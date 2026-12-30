"""PERISCOPE MCP server: sixteen read-only tools over a live Fusion session.

Contains all MCP protocol handling and zero Fusion knowledge -- it proxies the
bridge and shapes errors. The tool descriptions matter as much as the code: they
are the only thing the model reads before deciding which tool to call, so each
one says what it returns and what question it answers.

Every tool is annotated readOnlyHint=True / destructiveHint=False /
idempotentHint=True. Those are advisory client hints; the actual guarantee is
that no write path exists anywhere in PERISCOPE.

Transport is stdio, which means stdout is the protocol wire. Nothing may print
there -- a single stray write kills the client with a JSON parse error on
mcp 1.28.x. All logging goes to stderr.
"""

import base64
import json
import logging
import sys
from typing import Annotated, Literal
from urllib.parse import quote

from mcp.server.fastmcp import FastMCP, Image
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import BlobResourceContents, EmbeddedResource, ToolAnnotations
from pydantic import Field

from .bridge import Bridge
from .errors import PeriscopeError, BRIDGE_UNREACHABLE

__version__ = "1.3.0"

logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    force=True,
)
LOG = logging.getLogger("periscope.mcp")

INSTRUCTIONS = """\
PERISCOPE gives you read-only visibility into Autodesk Fusion Design and Drawing
documents that are open on this machine right now. It cannot modify anything.

Use it to answer questions about live assembly state and evaluated geometry:
what is in the browser tree, which components are grounded, what relationships
exist, what the timeline health looks like, how large the final B-Rep geometry
is, and the direct distance or angle between token-addressed entities.

Start with fusion_health if anything seems wrong -- it reports whether the local
bridge/add-in is reachable and whether Fusion's main thread is responsive.

Design-data tools take an optional `document` name for an already-open Design.
Drawing tools likewise target an already-open Drawing. Session information,
selection and viewport describe Fusion's active UI. No tool switches or
activates documents.

For a Drawing, call get_drawing_info to inspect released metadata and the exact
API coverage, then capture_drawing to receive all rendered sheets as one PDF.
Do not claim access to a sheet/view/dimension/annotation tree: Fusion's released
Drawing API does not expose one.

For multi-body designs start with get_bodies, even when get_assembly_tree
reports zero occurrences. Use get_body_topology on one body token to find
faces, circular edges and datums without touching the camera or selection.
Pass next_offset unchanged until null. A filtered page may be empty before
the end. Restart after edits. Use the same document throughout. Omit document
for the active design, especially when two tabs have the same name.

For physical distance or angle questions, prefer `measure` whenever suitable
entity tokens exist. For total physical extents, prefer precise evaluated bounds
from `get_geometry_context`. Parameters describe nominal feature inputs and
design intent; downstream split, remove, move, pattern or scale operations can
make them differ from the final evaluated geometry.

Label arithmetic as derived and show its formula and assumptions. Never claim
exact parallelism, orthogonality or symmetry from viewport appearance, a rigid
group, a mirror feature, constraint health or a zero offset alone. If Fusion
cannot provide a direct measurement, state that limitation instead of filling
the gap with plausible CAD intent.

Diagnosing a conflicting relationship: get_constraints, get_joints and
get_timeline each return an `unhealthy` list of items that are not explicitly
healthy, including errors, warnings and unknown/unreadable health.
Cross-reference the occurrence paths
between them -- an over-constrained assembly usually shows up as two things
holding the same pair of occurrences, or as a rigid group whose member is also
grounded (get_rigid_groups reports `shared_members` and `contains_grounded` for
exactly this).
"""

READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

mcp = FastMCP("periscope", instructions=INSTRUCTIONS)

_BRIDGE = None


def bridge():
    """Built lazily so an unconfigured install still starts and reports why."""
    global _BRIDGE
    if _BRIDGE is None:
        _BRIDGE = Bridge()
        LOG.info("bridge target %s", _BRIDGE.base)
    return _BRIDGE


