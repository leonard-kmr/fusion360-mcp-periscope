"""Verify the read-only selection contract between Fusion and the bridge.

Use the fake Fusion API to distinguish stale pages from valid continuations,
including edits outside the requested slice and repeated property failures.
No live document, mouse input or saved design is needed.
"""

import os
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extractor"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakefusion  # noqa: E402
from periscope_extract import selection  # noqa: E402
from periscope_extract.geometry import GeometryContextError  # noqa: E402


def _selected_face(index: int) -> fakefusion.Selection:
    face = fakefusion.Face(str(index), "Cylinder")
    # Fusion's BRepFace and BRepEdge have owners and tokens but no name.
    del face.name
    face.body = SimpleNamespace(name="Plate", entityToken="body-token")
    return fakefusion.Selection(face)


def _application(count: int) -> SimpleNamespace:
    return SimpleNamespace(
        activeDocument=SimpleNamespace(name="Module", creationId="one", isSaved=False),
        userInterface=fakefusion.UserInterface([_selected_face(index) for index in range(count)]),
    )


def test_default_cutoff_is_recoverable_without_selecting_again() -> None:
    app = _application(1263)
    original = list(app.userInterface.activeSelections)
    received = []
    cursor = None
    for page in range(7):
        result = selection.extract_selection(app, cursor=cursor)
        assert result["count"] == result["total"] == 1263
        assert result["returned"] == len(result["selection"]) == (200 if page < 6 else 63)
        received.extend(item["token"] for item in result["selection"])
        assert result["remaining"] == 1263 - len(received)
        cursor = result["next_cursor"]
        assert bool(cursor) == ("truncated" in result) == (page < 6)
        assert not result.get("warnings")
    assert received == [pick.entity.entityToken for pick in original]
    assert list(app.userInterface.activeSelections) == original


def test_limit_can_change_without_skipping_or_repeating_a_pick() -> None:
    app = _application(4)
    first = selection.extract_selection(app, limit=1)
    second = selection.extract_selection(app, cursor=first["next_cursor"], limit=2)
    assert [item["token"] for item in second["selection"]] == ["tok:face:1", "tok:face:2"]
    assert second["remaining"] == 1
    assert second["selection"][0]["body"] == {"name": "Plate", "token": "body-token"}
    assert second["selection"][0]["geometry_type"] == "Cylinder"
    assert second["selection"][0]["picked_point_cm"] == [1.0, 2.0, 3.0]


@pytest.mark.parametrize(
    "change",
    ["count", "reorder", "earlier", "later", "pick", "occurrence", "document", "missing", "token"],
)
def test_changed_selection_is_rejected_even_for_equal_counts(change: str) -> None:
    app = _application(5)
    picks = app.userInterface.activeSelections._items
    cursor = selection.extract_selection(app, limit=1)["next_cursor"]
    assert cursor
    if change == "count":
        picks.pop()
    elif change == "reorder":
        picks[3], picks[4] = picks[4], picks[3]
    elif change == "earlier":
        picks[0] = _selected_face(10)
    elif change == "later":
        picks[-1] = _selected_face(10)
    elif change == "pick":
        picks[-1].point.x += 1
    elif change == "occurrence":
        picks[-1].entity.assemblyContext = SimpleNamespace(entityToken="occurrence-token")
    elif change == "document":
        app.activeDocument.creationId = "other"
    elif change == "missing":
        app.userInterface.activeSelections = None
    elif change == "token":
        del picks[-1].entity.entityToken
    with pytest.raises(GeometryContextError, match="restart") as failure:
        selection.extract_selection(app, cursor=cursor, limit=1)
    assert failure.value.code == "bad_request"


def test_saved_copies_with_same_creation_id_are_distinct() -> None:
    app = _application(3)
    app.activeDocument.isSaved = True
    app.activeDocument.dataFile = SimpleNamespace(id="original")
    cursor = selection.extract_selection(app, limit=1)["next_cursor"]
    app.activeDocument.dataFile.id = "copy"
    with pytest.raises(GeometryContextError, match="restart"):
        selection.extract_selection(app, cursor=cursor)


def test_edited_offset_is_rejected_even_when_still_within_range() -> None:
    app = _application(4)
    cursor = selection.extract_selection(app, limit=1)["next_cursor"]
    edited = cursor.replace(".1.", ".2.")
    assert edited != cursor
    with pytest.raises(GeometryContextError, match="restart"):
        selection.extract_selection(app, cursor=edited)


def test_selection_cleared_between_pages_requires_restart() -> None:
    app = _application(4)
    cursor = selection.extract_selection(app, limit=1)["next_cursor"]
    app.userInterface.activeSelections = fakefusion.Collection()
    with pytest.raises(GeometryContextError, match="restart"):
        selection.extract_selection(app, cursor=cursor)


@pytest.mark.parametrize("limit", [0, -1, 201, True, 1.5, "1", None])
def test_invalid_limit_rejected_before_touching_fusion(limit: object) -> None:
    with pytest.raises(GeometryContextError, match="limit") as failure:
        selection.extract_selection(None, limit=limit)
    assert failure.value.code == "bad_request"


