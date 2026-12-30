"""The MCPB bundle: what the Claude desktop app's chat side actually installs.

install/build_mcpb.py generates a thin launcher — a manifest plus a stub entry
point — whose whole promise is that the app ends up running the same
interpreter, the same repository code, and the same sixteen read-only tools as
every other stdio-MCP client. These tests build a real bundle and then drive
the manifest's literal command with a real MCP client, so a manifest typo, a
stub import error, a drifted tool list, or an accidentally bundled secret
fails here instead of silently inside the app.
"""

import asyncio
import json
import os
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, os.path.join(ROOT, "install"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import build_mcpb  # noqa: E402
import register  # noqa: E402
from test_bridge import Harness, TOKEN  # noqa: E402
from test_mcp_server import TOOL_NAMES  # noqa: E402

pytest.importorskip("mcp.client.stdio")
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402


@pytest.fixture(scope="module")
def bundle(tmp_path_factory: pytest.TempPathFactory) -> str:
    out_dir = tmp_path_factory.mktemp("mcpb-dist")
    path = build_mcpb.build(str(out_dir))
    assert build_mcpb.check(path) == []
    return path


def read_manifest(bundle: str) -> dict[str, Any]:
    with zipfile.ZipFile(bundle, "r") as zf:
        return json.loads(zf.read("manifest.json").decode("utf-8"))


# -- the archive itself -----------------------------------------------------


def test_bundle_contains_exactly_the_manifest_and_the_stub(bundle: str) -> None:
    """No token, no design data, no vendored code — ever."""
    with zipfile.ZipFile(bundle, "r") as zf:
        names = set(zf.namelist())
        stub = zf.read("server/main.py").decode("utf-8")
    assert names == {"manifest.json", "server/main.py"}
    assert stub == build_mcpb.STUB


def test_manifest_declares_the_registered_command(bundle: str) -> None:
    manifest = read_manifest(bundle)
    assert manifest["manifest_version"] == "0.3"
    assert manifest["name"] == "periscope"
    assert manifest["author"]["name"]

    import periscope_mcp

    assert manifest["version"] == periscope_mcp.__version__

    server = manifest["server"]
    assert server["entry_point"] == "server/main.py"

    mcp_config = server["mcp_config"]
    # The exact same process register.py configures for Claude Code.
    assert mcp_config["command"] == register.venv_python()
    assert os.path.exists(mcp_config["command"])
    pythonpath = mcp_config["env"]["PYTHONPATH"]
    assert os.path.isdir(os.path.join(pythonpath, "periscope_mcp"))
    assert mcp_config["args"] == ["${__dirname}/server/main.py"]


def test_manifest_tools_match_the_server_surface(bundle: str) -> None:
    declared = {tool["name"] for tool in read_manifest(bundle)["tools"]}
    assert declared == TOOL_NAMES, "manifest drifted: {0}".format(declared ^ TOOL_NAMES)


@pytest.mark.parametrize("change", ["missing_tool", "extra_tool", "missing_entry", "extra_entry"])
def test_bundle_verification_rejects_inventory_drift(
    bundle: str, tmp_path: Path, change: str
) -> None:
    manifest = read_manifest(bundle)
    if change == "missing_tool":
        manifest["tools"].pop()
    if change == "extra_tool":
        manifest["tools"].append({"name": "unexpected"})
    altered = tmp_path / "altered.mcpb"
    with zipfile.ZipFile(altered, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        if change != "missing_entry":
            archive.writestr("server/main.py", build_mcpb.STUB)
        if change == "extra_entry":
            archive.writestr("unrelated.txt", "unexpected")
    assert build_mcpb.check(str(altered))


# -- the manifest's command, actually run -----------------------------------


@pytest.fixture(scope="module")
def live(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Harness, Path]]:
    harness = Harness(timeout_s=3.0)
    home = tmp_path_factory.mktemp("periscope-home")
    (home / "token").write_text(TOKEN, encoding="utf-8")
    (home / "config.json").write_text(json.dumps({
        "config_version": 1,
        "host": "127.0.0.1",
        "port": harness.port,
        "token_file": str(home / "token"),
        "request_timeout_s": 3.0,
        "log_dir": str(home / "logs"),
    }), encoding="utf-8")
    yield harness, home
    harness.close()


def installed_server_params(
    bundle: str, extract_dir: Path, port: int, home: Path
) -> StdioServerParameters:
    """Spawn exactly what the app would: extracted bundle, substituted args."""
    manifest = read_manifest(bundle)
    with zipfile.ZipFile(bundle, "r") as zf:
        zf.extractall(extract_dir)
    mcp_config = manifest["server"]["mcp_config"]
    env = dict(os.environ)
    env.update(mcp_config["env"])
    env["PERISCOPE_HOME"] = str(home)
    env["PERISCOPE_PORT"] = str(port)
    env["PERISCOPE_TOKEN"] = TOKEN
    args = [arg.replace("${__dirname}", str(extract_dir)) for arg in mcp_config["args"]]
    return StdioServerParameters(command=mcp_config["command"], args=args, env=env)


def test_the_manifest_command_serves_all_sixteen_tools_read_only(
    bundle: str, live: tuple[Harness, Path], tmp_path: Path
) -> None:
    harness, home = live

    async def body() -> tuple[Any, Any]:
        params = installed_server_params(bundle, tmp_path, harness.port, home)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                health = await session.call_tool("fusion_health", {})
                return listed, health

    listed, health = asyncio.run(body())
    names = {tool.name for tool in listed.tools}
    assert names == TOOL_NAMES, "tool surface drifted: {0}".format(names ^ TOOL_NAMES)
    for tool in listed.tools:
        assert tool.annotations is not None, tool.name
        assert tool.annotations.readOnlyHint is True, tool.name
    assert health.isError is not True
    payload = json.loads(health.content[0].text)
    assert payload["reachable"] is True