def _call(path, params=None, timeout=None):
    try:
        return bridge().data(path, params, timeout)
    except PeriscopeError as exc:
        LOG.warning("%s -> %s: %s", path, exc.code, exc.message)
        # Raise rather than return: a returned error string carries
        # isError=False and the model treats it as the answer.
        raise ToolError(exc.as_text()) from exc


def _doc(document):
    return {"document": document} if document else None


# -- tools -----------------------------------------------------------------


@mcp.tool(annotations=READ_ONLY)
def fusion_health() -> dict:
    """Check whether PERISCOPE can see Fusion, and how healthy the link is.

    Answers even when Fusion is busy or no document is open, and never raises --
    diagnosing "why did that fail?" is its entire job. Reports bridge
    reachability, Fusion and embedded-Python versions, add-in version, the
    active document, whether Fusion's main thread is currently responsive, the
    name of any command that is blocking it, and round-trip latency.

    Run this first whenever another PERISCOPE tool reports a problem.
    """
    link = bridge()
    if not link.port_open():
        # Answer immediately rather than waiting out an HTTP timeout: this is
        # the common case (Fusion closed, or the add-in never started).
        return {
            "reachable": False,
            "error": {
                "code": BRIDGE_UNREACHABLE,
                "message": "Nothing is listening at {0}.".format(link.base),
                "fix": (
                    "Start Fusion, then press Shift+S, open the Add-Ins tab, select "
                    "PERISCOPE and click Run. Tick 'Run on Startup' to avoid repeating this."
                ),
            },
            "bridge": link.describe(),
            "mcp_server_version": __version__,
        }
    try:
        envelope = link.get("/health")
    except PeriscopeError as exc:
        return {
            "reachable": False,
            "error": exc.as_dict(),
            "bridge": link.describe(),
            "mcp_server_version": __version__,
        }
    payload = envelope.get("data") or {}
    payload["reachable"] = True
    payload["round_trip_ms"] = envelope.get("round_trip_ms")
    payload["mcp_server_version"] = __version__
    return payload


@mcp.tool(annotations=READ_ONLY)
def get_session_info(document: str | None = None) -> dict:
    """List open Fusion documents and describe the active Design or Drawing.

    Returns every open document (name, modified/saved state, whether it is a
    Design or Drawing), plus the active workspace, available camera pose, command and
    applicable Design type/timeline or Drawing units/PDF capability.

    Use this to find out what the user is actually working on before asking more
    specific questions, or to get the exact document name to pass to other tools.
    Session context belongs to Fusion's active UI; the optional `document`
    argument is accepted for compatibility but does not activate or select one.
    """
    return _call("/session", _doc(document))


@mcp.tool(annotations=READ_ONLY)
def get_assembly_tree(
    document: str | None = None,
    depth: int | None = None,
    detail: str = "identity",
) -> dict:
    """Return the occurrence hierarchy exactly as the Fusion browser shows it.

    Each occurrence carries its display name, full browser path, component, both
    grounded flags (`is_grounded` = the padlock; `is_ground_to_parent` = fixed
    relative to parent), visibility, and an entityToken for identifying and
    disambiguating returned entities. The default `detail="identity"` avoids
    optional count and health reads for a cheap, reliable hierarchy. Request
    `detail="counts"` to add body/joint/rigid-group counts and occurrence health.

    `depth` limits how deep to walk (default 12). Grounded components are the
    usual culprit behind an assembly that will not move as expected.
    """
    return _call("/tree", {"document": document, "depth": depth, "detail": detail})


