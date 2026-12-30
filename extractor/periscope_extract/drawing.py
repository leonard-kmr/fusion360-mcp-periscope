"""Released Drawing-API reads and an all-sheets PDF capture.

Fusion's released Drawing API is intentionally small: it exposes the Drawing
product, its units and an export manager, but not a stable collection of
sheets, views, dimensions or annotations.  PERISCOPE therefore reports that
boundary directly and uses PDF export as the useful visual access path.

Export writes to a temporary file because Fusion has no in-memory PDF API.  The
file is read back, base64-encoded for the bridge, and removed.  The Drawing
document itself is never modified or activated.
"""

import base64
import os
import tempfile
from typing import Any

from . import safe

PDF_MIME_TYPE = "application/pdf"
MAX_PDF_BYTES = 16 * 1024 * 1024


def extract_drawing(drawing: Any, requested_document: str | None = None) -> dict[str, Any]:
    """Return the released metadata Fusion exposes for one Drawing product."""
    collector = safe.Collector()
    document = safe.get(drawing, "parentDocument", collector=collector)
    units = safe.get(drawing, "unitsManager", collector=collector)
    export_manager = safe.get(drawing, "exportManager", collector=collector)

    payload = {
        "document": safe.get_str(document, "name", collector=collector),
        "requested_document": requested_document,
        "is_active": safe.get_bool(document, "isActive", None, collector),
        "is_modified": safe.get_bool(document, "isModified", None, collector),
        "is_saved": safe.get_bool(document, "isSaved", None, collector),
        "version": safe.get_str(document, "version", collector=collector),
        "drawing": safe.prune({
            "object_type": safe.object_type(drawing),
            "product_type": safe.get_str(drawing, "productType", collector=collector),
            "is_valid": safe.get_bool(drawing, "isValid", None, collector),
            "units": safe.prune({
                "internal": safe.get_str(units, "internalUnits", collector=collector),
                "default_length": safe.get_str(
                    units, "defaultLengthUnits", collector=collector
                ),
            }) or None,
        }),
        "pdf_capture": {
            "supported": export_manager is not None,
            "scope": "all sheets",
            "mime_type": PDF_MIME_TYPE,
            "max_bytes": MAX_PDF_BYTES,
        },
        "coverage": {
            "supported": True,
            "source": "Fusion Drawing API (released surface only)",
            "can_read": [
                "drawing document state and Drawing product metadata",
                "drawing units",
                "all sheets as a single PDF",
            ],
            "cannot_read": [
                "sheet list, count, names or active-sheet identity",
                "drawing views and their referenced model entities",
                "dimensions, annotations, title-block fields or border geometry",
            ],
            "note": (
                "Those drawing contents are not exposed by Fusion's released Drawing "
                "API. Use capture_drawing for the rendered sheets."
            ),
        },
    }
    if collector.warnings:
        payload["warnings"] = collector.as_list()
    return safe.prune(payload)


def capture_drawing_pdf(
    drawing: Any, path: str | None = None, embed: bool = True
) -> dict[str, Any]:
    """Export all sheets to PDF without changing or activating the Drawing."""
    collector = safe.Collector()
    document = safe.get(drawing, "parentDocument", collector=collector)
    document_name = safe.get_str(document, "name", collector=collector)
    export_manager = safe.get(drawing, "exportManager", collector=collector)
    if export_manager is None:
        return {
            "saved": False,
            "document": document_name,
            "error": "Fusion did not expose a DrawingExportManager for this drawing.",
        }

    temporary = path is None
    if temporary:
        handle, path = tempfile.mkstemp(prefix="periscope_drawing_", suffix=".pdf")
        os.close(handle)
        # The exporter expects to create the destination itself.
        _cleanup(path)

    result = {
        "document": document_name,
        "scope": "all sheets",
        "mime_type": PDF_MIME_TYPE,
        "path": path,
    }

    options = safe.call(
        export_manager,
        "createPDFExportOptions",
        path,
        default=None,
        collector=collector,
        where="DrawingExportManager",
    )
    if options is None:
        result["saved"] = False
        result["error"] = "Fusion could not create PDF export options for this drawing."
        _finish(result, path, temporary, collector)
        return safe.prune(result)

    # These settings affect only the temporary export options, never the
    # Drawing. All-sheets is Fusion's documented default, so no preview enum or
    # active-sheet state is required.
    try:
        options.openPDF = False
        if options.openPDF is not False:
            raise RuntimeError("The PDF viewer setting did not take effect.")
    except Exception as exc:  # A viewer would interrupt the user's desktop.
        collector.warn("PDFExportOptions.openPDF", exc)
        result.update(saved=False, error="Could not disable the PDF viewer. Export skipped.")
        _finish(result, path, temporary, collector)
        return safe.prune(result)
    try:
        options.useLineWeights = True
    except Exception as exc:  # Optional styling must not affect viewer suppression.
        collector.warn("PDFExportOptions.useLineWeights", exc)

    ok = safe.call(
        export_manager,
        "execute",
        options,
        default=False,
        collector=collector,
        where="DrawingExportManager",
    )
    if not ok or not os.path.exists(path):
        result["saved"] = False
        result["error"] = (
            "Fusion's DrawingExportManager did not produce a PDF. The drawing may "
            "still be loading or a command may be blocking export."
        )
        _finish(result, path, temporary, collector)
        return safe.prune(result)

    try:
        size = os.path.getsize(path)
        result["bytes"] = size
        if size > MAX_PDF_BYTES:
            result["saved"] = False
            result["error"] = (
                "The exported drawing is {0} bytes, above PERISCOPE's {1}-byte "
                "embedding limit.".format(size, MAX_PDF_BYTES)
            )
        else:
            result["saved"] = True
            if embed:
                with open(path, "rb") as fh:
                    result["pdf_base64"] = base64.b64encode(fh.read()).decode("ascii")
    except OSError as exc:
        result["saved"] = False
        result["error"] = "Captured the PDF but could not read it back: {0}".format(exc)
    finally:
        _finish(result, path, temporary, collector)

    return safe.prune(result)


def _finish(
    result: dict[str, Any], path: str, temporary: bool, collector: safe.Collector
) -> None:
    if temporary:
        _cleanup(path)
        result.pop("path", None)
    if collector.warnings:
        result["warnings"] = collector.as_list()


def _cleanup(path: str) -> None:
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass
