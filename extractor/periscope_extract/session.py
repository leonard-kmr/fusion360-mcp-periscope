"""Session-level extraction: documents, products, units, workspace.

Also owns `resolve_design` and `resolve_drawing`, the two places that decide
which document a request is talking about. Resolution never activates a
document -- activating is a mutation, and PERISCOPE does not mutate. A
non-active document's Product is reachable through the document itself or
`document.products`, which is enough.
"""

from typing import Any

from . import refs
from . import safe
from .enums import DESIGN_TYPES

DESIGN_PRODUCT_TYPE = "DesignProductType"
DRAWING_PRODUCT_TYPE = "FusionDrawingProductType"


def resolve_design(app, wanted=None):
    """Return (Design or None, explanatory note).

    The note is always populated and is written for a human: when we return
    None it is the entire explanation the user gets.
    """
    if app is None:
        return None, "Fusion's Application object is unavailable."

    if wanted:
        document, note = _find_document(app, wanted)
        if document is None:
            return None, note
        design = _design_of(document)
        if design is None:
            return None, (
                "Document '{0}' is open but is not a Fusion Design "
                "(it may be a drawing or another document type).".format(
                    safe.get_str(document, "name") or wanted
                )
            )
        return design, "Resolved document '{0}'.".format(safe.get_str(document, "name") or wanted)

    product = safe.get(app, "activeProduct")
    design = _as_design(product)
    if design is not None:
        return design, "Active document."

    document = safe.get(app, "activeDocument")
    if document is None:
        return None, "No document is open in Fusion."
    design = _design_of(document)
    if design is not None:
        return design, "Active document (resolved via products)."
    return None, (
        "The active document '{0}' is not a Fusion Design. Switch to a Design "
        "document, or pass `document` to name one.".format(safe.get_str(document, "name") or "?")
    )


def resolve_drawing(
    app: Any, wanted: str | None = None, drawing_document_cast: Any = None
) -> tuple[Any | None, str]:
    """Return (Drawing or None, explanatory note) without activating a document."""
    if app is None:
        return None, "Fusion's Application object is unavailable."

    if wanted:
        document, note = _find_document(app, wanted)
        if document is None:
            return None, note
        drawing = _drawing_of(document, drawing_document_cast)
        if drawing is None:
            return None, (
                "Document '{0}' is open but is not a Fusion Drawing.".format(
                    safe.get_str(document, "name") or wanted
                )
            )
        return drawing, "Resolved drawing document '{0}'.".format(
            safe.get_str(document, "name") or wanted
        )

    product = safe.get(app, "activeProduct")
    drawing = _as_drawing(product)
    if drawing is not None:
        return drawing, "Active drawing document."

    document = safe.get(app, "activeDocument")
    if document is None:
        return None, "No document is open in Fusion."
    drawing = _drawing_of(document, drawing_document_cast)
    if drawing is not None:
        return drawing, "Active drawing document (resolved via document)."
    return None, (
        "The active document '{0}' is not a Fusion Drawing. Switch to a Drawing "
        "document, or pass `document` to name one.".format(
            safe.get_str(document, "name") or "?"
        )
    )


def _named_documents(app: Any) -> list[tuple[str, Any]] | None:
    """Only a complete enumeration can establish uniqueness for a named read."""
    collector = safe.Collector()
    documents = safe.get(app, "documents", collector=collector)
    count = safe.count_of(documents, collector)
    if collector.warnings or count is None or not 0 <= count <= safe.MAX_LIST:
        return None
    available = []
    for document in safe.iterate(documents, collector, "Application.documents"):
        name = safe.get(document, "name", collector=collector)
        if not isinstance(name, str) or not name.strip():
            return None
        available.append((name, document))
    if collector.warnings or len(available) != count:
        return None
    return available


def _find_document(app: Any, wanted: str) -> tuple[Any | None, str]:
    available = _named_documents(app)
    if available is None:
        return None, (
            "Cannot verify a unique document because Fusion could not list all open names. "
            "Retry or omit document to inspect the active one."
        )
    names = [name for name, _ in available]
    exact = [document for name, document in available if name == wanted]
    if len(exact) > 1:
        return None, (
            f"Multiple open documents are named '{wanted}'. "
            "Omit document to inspect the active one. No document was switched."
        )
    if exact:
        return exact[0], "exact name match"
    partial = [(name, document) for name, document in available if wanted.lower() in name.lower()]
    if len(partial) == 1:
        return partial[0][1], "matched '{0}'".format(partial[0][0])
    if len(partial) > 1:
        return None, "'{0}' matches {1} open documents: {2}. Use the full name.".format(
            wanted, len(partial), ", ".join(sorted(n for n, _ in partial))
        )
    if not names:
        return None, "No documents are open in Fusion."
    return None, "No open document matches '{0}'. Open documents: {1}.".format(
        wanted, ", ".join(sorted(n for n in names if n))
    )


