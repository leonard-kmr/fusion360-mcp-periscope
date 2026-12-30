"""Verify read-only body discovery without a running Fusion instance.

The shared Fusion doubles supply ownership and collection semantics. Synthetic
bodies exercise the inventory's paging and proxy guarantees, then pass the
discovered tokens directly to the production precise-bounds extractor.
"""

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

_REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPOSITORY / "extractor"))
sys.path.insert(0, str(_REPOSITORY / "tests"))

import fakefusion  # noqa: E402
from periscope_extract import bodies  # noqa: E402
from periscope_extract.geometry import GeometryContextError, extract_geometry_context  # noqa: E402


def _design() -> fakefusion.Design:
    root = fakefusion.Component("Fixture")
    root.preciseBoundingBox = SimpleNamespace(
        minPoint=SimpleNamespace(x=0.0, y=0.0, z=0.0),
        maxPoint=SimpleNamespace(x=15.0, y=2.5, z=10.0),
    )
    design = fakefusion.Design(root, SimpleNamespace(markerPosition=42), [], [])
    design.parentDocument = SimpleNamespace(name="Example", isModified=True)
    return design


def _body(
    component: fakefusion.Component, token: str, occurrence: fakefusion.Occurrence | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        objectType="adsk::fusion::BRepBody",
        isValid=True,
        name="Plate",
        entityToken=token,
        parentComponent=component,
        assemblyContext=occurrence,
        isVisible=False,
        isLightBulbOn=True,
        revisionId="body-revision",
        preciseBoundingBox=getattr(component, "preciseBoundingBox", None),
    )


def test_root_bodies_feed_precise_bounds_without_selection_or_occurrences() -> None:
    design = _design()
    root = design.rootComponent
    by_token = {f"body-{index}": _body(root, f"body-{index}") for index in range(24)}
    root.bRepBodies = fakefusion.Collection(by_token.values())
    design.findEntityByToken = lambda token: [by_token[token]]

    page = bodies.extract_bodies(design)
    assert page["coverage"]["complete"] and not page["warnings"]
    assert page["document"] == "Example" and page["root_revision_id"] == root.revisionId
    assert page["total"] == page["returned"] == 24
    assert page["remaining"] == 0 and page["next_offset"] is None
    first = page["bodies"][0]
    assert first["owner"] == {"name": root.name, "token": root.entityToken}
    assert first["occurrence_path"] is None and first["folder_path"] is None
    assert page["coverage"]["folder_paths_supported"] is False
    assert first["is_visible"] is False and first["is_light_bulb_on"] is True
    tokens = [entry["token"] for entry in page["bodies"]]
    assert tokens == list(by_token)
    bounds = extract_geometry_context(design, entity_tokens=tokens)
    assert bounds["coverage"]["complete"] and bounds["coverage"]["resolved_entities"] == 24
    extents = bounds["entities"][0]["bounds"]["extents"]
    assert [extents[axis]["display"] for axis in "xyz"] == ["150.00 mm", "25.00 mm", "100.00 mm"]
    assert design.timeline.markerPosition == 42 and design.parentDocument.isModified
    assert all(not body.isVisible and body.isLightBulbOn for body in by_token.values())


def test_root_pages_skip_unrequested_bodies_and_do_not_truncate_tokens() -> None:
    design = _design()
    root = design.rootComponent
    long_token = "T" * 5000
    root.bRepBodies = [fakefusion.Hostile(), _body(root, long_token), _body(root, "last")]
    root.allOccurrences = fakefusion.Hostile()
    middle = bodies.extract_bodies(design, scope="root", offset=1, limit=1)
    assert not middle["warnings"]
    assert middle["coverage"]["reason"] == "page_limit"
    assert middle["bodies"][0]["token"] == long_token
    assert middle["total"] == 3 and middle["remaining"] == 1
    final = bodies.extract_bodies(design, scope="root", offset=middle["next_offset"])
    assert [entry["token"] for entry in final["bodies"]] == ["last"]
    assert final["coverage"]["reason"] == "prior_pages"
    assert final["remaining"] == 0 and final["next_offset"] is None


def test_same_named_bodies_use_distinct_nested_proxies_and_preserve_order() -> None:
    design = _design()
    root = design.rootComponent
    root.bRepBodies.append(_body(root, "root"))
    shared = fakefusion.Component("Holder")
    shared.bRepBodies.append(_body(shared, "native"))
    for path in ("Top:1+Holder:1", "Top:2+Holder:1"):
        occurrence = fakefusion.Occurrence("Holder:1", shared, path=path)
        occurrence.bRepBodies.append(_body(shared, f"proxy:{path}", occurrence))
        root.allOccurrences.append(occurrence)
    first = bodies.extract_bodies(design, limit=1)
    assert first["total"] is None and first["coverage"]["total_note"]
    second = bodies.extract_bodies(design, offset=first["next_offset"], limit=1)
    third = bodies.extract_bodies(design, offset=second["next_offset"], limit=1)
    assert third["next_offset"] is None and third["remaining"] == 0
    combined = first["bodies"] + second["bodies"] + third["bodies"]
    assert [entry["name"] for entry in combined] == ["Plate"] * 3
    assert [entry["token"] for entry in combined] == [
        "root", "proxy:Top:1+Holder:1", "proxy:Top:2+Holder:1",
    ]
    assert [entry["occurrence_path"] for entry in combined] == [
        None, "Top:1+Holder:1", "Top:2+Holder:1",
    ]
    complete = bodies.extract_bodies(design)
    assert complete["bodies"] == combined and complete["total"] == 3
    assert complete["coverage"]["complete"]