@mcp.tool(annotations=READ_ONLY)
def get_joints(document: str | None = None) -> dict:
    """Return every joint, as-built joint and joint origin, with health state.

    For each joint: type and motion (revolute, slider, ...), the two occurrences
    it connects, geometry summary, offsets and angles with their expressions and
    units, limits, suppression, and health state with Fusion's own error or
    warning text.

    The `unhealthy` key is pre-filtered to joints that are not explicitly
    healthy, including unknown or unreadable health -- start there when asked
    which relationships are broken. Check `coverage`: an unavailable or partly
    unreadable source collection is not the same thing as a genuinely empty
    one. As-built joints
    do not expose health directly on current Fusion builds, so theirs is derived
    from the timeline and marked `source: timeline`.
    """
    return _call("/joints", _doc(document))


@mcp.tool(annotations=READ_ONLY)
def get_rigid_groups(document: str | None = None) -> dict:
    """Return every rigid group with its member occurrences.

    Also computes two things that are tedious to see in the browser and are
    common causes of over-constraint: `shared_members` lists occurrences that
    belong to more than one rigid group, and each group's `contains_grounded`
    lists members that are grounded (which pins the whole group). Check
    `supported`: false means Fusion could not return the source collection.
    """
    return _call("/rigid_groups", _doc(document))


@mcp.tool(annotations=READ_ONLY)
def get_constraints(document: str | None = None) -> dict:
    """Return assembly constraints from Assemble > Joint/Constrain Components.

    Each constraint reports its browser name, health state with Fusion's error
    text, suppression, timeline position, the occurrences it couples, and its
    geometric relationships. Each relationship reports whether it is a mate or
    an angle, its offset or angle value with expression and unit, whether it is
    flipped, and both constrained entities.

    Read the `coverage` block. Fusion's UI labels (Align / Angle / Center /
    Tangent) are not exposed by the API: `kind` is read from Fusion, while
    `inferred_ui_kind` is PERISCOPE's guess and is marked `inferred: true`.
    An empty `constraints` list with `coverage.supported: true` means the design
    genuinely has none -- it does not mean PERISCOPE could not see them.
    `unhealthy` contains every constraint that is not explicitly healthy,
    including unknown or unreadable health.
    """
    return _call("/constraints", _doc(document))


@mcp.tool(annotations=READ_ONLY)
def get_timeline(document: str | None = None) -> dict:
    """Return the timeline in order, with per-item health states.

    Each item: index, name, health, Fusion's error or warning message, whether
    it is suppressed or rolled back, its group, and the entity it created. The
    `unhealthy` includes every item not explicitly healthy, including unknown
    health; `suppressed` and `rolled_back` are also pre-filtered. If Fusion
    exposes a timeline but its count cannot be read, `supported` is false.

    The timeline is where Fusion records the errors that the browser only hints
    at with a small icon, so this is the second half of any "what is broken?"
    answer, alongside get_constraints and get_joints.
    """
    return _call("/timeline", _doc(document))


@mcp.tool(annotations=READ_ONLY)
def get_parameters(document: str | None = None) -> dict:
    """Return user parameters and model parameters with values and expressions.

    Each parameter includes its expression, numeric `value` or evaluated
    `text_value`, unit, display string, comment and creating feature.
    Supported sketch dimensions also identify the
    dimension subtype and directly attached sketch entities. These are nominal
    feature inputs and design intent, not final evaluated dimensions after
    downstream split, remove, move, pattern, scale or other shape-changing
    features. Use `get_geometry_context` or `measure` for physical size and
    clearance.
    """
    return _call("/parameters", _doc(document))


@mcp.tool(annotations=READ_ONLY)
def get_drawing_info(document: str | None = None) -> dict:
    """Describe an already-open Fusion Drawing and PERISCOPE's exact coverage.

    Returns document state, Drawing product type, drawing units, whether PDF
    capture is available, and explicit `can_read` / `cannot_read` lists. Use
    this before reasoning about a Drawing so the released Fusion API's limits
    are visible. An exact document name is best; a unique substring also works.
    PERISCOPE resolves the Drawing without activating or modifying it.
    """
    return _call("/drawing", _doc(document))


