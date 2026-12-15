# SPDX-License-Identifier: GPL-3.0-or-later
# tool_smoke.py - end-to-end smoke test of the LIVE tool surface the browser
# models see. It talks to the bridge exactly like the extension does, so a
# failure here is a failure a model would hit.
#
# Two kinds of probe:
#   SAFE  - a real, read-only call with real arguments. Proves the tool runs.
#   EMPTY - a call with {} for a tool that declares required params. The
#           rejection proves the name routes to the right server and the error
#           is formatted, WITHOUT mutating the user's place. Tools where {}
#           could still do something (playtest, start_stop_play, generators,
#           team_claim_task) are never probed this way.
#
# Usage:
#   python3 tool_smoke.py            # human table + exit 1 on FAIL
#   python3 tool_smoke.py --json out.json
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time

BRIDGE = "ws://127.0.0.1:17613"

# Tools whose default arguments would START work (play, generation, claims).
# Never send them {} - the schema check is enough.
NEVER_EMPTY = {
    "playtest", "start_stop_play", "team_claim_task", "character_navigation",
    "generate_mesh", "generate_material", "generate_texture", "generate_scene",
    "generate_avatar", "generate_procedural_model", "generate_animation",
    "auto_setup_avatar", "segment_mesh", "playtest_smoke",
}

# Real, read-only calls. {sid} is replaced with the live studio id.
SAFE = [
    ("studio_state", {}),
    ("list_roblox_studios", {}),
    ("get_studio_state", {"studio_id": "{sid}"}),
    ("get_console_output", {"studio_id": "{sid}"}),
    ("script_search", {"keywords": "Script", "studio_id": "{sid}"}),
    ("script_grep", {"query": "local ", "studio_id": "{sid}"}),
    ("search_game_tree", {"datamodel_type": "Edit", "max_depth": 2,
                          "head_limit": 5, "studio_id": "{sid}"}),
    ("inspect_instance", {"path": "Workspace", "studio_id": "{sid}"}),
    ("list_skills", {"studio_id": "{sid}"}),
    ("http_get", {"url": "https://example.com", "studio_id": "{sid}"}),
    ("search_asset", {"query": "tree", "maxResults": 3, "studio_id": "{sid}"}),
    ("team_list_tasks", {}),
    ("team_read_notes", {"limit": 5}),
    ("game_skills", {}),
    ("game_skill_search", {"query": "remote", "limit": 3}),
    ("luau_check", {"code": "local x: number = 1\nreturn x"}),
    ("luau_format", {"code": "local x=1 return x"}),
    ("luau_status", {}),
    ("studio_shot", {}),
    ("audit_place", {"max_scripts": 2}),
    ("export_place", {"dry_run": True}),
    ("script_map", {}),
    ("model_check", {"path": "Workspace"}),
    ("run_tests", {"match": "__zs_none__"}),
    ("web_read", {"url": "https://example.com"}),
    ("vault_graph", {}),
    ("vault_search", {"query": "studio", "limit": 5}),
    ("vault_read", {"note": "Home"}),
]

_id = iter(range(1, 10_000))


async def call(ws, name, args, timeout_ms=60000):
    cid = next(_id)
    t0 = time.monotonic()
    await ws.send(json.dumps({
        "type": "call_tool", "id": cid, "name": name,
        "arguments": args, "timeout": timeout_ms,
    }))
    deadline = t0 + timeout_ms / 1000 + 15
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return {"ok": False, "kind": "harness-timeout",
                    "error": "bridge never answered"}, (time.monotonic() - t0) * 1000
        msg = json.loads(await asyncio.wait_for(ws.recv(), left))
        if msg.get("id") == cid and msg.get("type") in ("tool_result", "error"):
            return msg, (time.monotonic() - t0) * 1000


# StudioMCP reports "nothing is attached" as a SUCCESSFUL call whose text is the
# refusal - so ok:true alone does not mean the tool worked. These strings are
# the environment saying no, not a defect in the tool.
OFFLINE = re.compile(
    r"no roblox studio instances are connected|unable to find an active studio "
    r"instance|previously active studio has disconnected|no roblox studio is "
    r"connected|doesn't have a place opened|no place opened", re.I)


def classify(msg):
    """OK / REJECTED / OFFLINE / FAIL / EMPTY."""
    if msg.get("ok"):
        text = msg.get("text") or ""
        if OFFLINE.search(text):
            return "OFFLINE"
        stripped = text.strip()
        # Our own servers report argument errors as {"ok": false, ...} in a
        # successful result - that is healthy validation, not a failure.
        if stripped.startswith("{") and '"ok": false' in stripped:
            return "REJECTED"
        if not stripped and not msg.get("images"):
            return "EMPTY"
        return "OK"
    err = (msg.get("error") or "").strip()
    kind = (msg.get("kind") or "").strip()
    low = err.lower()
    if kind in ("timeout", "harness-timeout", "disconnected"):
        return "FAIL"
    if "unknown tool" in low or "unknown command" in low:
        return "FAIL"
    # Argument / lookup validation is the correct answer to an empty probe.
    validation = (
        "required", "missing", "invalid", "must be", "expected",
        "not found", "no such", "cannot", "unable to find", "does not exist",
        "is required", "parameter",
    )
    if any(v in low for v in validation):
        return "REJECTED"
    return "FAIL"


