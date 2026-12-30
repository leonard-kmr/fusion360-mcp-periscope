# PERISCOPE — Features

Sixteen read-only MCP tools over a live Autodesk Fusion session. All are annotated
`readOnlyHint: true, destructiveHint: false, idempotentHint: true`, so compatible
clients can auto-approve the whole surface.

Design tools accept an optional `document` name to target any **open** Design —
including a referenced sub-design open in another tab. Session, selection, and
viewport always describe Fusion's active UI.

## Inspection tools

| Tool | Returns |
|---|---|
| `fusion_health` | Bridge reachability, Fusion/embedded-Python/add-in versions, active document, whether Fusion's main thread is responsive right now, the command blocking it if not, round-trip latency, and configuration diagnostics. **Never raises** — it is the diagnostic of last resort, and it answers even when everything else can't. |
| `get_session_info` | Open documents (name, modified/saved, is-a-Design), active workspace, design type (parametric/direct), unit settings, camera pose when available, timeline size and marker. |
| `get_assembly_tree` | Occurrence hierarchy as the Browser shows it: names, paths, component references, **both** grounded flags (`is_grounded` = the padlock, `is_ground_to_parent` = fixed relative to parent), visibility, entity tokens. `detail="identity"` (default) is cheap; `detail="counts"` adds per-occurrence joint/group/body counts. Depth-limitable; large trees return bounded partials with explicit warnings. |
| `get_joints` | Joints, as-built joints, joint origins: motion type, connected occurrences, geometry summary, offsets/angles with expressions and units, limits, suppression, health with Fusion's own error text. Pre-filtered `unhealthy` list. |
| `get_rigid_groups` | Members per group, plus two computed over-constraint tells: `shared_members` (occurrences in more than one group) and `contains_grounded` (a grounded member pins the whole group). |
| `get_constraints` | Assembly constraints: browser name, health + Fusion's error text, suppression, timeline position, per-relationship offsets with expressions. An honest `coverage` block states what the API can and cannot expose (see below). |
| `get_timeline` | Ordered items with health, error/warning text, suppressed and rolled-back state, groups, and the created entity with its token. Pre-filtered `unhealthy`, `suppressed`, `rolled_back`. |
| `get_parameters` | User and model parameters: name, expression, numeric value or evaluated text, unit, display string, the creating feature **with its token**, and `dimension_attachment` — the sketch dimension driving the parameter and the entities it constrains. Explicitly labeled as *nominal inputs*, not evaluated geometry. |
| `get_bodies` | Root bodies plus occurrence proxies, including hidden bodies. Names, tokens, owner, occurrence path and visibility. Folder paths are null with a coverage note. |
| `get_body_topology` | Indexed faces or edges of one evaluated body. Returns tokens, context, units, geometry types and supported analytic descriptors. |
| `get_drawing_info` | Open Drawing metadata, units, PDF availability and the limits of structured reads. |
| `capture_drawing` | All sheets of an open Drawing as an embedded PDF resource up to 16 MiB. |
| `get_selection` | What the user has selected right now: entity types, names, tokens, owning occurrence and body, geometry type, picked point. Turns "this face" into something addressable. |
| `capture_viewport` | PNG of the active viewport as MCP image content. Camera untouched — it photographs what the user sees. Native size capped at 1600 px on the long edge. |

## Paging and geometry

Use offset zero for the first discovery page. Pass `next_offset` unchanged on the next call until null. Keep the document, scope and filter fixed. Check warnings and inline failures on every page. An available continuation indicates more work. A completed final page can report `prior_pages` because that single page does not cover the entire result.

| Request | Behaviour |
|---|---|
| `get_bodies(scope="all", limit=50)` | Root first, then occurrence proxies. Use `root` for the root alone. Limit 1–200, up to 500 owners and a four-second soft budget. Offsets encode the owner and body position. Totals can be null when a page cannot count every owner. |
| `get_body_topology(body_token=..., kind="faces", limit=25)` | Query `faces` or `edges`. Limit 1–100, up to 500 source entries and a three-second soft budget. `total`, `remaining` and offsets refer to the unfiltered collection. An empty result can still have a continuation. |
| `get_selection(limit=200)` | Limit 1–200. Pass `next_cursor` as `cursor`. A changed selection or document invalidates it. If identity cannot be verified within 5,000 picks and four seconds, the first page includes a warning instead of an unsafe cursor. Check `remaining` even when the cursor is null. |

`geometry_type` accepts `plane` or `cylinder` for faces, and `circle`, `arc` or `line` for edges. Omit it for all types. Coordinates are XYZ in centimetres in the reported frame. A plane provides an interior point and surface normal. Reverse the normal for face orientation when `is_param_reversed` is true. Cylinders include an axis origin, direction, radius and wall sample. Circular edges expose centres, radii and normals. Unsupported analytic types still have tokens when readable.

Treat each call as a fresh read. Restart if the active document, revision or timeline changes. Fusion property reads cannot be preempted, so time budgets are soft.

## Measurement tools

| Tool | Returns |
|---|---|
| `measure` | Token-addressed measurement via Fusion's own `MeasureManager`: `minimum_distance` between two entities, `angle` (two entities or three points), `center_distance` between circular/arc edges. Results carry raw internal units (cm/rad), formatted display units, closest points, and a classification. |
| `get_geometry_context` | Evaluated geometry: root-design precise B-Rep bounds (post-feature truth, not nominal), and for up to 32 entity tokens — occurrence transforms with decomposed axes, component/body bounds, construction-plane definitions (offset value + reference entity). |

Every numeric answer is classified:

- **`fusion_measured`** — returned by `MeasureManager`.
- **`fusion_reported`** — a direct property (bounds, transform, plane definition).
- **`derived_from_fusion_geometry`** — arithmetic over reported geometry, with the formula stated.

Body tokens support bounds and clearance checks. Topology tokens support measurements appropriate to their entity type. Keep assembly and native component frames distinct.

## Honesty machinery

The consumer is an AI, so error text and coverage metadata are part of the product:

- **Empty ≠ blind.** `get_constraints` returns `coverage.supported: true` with an empty list when a design genuinely has none, and `supported: false` with a reason when the API could not be read. These are never conflated.
- **Read ≠ inferred.** Where Fusion doesn't expose a fact (e.g. the UI's Align/Center/Tangent labels), any guess is a separate field marked `"inferred": true` with its basis.
- **Broken entities stay visible.** An entity that fails to serialize becomes an inline error node carrying the failure — never a silently dropped item, never an empty-looking node impersonating a real one.
- **Bounded, labeled truncation.** Caps on occurrences, timeline items, and parameters always emit an explicit `truncated` message.
- **Typed errors with fixes.** `bridge_unreachable`, `fusion_busy`, `no_document`, `auth_failed`, `not_found`, `unsupported` — each with a human-actionable fix string (e.g. the exact Shift+S steps).

## Security posture

- Binds `127.0.0.1` only; refuses to start on any other host.
- Per-install bearer token (`secrets.token_urlsafe(32)`), required on every endpoint including health, compared with `hmac.compare_digest`, failing closed.
- Rejects any request carrying a browser `Origin` and any non-loopback `Host` (DNS-rebinding defence).
- No write surface exists to gate: non-GET methods return 405.
- Design data and screenshots leave the machine only as tool results into your own AI conversation.
