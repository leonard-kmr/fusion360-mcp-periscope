"""Verify read-only topology discovery between inventory and measurement.

Small Fusion-shaped objects exercise indexed traversal, context, failure
reporting and analytic values without importing adsk or requiring selection.
The centre-distance round trip uses the production measurement extractor.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extractor"))

from periscope_extract import measure, topology  # noqa: E402
from periscope_extract.geometry import GeometryContextError  # noqa: E402
from periscope_extract.topology import extract_body_topology  # noqa: E402


class _Collection:
    """Fusion collections support count/item, with no iteration guarantee."""

    def __init__(self, *items: object) -> None:
        self.items = items
        self.count = len(items)
        self.read_indices: list[int] = []

    def item(self, index: int) -> object:
        self.read_indices.append(index)
        result = self.items[index]
        if isinstance(result, Exception):
            raise result
        return result


def _point(x: float, y: float, z: float) -> SimpleNamespace:
    return SimpleNamespace(x=x, y=y, z=z)


def _surface(name: str, **properties: Any) -> SimpleNamespace:
    return SimpleNamespace(objectType=f"adsk::core::{name}", **properties)


def _face(geometry: object, token: str = "face") -> SimpleNamespace:
    return SimpleNamespace(
        objectType="adsk::fusion::BRepFace", entityToken=token, isValid=True,
        geometry=geometry, pointOnFace=_point(5, 0, 1), isParamReversed=True,
    )


def _bore() -> SimpleNamespace:
    face = _face(_surface(
        "Cylinder", origin=_point(1, 0.75, -3), axis=_point(0, 0, 1), radius=0.25
    ), "bore")
    face.pointOnFace = _point(1.25, 0.75, -2.95)
    return face


def _plane() -> SimpleNamespace:
    return _face(_surface("Plane", origin=_point(0, 0, 0), normal=_point(0, 1, 0)), "base")


def _edge(body: object, shape: str, token: str, x: float = 1) -> SimpleNamespace:
    geometry = _surface(
        shape, center=_point(x, 0.75, -3), normal=_point(0, 0, 1), radius=0.25,
        startPoint=_point(x + 0.25, 0.75, -3), endPoint=_point(x - 0.25, 0.75, -3),
    )
    return SimpleNamespace(
        objectType="adsk::fusion::BRepEdge", entityToken=token, isValid=True,
        geometry=geometry, body=body, assemblyContext=None,
    )


@pytest.fixture
def body() -> SimpleNamespace:
    component = SimpleNamespace(
        objectType="adsk::fusion::Component", name="Plate", entityToken="parent", isValid=True
    )
    return SimpleNamespace(
        objectType="adsk::fusion::BRepBody", isValid=True, name="Mount",
        entityToken="mount", parentComponent=component, assemblyContext=None,
        revisionId="revision-1", faces=_Collection(_plane(), _bore()), edges=_Collection(),
    )


def _design(*matches: object) -> SimpleNamespace:
    return SimpleNamespace(
        findEntityByToken=lambda token: matches if token == "mount" else [],
        parentDocument=SimpleNamespace(name="Example plate"),
    )


def test_geometry_is_evaluated_in_body_frame(body: SimpleNamespace) -> None:
    result = extract_body_topology(_design(body), "mount")
    assert result["coordinate_system"] == "native_component_context"
    assert result["body"]["owner"] == {"name": "Plate", "token": "parent"}
    assert result["length_unit"] == "cm"
    assert result["classification"] == "fusion_reported"
    assert result["coverage"]["complete"] and result["next_offset"] is None
    assert not result["warnings"]
    plane, bore = result["entities"]
    assert plane["geometry"] == {
        "point_on_face_cm": [5, 0, 1], "normal": [0, 1, 0], "is_param_reversed": True,
    }
    assert bore["geometry"] == {
        "point_on_face_cm": [1.25, 0.75, -2.95],
        "axis_origin_cm": [1, 0.75, -3], "axis": [0, 0, 1], "radius_cm": 0.25,
    }
    assert bore["type"] == "BRepFace" and bore["token"] == "bore"
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize(("wall_gap_mm", "height_mm"), [(5.44236, 7.19486), (4.5975, 6.35)])
def test_axis_height_uses_reported_geometry_instead_of_a_nominal_target(
    body: SimpleNamespace, wall_gap_mm: float, height_mm: float
) -> None:
    # Two synthetic fixtures share the same radius and have different datums.
    # A sampled wall point is offset from the axis by the actual radius.
    plane, bore = body.faces.items
    bore.geometry.radius = 0.17525
    bore.geometry.origin = _point(1, 1, -3)
    bore.pointOnFace = _point(1, 1 - bore.geometry.radius, -2.95)
    plane.pointOnFace = _point(1, bore.pointOnFace.y - wall_gap_mm / 10, -2.95)
    result = extract_body_topology(_design(body), "mount")
    datum, cylinder = [item["geometry"] for item in result["entities"]]
    assert datum["normal"] == [0, 1, 0] and cylinder["axis"] == [0, 0, 1]
    bottom = datum["point_on_face_cm"][1]
    assert 10 * (cylinder["axis_origin_cm"][1] - bottom) == pytest.approx(height_mm)
    assert 10 * (cylinder["point_on_face_cm"][1] - bottom) == pytest.approx(wall_gap_mm)


def test_occurrence_context_and_tokens_survive_filtering(body: SimpleNamespace) -> None:
    body.assemblyContext = SimpleNamespace(
        name="Plate:2", fullPathName="Fixture:1+Plate:2",
        entityToken="occurrence", component=body.parentComponent,
    )
    for face in body.faces.items:
        face.assemblyContext = body.assemblyContext
    result = extract_body_topology(_design(body), "mount", geometry_type="cylinder")
    assert result["coordinate_system"] == "assembly_context"
    assert result["assembly_context"]["token"] == "occurrence"
    assert result["body"]["occurrence_path"] == "Fixture:1+Plate:2"
    assert result["total"] == result["scanned"] == 2 and result["returned"] == 1
    assert result["entities"][0]["geometry_type"] == "Cylinder"
    assert result["entities"][0]["index"] == 1


def test_mismatched_proxy_cannot_supply_native_geometry(body: SimpleNamespace) -> None:
    body.assemblyContext = SimpleNamespace(
        name="Plate:2", fullPathName="Fixture:1+Plate:2",
        entityToken="occurrence", component=body.parentComponent,
    )
    for face in body.faces.items:
        face.assemblyContext = None
    result = extract_body_topology(_design(body), "mount")
    assert result["entities"] == [] and result["coverage"]["reason"] == "read_failures"
    assert "occurrence path" in result["warnings"][0]["error"]


def test_discovered_circle_and_arc_tokens_feed_measurement(body: SimpleNamespace) -> None:
    first = _edge(body, "Circle3D", "first")
    second = _edge(body, "Arc3D", "second", x=8)
    body.edges = _Collection(first, second, _edge(body, "Line3D", "line"))
    design = _design(body)
    matches = {"mount": [body], "first": [first], "second": [second]}
    design.findEntityByToken = matches.get
    circle = extract_body_topology(design, "mount", "edges", "circle")["entities"][0]
    arc = extract_body_topology(design, "mount", "edges", "Arc3D")["entities"][0]
    line = extract_body_topology(design, "mount", "edges", "line")["entities"][0]
    assert circle["geometry"] == {
        "center_cm": [1, 0.75, -3], "radius_cm": 0.25, "normal": [0, 0, 1],
    }
    assert arc["geometry"]["start_point_cm"] == [8.25, 0.75, -3]
    assert line["geometry"]["end_point_cm"] == [0.75, 0.75, -3]
    result = measure(None, design, "center_distance", circle["token"], arc["token"])
    assert result["value"] == 7 and result["internal_unit"] == "cm"


def test_paging_advances_by_examined_entries_and_stops_before_next(body: SimpleNamespace) -> None:
    body.faces = _Collection(_plane(), _bore(), _plane(), _bore())
    design = _design(body)
    first = extract_body_topology(design, "mount", geometry_type="Cylinder", limit=1)
    assert first["next_offset"] == first["remaining"] == 2
    assert body.faces.read_indices == [0, 1]
    assert first["coverage"]["reason"] == "page_limit"
    second = extract_body_topology(design, "mount", geometry_type="Cylinder", offset=2)
    assert second["entities"][0]["index"] == 3
    assert second["remaining"] == 0 and second["next_offset"] is None
    assert body.faces.read_indices == [0, 1, 2, 3]
    assert second["coverage"]["reason"] == "prior_pages"


def test_sparse_filter_can_resume_after_empty_page(body: SimpleNamespace) -> None:
    body.faces = _Collection(*([_plane()] * 500), _bore())
    first = extract_body_topology(_design(body), "mount", geometry_type="Cylinder")
    assert first["entities"] == [] and first["next_offset"] == 500
    assert first["coverage"]["reason"] == "scan_limit"
    second = extract_body_topology(
        _design(body), "mount", geometry_type="Cylinder", offset=first["next_offset"]
    )
    assert second["entities"][0]["index"] == 500 and second["next_offset"] is None


def test_time_budget_always_allows_progress(
    body: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = iter([0.0, 10.0])
    monkeypatch.setattr(topology, "monotonic", lambda: next(clock))
    result = extract_body_topology(_design(body), "mount", geometry_type="Cylinder")
    assert result["coverage"]["reason"] == "time_budget"
    assert result["next_offset"] == 1


@pytest.mark.parametrize("arguments", [
    {"body_token": " "}, {"body_token": 2}, {"kind": "vertices"}, {"kind": []},
    {"geometry_type": "circle"}, {"geometry_type": 2}, {"kind": "edges", "geometry_type": "plane"},
    {"offset": -1}, {"offset": False}, {"limit": 1.5}, {"limit": 0}, {"limit": 101},
])
def test_malformed_requests_fail_before_design_access(arguments: dict[str, Any]) -> None:
    with pytest.raises(GeometryContextError) as caught:
        extract_body_topology(None, **{"body_token": "mount", **arguments})
    assert caught.value.code == "bad_request"


def test_past_end_offset_is_rejected_but_empty_collection_is_complete(body: SimpleNamespace) -> None:
    with pytest.raises(GeometryContextError) as caught:
        extract_body_topology(_design(body), "mount", offset=3)
    assert caught.value.code == "bad_request"
    result = extract_body_topology(_design(body), "mount", "edges")
    assert result["coverage"]["complete"] and result["total"] == 0


@pytest.mark.parametrize(("matches", "code"), [
    ([], "not_found"), ([None], "not_found"), ([_plane()], "unsupported"),
    ([SimpleNamespace(isValid=False)], "not_found"),
    (_Collection(RuntimeError("stale")), "not_found"),
    (_Collection(_plane(), RuntimeError("stale")), "ambiguous_token"),
])
def test_nonunique_and_invalid_matches_fail_closed(matches: object, code: str) -> None:
    design = SimpleNamespace(findEntityByToken=lambda token: matches)
    with pytest.raises(GeometryContextError) as caught:
        extract_body_topology(design, "mount")
    assert caught.value.code == code
    if code == "ambiguous_token":
        assert matches.read_indices == []


@pytest.mark.parametrize("missing", ["assemblyContext", "parentComponent", "faces"])
def test_no_fabricated_frame_or_empty_success(body: SimpleNamespace, missing: str) -> None:
    delattr(body, missing)
    with pytest.raises(GeometryContextError) as caught:
        extract_body_topology(_design(body), "mount")
    assert caught.value.code == "unsupported"


def test_unreadable_geometry_is_not_a_filter_miss(body: SimpleNamespace) -> None:
    class BrokenFace:
        isValid = True

        @property
        def geometry(self) -> object:
            raise RuntimeError("Fusion proxy failed")

    body.faces = _Collection(_face(None), BrokenFace(), RuntimeError("read failed"), _bore())
    result = extract_body_topology(_design(body), "mount", geometry_type="Cylinder")
    assert result["entities"][0]["index"] == 3
    assert result["coverage"]["reason"] == "read_failures"
    assert "no geometry" in result["warnings"][0]["message"]
    assert "Fusion proxy failed" in result["warnings"][1]["error"]
    assert "read failed" in result["warnings"][2]["error"]


def test_bad_values_remain_local_and_json_safe(body: SimpleNamespace) -> None:
    broken = _bore()
    broken.geometry.radius = float("nan")
    malformed = _plane()
    malformed.geometry.normal.x = float("inf")
    missing_token = _plane()
    missing_token.entityToken = ""
    body.faces = _Collection(None, missing_token, broken, malformed, _face(_surface("NurbsSurface")))
    result = extract_body_topology(_design(body), "mount")
    assert not result["coverage"]["complete"] and len(result["warnings"]) == 4
    cylinder, plane, spline = result["entities"]
    assert "radius" in cylinder["geometry"]["error"]
    assert "XYZ" in plane["geometry"]["error"]
    assert spline["geometry"]["analytic_descriptor_available"] is False
    json.dumps(result, allow_nan=False)
