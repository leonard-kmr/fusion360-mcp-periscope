"""Exercise the path from an empty Fusion selection to a measured feature.

The bridge harness marshals reads onto a simulated Fusion main thread. Real
stdio requests exercise SDK schemas, token encoding and the loopback routes.
Only the design, its geometry and its UI state come from fixtures.
"""

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakefusion
from test_bridge import Harness, fetch


def _point(x: float, y: float, z: float) -> SimpleNamespace:
    return SimpleNamespace(x=x, y=y, z=z)


def _circle_edge(index: int, body: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(
        objectType="adsk::fusion::BRepEdge",
        entityToken=f"edge+{index}/=",
        body=body,
        assemblyContext=None,
        isValid=True,
        geometry=SimpleNamespace(
            objectType="adsk::core::Circle3D",
            center=_point(index * 2.5, 0.4, -2.0),
            normal=_point(0, 0, 1),
            radius=0.15,
        ),
    )


@pytest.fixture()
def discovery_bridge() -> Iterator[Harness]:
    harness = Harness(timeout_s=3.0)
    try:
        root = harness.design.rootComponent
        root.occurrences = root.allOccurrences = fakefusion.Collection()
        body = SimpleNamespace(
            name="Mount", objectType="adsk::fusion::BRepBody",
            entityToken="body+/=&?", isValid=True, isLightBulbOn=False,
            isVisible=False, parentComponent=root, assemblyContext=None,
        )
        edges = [_circle_edge(index, body) for index in range(2)]
        body.edges = fakefusion.Collection(edges)
        root.bRepBodies = fakefusion.Collection([body])
        lookup = {entity.entityToken: [entity] for entity in [body, *edges]}
        lookup["split"] = edges
        harness.design.findEntityByToken = lambda token: lookup.get(token, [])
        harness.app.activeDocument.creationId = "fixture"
        harness.app.userInterface.activeSelections = fakefusion.Collection()
        harness.app.activeViewport.camera = SimpleNamespace(
            eye=_point(0, 0, 10), target=_point(0, 0, 0),
            upVector=_point(0, 1, 0), viewExtents=4.0, cameraType=1,
        )
        yield harness
    finally:
        harness.close()


def test_discover_and_measure_hidden_body_without_selection(
    discovery_bridge: Harness, tmp_path: Path
) -> None:
    pytest.importorskip("mcp.client.stdio")
    from test_mcp_server import _payload, run

    async def inspect(session: Any) -> None:
        async def read(tool: str, **arguments: Any) -> dict[str, Any]:
            return _payload(await session.call_tool(tool, arguments))

        before = await read("get_session_info")
        assert before["camera"]["eye_cm"] == [0, 0, 10]
        assert (await read("get_selection"))["total"] == 0
        assert (await read("get_assembly_tree"))["occurrence_count"] == 0
        inventory = await read("get_bodies", scope="root", document="PeriscopeTest v3")
        body = inventory["bodies"][0]
        assert body["is_visible"] is False
        query = {"kind": "edges", "geometry_type": "circle", "body_token": body["token"]}
        first = await read("get_body_topology", **query, limit=1)
        second = await read("get_body_topology", **query, offset=first["next_offset"])
        assert second["next_offset"] is None
        measured = await read(
            "measure", kind="center_distance",
            entity_token_one=first["entities"][0]["token"],
            entity_token_two=second["entities"][0]["token"],
        )
        assert measured["classification"] == "derived_from_fusion_geometry"
        assert measured["value"] == pytest.approx(2.5)
        assert not measured["warnings"]
        assert (await read("get_selection"))["count"] == 0
        assert (await read("get_bodies", scope="root")) == inventory
        assert await read("get_session_info") == before

        for arguments in ({"limit": True}, {"offset": -1}, {"limit": 201}):
            assert (await session.call_tool("get_bodies", arguments)).isError
        assert (await session.call_tool("get_selection", {"cursor": ""})).isError
        invalid_filter = {**query, "geometry_type": ""}
        assert (await session.call_tool("get_body_topology", invalid_filter)).isError

    run(discovery_bridge.port, tmp_path, inspect)


def test_cursor_reaches_mcp_and_detects_a_changed_selection(
    discovery_bridge: Harness, tmp_path: Path
) -> None:
    pytest.importorskip("mcp.client.stdio")
    from test_mcp_server import _payload, run

    selections = [fakefusion.Selection(fakefusion.Face(str(i), "Plane")) for i in range(201)]
    interface = discovery_bridge.app.userInterface
    interface.activeSelections = fakefusion.Collection(selections)

    async def inspect(session: Any) -> None:
        first = _payload(await session.call_tool("get_selection", {}))
        assert first["remaining"] == 1
        continuation = {"cursor": first["next_cursor"]}
        last = _payload(await session.call_tool("get_selection", continuation))
        assert last["remaining"] == 0 and last["returned"] == 1
        assert last["selection"][0]["token"] == "tok:face:200"
        interface.activeSelections = fakefusion.Collection(reversed(selections))
        changed = await session.call_tool("get_selection", continuation)
        assert changed.isError and "restart" in changed.content[0].text.lower()

    run(discovery_bridge.port, tmp_path, inspect)


def test_duplicate_names_do_not_choose_a_different_tab(discovery_bridge: Harness) -> None:
    app = discovery_bridge.app
    duplicate = fakefusion.Document(app.activeDocument.name, discovery_bridge.design, active=False)
    app.documents = fakefusion.Collection([duplicate, app.activeDocument])
    query = urlencode({"document": duplicate.name})
    status, rejected = fetch(discovery_bridge, "/bodies?" + query)
    assert status == 404
    assert "Multiple open documents" in rejected["error"]["message"]
    assert fetch(discovery_bridge, "/bodies")[1]["data"]["total"] == 1


@pytest.mark.parametrize("failure", ["slot", "name", "count", "null", "too_many"])
def test_unreadable_documents_cannot_hide_a_duplicate(
    discovery_bridge: Harness, failure: str
) -> None:
    class UnreliableDocuments(fakefusion.Collection):
        @property
        def count(self) -> int:
            if failure == "count":
                raise RuntimeError("unreadable count")
            return 5000 if failure == "too_many" else 2

        def item(self, index: int) -> object:
            if index == 0:
                if failure == "slot":
                    raise RuntimeError("stale tab")
                if failure == "null":
                    return None
                if failure == "name":
                    return SimpleNamespace(name=None)
            return super().item(index)

    app = discovery_bridge.app
    active = app.activeDocument
    app.documents = UnreliableDocuments([active, active])
    for endpoint in ("/bodies", "/drawing_pdf"):
        status, response = fetch(discovery_bridge, endpoint + "?document=PeriscopeTest")
        assert status == 404 and "Cannot verify" in response["error"]["message"]
    assert fetch(discovery_bridge, "/bodies")[0] == 200


def test_verification_filenames_exclude_query_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "install"))
    import verify

    assert verify._response_filename("/body_topology?body_token=x+/=") == "body_topology.json"
    assert verify._response_filename("/geometry_context?precision=precise") == "geometry_context.json"


@pytest.mark.parametrize(("path", "status", "code"), [
    ("/bodies?offset=-1", 400, "bad_request"),
    ("/bodies?limit=invalid", 400, "bad_request"),
    ("/body_topology", 400, "bad_request"),
    ("/body_topology?body_token=missing", 404, "not_found"),
    ("/body_topology?body_token=split", 409, "ambiguous_token"),
    ("/selection?limit=201", 400, "bad_request"),
    ("/selection?cursor=unknown", 400, "bad_request"),
])
def test_discovery_errors_survive_http(
    discovery_bridge: Harness, path: str, status: int, code: str
) -> None:
    actual_status, response = fetch(discovery_bridge, path)
    assert actual_status == status and response["error"]["code"] == code
