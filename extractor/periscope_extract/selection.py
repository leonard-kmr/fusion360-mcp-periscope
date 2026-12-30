"""Read a bounded page of the user's picks on Fusion's main thread.

The bridge and dump script consume plain entity references and picked points.
Fusion exposes a mutable, ordered Selections collection without a revision ID.
A stateless cursor checks that collection before continuing across calls, so
no application object or entity proxy outlives the read.
"""

import hashlib
import json
import re
from time import monotonic
from typing import Any

from . import refs, safe
from .geometry import GeometryContextError

MAX_SELECTIONS = 200
_MAX_FINGERPRINT_ITEMS = 5000
_FINGERPRINT_BUDGET_SECONDS = 4.0
_CURSOR_PATTERN = re.compile(r"s1\.([1-9][0-9]{0,3})\.[0-9a-f]{64}")


def extract_selection(
    app: Any, cursor: str | None = None, limit: int = MAX_SELECTIONS
) -> dict[str, Any]:
    """Keep count as the full selection size for clients predating pagination."""
    offset = _validated_offset(cursor, limit)
    collector = safe.Collector()
    ui = safe.get(app, "userInterface", collector=collector)
    selections = safe.get(ui, "activeSelections", collector=collector)
    count = safe.count_of(selections, collector)
    if count is None:
        if cursor is not None:
            raise _stale_cursor()
        return {
            "selection": [],
            "count": 0,
            "total": None,
            "returned": 0,
            "remaining": None,
            "next_cursor": None,
            "note": "Fusion's selection set is unavailable.",
            "warnings": collector.as_list(),
        }

    end = min(offset + limit, count)
    next_cursor = _check_page(app, selections, count, cursor, offset, end, collector)
    items = [_read_slot(selections, index, collector) for index in range(offset, end)]
    payload = {
        "selection": items,
        "count": count,
        "total": count,
        "returned": len(items),
        "remaining": count - end,
        "next_cursor": next_cursor,
        "active_command": safe.get_str(ui, "activeCommand", collector=collector),
    }
    if count == 0:
        payload["note"] = "Nothing is selected in Fusion right now."
    if end < count:
        span = f"the first {end}" if offset == 0 else f"{offset + 1} through {end}"
        payload["truncated"] = f"Reported {span} of {count} selected entities."
    if collector.warnings:
        payload["warnings"] = _group_warnings(collector)
    return payload


def _validated_offset(cursor: str | None, limit: int) -> int:
    if type(limit) is not int or not 1 <= limit <= MAX_SELECTIONS:
        raise GeometryContextError(
            "bad_request", f"Selection limit must be an integer from 1 through {MAX_SELECTIONS}."
        )
    if cursor is None:
        return 0
    match = _CURSOR_PATTERN.fullmatch(cursor) if isinstance(cursor, str) else None
    if match is None:
        raise GeometryContextError("bad_request", "Invalid selection cursor, restart without it.")
    return int(match.group(1))


def _stale_cursor() -> GeometryContextError:
    return GeometryContextError(
        "bad_request",
        "The selection or active document changed or cannot be verified. "
        "Please restart get_selection without a cursor.",
    )


def _check_page(
    app: Any,
    selections: Any,
    count: int,
    cursor: str | None,
    offset: int,
    end: int,
    collector: safe.Collector,
) -> str | None:
    if cursor is None and end == count:
        # A complete one-call result does not need document or token identity.
        return None
    if offset >= count:
        raise _stale_cursor()
    try:
        fingerprint = _fingerprint(app.activeDocument, selections, count)
    except Exception as exc:  # Fusion proxies may be stale or lack a stable token.
        if cursor is not None:
            raise _stale_cursor() from exc
        collector.warn(
            "selection.paging", exc,
            "Cannot verify a continuation. Narrow the selection or retry the first page.",
        )
        return None
    if cursor is not None and cursor != _cursor_for(fingerprint, offset):
        raise _stale_cursor()
    return _cursor_for(fingerprint, end) if end < count else None


