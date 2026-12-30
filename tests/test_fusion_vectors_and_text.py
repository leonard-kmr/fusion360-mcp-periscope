"""Regression cases for Fusion's vector collections and text parameters."""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extractor"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakefusion  # noqa: E402
from periscope_extract import extract_parameters, safe  # noqa: E402


class JointVector:
    """Like the SWIG vectors in Fusion 2704.1.53, no count or item."""

    def __init__(self, items: list[str]) -> None:
        self.items = items

    def __len__(self) -> int:
        return len(self.items)

    def __getitem__(self, index: int) -> str:
        return self.items[index]


def test_fusion_vectors_do_not_report_missing_count() -> None:
    collector = safe.Collector()
    for items in ([], ["first", "second"]):
        vector = JointVector(items)
        assert safe.count_of(vector, collector) == len(items)
        assert list(safe.iterate(vector, collector, "allJoints")) == items
    assert not collector.warnings


def test_vector_read_failure_does_not_hide_later_items_or_truncation() -> None:
    class BrokenVector(JointVector):
        def __getitem__(self, index: int) -> str:
            if index == 1:
                raise RuntimeError("unreadable joint")
            return super().__getitem__(index)

    collector = safe.Collector()
    vector = BrokenVector(["first", "broken", "third", "fourth"])
    assert list(safe.iterate(vector, collector, "allJoints", limit=3)) == ["first", "third"]
    assert collector.warnings[0]["where"] == "allJoints.item(1)"
    assert "unreadable joint" in collector.warnings[0]["error"]
    assert "truncated at 3 of 4" in collector.warnings[1]["message"]


class TextParameter:
    valueType = 1
    unit = "Text"
    comment = ""
    isFavorite = False

    def __init__(self, name: str, expression: str, text: str) -> None:
        self.name = name
        self.entityToken = "tok:" + name
        self.expression = expression
        self.textValue = text

    @property
    def value(self) -> float:
        raise RuntimeError("Parameter is not numeric type")


def test_text_parameters_return_evaluated_text_and_keep_expressions() -> None:
    user = TextParameter("label", "''", "")
    model = TextParameter("d14", "label + 'front face'", "front face")
    numeric = fakefusion.Parameter("d15", 0.6, expression="6 mm")
    design = fakefusion.Design(None, None, [user], [user, model, numeric])
    data = extract_parameters(design)
    assert not data.get("warnings")
    assert data["user_parameters"][0]["text_value"] == ""
    text, length = data["model_parameters"]
    assert text["expression"] == model.expression
    assert text["display"] == text["text_value"] == "front face"
    assert "value" not in text
    assert length["value"] == 0.6 and length["display"] == "6.00 mm"
    assert "text_value" not in length


def test_unreadable_text_still_warns_and_preserves_expression() -> None:
    model = TextParameter("d14", "label", "unavailable")
    del model.textValue
    data = extract_parameters(fakefusion.Design(None, None, [], [model]))
    node = data["model_parameters"][0]
    assert node["expression"] == "label"
    assert "text_value" not in node and "display" not in node
    assert data["warnings"][0]["where"] == "TextParameter.textValue"