def _design_of(document):
    products = safe.get(document, "products")
    if products is None:
        return None
    design = safe.call(products, "itemByProductType", DESIGN_PRODUCT_TYPE, default=None)
    design = _as_design(design)
    if design is not None:
        return design
    for product in safe.iterate(products, where="Document.products"):
        design = _as_design(product)
        if design is not None:
            return design
    return None


def _drawing_of(document: Any, drawing_document_cast: Any = None) -> Any | None:
    # DrawingDocument.drawing is the released, direct access path.
    drawing = _as_drawing(safe.get(document, "drawing"))
    if drawing is not None:
        return drawing

    # Application.documents exposes core.Document proxies. The documented
    # DrawingDocument.drawing property is available only after
    # adsk.drawing.DrawingDocument.cast on the live 2704.1.36 build.
    if callable(drawing_document_cast):
        cast_document = safe.call(
            drawing_document_cast,
            "__call__",
            document,
            default=None,
        )
        drawing = _as_drawing(safe.get(cast_document, "drawing"))
        if drawing is not None:
            return drawing

    # Keep a Products fallback for API-proxy variations and non-active docs.
    products = safe.get(document, "products")
    if products is None:
        return None
    drawing = safe.call(
        products, "itemByProductType", DRAWING_PRODUCT_TYPE, default=None
    )
    drawing = _as_drawing(drawing)
    if drawing is not None:
        return drawing
    for product in safe.iterate(products, where="Document.products"):
        drawing = _as_drawing(product)
        if drawing is not None:
            return drawing
    return None


def _as_design(product):
    """Duck-type rather than isinstance: adsk classes do not import cleanly here."""
    if product is None:
        return None
    if safe.get(product, "rootComponent") is None:
        return None
    if safe.get(product, "timeline", "__missing__") == "__missing__":
        # A Design always has a timeline attribute even in direct-modelling
        # mode (it just reports count 0), so its absence means this is some
        # other product type wearing a rootComponent.
        return None
    return product


def _as_drawing(product: Any) -> Any | None:
    """Identify Drawing by its documented Product.productType string."""
    if product is None:
        return None
    if safe.get_str(product, "productType") == DRAWING_PRODUCT_TYPE:
        return product
    if safe.object_type(product) == "adsk::drawing::Drawing":
        return product
    return None


def health_snapshot(app: Any, drawing_document_cast: Any = None) -> dict[str, Any]:
    """Cheap facts for `/health`. Must not walk the design."""
    collector = safe.Collector()
    snapshot = {}
    document = safe.get(app, "activeDocument", collector=collector)
    snapshot["active_document"] = safe.get_str(document, "name", collector=collector)
    snapshot["document_count"] = safe.count_of(safe.get(app, "documents"), collector)
    snapshot["has_active_jobs"] = safe.get_bool(app, "hasActiveJobs", None, collector)
    snapshot["startup_complete"] = safe.get_bool(app, "isStartupComplete", None, collector)

    ui = safe.get(app, "userInterface", collector=collector)
    # The name of the running command is the single most useful thing to know
    # when a request times out: it names the dialog that is blocking Fusion.
    snapshot["active_command"] = safe.get_str(ui, "activeCommand", collector=collector)
    workspace = safe.get(ui, "activeWorkspace", collector=collector)
    snapshot["active_workspace"] = safe.get_str(workspace, "name", collector=collector)

    design, note = resolve_design(app, None)
    snapshot["has_design"] = design is not None
    snapshot["design_note"] = note
    if design is not None:
        snapshot["design_type"] = safe.enum_name(
            DESIGN_TYPES, safe.get(design, "designType", None, collector)
        )
        timeline = safe.get(design, "timeline", collector=collector)
        snapshot["timeline_count"] = safe.count_of(timeline, collector)
    drawing, drawing_note = resolve_drawing(
        app, None, drawing_document_cast=drawing_document_cast
    )
    snapshot["has_drawing"] = drawing is not None
    snapshot["drawing_note"] = drawing_note
    if drawing is not None:
        snapshot["drawing_product_type"] = safe.get_str(
            drawing, "productType", collector=collector
        )
    if collector.warnings:
        snapshot["warnings"] = collector.as_list()
    return safe.prune(snapshot)


