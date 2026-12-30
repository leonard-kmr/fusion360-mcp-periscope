"""Discover measurable faces and edges on one evaluated Fusion B-Rep body.

The bridge provides a resolved design and a body inventory token. This layer
reads indexed native or occurrence-context collections on the Fusion thread,
delegates analytic reads to topology_descriptors and returns plain JSON data.
It retains no proxies between requests. Offsets index the source collection,
so even a sparse filter can advance without an unbounded walk.
"""

from __future__ import annotations

from time import monotonic
from typing import TYPE_CHECKING, Any

from . import refs, safe
from .geometry import GeometryContextError
from .topology_descriptors import describe_geometry

if TYPE_CHECKING:
    from adsk.fusion import BRepBody, BRepEdge, BRepEdges, BRepFace, BRepFaces, Design

_GEOMETRY_TYPES = {
    "faces": ("Plane", "Cylinder"),
    "edges": ("Circle3D", "Arc3D", "Line3D"),
}
_MAX_RESULTS = 100
_SCAN_LIMIT = 500
_TIME_BUDGET_SECONDS = 3.0


def extract_body_topology(
    design: Design,
    body_token: str,
    kind: str = "faces",
    geometry_type: str | None = None,
    offset: int = 0,
    limit: int = 25,
) -> dict[str, Any]:
    """Return one bounded page of tokens and analytic geometry from a body."""
    geometry_filter = _validate_request(body_token, kind, geometry_type, offset, limit)
    body = _resolve_body(design, body_token)
    collector = safe.Collector()
    context = _body_context(body, collector)
    collection = safe.get(body, kind, collector=collector)
    total = safe.count_of(collection, collector)
    if total is None or total < 0:
        raise GeometryContextError(
            "unsupported", f"Fusion could not read the body's {kind} collection.",
            collector.as_list(),
        )
    if offset > total:
        raise GeometryContextError("bad_request", f"offset exceeds the {kind} count of {total}.")

    entities, position, reason = _scan_collection(
        collection, total, offset, limit, geometry_filter, context["body"]["occurrence_path"], collector
    )
    if collector.warnings and reason is None:
        reason = "read_failures"
    return {
        **context,
        "document": safe.get_str(safe.get(design, "parentDocument"), "name"),
        "classification": "fusion_reported",
        "length_unit": refs.INTERNAL_LENGTH_UNIT,
        "kind": kind,
        "geometry_type": geometry_filter,
        "entities": entities,
        "offset": offset,
        "total": total,
        "scanned": position - offset,
        "returned": len(entities),
        "remaining": total - position,
        "next_offset": position if position < total else None,
        "coverage": {
            "complete": offset == 0 and reason is None,
            "reason": reason or ("prior_pages" if offset else None),
            "counts": "total and remaining count source entries before filtering.",
        },
        "warnings": collector.as_list(),
    }


def _validate_request(
    body_token: str, kind: str, geometry_type: str | None, offset: int, limit: int
) -> str | None:
    if not isinstance(body_token, str) or not body_token.strip():
        raise GeometryContextError("bad_request", "body_token must be a non-empty string.")
    if not isinstance(kind, str) or kind not in _GEOMETRY_TYPES:
        raise GeometryContextError("bad_request", "kind must be 'faces' or 'edges'.")
    if type(offset) is not int or offset < 0:
        raise GeometryContextError("bad_request", "offset must be a non-negative integer.")
    if type(limit) is not int or not 1 <= limit <= _MAX_RESULTS:
        raise GeometryContextError("bad_request", f"limit must be an integer from 1 to {_MAX_RESULTS}.")
    if geometry_type is None:
        return None
    for candidate in _GEOMETRY_TYPES[kind]:
        if isinstance(geometry_type, str) and geometry_type.lower() in (
            candidate.lower(), candidate.removesuffix("3D").lower()
        ):
            return candidate
    allowed = ", ".join(_GEOMETRY_TYPES[kind])
    raise GeometryContextError("bad_request", f"Use {allowed} for {kind}, or omit geometry_type.")


