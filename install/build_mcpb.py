"""Build the PERISCOPE MCPB bundle for the Claude desktop app's chat side.

Current unified Claude desktop builds do not read `mcpServers` from
claude_desktop_config.json: the app treats that file as its own preferences
store, ignores the key, and discards it on the next preferences write
(observed 2026-08-04; DEVLOG). The chat side loads local MCP servers as
Desktop Extensions instead — `.mcpb` files, which are zip archives carrying a
manifest.json (manifest_version 0.3, https://github.com/anthropics/mcpb).

This builds a **thin launcher** bundle. It contains no server code and no
dependencies: the manifest's command is this repository's venv interpreter and
its PYTHONPATH is this repository's `server/` directory — byte-for-byte the
process install/register.py configures for Claude Code. Nothing can drift
between the chat surface and what Claude Code, Codex, or any other stdio-MCP
client runs, and the server itself stays AI-vendor-agnostic; like register.py,
this file is a client-specific registration convenience kept out of `server/`.

The output embeds this machine's absolute paths, so it is generated into
`dist/` (gitignored) and never committed. Rebuild after moving the repository;
reinstall in the app (open the .mcpb file with Claude) after rebuilding.

Usage:
    python install/build_mcpb.py           # write dist/periscope.mcpb
    python install/build_mcpb.py --show    # print the manifest, write nothing
"""

import argparse
import json
import os
import re
import sys
import zipfile
from typing import Any

from register import venv_python

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUNDLE_NAME = "periscope.mcpb"

# One-line descriptions for the install dialog. The names must track the
# server's actual tool surface; tests/test_mcpb.py fails if they drift.
TOOLS = [
    ("fusion_health", "Bridge, Fusion and add-in health, active document, responsiveness, latency."),
    ("get_session_info", "Open documents and active workspace, design type, units, timeline position."),
    ("get_assembly_tree", "Nested occurrences, browser paths, identity, visibility, grounded flags."),
    ("get_joints", "Joints, as-built joints and joint origins with motion type, limits and health."),
    ("get_rigid_groups", "Rigid-group members, health, grounded and shared members."),
    ("get_constraints", "Assembly constraints with relationships, offsets, suppression and health."),
    ("get_timeline", "Ordered timeline items with marker, suppression, rollback and error text."),
    ("get_parameters", "User and model parameters with expressions, values, units and attachments."),
    ("get_drawing_info", "Open Drawing metadata, units, PDF support and explicit API coverage."),
    ("capture_drawing", "All sheets of an open Fusion Drawing as one embedded PDF resource."),
    ("measure", "Direct Fusion minimum-distance, angle and centre-distance measurements."),
    ("get_geometry_context", "Evaluated B-Rep bounds, occurrence transforms and construction planes."),
    ("get_bodies", "Discover root and occurrence bodies, visibility, owners and tokens."),
    ("get_body_topology", "Filter faces and edges for datums, bore axes, radii and centres."),
    ("get_selection", "Page through a checked UI selection with owner and geometry context."),
    ("capture_viewport", "PNG snapshot of the active viewport without moving the camera."),
]

# The MCPB spec requires an entry point inside the bundle; the real server
# lives in the repository named by the manifest's PYTHONPATH. Kept trivial so
# an import failure surfaces as a clean traceback on stderr.
STUB = '''"""PERISCOPE thin launcher (MCPB bundle for the Claude desktop app).

The real server is the repository package named by PYTHONPATH in this
bundle's manifest.json; nothing is vendored here, so this bundle always runs
the same code as every other stdio-MCP client of PERISCOPE.
"""

from periscope_mcp.server import main

if __name__ == "__main__":
    main()
'''


def server_version() -> str:
    path = os.path.join(REPO, "server", "periscope_mcp", "__init__.py")
    with open(path, "r", encoding="utf-8") as fh:
        match = re.search(r'__version__\s*=\s*"([^"]+)"', fh.read())
    if not match:
        raise SystemExit("cannot find __version__ in %s" % path)
    return match.group(1)


def manifest() -> dict[str, Any]:
    return {
        "manifest_version": "0.3",
        "name": "periscope",
        "display_name": "PERISCOPE",
        "version": server_version(),
        "description": (
            "Read-only live view of the Autodesk Fusion Design or Drawing you "
            "have open. Inspect bodies, faces, edges and assembly state, measure "
            "evaluated geometry, page a selection and capture views or Drawing PDFs. "
            "No Fusion-document mutation tools."
        ),
        "author": {"name": "leonard-kmr"},
        "license": "MIT",
        "keywords": ["autodesk", "fusion", "cad", "read-only", "assembly"],
        "server": {
            # "binary" because the command must run exactly as written: the
            # repo venv interpreter needs no runtime provided by the host.
            "type": "binary",
            "entry_point": "server/main.py",
            "mcp_config": {
                "command": venv_python(),
                "args": ["${__dirname}/server/main.py"],
                "env": {"PYTHONPATH": os.path.join(REPO, "server")},
            },
        },
        "tools": [{"name": name, "description": desc} for name, desc in TOOLS],
        "compatibility": {"platforms": [sys.platform]},
    }


def build(out_dir: str) -> str:
    data = manifest()
    out_path = os.path.join(out_dir, BUNDLE_NAME)
    os.makedirs(out_dir, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(data, indent=2) + "\n")
        zf.writestr("server/main.py", STUB)
    return out_path


def check(path: str) -> list[str]:
    """Re-read the written bundle and verify its own contract."""
    problems = []
    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()
        if sorted(names) != ["manifest.json", "server/main.py"]:
            return ["unexpected bundle contents: %s" % sorted(names)]
        data = json.loads(zf.read("manifest.json").decode("utf-8"))
    declared_tools = [tool["name"] for tool in data.get("tools", [])]
    if sorted(declared_tools) != sorted(name for name, _ in TOOLS):
        problems.append("manifest tool list differs from the server contract")
    entry = data["server"]["entry_point"]
    if entry not in names:
        problems.append("entry_point %s is not in the bundle" % entry)
    command = data["server"]["mcp_config"]["command"]
    if not os.path.exists(command):
        problems.append("manifest command does not exist: %s" % command)
    pythonpath = data["server"]["mcp_config"]["env"]["PYTHONPATH"]
    if not os.path.isdir(os.path.join(pythonpath, "periscope_mcp")):
        problems.append("PYTHONPATH does not contain periscope_mcp: %s" % pythonpath)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the PERISCOPE .mcpb bundle for the Claude desktop app."
    )
    parser.add_argument("--show", action="store_true", help="print the manifest, write nothing")
    parser.add_argument("--out", default=os.path.join(REPO, "dist"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.show:
        print(json.dumps(manifest(), indent=2))
        return 0

    path = build(args.out)
    problems = check(path)
    if problems:
        for problem in problems:
            print("  PROBLEM: %s" % problem)
        return 1

    print("Wrote %s" % path)
    print("  command:    %s" % manifest()["server"]["mcp_config"]["command"])
    print("  PYTHONPATH: %s" % manifest()["server"]["mcp_config"]["env"]["PYTHONPATH"])
    print()
    print("Install: open the file with the Claude desktop app (double-click it,")
    print("or use the app's Settings > Extensions to add it), accept the install")
    print("dialog, then start a new chat. The bundle embeds this machine's")
    print("absolute paths: rebuild and reinstall if the repository moves.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