def first_json(text):
    """studio_state / list_roblox_studios return JSON in the text block."""
    if not isinstance(text, str):
        return None
    s = text.find("{")
    if s == -1:
        return None
    try:
        return json.loads(text[s:])
    except Exception:
        return None


def find_studio_id(text):
    obj = first_json(text)
    if isinstance(obj, dict):
        for key in ("studio_id", "id", "studioId"):
            if obj.get(key):
                return str(obj[key])
        for k, v in obj.items():
            if isinstance(v, dict):
                for key in ("studio_id", "id", "studioId"):
                    if v.get(key):
                        return str(v[key])
    return None


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bridge", default=BRIDGE)
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    try:
        import websockets
    except ImportError:
        print("websockets is not installed (pip install websockets)")
        return 2

    try:
        ws = await websockets.connect(args.bridge, open_timeout=5)
    except Exception as e:
        print(f"BRIDGE UNREACHABLE at {args.bridge}: {type(e).__name__}: {e}")
        return 2

    async with ws:
        await ws.send(json.dumps({"type": "list_tools", "id": 0}))
        tools, servers = [], []
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), 30))
            if m.get("id") == 0 and m.get("type") == "tools":
                tools, servers = m.get("tools") or [], m.get("servers") or []
                break

        print(f"servers: {', '.join(s['id'] + '=' + str(s['tools']) for s in servers)}")
        print(f"catalogue: {len(tools)} tools\n")

        # ── catalogue sanity ────────────────────────────────────────────────
        schema_problems = []
        for t in tools:
            sch = t.get("inputSchema") or {}
            props = sch.get("properties") or {}
            for req in sch.get("required") or []:
                if req not in props:
                    schema_problems.append(f"{t['name']}: required '{req}' not in properties")
            for pname, p in props.items():
                if not isinstance(p, dict) or not p.get("type"):
                    schema_problems.append(f"{t['name']}.{pname}: no type")
            if not (t.get("description") or "").strip():
                schema_problems.append(f"{t['name']}: empty description")
        print(f"schema problems: {len(schema_problems)}")
        for p in schema_problems[:10]:
            print("  !", p)

        # ── resolve a studio id for the calls that demand one ──────────────
        sid = ""
        for probe in ("studio_state", "list_roblox_studios"):
            try:
                msg, _ = await call(ws, probe, {}, 20000)
            except Exception as e:
                print(f"  {probe}: {type(e).__name__}")
                continue
            if msg.get("ok"):
                sid = find_studio_id(msg.get("text")) or sid
            if sid:
                print(f"studio_id resolved from {probe}: {sid}")
                break
        if not sid:
            print("!! no studio_id resolved - tools that require it cannot be tested")

        results = []

        async def run(name, args, mode):
            args = {k: (sid if v == "{sid}" else v) for k, v in args.items()}
            if sid:
                for k, v in list(args.items()):
                    if v == "{sid}":
                        args[k] = sid
            # Drop a studio_id we could not resolve, rather than sending "".
            if not sid and "studio_id" in args:
                args.pop("studio_id")
            try:
                msg, ms = await call(ws, name, args, 90000)
            except Exception as e:
                msg, ms = {"ok": False, "kind": type(e).__name__, "error": str(e)}, 0.0
            verdict = classify(msg)
            detail = ""
            if msg.get("ok"):
                text = msg.get("text") or ""
                imgs = msg.get("images") or []
                detail = f"{len(text)}ch" + (f" +{len(imgs)}img" if imgs else "")
                if not text.strip():
                    detail = "empty result"
            else:
                detail = f"[{msg.get('kind') or '-'}] " + (msg.get("error") or "")[:150]
            results.append({"tool": name, "mode": mode, "verdict": verdict,
                            "ms": round(ms), "detail": detail})
            flag = {"OK": " ok ", "REJECTED": "rej ", "OFFLINE": "off ",
                    "FAIL": "FAIL", "EMPTY": "EMPTY"}[verdict]
            print(f"  {flag} {name:<28} {ms:7.0f}ms  {detail}")

        print("\n-- safe live calls")
        for name, probe_args in SAFE:
            await run(name, dict(probe_args), "safe")

        print("\n-- empty-args probes (validation path)")
        by_name = {t["name"]: t for t in tools}
        for name, t in by_name.items():
            if name in NEVER_EMPTY or any(r["tool"] == name for r in results):
                continue
            sch = t.get("inputSchema") or {}
            if not sch.get("required"):
                continue  # {} would actually EXECUTE this tool - never do that
            await run(name, {}, "empty")

        print("\n-- not exercised")
        untested = [n for n in by_name
                    if n not in NEVER_EMPTY and not any(r["tool"] == n for r in results)]
        print("  " + ", ".join(untested) if untested else "  (none)")

        counts = {}
        for r in results:
            counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
        print("\nsummary: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
        offline = [r for r in results if r["verdict"] == "OFFLINE"]
        if offline:
            print(f"{len(offline)} tool(s) could not be exercised: no Roblox Studio is "
                  "attached (environment, not a tool defect)")
        fails = [r for r in results if r["verdict"] == "FAIL"]
        if fails:
            print("\nFAILURES")
            for r in fails:
                print(f"  {r['tool']}: {r['detail']}")

        if args.json:
            with open(args.json, "w") as fh:
                json.dump({"tools": len(tools), "servers": servers,
                           "schema_problems": schema_problems,
                           "studio_id": sid, "results": results}, fh, indent=2)
            print(f"\nwrote {args.json}")
        return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