def _camera_snapshot(app: Any, collector: safe.Collector) -> dict[str, Any] | None:
    """Expose the current pose for comparison without assigning a viewport camera."""
    viewport = safe.get(app, "activeViewport")
    camera = safe.get(viewport, "camera")
    if camera is None:
        return None
    return safe.prune({
        "eye_cm": refs.point3d(safe.get(camera, "eye", collector=collector), collector),
        "target_cm": refs.point3d(safe.get(camera, "target", collector=collector), collector),
        "up_vector": refs.vector3d(safe.get(camera, "upVector", collector=collector), collector),
        "view_extents": safe.get_num(camera, "viewExtents", collector=collector),
        "camera_type": safe.get(camera, "cameraType", collector=collector),
    }) or None


def extract_session(app: Any, drawing_document_cast: Any = None) -> dict[str, Any]:
    collector = safe.Collector()
    payload = {
        "fusion_version": safe.get_str(app, "version", collector=collector),
        "user_name": safe.get_str(app, "userName", collector=collector),
        "is_offline": safe.get_bool(app, "isOffLine", None, collector),
        "has_active_jobs": safe.get_bool(app, "hasActiveJobs", None, collector),
        "camera": _camera_snapshot(app, collector),
    }

    ui = safe.get(app, "userInterface", collector=collector)
    workspace = safe.get(ui, "activeWorkspace", collector=collector)
    payload["active_workspace"] = safe.prune({
        "name": safe.get_str(workspace, "name", collector=collector),
        "id": safe.get_str(workspace, "id", collector=collector),
        "product_type": safe.get_str(workspace, "productType", collector=collector),
    }) or None
    payload["active_command"] = safe.get_str(ui, "activeCommand", collector=collector)

    active_document = safe.get(app, "activeDocument", collector=collector)
    active_name = safe.get_str(active_document, "name", collector=collector)
    payload["active_document"] = active_name

    documents = []
    for document in safe.iterate(safe.get(app, "documents"), collector, "Application.documents"):
        name = safe.get_str(document, "name", collector=collector)
        is_design = _design_of(document) is not None
        is_drawing = _drawing_of(document, drawing_document_cast) is not None
        documents.append(safe.prune({
            "name": name,
            "is_active": safe.get_bool(document, "isActive", None, collector),
            "is_modified": safe.get_bool(document, "isModified", None, collector),
            "is_saved": safe.get_bool(document, "isSaved", None, collector),
            "version": safe.get_str(document, "version", collector=collector),
            "kind": "design" if is_design else "drawing" if is_drawing else "other",
            "is_design": is_design,
            "is_drawing": is_drawing,
        }))
    payload["documents"] = documents

    design, note = resolve_design(app, None)
    payload["design_note"] = note
    if design is None:
        payload["design"] = None
        drawing, drawing_note = resolve_drawing(
            app, None, drawing_document_cast=drawing_document_cast
        )
        payload["drawing_note"] = drawing_note
        if drawing is not None:
            units = safe.get(drawing, "unitsManager", collector=collector)
            payload["drawing"] = safe.prune({
                "product_type": safe.get_str(drawing, "productType", collector=collector),
                "units": safe.prune({
                    "internal": safe.get_str(units, "internalUnits", collector=collector),
                    "default_length": safe.get_str(
                        units, "defaultLengthUnits", collector=collector
                    ),
                }) or None,
                "pdf_capture_supported": safe.get(
                    drawing, "exportManager", collector=collector
                ) is not None,
            })
        if collector.warnings:
            payload["warnings"] = collector.as_list()
        return safe.prune(payload)

    root = safe.get(design, "rootComponent", collector=collector)
    timeline = safe.get(design, "timeline", collector=collector)
    units = safe.get(design, "unitsManager", collector=collector)
    fusion_units = safe.get(design, "fusionUnitsManager", collector=collector)

    payload["design"] = safe.prune({
        "design_type": safe.enum_name(
            DESIGN_TYPES, safe.get(design, "designType", None, collector)
        ),
        "root_component": safe.get_str(root, "name", collector=collector),
        "root_component_token": safe.get_str(root, "entityToken", collector=collector),
        "is_root_component_active": safe.get_bool(design, "isRootComponentActive", None, collector),
        "active_component": safe.get_str(
            safe.get(design, "activeComponent", collector=collector), "name", collector=collector
        ),
        "timeline_count": safe.count_of(timeline, collector),
        "timeline_marker_position": safe.get_num(timeline, "markerPosition", None, collector),
        "is_configured_design": safe.get_bool(design, "isConfiguredDesign", None, collector),
        "units": safe.prune({
            "internal": safe.get_str(units, "internalUnits", collector=collector),
            "default_length": safe.get_str(units, "defaultLengthUnits", collector=collector),
            "internal_angle": refs.INTERNAL_ANGLE_UNIT,
        }) or None,
        "unit_system": safe.get(fusion_units, "unitSystem", None, collector),
    })

    if collector.warnings:
        payload["warnings"] = collector.as_list()
    return safe.prune(payload)