@mcp.tool(annotations=READ_ONLY)
def capture_drawing(document: str | None = None) -> EmbeddedResource:
    """Capture all sheets of an already-open Fusion Drawing as one PDF resource.

    This is the visual access path for Drawing contents because Fusion's
    released API does not expose a stable sheet/view/dimension/annotation tree.
    PERISCOPE asks Fusion to export to a temporary PDF, embeds the bytes in the
    MCP response, and removes the temporary file. It never activates or changes
    the Drawing. An exact document name is best; a unique substring also works.
    """
    data = _call("/drawing_pdf", _doc(document))
    if not data or not data.get("saved"):
        raise ToolError(
            "[internal] Fusion could not render the Drawing as PDF.\n"
            "Fix: Wait for the Drawing to finish loading, close any command dialog, "
            "and try again.\n"
            "Detail: " + str((data or {}).get("error", "no detail"))[:400]
        )
    encoded = data.get("pdf_base64")
    if not encoded:
        raise ToolError(
            "[internal] The bridge captured the Drawing but returned no PDF data."
        )
    name = data.get("document") or document or "drawing"
    uri = "periscope://drawing/{0}.pdf".format(quote(str(name), safe=""))
    return EmbeddedResource(
        type="resource",
        resource=BlobResourceContents(
            uri=uri,
            mimeType="application/pdf",
            blob=encoded,
        ),
    )


@mcp.tool(annotations=READ_ONLY)
def measure(
    kind: str,
    entity_token_one: str,
    entity_token_two: str,
    entity_token_three: str | None = None,
    document: str | None = None,
) -> dict:
    """Measure live Fusion entities addressed by their opaque entity tokens.

    `minimum_distance` and `angle` call Fusion's read-only MeasureManager
    directly. Distances return the raw centimetre value plus the design-length
    display; angles return raw radians plus an explicit degree display. Measured
    positions are included when Fusion supplies them. `angle` accepts an optional
    third token for a three-point angle. `center_distance` is limited to two
    circular or arc B-Rep edges with unique Fusion-provided centres; it is
    explicitly classified as derived from Fusion geometry and returns its
    point-distance formula. Tokens must resolve to exactly one supported entity;
    PERISCOPE never chooses among ambiguous matches.
    """
    return _call("/measure", {
        "kind": kind,
        "entity_token_one": entity_token_one,
        "entity_token_two": entity_token_two,
        "entity_token_three": entity_token_three,
        "document": document,
    })


@mcp.tool(annotations=READ_ONLY)
def get_geometry_context(
    document: str | None = None,
    entity_tokens: list[str] | None = None,
    precision: str = "precise",
) -> dict:
    """Return evaluated B-Rep bounds and direct placement context from Fusion.

    The response always includes root-component physical bounds using exactly
    the requested `precise` or `fast` Fusion property; precise failures are not
    silently replaced with fast estimates. Up to 32 optional tokens can add
    occurrence transforms and bounds, component/body bounds, or construction
    plane geometry and bounded definition context. It does not enumerate face
    topology or infer symmetry, alignment or final dimensions from parameters.
    Prefer precise root bounds for total evaluated assembly height and width.
    """
    params = {
        "document": document,
        "precision": precision,
        "entity_tokens": json.dumps(entity_tokens) if entity_tokens is not None else None,
    }
    return _call("/geometry_context", params)


@mcp.tool(annotations=READ_ONLY)
def get_bodies(
    document: str | None = None,
    scope: Literal["all", "root"] = "all",
    offset: Annotated[int, Field(strict=True, ge=0)] = 0,
    limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 50,
) -> dict:
    """Discover evaluated B-Rep bodies without selecting or revealing anything.

    Start here for a multi-body design, including one with no occurrences.
    Scope all includes root bodies and occurrence proxies. Scope root reads
    only the root component. Disambiguate names with occurrence_path, owner
    and token. Follow next_offset unchanged until null with the same scope
    and document. Check coverage and warnings. Restart if the model changes.
    Feed tokens to get_geometry_context, get_body_topology or measure.
    """
    return _call("/bodies", {
        "document": document, "scope": scope, "offset": offset, "limit": limit,
    })


