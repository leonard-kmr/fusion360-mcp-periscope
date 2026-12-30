# PERISCOPE — Instructions for AI agents

You are talking to a live Autodesk Fusion session through strictly read-only
tools. You cannot modify the design, and nothing you do needs user confirmation
on safety grounds. This file tells you how to get correct answers cheaply.

## Getting connected

- **As an MCP client:** sixteen stdio tools, registered per the README. Start
  with `fusion_health` whenever anything misbehaves — it answers even when
  Fusion is busy or closed, and its error objects contain the exact fix.
- **Direct HTTP** (for shells/scripts): `http://127.0.0.1:8735` with
  `Authorization: Bearer <token>`. The token file lives **beside the installed
  add-in**: `%APPDATA%\Autodesk\Autodesk Fusion 360\API\AddIns\Periscope\token`.
  Endpoints mirror the tools: `/health /session /tree /joints /rigid_groups
  /constraints /timeline /parameters /drawing /drawing_pdf /measure
  /geometry_context /bodies /body_topology /selection
  /viewport /probe` (GET only). `entity_tokens` takes a URL-encoded JSON array.
- One-shot everything-dump: `python install/verify.py --save <dir> --probe`.

## Inspect a part without picking it

Use `get_bodies` before attempting UI selection, including in designs with zero
occurrences. Keep hidden bodies in the inventory. Follow `next_offset` with
the same scope and document until null. Discover datum faces, bore axes and
rim centres with `get_body_topology`. A sparse filter can return an empty
page before the end. See the [inspection skill](skills/periscope/SKILL.md)
for coordinate checks and the axis-height calculation.

For existing picks, pass `next_cursor` to `get_selection`. Restart on a stale
cursor. If continuation is unavailable, state how many entries remain.
For duplicate document names omit `document` to inspect the active one.
Use `get_drawing_info` and `capture_drawing` for an open Drawing.

## The discipline that matters most

**Measure; don't infer.** The tool surface exists because AI models reconstruct
physical dimensions from nominal parameters, constraint intent, mirror features,
and viewport appearance — and get them plausibly, expensively wrong.

1. For any physical size, extent, clearance, or spacing: use
   `get_geometry_context` (evaluated precise bounds) or `measure`
   (`MeasureManager`). These reflect what downstream split/remove/pattern
   features actually left behind.
2. **Parameters are design intent, not results.** A `1000 mm` extrusion
   parameter is not the length of the part if a later feature cut it down.
   Treat `get_parameters` values as nominal until evaluated geometry confirms them.
3. Every numeric result is classified `fusion_measured`, `fusion_reported`, or
   `derived_from_fusion_geometry`. **Propagate these labels into your answers.**
   If you do arithmetic on reported values, say so and show the formula.
4. Never claim exact parallelism, orthogonality, or symmetry from a viewport
   image, a rigid group, a mirror feature, healthy constraints, or zero offsets
   alone. Those prove intent. Only measurement proves position — sub-0.1 mm
   assembly shifts are real, invisible in all of the above, and expensive.
5. If a direct measurement isn't available, state the limitation. Do not fill
   the gap with plausible CAD reasoning presented as fact.

## Composing the tools

Entity **tokens** are the connective tissue. Sources: `get_assembly_tree`
nodes, `get_rigid_groups` members, `get_timeline` entities (construction
planes!), `get_selection`, and `get_parameters` → `dimension_attachment.entity`.
Use supported body tokens for bounds and supported face or edge tokens for measurements.

Useful patterns:

- *"Which relationships are broken?"* → `get_constraints`, `get_joints`,
  `get_timeline` each pre-filter an `unhealthy` list; cross-reference occurrence
  paths between them. `get_rigid_groups` flags `shared_members` and
  `contains_grounded` — the two classic over-constraint causes.
- *"How big / how far?"* → root bounds from `get_geometry_context
  (precision="precise")` for extents; `measure(minimum_distance)` between two
  occurrence tokens for clearances; `center_distance` between circular edge
  tokens for hole spacings.
- *"What does this plane's offset mean?"* → its token from `get_timeline`, then
  `get_geometry_context` returns the offset value **and the reference entity**.
- *"What the user is pointing at"* → `get_selection`, then measure or
  geometry-context the returned tokens.
- A referenced sub-design (e.g. an inserted component) can be inspected in full
  by passing its document name (`document=` parameter) **if it is open in
  another tab** — check `get_session_info` for open documents.

## Known gaps and quirks (be honest about these)

- **Constraint entities are unreadable.** The Fusion API only exposes an
  existing constraint's mated entities/mate-kind after a timeline roll — a
  write, which PERISCOPE structurally refuses. You get names, health, Fusion's
  own error text, offsets, and timeline order; you do not get "which faces".
  Say so rather than guessing.
- **Big trees return bounded partials.** `get_assembly_tree` may stop at its
  work budget with an explicit warning. Occurrence tokens are also available
  cheaply from `get_rigid_groups` and `get_selection`.
- Fusion's internal units are **cm and radians** regardless of display units;
  payloads carry both raw and display values — quote display values to users.
- Each call is a fresh snapshot, not a transaction. If the user edits between
  calls, re-query.
- A modal dialog or long compute yields `fusion_busy` (with fix text), not a
  hang. `fusion_health` tells you which command is blocking.
- `unhealthy` means *not explicitly healthy* — it includes unknown/unreadable
  health. Check the state and message before declaring something broken.
