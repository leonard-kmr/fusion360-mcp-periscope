"""Live verification against a running Fusion + PERISCOPE add-in.

Run this from a shell after the add-in has started in Fusion. It exercises every
token-free endpoint, checks the security posture, times each call, and prints a
verdict plus the specific things worth eyeballing. Token-addressed measurement
is covered by the Sprint 2 live acceptance pass once suitable entities exist.

    python install/verify.py              # full pass
    python install/verify.py --probe      # also dump the API-surface probe
    python install/verify.py --save DIR   # write every response to DIR

Exit code is 0 only if every required check passed.
"""

import argparse
import base64
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "server"))

from periscope_mcp import config as cfg_mod  # noqa: E402
from periscope_mcp.bridge import resolve_token  # noqa: E402

PASS, FAIL, WARN, INFO = "PASS", "FAIL", "WARN", "info"
_RESULTS = []


def record(status, label, detail=""):
    _RESULTS.append((status, label, detail))
    marker = {PASS: "  ok  ", FAIL: " FAIL ", WARN: " warn ", INFO: "      "}[status]
    print("[{0}] {1}{2}".format(marker, label, ("  -- " + detail) if detail else ""))


def request(base, path, token, headers=None, method="GET", timeout=20):
    url = base + path
    req = urllib.request.Request(url, method=method)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        body, status = exc.read(), exc.code
    elapsed = (time.time() - started) * 1000.0
    try:
        payload = json.loads(body.decode("utf-8"))
    except ValueError:
        payload = {"_raw": body[:400].decode("utf-8", "replace")}
    return status, payload, elapsed


