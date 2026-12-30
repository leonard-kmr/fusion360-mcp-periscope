"""Discover evaluated bodies for the bridge's read-only geometry tools.

Fusion exposes root bodies separately from occurrence proxies. Walk those
collections in that order on the main thread and return plain references for
measurement and topology queries. Continuations store positions only. Neither
Fusion handles nor an earlier design snapshot survive between requests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from time import monotonic
from typing import TYPE_CHECKING, Any

from . import safe
from .geometry import GeometryContextError

if TYPE_CHECKING:
    from adsk.fusion import BRepBodies, BRepBody, Component, Design, Occurrence, OccurrenceList


_MAX_PAGE_SIZE = 200
_MAX_OWNERS_PER_PAGE = 500
_WORK_BUDGET_SECONDS = 4.0

# Encode two zero-based indices in one JSON-safe integer. Owner 0 is the root,
# so a root-only offset is just the body index. Direct owner lookup prevents
# repeated scans of thousands of empty occurrences on later pages.
_OWNER_STRIDE = 1 << 26
_MAX_OFFSET = (1 << 53) - 1


def _validate_request(offset: int, limit: int, scope: str) -> tuple[int, int]:
    if scope not in ("root", "all"):
        raise GeometryContextError("bad_request", "scope must be 'root' or 'all'.")
    if type(limit) is not int or not 1 <= limit <= _MAX_PAGE_SIZE:
        raise GeometryContextError("bad_request", f"limit must be an integer from 1 to {_MAX_PAGE_SIZE}.")
    if type(offset) is not int or not 0 <= offset <= _MAX_OFFSET:
        raise GeometryContextError("bad_request", "Use offset 0 or the previous page's next_offset.")
    return divmod(offset, _OWNER_STRIDE)


def _collection_count(
    collection: BRepBodies | OccurrenceList | None, label: str, collector: safe.Collector
) -> int | None:
    count = safe.count_of(collection, collector, label)
    if count is None or count < 0:
        collector.warn(label, message="Fusion did not provide a usable collection count.")
        return None
    return count


def _collection_item(
    collection: BRepBodies | OccurrenceList, index: int, label: str, collector: safe.Collector
) -> BRepBody | Occurrence | None:
    try:
        getter = getattr(collection, "item", None)
        item = getter(index) if callable(getter) else collection[index]
    except Exception as failure:  # Fusion proxies may fail on one item only.
        collector.warn(f"{label}.item({index})", failure)
        return None
    if item is None:
        collector.warn(f"{label}.item({index})", message="Fusion returned a null item.")
    return item


def _owner_reference(
    owner: Component | Occurrence, is_root: bool, collector: safe.Collector
) -> dict[str, Any]:
    """Cross the Fusion boundary once per owner, regardless of body count."""
    component = owner if is_root else safe.get(owner, "component", collector=collector)
    if component is None:
        collector.warn("Occurrence.component", message="Fusion did not return the owning component.")
    return {
        "owner": {
            "name": safe.get_str(component, "name", collector=collector),
            "token": safe.get(component, "entityToken", collector=collector),
        },
        "occurrence_path": None if is_root else safe.get(owner, "fullPathName", collector=collector),
    }


def _body_reference(
    body: BRepBody | None,
    body_index: int,
    owner_reference: dict[str, Any],
    is_root: bool,
    collector: safe.Collector,
) -> dict[str, Any]:
    reference = {**owner_reference, "index": body_index}
    if body is None:
        return {**reference, "error": "Fusion could not read this body."}
    reference.update({
        "name": safe.get_str(body, "name", collector=collector),
        "folder_path": None,
        "is_visible": safe.get_bool(body, "isVisible", collector=collector),
        "is_light_bulb_on": safe.get_bool(body, "isLightBulbOn", collector=collector),
    })

    # Never substitute a native component token for an instance in the assembly.
    # Two occurrences may expose the very same names at different positions.
    problem = None
    if safe.get(body, "isValid", collector=collector) is not True:
        problem = "Fusion reports an invalid body."
    elif not is_root:
        occurrence_path = owner_reference["occurrence_path"]
        context = safe.get(body, "assemblyContext", collector=collector)
        context_path = safe.get(context, "fullPathName", collector=collector)
        if not occurrence_path or context_path != occurrence_path:
            problem = "Cannot verify the body proxy's occurrence path."
    token = safe.get(body, "entityToken", collector=collector)
    if problem is None and (not isinstance(token, str) or not token.strip()):
        problem = "Fusion returned no body token."
    if problem:
        collector.warn(f"bRepBodies.item({body_index})", message=problem)
        reference["error"] = problem
    else:
        reference["token"] = token
    return reference


@dataclass
class _BodyPage:
    """Track counts independently of failures to read individual bodies."""

    offset: int
    limit: int
    deadline: float
    collector: safe.Collector = field(default_factory=safe.Collector)
    bodies: list[dict[str, Any]] = field(default_factory=list)
    next_offset: int | None = None
    stop_reason: str | None = None
    counted_owners: int = 0
    counted_bodies: int = 0

    def pause_before(self, owner_index: int, body_index: int) -> bool:
        position = owner_index * _OWNER_STRIDE + body_index
        if len(self.bodies) >= self.limit:
            self.stop_reason = "page_limit"
        elif owner_index - self.offset // _OWNER_STRIDE >= _MAX_OWNERS_PER_PAGE:
            self.stop_reason = "owner_limit"
        elif position != self.offset and monotonic() >= self.deadline:
            # Always allow the first position to make progress after a slow
            # collection lookup. Fusion property reads cannot be preempted.
            self.stop_reason = "time_budget"
        else:
            return False
        self.next_offset = position
        return True

    def read_owner(self, owner: Component | Occurrence, owner_index: int, start: int) -> None:
        collection = safe.get(owner, "bRepBodies", collector=self.collector)
        count = _collection_count(collection, "bRepBodies", self.collector)
        if count is None:
            return
        if count > _OWNER_STRIDE:
            raise GeometryContextError("unsupported", "Too many bodies in one owner to page safely.")
        if start > count:
            raise GeometryContextError("bad_request", "Body offset is past the collection. Restart at 0.")
        self.counted_owners += 1
        self.counted_bodies += count
        if start == count:
            return
        owner_reference = _owner_reference(owner, owner_index == 0, self.collector)
        for body_index in range(start, count):
            if self.pause_before(owner_index, body_index):
                return
            body = _collection_item(collection, body_index, "bRepBodies", self.collector)
            self.bodies.append(
                _body_reference(body, body_index, owner_reference, owner_index == 0, self.collector)
            )

    def result(self, scope: str, occurrence_count: int | None) -> dict[str, Any]:
        first_owner, first_body = divmod(self.offset, _OWNER_STRIDE)
        # A continuation can jump over uncounted owners. Do not invent totals
        # or replay all preceding collections just to count them.
        tail_counted = occurrence_count is not None and (
            self.counted_owners + first_owner == occurrence_count + 1
        )
        total = self.counted_bodies if tail_counted and first_owner == 0 else None
        remaining = self.counted_bodies - first_body - len(self.bodies) if tail_counted else None
        warnings = self.collector.as_list()
        reason = self.stop_reason
        if reason is None and warnings:
            reason = "read_failures"
        if reason is None and self.offset:
            reason = "prior_pages"
        return {
            "classification": "fusion_reported",
            "scope": scope,
            "offset": self.offset,
            "limit": self.limit,
            "next_offset": self.next_offset,
            "total": total,
            "returned": len(self.bodies),
            "remaining": remaining,
            "bodies": self.bodies,
            "coverage": {
                "complete": reason is None,
                "reason": reason,
                "total_note": None if total is not None else "This page did not count every owner.",
                "folder_paths_supported": False,
                "folder_note": "Fusion's BRepBody API does not expose browser folder membership.",
            },
            "warnings": warnings,
        }


def extract_bodies(
    design: Design, offset: int = 0, limit: int = 50, scope: str = "all"
) -> dict[str, Any]:
    """Page root bodies followed by occurrence proxies in Fusion collection order.

    Pass next_offset unchanged for the same scope and document. Start over
    after design edits. Each body index is local to its owning collection.
    """
    start_owner, start_body = _validate_request(offset, limit, scope)
    page = _BodyPage(offset, limit, monotonic() + _WORK_BUDGET_SECONDS)
    root = safe.get(design, "rootComponent", collector=page.collector)
    if root is None:
        raise GeometryContextError("not_found", "Fusion did not return the design's root component.")
    occurrences = None
    occurrence_count = 0
    if scope == "all":
        occurrences = safe.get(root, "allOccurrences", collector=page.collector)
        occurrence_count = _collection_count(occurrences, "allOccurrences", page.collector)
    if occurrence_count is not None and occurrence_count > _MAX_OFFSET // _OWNER_STRIDE:
        raise GeometryContextError("unsupported", "Too many occurrences to page safely. Use scope='root'.")
    if occurrence_count is not None and start_owner > occurrence_count:
        raise GeometryContextError("bad_request", "Occurrence offset is out of range. Restart at 0.")

    for owner_index in range(start_owner, (occurrence_count or 0) + 1):
        body_index = start_body if owner_index == start_owner else 0
        if page.pause_before(owner_index, body_index):
            break
        owner = root if owner_index == 0 else _collection_item(
            occurrences, owner_index - 1, "allOccurrences", page.collector
        )
        if owner is not None:
            page.read_owner(owner, owner_index, body_index)
        if page.next_offset is not None:
            break
    return {
        "document": safe.get_str(safe.get(design, "parentDocument"), "name"),
        "root_revision_id": safe.get_str(root, "revisionId"),
        **page.result(scope, occurrence_count),
    }