@mcp.tool(annotations=READ_ONLY)
def get_body_topology(
    body_token: Annotated[str, Field(min_length=1)],
    document: str | None = None,
    kind: Literal["faces", "edges"] = "faces",
    geometry_type: Annotated[str, Field(min_length=1)] | None = None,
    offset: Annotated[int, Field(strict=True, ge=0)] = 0,
    limit: Annotated[int, Field(strict=True, ge=1, le=100)] = 25,
) -> dict:
    """Find measurable faces or edges of one evaluated body from get_bodies.

    Filter faces by plane or cylinder, edges by circle, arc or line. Omit the
    filter for all types. Coordinates are XYZ in cm in the reported frame.
    Read points and normals for datums, axes and radii for bores, and edge
    centres for pitch. Supply tokens to measure. A cylinder origin lies on
    its axis and need not lie on a trimmed end. Follow next_offset until
    null, even on empty pages. Counts refer to the unfiltered collection.
    """
    return _call("/body_topology", {
        "body_token": body_token, "document": document, "kind": kind,
        "geometry_type": geometry_type, "offset": offset, "limit": limit,
    })


@mcp.tool(annotations=READ_ONLY)
def get_selection(
    document: str | None = None,
    cursor: Annotated[str, Field(min_length=1)] | None = None,
    limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 200,
) -> dict:
    """Return what the user currently has selected in Fusion's UI.

    Each selected entity: its type, name, entityToken, the occurrence and body
    that own it, its geometry type, and the picked point. Use this when the user
    says "this face" or "the thing I just clicked" -- it turns a demonstrative
    into something addressable.

    Also reports the running command, if any. Selection belongs to Fusion's
    active UI. Pass next_cursor as cursor to continue an unchanged selection.
    Restart without a cursor if the selection changed. The optional document
    argument does not switch documents. For unselected bodies use get_bodies.
    """
    return _call("/selection", {"document": document, "cursor": cursor, "limit": limit})


@mcp.tool(annotations=READ_ONLY)
def capture_viewport(
    document: str | None = None,
    width: int | None = None,
    height: int | None = None,
) -> Image:
    """Capture the current Fusion viewport as a PNG image.

    The camera is left exactly as the user has it -- PERISCOPE does not fit,
    rotate or otherwise touch the view. Defaults to the viewport's native size,
    capped at 1600 px on the long edge. Give `width` alone (or `height` alone)
    to scale proportionally.

    Use this to see what the user is looking at when a question is visual, or to
    confirm which part of an assembly a described problem refers to. The
    viewport belongs to Fusion's active UI; the optional `document` argument
    does not switch documents.
    """
    params = {"document": document, "width": width, "height": height}
    data = _call("/viewport", params)
    if not data or not data.get("saved"):
        raise ToolError(
            "[internal] Fusion could not render the viewport.\n"
            "Fix: A command dialog may be open, or no design document is active. "
            "Close any dialog in Fusion and try again.\n"
            "Detail: " + str((data or {}).get("error", "no detail"))[:400]
        )
    encoded = data.get("png_base64")
    if not encoded:
        raise ToolError(
            "[internal] The bridge captured the viewport but returned no image data."
        )
    # format= is mandatory: without it the SDK silently claims image/png even
    # for other formats, which would be a lie waiting to happen.
    return Image(data=base64.b64decode(encoded), format="png")


def main():
    LOG.info("PERISCOPE MCP server %s starting (stdio)", __version__)
    try:
        link = Bridge()
        LOG.info("bridge %s | config %s | token %s",
                 link.base, link.config_path, "loaded" if link._token else "MISSING")
    except Exception:  # noqa: BLE001
        # Never let configuration trouble stop the server from starting: the
        # client would show a dead connection instead of a fixable error, and
        # fusion_health exists precisely to explain this case.
        LOG.exception("could not pre-resolve bridge configuration")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
