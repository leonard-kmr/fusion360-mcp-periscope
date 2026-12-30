---
name: periscope
description: Inspect and measure an open Autodesk Fusion 360 design or drawing with the read-only Periscope MCP. Use for body discovery, mounting holes, clearances, assembly diagnostics, selection, parameters and drawing snapshots.
---

# Periscope inspection

Use `fusion_health` and `get_session_info` to identify the active tab and units. Omit `document` for the active Design. Pass a unique open name to query another Design without activating it. Keep the same target across calls. Selection, camera and viewport always belong to the active UI.

## From no selection to a measurement

1. Call `get_bodies` even if `get_assembly_tree` reports zero occurrences. Use `scope="root"` to restrict the search. Include hidden bodies. Disambiguate names by owner and occurrence path, then use the returned body token.
2. Follow `next_offset` verbatim as `offset` until null for both discovery tools. Keep the filters fixed. An empty page may have a continuation. On the final page, `coverage.reason="prior_pages"` means earlier pages also contributed. Check every page for warnings and inline failures. Restart if the document, revision or timeline changes.
3. For evaluated extents, send at most 32 body tokens at a time to `get_geometry_context(precision="precise")`. Check resolved, failed and incomplete counts. For clearances use `measure(kind="minimum_distance")`. A zero minimum alone cannot distinguish contact from overlap.
4. Use `get_body_topology(body_token=..., kind="faces", geometry_type="cylinder")` for axes and radii, then `geometry_type="plane"` for datum points and normals. Filter `kind="edges"` by `circle` or `arc` for rim centres. Compare coordinates only within a common frame. Count distinct axes, since two rims or several faces can represent one bore.
5. For pitch, choose corresponding rims on the same side and use `measure(kind="center_distance")`. This is a 3D centre distance. Verify the centres lie at the same depth before calling it in-plane pitch.
6. For axis height over a plane, first check that the axis is parallel to the plane. With axis direction **a** and unit plane normal **n**, their dot product should be zero within the stated tolerance. Compute `abs(dot(axis_origin_cm - point_on_face_cm, n))` in cm. A cylinder origin can lie anywhere on the axis. A picked point on the circumference cannot stand in for the centre.

Preserve each result's classification. Label your arithmetic `derived_from_fusion_geometry`, state the formula and units, and separate nominal parameters or target dimensions from the evaluated model. Multiply centimetres by 10 for millimetres. If a necessary descriptor or token is missing, report that gap.

## Other starting points

- For an existing selection, page `get_selection` with `next_cursor`. Restart after a stale cursor. If remaining entries have no cursor, report incomplete coverage and use body discovery when possible.
- For assembly trouble, cross-check grounding, rigid groups, joints, constraints and timeline messages. Suppression and unreadable health are different from a Fusion error.
- For a Drawing, use `get_drawing_info` and, if visual inspection is needed, `capture_drawing`. Sheet contents are rendered into a PDF.

Periscope never needs a viewport selection or camera movement to discover geometry. Leave the model and UI untouched. If a tool is absent, check that the server and add-in both report version 1.3.0 or later and refresh the MCP client.
