# PERISCOPE · Read-only MCP for Autodesk Fusion

Inspect an open Autodesk Fusion Design or Drawing from a local MCP client. **Version 1.3.0** can find and measure hidden geometry with nothing selected. The camera, visibility, timeline and document stay where you left them.

> Find the two outer mounting holes in the plate. Measure their pitch and the height of each axis above the underside. Show which geometry you used.

Start with `get_bodies`, even if the assembly tree is empty. Follow a body token into `get_body_topology` to find planes, cylinders and circular edges. Use the resulting tokens with `measure`. Use `get_geometry_context` for the final extents of the part.

## Architecture

```text
Local MCP client
    │ stdio
Python MCP server
    │ authenticated GET on 127.0.0.1
Fusion add-in
    │ custom event on Fusion's main thread
Read-only extractor
```

The Python server and Fusion run in separate processes. The add-in uses Fusion's embedded interpreter and the standard library. The connector has no arbitrary code execution or design editing tools. Viewport images and Drawing PDFs use temporary local files. Tool results, including design data, go to your chosen client. Its privacy settings apply.

## Quick start

Windows is the tested platform. Install Autodesk Fusion and Python 3.10 or later. macOS paths are provided but remain unverified.

```powershell
git clone https://github.com/leonard-kmr/fusion360-mcp-periscope
cd fusion360-mcp-periscope
python install/install.py
```

In Fusion press **Shift+S**, run **Periscope** and enable **Run on Startup**. With a Design open, run `python install/verify.py --probe`.

For Codex on Windows, register from the clone using PowerShell.

```powershell
codex mcp add periscope --env "PYTHONPATH=$PWD\server" -- "$PWD\server\.venv\Scripts\python.exe" -m periscope_mcp
```

The optional [Periscope skill](skills/periscope/SKILL.md) guides discovery and measurement. To install it, copy the `skills/periscope` directory to your Codex skills directory, normally `~/.codex/skills/`. Start a fresh session and call `fusion_health`.

For Claude Code use `python install/register.py --claude-code`. For Claude Desktop use `python install/build_mcpb.py` and install the generated `dist/periscope.mcpb` locally. Other stdio clients can launch the server environment's Python with `-m periscope_mcp` and `PYTHONPATH` set to the absolute `server` directory.

See the [installation notes](install/README.md) for upgrades and rollback.

## What you can inspect

The [sixteen read-only tools](FEATURES.md) cover body and feature discovery, evaluated dimensions, assembly relationships, timeline health, parameters, the current selection, viewport and Drawing capture. See the [agent guide](AGENTS.md) for how to interpret the results and the [verification guide](tests/README.md) for test instructions.

- Only documents already open in Fusion are available. Omit the document name for the active tab. A duplicate exact name requires disambiguation.
- Large queries return bounded pages. An empty filtered page may have a continuation. Restart after edits.
- Fusion does not expose body Browser folder membership through the supported API. Use owner, occurrence path and token to distinguish bodies.
- Drawing capture includes all sheets in one PDF. A structured view or dimension tree is unavailable.
- The API may require a timeline change to read constraint entities. Periscope leaves the timeline alone and reports that gap.
- A modal dialog or long computation may yield `fusion_busy`. Retry when Fusion is responsive.

## Credits

The transport and threading patterns were informed by reading several MIT-licensed Fusion MCP projects, chiefly [ndoo/fusion360-mcp-bridge](https://github.com/ndoo/fusion360-mcp-bridge) and [frankhommers/autodesk-fusion-mcp](https://github.com/frankhommers/autodesk-fusion-mcp). Neither was forked: both are authoring tools with code-execution surfaces, and PERISCOPE's read-only diagnostics surface had no prior art to adapt.

## License

[MIT](LICENSE)