def _resolve_body(design: Design, body_token: str) -> BRepBody:
    """Check the raw match count before touching any candidate.

    A generic best-effort iteration could drop an unreadable second match,
    inadvertently treating an ambiguous token as unique.
    """
    collector = safe.Collector()
    matches = safe.call(design, "findEntityByToken", body_token, collector=collector)
    match_count = safe.count_of(matches, collector)
    if collector.warnings or not match_count:
        raise GeometryContextError(
            "not_found", "Cannot resolve body_token in this design.", collector.as_list()
        )
    if match_count != 1:
        raise GeometryContextError(
            "ambiguous_token", "Multiple entities match body_token.", {"candidate_count": match_count}
        )
    try:
        body = _item_at(matches, 0)
    except Exception as error:
        raise GeometryContextError(
            "not_found", "Fusion could not read the body match.", safe.exception_summary(error)
        ) from error
    if safe.get(body, "isValid", collector=collector) is not True:
        raise GeometryContextError("not_found", "Invalid or unreadable body.", collector.as_list())
    if safe.short_type(body) != "BRepBody":
        raise GeometryContextError("unsupported", "body_token must resolve to a BRepBody.")
    return body


def _item_at(collection: Any, index: int) -> Any:
    """Support both Fusion's indexed collections and its Python vectors."""
    getter = getattr(collection, "item", None)
    return getter(index) if callable(getter) else collection[index]


def _body_context(body: BRepBody, collector: safe.Collector) -> dict[str, Any]:
    """Keep proxy coordinates and identity together, without re-transforming."""
    occurrence = safe.get(body, "assemblyContext", collector=collector)
    owner = safe.get(body, "parentComponent", collector=collector)
    path = safe.get(occurrence, "fullPathName", collector=collector)
    if collector.warnings or owner is None or (occurrence is not None and not path):
        raise GeometryContextError(
            "unsupported", "Unable to establish the body's coordinate frame.", collector.as_list()
        )
    return {
        "body": {
            "name": safe.get_str(body, "name", collector=collector),
            "token": safe.get(body, "entityToken", collector=collector),
            "revision_id": safe.get_str(body, "revisionId"),
            "owner": {
                "name": safe.get_str(owner, "name", collector=collector),
                "token": safe.get(owner, "entityToken", collector=collector),
            },
            "occurrence_path": path,
        },
        "assembly_context": refs.occurrence_ref(occurrence, collector),
        "coordinate_system": "assembly_context" if occurrence is not None else "native_component_context",
    }


def _scan_collection(
    collection: BRepFaces | BRepEdges,
    total: int,
    offset: int,
    limit: int,
    geometry_filter: str | None,
    occurrence_path: str | None,
    collector: safe.Collector,
) -> tuple[list[dict[str, Any]], int, str | None]:
    """Charge every examined index to the budget, even filter misses."""
    entities = []
    deadline = monotonic() + _TIME_BUDGET_SECONDS
    for index in range(offset, total):
        if len(entities) == limit:
            return entities, index, "page_limit"
        if index - offset >= _SCAN_LIMIT:
            return entities, index, "scan_limit"
        if index > offset and monotonic() >= deadline:
            return entities, index, "time_budget"
        try:
            entity = _item_at(collection, index)
            row = _entity_row(entity, index, geometry_filter, occurrence_path, collector)
            if row:
                entities.append(row)
        except Exception as error:  # Keep later entities reachable after a stale proxy.
            collector.warn(f"topology[{index}]", error)
    return entities, total, None


def _entity_row(
    entity: BRepFace | BRepEdge,
    index: int,
    geometry_filter: str | None,
    occurrence_path: str | None,
    collector: safe.Collector,
) -> dict[str, Any] | None:
    if entity is None or entity.isValid is not True:
        raise ValueError("Invalid or missing topology entity.")
    if occurrence_path is not None:
        context = entity.assemblyContext
        if context is None or context.fullPathName != occurrence_path:
            raise ValueError("Topology entity does not share the body's occurrence path.")
    descriptor = describe_geometry(entity, collector, geometry_filter=geometry_filter)
    if not descriptor:
        return None
    token = entity.entityToken
    if not isinstance(token, str) or not token.strip():
        raise ValueError("No usable entity token.")
    return {"index": index, "token": token, "type": safe.short_type(entity), **descriptor}