def test_owner_budget_advances_past_empty_occurrences(monkeypatch: pytest.MonkeyPatch) -> None:
    design = _design()
    root = design.rootComponent
    empty = fakefusion.Occurrence("Empty:1", root)
    last = fakefusion.Occurrence("Part:1", root)
    last.bRepBodies.append(_body(root, "end", last))
    root.allOccurrences = [empty, last]
    monkeypatch.setattr(bodies, "_MAX_OWNERS_PER_PAGE", 2)
    partial = bodies.extract_bodies(design)
    assert not partial["bodies"] and partial["next_offset"] > 0
    assert partial["coverage"]["reason"] == "owner_limit"
    final = bodies.extract_bodies(design, offset=partial["next_offset"])
    assert final["bodies"][0]["token"] == "end" and final["next_offset"] is None


def test_time_budget_makes_progress_without_skipping_bodies(monkeypatch: pytest.MonkeyPatch) -> None:
    design = _design()
    root = design.rootComponent
    root.bRepBodies = [_body(root, "first"), _body(root, "second")]
    monkeypatch.setattr(bodies, "_WORK_BUDGET_SECONDS", 0)
    first = bodies.extract_bodies(design)
    assert first["coverage"]["reason"] == "time_budget"
    assert first["returned"] == first["remaining"] == first["next_offset"] == 1
    last = bodies.extract_bodies(design, offset=first["next_offset"])
    assert last["bodies"][0]["token"] == "second" and last["next_offset"] is None


def test_unusable_items_leave_explicit_gaps_and_keep_later_tokens() -> None:
    class BrokenCollection(fakefusion.Collection):
        def item(self, index: int) -> object:
            if index == 0:
                raise RuntimeError("unreadable slot")
            return super().item(index)

    design = _design()
    root = design.rootComponent
    stale = _body(root, "stale")
    stale.isValid = False
    root.bRepBodies = BrokenCollection([None, None, stale, _body(root, ""), _body(root, "ok")])
    occurrence = fakefusion.Occurrence("Holder:1", root)
    occurrence.bRepBodies.append(_body(root, "wrong-native"))
    root.allOccurrences.append(occurrence)
    result = bodies.extract_bodies(design)
    assert result["total"] == 6 and result["coverage"]["reason"] == "read_failures"
    assert [item.get("token") for item in result["bodies"]] == [None] * 4 + ["ok", None]
    assert all("error" in item for item in result["bodies"] if "token" not in item)
    assert "unreadable slot" in result["warnings"][0]["error"]


def test_unavailable_owners_do_not_look_empty_or_hide_root_bodies() -> None:
    design = _design()
    root = design.rootComponent
    root.bRepBodies.append(_body(root, "root"))
    for unavailable in (None, [None, fakefusion.Hostile()]):
        root.allOccurrences = unavailable
        result = bodies.extract_bodies(design)
        assert result["warnings"] and not result["coverage"]["complete"]
        assert result["total"] is None and result["remaining"] is None
        assert result["bodies"][0]["token"] == "root"
    root.bRepBodies = None
    missing = bodies.extract_bodies(design, scope="root")
    assert missing["total"] is None and missing["warnings"]


def test_missing_component_metadata_warns_without_losing_verified_proxy() -> None:
    design = _design()
    root = design.rootComponent
    occurrence = fakefusion.Occurrence("Holder:1", None)
    occurrence.bRepBodies.append(_body(root, "proxy", occurrence))
    root.allOccurrences.append(occurrence)
    result = bodies.extract_bodies(design)
    assert result["total"] == 1 and not result["coverage"]["complete"]
    assert result["warnings"][0]["where"] == "Occurrence.component"
    assert result["bodies"][0]["token"] == "proxy"
    assert result["bodies"][0]["owner"]["name"] is None


def test_empty_design_and_exact_page_endpoint_are_distinct_from_read_errors() -> None:
    design = _design()
    empty = bodies.extract_bodies(design)
    assert empty["total"] == 0 and not empty["bodies"] and empty["coverage"]["complete"]
    design.rootComponent.bRepBodies.append(_body(design.rootComponent, "only"))
    end = bodies.extract_bodies(design, offset=1)
    assert end["total"] == 1 and end["remaining"] == end["returned"] == 0
    assert end["next_offset"] is None and not end["warnings"]


@pytest.mark.parametrize("arguments", [
    {"offset": -1}, {"offset": 1.5}, {"offset": True}, {"offset": 1 << 53},
    {"offset": 1}, {"offset": 1 << 26}, {"limit": 0}, {"limit": False},
    {"limit": 201}, {"limit": "10"}, {"scope": "active"},
])
def test_invalid_or_stale_pages_are_rejected(arguments: dict[str, object]) -> None:
    with pytest.raises(GeometryContextError) as failure:
        bodies.extract_bodies(_design(), **arguments)
    assert failure.value.code == "bad_request"


def test_no_root_and_unrepresentable_collection_sizes_fail_explicitly() -> None:
    design = _design()
    oversized = SimpleNamespace(count=1 << 27)
    design.rootComponent.allOccurrences = oversized
    with pytest.raises(GeometryContextError) as failure:
        bodies.extract_bodies(design)
    assert failure.value.code == "unsupported"
    design.rootComponent.bRepBodies = oversized
    with pytest.raises(GeometryContextError) as failure:
        bodies.extract_bodies(design, scope="root")
    assert failure.value.code == "unsupported"
    design.rootComponent = None
    with pytest.raises(GeometryContextError) as failure:
        bodies.extract_bodies(design)
    assert failure.value.code == "not_found"