@pytest.mark.parametrize("cursor", ["", "one", pytest.param("9" * 8000, id="oversized"), True, {}])
def test_invalid_cursor_rejected_before_touching_fusion(cursor: object) -> None:
    with pytest.raises(GeometryContextError, match="cursor") as failure:
        selection.extract_selection(None, cursor=cursor)
    assert failure.value.code == "bad_request"


def test_missing_identity_gives_a_partial_page_without_an_unverifiable_cursor() -> None:
    app = _application(3)
    del app.userInterface.activeSelections.item(2).entity.entityToken
    result = selection.extract_selection(app, limit=1)
    assert result["returned"] == 1 and result["remaining"] == 2
    assert result["next_cursor"] is None
    assert result["truncated"]
    assert "entityToken" in str(result["warnings"])


@pytest.mark.parametrize("defect", ["blank", "invalid", "nonfinite", "document"])
def test_ambiguous_snapshot_never_returns_a_cursor(defect: str) -> None:
    app = _application(3)
    pick = app.userInterface.activeSelections.item(2)
    if defect == "blank":
        pick.entity.entityToken = "  "
    elif defect == "invalid":
        pick.entity = SimpleNamespace(isValid=False)
    elif defect == "nonfinite":
        pick.point.x = float("nan")
    elif defect == "document":
        app.activeDocument.creationId = None
    result = selection.extract_selection(app, limit=1)
    assert result["returned"] == 1
    assert result["next_cursor"] is None
    assert result["warnings"][0]["where"] == "selection.paging"


def test_absent_pick_location_is_supported_and_distinct_from_a_new_point() -> None:
    app = _application(3)
    pick = app.userInterface.activeSelections.item(0)
    original_point = pick.point
    pick.point = None
    first = selection.extract_selection(app, limit=1)
    assert "picked_point_cm" not in first["selection"][0]
    assert first["next_cursor"]
    pick.point = original_point
    with pytest.raises(GeometryContextError, match="restart"):
        selection.extract_selection(app, cursor=first["next_cursor"])


def test_over_budget_does_not_issue_a_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(selection, "_FINGERPRINT_BUDGET_SECONDS", 0)
    result = selection.extract_selection(_application(3), limit=1)
    assert result["next_cursor"] is None
    assert result["returned"] == 1 and result["remaining"] == 2
    assert "budget" in str(result["warnings"])


def test_oversized_selection_can_still_return_the_first_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(selection, "_MAX_FINGERPRINT_ITEMS", 2)
    result = selection.extract_selection(_application(3), limit=1)
    assert result["next_cursor"] is None
    assert result["remaining"] == 2
    assert "limit" in str(result["warnings"])


def test_unavailable_selection_is_distinct_from_an_empty_selection() -> None:
    app = _application(0)
    empty = selection.extract_selection(app)
    assert empty["total"] == empty["remaining"] == empty["returned"] == 0
    assert empty["next_cursor"] is None and "Nothing" in empty["note"]
    app.userInterface.activeSelections = None
    unavailable = selection.extract_selection(app)
    assert unavailable["total"] is None and unavailable["next_cursor"] is None
    assert "unavailable" in unavailable["note"]


def test_unsupported_names_are_quiet_but_real_read_errors_are_grouped() -> None:
    class BrokenEdge:
        objectType = "adsk::fusion::BRepEdge"
        entityToken = "edge-token"
        isValid = True
        assemblyContext = None
        geometry = None

        @property
        def body(self) -> None:
            raise RuntimeError("owner read failed")

    app = _application(2)
    for _ in range(12):
        app.userInterface.activeSelections.append(fakefusion.Selection(BrokenEdge()))
    result = selection.extract_selection(app)
    assert result["returned"] == 14
    assert len(result["warnings"]) == 1
    warning = result["warnings"][0]
    assert "owner read failed" in warning["error"] and warning["count"] == 12


@pytest.mark.parametrize("failure", [RuntimeError, AttributeError])
def test_declared_but_unreadable_names_keep_the_diagnostic(failure: type[Exception]) -> None:
    class BrokenName:
        objectType = "adsk::fusion::BRepBody"
        entityToken = "body-token"
        isValid = True
        assemblyContext = None

        @property
        def name(self) -> str:
            raise failure("Cannot read this name")

    app = _application(0)
    app.userInterface.activeSelections.append(fakefusion.Selection(BrokenName()))
    result = selection.extract_selection(app)
    assert result["selection"][0]["token"] == "body-token"
    assert result["warnings"][0]["where"] == "BrokenName.name"
    assert "Cannot read this name" in result["warnings"][0]["error"]


def test_unreadable_selection_slot_does_not_shift_the_remaining_results() -> None:
    app = _application(3)
    app.userInterface.activeSelections._items[1] = None
    result = selection.extract_selection(app)
    assert result["returned"] == 3
    assert "error" in result["selection"][1]
    assert result["selection"][2]["token"] == "tok:face:2"


def test_null_entity_is_an_explicit_failure() -> None:
    app = _application(1)
    app.userInterface.activeSelections.item(0).entity = None
    result = selection.extract_selection(app)
    assert "no entity" in result["selection"][0]["error"]