def _cursor_for(fingerprint: bytes, offset: int) -> str:
    # Bind the offset to this snapshot to catch accidental cursor edits.
    checksum = hashlib.sha256(fingerprint + str(offset).encode("ascii")).hexdigest()
    return f"s1.{offset}.{checksum}"


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing {field} for selection paging.")
    return value


def _document_identity(document: Any) -> tuple[str, str, str | None]:
    # Copies can share a creationId, and new documents have no DataFile.
    return (
        _identifier(document.creationId, "creationId"),
        _identifier(document.name, "document name"),
        _identifier(document.dataFile.id, "dataFile.id") if document.isSaved else None,
    )


def _pick_identity(pick: Any, index: int) -> bytes:
    entity = pick.entity
    if not entity.isValid:
        raise ValueError(f"Invalid selected entity at index {index}.")
    occurrence = getattr(entity, "assemblyContext", None)
    point = pick.point
    # Fusion can issue different tokens for the same object. Treat token
    # drift conservatively as a reason to restart this pagination sequence.
    identity = (
        entity.objectType,
        _identifier(entity.entityToken, "entityToken"),
        _identifier(occurrence.entityToken, "occurrence token") if occurrence is not None else None,
        (point.x, point.y, point.z) if point is not None else None,
    )
    return json.dumps(identity, allow_nan=False).encode("utf-8")


def _fingerprint(document: Any, selections: Any, count: int) -> bytes:
    """Check all picks, even changes past the page that would otherwise be returned."""
    if count > _MAX_FINGERPRINT_ITEMS:
        raise ValueError(f"Selection verification limit is {_MAX_FINGERPRINT_ITEMS} picks.")
    deadline = monotonic() + _FINGERPRINT_BUDGET_SECONDS
    snapshot = (_document_identity(document), count)
    checksum = hashlib.sha256(json.dumps(snapshot).encode("utf-8"))
    for index in range(count):
        if monotonic() >= deadline:
            raise TimeoutError("Selection verification exceeded its time budget.")
        checksum.update(_pick_identity(selections.item(index), index))
    return checksum.digest()


def _group_warnings(collector: safe.Collector) -> list[dict[str, Any]]:
    grouped = {}
    for warning in collector.warnings:
        key = (warning["where"], warning.get("error"), warning.get("message"))
        entry = grouped.setdefault(key, {**warning, "count": 0})
        entry["count"] += 1
    return list(grouped.values())


def _read_slot(selections: Any, index: int, collector: safe.Collector) -> dict[str, Any]:
    try:
        selection = selections.item(index)
        if selection is None:
            raise ValueError("Fusion returned no selection at this index.")
        return _selection(selection, collector)
    except Exception as exc:  # Keep the source index and all subsequent picks.
        return {"where": f"selection[{index}]", "error": safe.exception_summary(exc)}


def _selection(selection: Any, collector: safe.Collector) -> dict[str, Any]:
    entity = safe.get(selection, "entity", collector=collector)
    if entity is None:
        raise ValueError("Fusion returned no entity for this selection.")
    node = dict(refs.entity_ref(entity, collector) or {})
    node["object_type"] = safe.object_type(entity)

    # Walk up to the owning occurrence and component so the answer can be
    # phrased the way the Browser reads.
    context = safe.get(entity, "assemblyContext", collector=collector)
    if context is not None:
        node["occurrence"] = refs.occurrence_ref(context, collector)

    # Both properties are part of the face and edge API. For other selections
    # these are optional subtype probes, so absence is expected.
    topology_collector = collector if node.get("type") in ("BRepFace", "BRepEdge") else None
    body = safe.get(entity, "body", collector=topology_collector)
    if body is not None:
        node["body"] = safe.prune({
            "name": safe.get_str(body, "name", collector=collector),
            "token": safe.get_str(body, "entityToken", collector=collector),
        }) or None

    point = safe.get(selection, "point", collector=collector)
    coords = refs.point3d(point, collector)
    if coords:
        node["picked_point_cm"] = coords

    # Faces and edges have geometry worth naming: "the cylindrical face" is a
    # far more useful thing to tell a user than "BRepFace".
    geometry = safe.get(entity, "geometry", collector=topology_collector)
    if geometry is not None:
        node["geometry_type"] = safe.short_type(geometry)

    return safe.prune(node)
