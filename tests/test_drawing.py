"""Drawing metadata and PDF capture shaping against the fake Fusion surface."""

import base64
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extractor"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakefusion  # noqa: E402
import periscope_extract as extract  # noqa: E402


def _scenario() -> tuple[fakefusion.Application, fakefusion.Document, fakefusion.Drawing]:
    app, _ = fakefusion.build_scenario()
    drawing_document = next(doc for doc in app.documents if doc.name == "SomeDrawing")
    return app, drawing_document, drawing_document.drawing


def test_resolve_named_drawing_without_activating_it() -> None:
    app, document, drawing = _scenario()
    try:
        resolved, note = extract.resolve_drawing(app, "SomeDraw")
        assert resolved is drawing
        assert "SomeDrawing" in note
        assert document.isActive is False
        assert app.activeDocument.name == "PeriscopeTest v3"
    finally:
        app.shutdown()


def test_resolve_named_core_document_through_drawing_document_cast() -> None:
    app, document, drawing = _scenario()
    try:
        # Live Application.documents yields a core.Document proxy. Its Drawing
        # property becomes available only after DrawingDocument.cast.
        document.drawing = None
        document.products = fakefusion.Collection()
        wrapper = type("DrawingDocument", (), {"drawing": drawing})()
        resolved, note = extract.resolve_drawing(
            app,
            "SomeDrawing",
            drawing_document_cast=lambda candidate: wrapper if candidate is document else None,
        )
        assert resolved is drawing
        assert "SomeDrawing" in note
        assert document.isActive is False
    finally:
        app.shutdown()


def test_resolve_active_drawing_product() -> None:
    app, document, drawing = _scenario()
    try:
        for open_document in app.documents:
            open_document.isActive = open_document is document
        resolved, note = extract.resolve_drawing(app)
        assert resolved is drawing
        assert "Active drawing" in note
    finally:
        app.shutdown()


def test_drawing_metadata_states_released_api_coverage() -> None:
    app, _, drawing = _scenario()
    try:
        payload = extract.extract_drawing(drawing, requested_document="SomeDraw")
        assert payload["document"] == "SomeDrawing"
        assert payload["requested_document"] == "SomeDraw"
        assert payload["drawing"]["product_type"] == "FusionDrawingProductType"
        assert payload["drawing"]["units"]["internal"] == "cm"
        assert payload["pdf_capture"]["supported"] is True
        assert "all sheets as a single PDF" in payload["coverage"]["can_read"]
        assert any("drawing views" in item for item in payload["coverage"]["cannot_read"])
    finally:
        app.shutdown()


def test_pdf_capture_embeds_bytes_and_removes_the_temporary_file() -> None:
    app, document, drawing = _scenario()
    try:
        before = (document.isActive, document.isModified, document.isSaved)
        payload = extract.capture_drawing_pdf(drawing)
        assert payload["saved"] is True
        assert payload["mime_type"] == "application/pdf"
        assert base64.b64decode(payload["pdf_base64"]).startswith(b"%PDF-")
        assert "path" not in payload

        options = drawing.exportManager.executed[-1]
        assert options.useLineWeights is True
        assert options.openPDF is False
        assert not os.path.exists(options.filename)
        assert (document.isActive, document.isModified, document.isSaved) == before
    finally:
        app.shutdown()


def test_pdf_capture_refuses_an_oversized_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    app, _, drawing = _scenario()
    try:
        drawing.exportManager.pdf_bytes = b"%PDF" + (b"x" * 32)
        monkeypatch.setitem(extract.capture_drawing_pdf.__globals__, "MAX_PDF_BYTES", 16)
        payload = extract.capture_drawing_pdf(drawing)
        assert payload["saved"] is False
        assert "embedding limit" in payload["error"]
        assert "pdf_base64" not in payload
    finally:
        app.shutdown()