def _response_filename(path: str) -> str:
    """Keep query strings and entity tokens out of filenames on all platforms."""
    return path.partition("?")[0].strip("/").replace("/", "_") + ".json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify a live PERISCOPE bridge.")
    parser.add_argument("--probe", action="store_true", help="print the API-surface probe summary")
    parser.add_argument("--save", metavar="DIR", help="write every response to DIR")
    args = parser.parse_args(argv)

    config, config_path = cfg_mod.load_config()
    base = cfg_mod.base_url(config)
    token = resolve_token(config)

    print("PERISCOPE live verification")
    print("  bridge: %s" % base)
    print("  config: %s" % (config_path or "(defaults)"))
    print("  token:  %s\n" % ("loaded" if token else "MISSING"))

    if not token:
        record(FAIL, "token", "no token at %s -- run install/install.py" % config.get("token_file"))
        return summarise()

    # -- reachability ------------------------------------------------------
    host = config.get(cfg_mod.K_HOST)
    port = int(config.get(cfg_mod.K_PORT))
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(1.0)
    reachable = probe.connect_ex((host, port)) == 0
    probe.close()
    if not reachable:
        record(FAIL, "bridge reachable", "nothing listening on %s:%d" % (host, port))
        print("\n  Start Fusion, press Shift+S, Add-Ins tab, select PERISCOPE, click Run.")
        return summarise()
    record(PASS, "bridge reachable", "%s:%d" % (host, port))

    # -- security posture ---------------------------------------------------
    status, payload, _ = request(base, "/health", None)
    ok = status == 401 and payload.get("error", {}).get("code") == "auth_failed"
    record(PASS if ok else FAIL, "rejects a request with no token", "HTTP %d" % status)

    status, payload, _ = request(base, "/health", "wrong-token")
    record(PASS if status == 401 else FAIL, "rejects a wrong token", "HTTP %d" % status)

    status, payload, _ = request(base, "/health", token, {"Origin": "https://evil.example"})
    record(PASS if status == 401 else FAIL, "rejects a browser Origin", "HTTP %d" % status)

    status, payload, _ = request(base, "/health", token, {"Host": "attacker.example"})
    record(PASS if status == 401 else FAIL, "rejects a non-loopback Host", "HTTP %d" % status)

    status, payload, _ = request(base, "/joints", token, method="POST")
    ok = status == 405 and "read-only" in json.dumps(payload)
    record(PASS if ok else FAIL, "refuses POST (read-only)", "HTTP %d" % status)

    # -- health -------------------------------------------------------------
    status, payload, elapsed = request(base, "/health", token)
    if status != 200 or not payload.get("ok"):
        record(FAIL, "/health", json.dumps(payload)[:300])
        return summarise()
    data = payload["data"]
    record(PASS, "/health", "%.0f ms" % elapsed)
    record(INFO, "  fusion", str(data.get("fusion_version")))
    record(INFO, "  embedded python", str(data.get("python_version_full"))[:60])
    record(INFO, "  add-in", str(data.get("addin_version")))
    record(INFO, "  document", str(data.get("active_document")))
    record(INFO, "  workspace", str(data.get("active_workspace")))
    record(
        PASS if data.get("fusion_responsive") else WARN,
        "Fusion main thread responsive",
        "" if data.get("fusion_responsive") else json.dumps(data.get("fusion_state"))[:200],
    )
    record(
        PASS if data.get("extractor_loaded") else FAIL,
        "extractor loaded",
        str(data.get("extractor_error") or ""),
    )
    if data.get("active_command"):
        record(WARN, "a Fusion command is active", str(data["active_command"]))

    if data.get("has_drawing"):
        saved = {}
        if args.save:
            os.makedirs(args.save, exist_ok=True)
        for path, validate in (
            ("/session", lambda d: "documents" in d and "drawing" in d),
            ("/drawing", lambda d: d.get("pdf_capture", {}).get("supported") is True),
            ("/selection", lambda d: "selection" in d),
        ):
            status, response, endpoint_elapsed = request(base, path, token)
            if status != 200 or not response.get("ok"):
                record(FAIL, path, json.dumps(response.get("error", response))[:250])
                continue
            saved[path] = response
            record(
                PASS if validate(response["data"]) else FAIL,
                path,
                "%.0f ms" % endpoint_elapsed,
            )

        status, response, endpoint_elapsed = request(
            base, "/drawing_pdf", token, timeout=60
        )
        if status == 200 and response.get("ok") and response["data"].get("saved"):
            pdf = base64.b64decode(response["data"]["pdf_base64"])
            ok = pdf.startswith(b"%PDF-")
            record(
                PASS if ok else FAIL,
                "/drawing_pdf",
                "%d KB, %.0f ms" % (len(pdf) // 1024, endpoint_elapsed),
            )
            saved["/drawing_pdf"] = response
            if args.save:
                with open(os.path.join(args.save, "drawing.pdf"), "wb") as fh:
                    fh.write(pdf)
        else:
            record(FAIL, "/drawing_pdf", json.dumps(response.get("error", response))[:250])
            saved["/drawing_pdf_error"] = response

        drawing_data = saved.get("/drawing", {}).get("data", {})
        print("\nWhat the released Drawing API exposes:")
        print("  document           %s" % drawing_data.get("document"))
        print("  units              %s" % (drawing_data.get("drawing") or {}).get("units"))
        print("  readable           %s" % ", ".join(
            (drawing_data.get("coverage") or {}).get("can_read") or []
        ))
        print("  unavailable        %s" % ", ".join(
            (drawing_data.get("coverage") or {}).get("cannot_read") or []
        ))

        if args.save:
            for path, response in saved.items():
                if path == "/drawing_pdf":
                    continue
                name = _response_filename(path)
                with open(os.path.join(args.save, name), "w", encoding="utf-8") as fh:
                    json.dump(response, fh, indent=2, ensure_ascii=False)
            print("\n  Responses written to %s" % args.save)
        return summarise()

    if not data.get("has_design"):
        record(WARN, "no supported document open", str(data.get("design_note")))
        print("\n  Open a Fusion Design or Drawing document to exercise the data endpoints.")
        return summarise()

    # -- data endpoints ------------------------------------------------------
    checks = [
        ("/session", lambda d: "documents" in d),
        ("/tree", lambda d: "occurrences" in d),
        ("/joints", lambda d: "joints" in d),
        ("/rigid_groups", lambda d: "rigid_groups" in d),
        ("/constraints", lambda d: "coverage" in d),
        ("/timeline", lambda d: "items" in d),
        ("/parameters", lambda d: "user_parameters" in d),
        ("/geometry_context?precision=precise", lambda d: "root_bounds" in d),
        ("/bodies?scope=root&limit=1", lambda d: "bodies" in d and "next_offset" in d),
        ("/selection", lambda d: "selection" in d and "next_cursor" in d),
    ]
    saved = {}
    for path, validate in checks:
        status, payload, elapsed = request(base, path, token)
        if status != 200 or not payload.get("ok"):
            record(FAIL, path, json.dumps(payload.get("error", payload))[:250])
            continue
        data = payload["data"]
        saved[path] = payload
        ok = validate(data)
        record(PASS if ok else FAIL, path, "%.0f ms" % elapsed)
        warnings = data.get("warnings") or []
        if warnings:
            record(WARN, "  %s warnings" % path, "%d: %s" % (len(warnings), json.dumps(warnings[:2])[:200]))

    # A sketch-only design can legitimately have no B-Rep bodies.
    inventory = saved.get("/bodies?scope=root&limit=1", {}).get("data", {})
    bodies = inventory.get("bodies", [])
    if bodies and bodies[0].get("token"):
        query = urlencode({"body_token": bodies[0]["token"], "limit": 1})
        status, page, elapsed = request(base, "/body_topology?" + query, token)
        topology = page.get("data", {})
        saved["/body_topology"] = page
        ok = status == 200 and "entities" in topology and "next_offset" in topology
        record(PASS if ok else FAIL, "/body_topology", "%.0f ms" % elapsed)
        if topology.get("warnings"):
            record(WARN, "/body_topology warnings", str(topology["warnings"][:2])[:200])
    else:
        record(INFO, "/body_topology skipped", "No usable first root body.")

    # -- viewport ------------------------------------------------------------
    status, payload, elapsed = request(base, "/viewport", token, timeout=40)
    if status == 200 and payload.get("ok") and payload["data"].get("saved"):
        data = payload["data"]
        png = base64.b64decode(data["png_base64"])
        ok = png[:8] == b"\x89PNG\r\n\x1a\n"
        record(PASS if ok else FAIL, "/viewport",
               "%dx%d, %d KB, %.0f ms" % (data["width"], data["height"], len(png) // 1024, elapsed))
        saved["/viewport"] = payload
        if args.save:
            os.makedirs(args.save, exist_ok=True)
            with open(os.path.join(args.save, "viewport.png"), "wb") as fh:
                fh.write(png)
    else:
        record(FAIL, "/viewport", json.dumps(payload.get("error", payload))[:250])

    # -- the things worth eyeballing ----------------------------------------
    print("\nWhat the live design actually contains:")
    tree = saved.get("/tree", {}).get("data", {})
    joints = saved.get("/joints", {}).get("data", {})
    groups = saved.get("/rigid_groups", {}).get("data", {})
    constraints = saved.get("/constraints", {}).get("data", {})
    timeline = saved.get("/timeline", {}).get("data", {})
    print("  occurrences        %s (total %s)" % (
        tree.get("occurrence_count"), tree.get("total_occurrences")))
    print("  joints             %s  (as-built %s, origins %s)" % (
        (joints.get("counts") or {}).get("joints"),
        (joints.get("counts") or {}).get("as_built_joints"),
        (joints.get("counts") or {}).get("joint_origins")))
    print("  rigid groups       %s" % groups.get("count"))
    print("  assembly constraints %s  (coverage.supported=%s)" % (
        constraints.get("count"), (constraints.get("coverage") or {}).get("supported")))
    print("  timeline items     %s" % timeline.get("count"))

    unhealthy = []
    for label, block in (("joint", joints), ("constraint", constraints), ("timeline", timeline)):
        for item in block.get("unhealthy") or []:
            unhealthy.append("    %-11s %-28s %s" % (
                label, str(item.get("name"))[:28],
                str(item.get("message") or item.get("state"))[:90]))
    if unhealthy:
        print("\n  UNHEALTHY ITEMS (this is the product working):")
        print("\n".join(unhealthy))
    else:
        print("\n  Nothing unhealthy in this design. To exercise the diagnostic path,")
        print("  build the conflicting test assembly from TESTS.md and re-run.")

    shared = groups.get("shared_members") or []
    if shared:
        print("\n  Occurrences in more than one rigid group:")
        for entry in shared:
            print("    %s -> %s" % (entry["occurrence_path"], ", ".join(entry["in_groups"])))

    if constraints.get("count"):
        print("\n  Constraint relationships (kind is read; inferred_ui_kind is a guess):")
        for constraint in constraints.get("constraints", [])[:8]:
            for rel in constraint.get("relationships", [])[:4]:
                offset = (rel.get("offset_or_angle") or {}).get("display", "-")
                inferred = (rel.get("inferred_ui_kind") or {}).get("label", "-")
                print("    %-22s kind=%-6s offset=%-12s inferred=%s" % (
                    str(constraint.get("name"))[:22], rel.get("kind"), offset, inferred))

    # -- probe ---------------------------------------------------------------
    if args.probe:
        status, payload, elapsed = request(base, "/probe", token, timeout=60)
        if status == 200 and payload.get("ok"):
            report = payload["data"]
            print("\nAPI-surface probe (%.0f ms):" % elapsed)
            print("  " + report["verdict"])
            summary = report["summary"]
            print("  probed %d attributes: %d missing, %d raising" % (
                summary["attributes_probed"], summary["missing"], summary["raising"]))
            for problem in summary["problems"][:40]:
                print("    - " + problem)
            saved["/probe"] = payload
        else:
            record(FAIL, "/probe", json.dumps(payload)[:250])

    if args.save:
        os.makedirs(args.save, exist_ok=True)
        for path, payload in saved.items():
            name = _response_filename(path)
            with open(os.path.join(args.save, name), "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, ensure_ascii=False)
        print("\n  Responses written to %s" % args.save)

    return summarise()


def summarise():
    failures = [r for r in _RESULTS if r[0] == FAIL]
    warnings = [r for r in _RESULTS if r[0] == WARN]
    print("\n" + "=" * 66)
    if failures:
        print("VERIFICATION FAILED: %d check(s)" % len(failures))
        for _, label, detail in failures:
            print("  - %s  %s" % (label, detail))
        return 1
    print("VERIFICATION PASSED%s" % (
        "  (%d warning(s))" % len(warnings) if warnings else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
