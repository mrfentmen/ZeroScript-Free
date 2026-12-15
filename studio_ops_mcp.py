#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""studio_ops_mcp.py - one call to look at the game and one call to playtest it.

Why this exists: the Roblox tools are precise but fragmented. A playtest is six
calls the model has to get right in order (list studios -> start play -> sleep ->
console -> screenshot -> stop), and every one of them needs a studio_id it must
discover first. Forget the stop and Studio sits in play mode. This server turns
that into single, safe verbs:

    studio_state   which Studio/place is open, its state, and the studio_id
    studio_shot    a screenshot of the current view (no play mode needed)
    playtest       start -> wait -> console + screenshot -> ALWAYS stop -> verdict
    audit_place    check every script in the place at once, splitting real errors
                   from the references the checker cannot resolve

It is a client of the local bridge (the same WebSocket the extension uses), so it
adds no new Studio access - it just batches existing Roblox tools and hands the
screenshot back as an image the model can actually look at.

    config.json:  "studio": { "command": "studio_ops_mcp.py", "args": [] }

ZS_BRIDGE_WS overrides ws://127.0.0.1:17613. stdlib + websockets only.
"""

import asyncio
import hashlib
import json
import os
import re
import sys
import time

VERSION = "1.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE = os.environ.get("ZS_BRIDGE_WS") or "ws://127.0.0.1:17613"
MAX_PLAY_SECONDS = 60.0
MAX_AUDIT_SCRIPTS = 60
MAX_EXPORT_SCRIPTS = 600
EXPORT_DIR = os.path.join(HERE, "place")

try:  # one implementation of "the checker could not see this", not two
    from luau_tools_mcp import classify as _classify
except Exception:  # only if the file was moved away from its sibling
    def _classify(findings):
        return [dict(f, unresolved=False) for f in findings]

# Dedupe by (class, source): a free model pasted 15 times is ONE script to check,
# and the copy count is reported instead of 15 identical rows.
_ENUM_CODE = r'''
local seen, list = {}, {}
for _, d in ipairs(game:GetDescendants()) do
	if d:IsA("LuaSourceContainer") then
		local key = d.ClassName .. "|" .. d.Source
		local e = seen[key]
		if not e then
			e = { class = d.ClassName,
				len = select(2, string.gsub(d.Source, "\n", "")) + 1, paths = {} }
			seen[key] = e
			table.insert(list, e)
		end
		table.insert(e.paths, d:GetFullName())
	end
end
local out = {}
for _, e in ipairs(list) do
	table.insert(out, string.format("%s\t%d\t%s", e.class, e.len,
		table.concat(e.paths, " ; ")))
end
return { unique = #list, rows = table.concat(out, "\n") }
'''

_FETCH_CODE = r'''
local function get(path)
	local inst = game
	for seg in string.gmatch(path, "[^%.]+") do
		inst = inst:FindFirstChild(seg)
		if not inst then return nil end
	end
	return inst
end
local s = get(__PATH__)
return { source = s and s.Source or "", class = s and s.ClassName or "?" }
'''


class BridgeError(Exception):
    pass


# ── bridge client ───────────────────────────────────────────────────────────
def _call(name, args, timeout_ms=60000):
    """One tool call through the bridge. Opens/closes a socket per call so the
    server has no state to get stale and no startup race with the bridge."""
    try:
        import websockets
    except Exception:
        raise BridgeError("the `websockets` module is missing in this Python; the "
                          "bridge uses the same interpreter, so start the bridge "
                          "with that one")

    async def go():
        try:
            async with websockets.connect(BRIDGE, open_timeout=4,
                                          close_timeout=2) as ws:
                await ws.send(json.dumps({
                    "type": "call_tool", "id": 1, "name": name,
                    "arguments": args, "timeout": timeout_ms,
                }))
                while True:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=(timeout_ms / 1000.0) + 20)
                    m = json.loads(raw)
                    if m.get("id") == 1:
                        return m
        except BridgeError:
            raise
        except Exception as e:
            raise BridgeError("bridge unreachable at %s (%s) - is bridge.py running?"
                              % (BRIDGE, e))

    return asyncio.run(go())


def _call_ok(name, args, timeout_ms=60000):
    r = _call(name, args, timeout_ms)
    if not r.get("ok"):
        raise BridgeError("%s failed: %s" % (name, r.get("error") or "unknown error"))
    return r


def _studios():
    r = _call_ok("list_roblox_studios", {}, 20000)
    txt = (r.get("text") or "").strip()
    try:
        data = json.loads(txt)
    except ValueError:
        raise BridgeError("could not read the studio list: %s" % txt[:300])
    out = data.get("studios") if isinstance(data, dict) else data
    return out or []


def _pick_studio(want):
    studios = _studios()
    if not studios:
        raise BridgeError("no Roblox Studio is connected to the MCP server. Open "
                          "Studio, load a place, and check Assistant Settings > "
                          "MCP Servers")
    if want:
        for s in studios:
            if s.get("id") == want:
                return s
        raise BridgeError("no studio with id %s. Open: %s"
                          % (want, ", ".join("%s (%s)" % (s.get("name"), s.get("id"))
                                             for s in studios)))
    if len(studios) > 1:
        # Ambiguity must be surfaced, not guessed: the agent would edit the wrong place.
        raise BridgeError("several Studios are open - pass studio_id: %s"
                          % ", ".join("%s (%s)" % (s.get("name"), s.get("id"))
                                      for s in studios))
    return studios[0]


def _images(r):
    out = []
    for im in (r.get("images") or []):
        if isinstance(im, str) and im.startswith("data:"):
            head, _, b64 = im.partition(",")
            mime = head[5:].split(";")[0] or "image/png"
            out.append({"type": "image", "data": b64, "mimeType": mime})
        elif isinstance(im, dict) and im.get("data"):
            out.append({
                "type": "image",
                "data": str(im["data"]).split(",", 1)[-1],
                "mimeType": im.get("mimeType") or im.get("mime_type") or "image/png",
            })
    return out


# ── console parsing ─────────────────────────────────────────────────────────
_TS = re.compile(r"^\s*\[?\d{1,2}:\d{2}:\d{2}")
# Engine/plumbing chatter that says nothing about the game's code. Without this
# every playtest "fails": Studio repeats one unapproved-asset line per frame, and
# the MCP proxy logs its own localhost hiccups into the same console.
NOISE = re.compile(r"asset is not approved|robloxstudio-mcp|connectfail|"
                   r"contentid: rbxassetid|failed to load asset|proxy register", re.I)


def _console(text):
    """Collapse duplicate lines, then split real code errors from engine noise."""
    raw = [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()]
    counts, order = {}, []
    for ln in raw:
        key = _TS.sub("", ln).strip()
        if key not in counts:
            counts[key] = 0
            order.append((ln, key))
        counts[key] += 1
    errors, warns, noise = [], [], []
    for _ln, key in order:
        n = counts[key]
        tag = ("  (x%d)" % n) if n > 1 else ""
        if NOISE.search(key):
            noise.append(key[:140] + tag)
        elif re.search(r"\berror\b|\bfailed\b|stack begin", key, re.I):
            errors.append(key[:240] + tag)
        elif re.search(r"\bwarn", key, re.I):
            warns.append(key[:240] + tag)
    return {"total": len(raw), "errors": errors, "warns": warns,
            "noise": noise, "last": raw[-1][:240] if raw else ""}


# ── tools ───────────────────────────────────────────────────────────────────
def tool_state(a):
    try:
        s = _pick_studio(a.get("studio_id"))
        st = _call_ok("get_studio_state", {"studio_id": s["id"]}, 30000)
    except BridgeError as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
    body = (st.get("text") or "").strip()
    return json.dumps({
        "ok": True, "studio_id": s["id"], "place": s.get("name"),
        "state": body[:1500],
        "hint": ("Use this studio_id for every Roblox call. Next: studio_shot to look "
                 "at the view, or playtest to run the game and collect console output."),
    }, ensure_ascii=False)


def tool_shot(a):
    try:
        s = _pick_studio(a.get("studio_id"))
        args = {"studio_id": s["id"], "capture_id": "ScreenCapture_zs"}
        cam, look = a.get("camera_position"), a.get("look_at_position")
        if isinstance(cam, list) and len(cam) == 3:
            args["camera_position"] = cam
        if isinstance(look, list) and len(look) == 3:
            args["look_at_position"] = look
        r = _call_ok("screen_capture", args, 120000)
    except BridgeError as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
    text = "studio_shot: captured %s (%s)" % (s.get("name"), s["id"])
    if not _images(r):
        text += "\nNo image came back - the viewport may not be visible in Studio."
    return json.dumps({"ok": True, "text": text, "images": _images(r)},
                      ensure_ascii=False)


def tool_playtest(a):
    try:
        s = _pick_studio(a.get("studio_id"))
    except BridgeError as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
    try:
        seconds = float(a.get("seconds") or 8)
    except (TypeError, ValueError):
        seconds = 8.0
    seconds = max(1.0, min(seconds, MAX_PLAY_SECONDS))
    want_shot = a.get("capture") is not False
    events, started, shot, console_text = [], False, None, ""
    t0 = time.time()
    joined = False
    try:
        # Never restart a play session somebody else started, and never stop one:
        # the user may be mid-test. We join it, read it, and leave it alone.
        try:
            state = _call("get_studio_state", {"studio_id": s["id"]}, 30000)
            joined = "mode: play" in (state.get("text") or "").lower()
        except BridgeError:
            joined = False
        if joined:
            events.append("joined a play session that was ALREADY running "
                          "(it will be left running)")
        else:
            r = _call("start_stop_play", {"is_start": True, "studio_id": s["id"]}, 40000)
            events.append("start play: %s" % ("ok" if r.get("ok") else
                                              (r.get("error") or "failed")))
            if not r.get("ok"):
                return json.dumps({"ok": False, "error": "could not start play mode: %s"
                                   % (r.get("error") or r.get("text") or "unknown")},
                                  ensure_ascii=False)
            started = True
        time.sleep(seconds)
        con = _call("get_console_output", {"studio_id": s["id"]}, 40000)
        console_text = con.get("text") or ""
        events.append("console: %s" % ("ok" if con.get("ok") else
                                       (con.get("error") or "failed")))
        if want_shot:
            shot = _call("screen_capture",
                         {"capture_id": "ScreenCapture_playtest",
                          "studio_id": s["id"]}, 120000)
            events.append("screenshot: %s" % ("ok" if shot and shot.get("ok")
                                              else "failed"))
    finally:
        if started:
            stop = _call("start_stop_play", {"is_start": False, "studio_id": s["id"]}, 40000)
            events.append("stop play: %s" % ("ok" if stop.get("ok") else "failed - "
                                             "Studio may still be in play mode"))
        elif joined:
            events.append("play mode left running (we did not start it)")

    cs = _console(console_text)
    errors, warns = cs["errors"], cs["warns"]
    verdict = ("ERRORS in play" if errors else
               ("warnings only" if warns else "clean"))
    out = [
        "playtest: %s  (%.1fs in play, %s)" % (verdict, time.time() - t0, s.get("name")),
        "console: %d line(s) -> %d unique error(s), %d warning(s), %d engine-noise line(s)"
        % (cs["total"], len(errors), len(warns), len(cs["noise"])),
    ]
    for e in errors[:12]:
        out.append("  ERR  " + e)
    for w in warns[:6]:
        out.append("  WARN " + w)
    if cs["noise"] and not errors:
        out.append("  (ignored engine noise: %s)" % "; ".join(cs["noise"][:2]))
    if not errors and not warns and cs["last"]:
        out.append("  last: " + cs["last"])
    out.append("  " + " | ".join(events))
    if errors:
        out.append("NEXT: fix the error(s) with luau_check/script_read, then playtest again.")
    elif not cs["total"]:
        out.append("NOTE: the console was empty - the game may not have printed anything, "
                   "or play mode never started.")
    images = _images(shot) if shot else []
    return json.dumps({"ok": not errors, "verdict": verdict, "text": "\n".join(out),
                       "images": images, "console": console_text[-6000:]},
                      ensure_ascii=False)


# ── place-wide audit ────────────────────────────────────────────────────────
def tool_audit(a):
    try:
        s = _pick_studio(a.get("studio_id"))
    except BridgeError as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
    prefix = str(a.get("path_prefix") or "").strip()
    try:
        cap = int(a.get("max_scripts") or MAX_AUDIT_SCRIPTS)
    except (TypeError, ValueError):
        cap = MAX_AUDIT_SCRIPTS
    cap = max(1, min(cap, 400))
    show_style = a.get("include_style") is True
    # Resolve modules through the export when there is one: it is the difference
    # between "Key 'Shared' not found in external type 'ReplicatedStorage'" and a
    # real type error.
    project = str(a.get("project") or "").strip() or None
    if not project and os.path.isfile(os.path.join(EXPORT_DIR, "sourcemap.json")):
        project = EXPORT_DIR

    try:
        r = _call_ok("execute_luau", {"studio_id": s["id"], "datamodel_type": "Edit",
                                      "code": _ENUM_CODE}, 120000)
        data = json.loads(r.get("text") or "{}")
    except (BridgeError, ValueError) as e:
        return json.dumps({"ok": False,
                           "error": "could not enumerate scripts: %s" % e},
                          ensure_ascii=False)

    rows = []
    for ln in (data.get("rows") or "").splitlines():
        parts = ln.split("\t")
        if len(parts) < 3:
            continue
        paths = [p for p in parts[2].split(" ; ") if p]
        if not paths or (prefix and not paths[0].startswith(prefix)):
            continue
        try:
            lines = int(parts[1] or 0)
        except ValueError:
            lines = 0
        rows.append({"path": paths[0], "class": parts[0], "lines": lines,
                     "copies": len(paths)})
    rows.sort(key=lambda x: x["path"])
    total, rows = len(rows), rows[:cap]

    checked, bad, failed = [], [], []
    wcnt = scnt = ucnt = empty = 0
    for row in rows:
        code = _FETCH_CODE.replace("__PATH__", json.dumps(row["path"]))
        try:
            fr = _call_ok("execute_luau", {"studio_id": s["id"], "datamodel_type": "Edit",
                                           "code": code}, 120000)
            src = (json.loads(fr.get("text") or "{}").get("source") or "")
        except (BridgeError, ValueError) as e:
            failed.append({"path": row["path"], "error": str(e)[:200]})
            continue
        if not src.strip():
            empty += 1  # e.g. a disabled Script; nothing to check, not a failure
            continue
        name = row["path"].rsplit(".", 1)[-1] + ".luau"
        check_args = {"code": src, "name": name}
        if project:
            check_args["project"] = project
        cr = _call("luau_check", check_args, 150000)
        if not cr.get("ok") and not cr.get("text"):
            failed.append({"path": row["path"],
                           "error": (cr.get("error") or "luau_check failed")[:200]})
            continue
        try:
            d = json.loads(cr.get("text") or "{}")
        except ValueError:
            # Keep the ACTUAL text in the error. Reporting only "returned no
            # JSON" hid why the call failed (seen live: a real one-script place
            # skipped with no diagnosis), and a skip the agent cannot see is a
            # script the audit silently never checked.
            failed.append({"path": row["path"],
                           "error": ("luau_check returned no JSON: "
                                     + (cr.get("text") or cr.get("error") or "")[:200])})
            continue
        fs = _classify(d.get("findings") or [])
        errs = [f for f in fs if f["severity"] == "error" and not f["unresolved"]]
        wrn = [f for f in fs if f["severity"] == "warning" and not f["unresolved"]]
        sty = [f for f in fs if not f["unresolved"]
               and f["severity"] not in ("error", "warning")]
        unr = [f for f in fs if f["unresolved"]]
        wcnt += len(wrn)
        scnt += len(sty)
        ucnt += len(unr)
        checked.append({"path": row["path"], "lines": row["lines"],
                        "copies": row["copies"], "errors": len(errs),
                        "warnings": len(wrn), "style": len(sty),
                        "unresolved": len(unr)})
        if errs:
            bad.append({"path": row["path"], "copies": row["copies"],
                        "errors": [{"line": f["line"], "msg": f["message"][:200]}
                                   for f in errs[:8]],
                        "more": max(0, len(errs) - 8)})

    verdict = ("ERRORS in %d script(s) - fix before playtesting" % len(bad)
               if bad else ("warnings only" if wcnt else "clean"))
    out = ["audit_place: %s  (%s)" % (verdict, s.get("name")),
           "%d script(s), %d line(s) checked; %d with errors, %d warning(s), "
           "%d style, %d unresolved"
           % (len(checked), sum(c["lines"] for c in checked), len(bad), wcnt, scnt, ucnt)]
    for b in bad:
        out.append("  ERR   %s%s" % (b["path"],
                                     ("  (x%d copies)" % b["copies"])
                                     if b["copies"] > 1 else ""))
        for e in b["errors"]:
            out.append("          L%-5d %s" % (e["line"], e["msg"]))
        if b["more"]:
            out.append("          ... %d more" % b["more"])
    if show_style:
        for c in checked:
            if c["style"]:
                out.append("  STYLE %s  %d finding(s)" % (c["path"], c["style"]))
        for c in checked:
            if c["warnings"]:
                out.append("  WARN  %s  %d finding(s)" % (c["path"], c["warnings"]))
    if ucnt:
        out.append("  %d UNRES finding(s): module paths / API members the checker cannot "
                   "see%s. Not defects, not blocking."
                   % (ucnt, "" if project else " (no sourcemap - run export_place)"))
    elif project:
        out.append("  modules resolved through %s"
                   % os.path.relpath(os.path.join(project, "sourcemap.json"), HERE))
    if empty:
        out.append("  (skipped %d script(s) with no source)" % empty)
    if total > len(rows):
        out.append("  NOTE: %d script(s) not checked (max_scripts=%d; narrow with "
                   "path_prefix)." % (total - len(rows), cap))
    for f in failed[:5]:
        out.append("  SKIP  %s: %s" % (f["path"], f["error"]))
    if bad:
        out.append("NEXT: fix the ERR lines, then run audit_place again (or playtest the "
                   "filtered slice with path_prefix).")
    return json.dumps({"ok": not bad, "verdict": verdict, "text": "\n".join(out),
                       "scripts": checked, "empty": empty, "failed": failed},
                      ensure_ascii=False)


# ── place export → Rojo tree + sourcemap ─────────────────────────────────────
# Every "Unknown require" / "Key 'X' not found in external type 'Instance'"
# finding exists only because the checker is handed ONE file at a time and has no
# idea what game.ReplicatedStorage.Shared.Config points at. Exporting the place
# to a Rojo-shaped tree plus sourcemap.json gives luau-lsp the DataModel, so
# those findings turn into real type checking (or disappear).
#
# Files land in place/ so `git diff` shows exactly what the agent changed, and
# `git checkout -- place` is the undo that Studio's own history cannot give.
_EXPORT_TREE_CODE = r'''
local scripts = {}
for _, d in ipairs(game:GetDescendants()) do
	if d:IsA("LuaSourceContainer") then
		table.insert(scripts, d)
	end
end
local keep = {}
for _, s in ipairs(scripts) do
	local p = s.Parent
	while p and p ~= game do
		keep[p] = true
		p = p.Parent
	end
end
local function build(inst)
	local kids, children = {}, inst:GetChildren()
	for i = 1, #children do
		local ch = children[i]
		local e = { n = ch.Name, c = ch.ClassName, i = i }
		if ch:IsA("LuaSourceContainer") then e.s = true end
		if keep[ch] then e.k = build(ch) end
		if e.s or e.k then table.insert(kids, e) end
	end
	return kids
end
return { root = build(game), scripts = #scripts }
'''

# Fetch by CHILD INDEX, not by name: Roblox allows two siblings with the same
# name, and GetFullName() is ambiguous when a name contains a dot.
_EXPORT_FETCH_CODE = r'''
local paths = __PATHS__
local out = {}
for _, segs in ipairs(paths) do
	local inst, alive = game, true
	for _, ix in ipairs(segs) do
		local kids = inst:GetChildren()
		inst = kids[ix]
		if not inst then alive = false break end
	end
	if alive and inst and inst:IsA("LuaSourceContainer") then
		table.insert(out, { s = inst.Source, c = inst.ClassName, p = inst:GetFullName() })
	else
		table.insert(out, { e = "gone" })
	end
end
return out
'''

_EXT = {"Script": ".server.luau", "LocalScript": ".client.luau"}
_INIT = {"Script": "init.server.luau", "LocalScript": "init.client.luau"}
_FETCH_BATCH = 6


def _as_list(v):
    """Normalize an execute_luau result to a list of dicts.

    Roblox's JSON encoder serialises a Lua table as an OBJECT ({"1": ...})
    whenever it is not a perfectly sequential array - which a table of children
    stops being the moment any entry gains a field. Sorting by the numeric key
    restores the original order, which is the child order the fetch indexes by.
    """
    if isinstance(v, list):
        return [x for x in v if isinstance(x, dict)]
    if isinstance(v, dict):
        items = []
        for k, x in v.items():
            if not isinstance(x, dict):
                continue
            try:
                key = int(k)
            except (TypeError, ValueError):
                key = len(items)
            items.append((key, x))
        items.sort(key=lambda p: p[0])
        return [x for _, x in items]
    return []


def _safe_name(name, used):
    """A name Rojo and the filesystem both accept, unique per parent (macOS is
    case-insensitive, so 'Foo' and 'foo' must not both be written)."""
    s = re.sub(r"[^A-Za-z0-9 _\-().]", "_", str(name or "")).strip().strip(".")
    if not s:
        s = "Unnamed"
    base, n, low = s, 2, s.lower()
    while low in used:
        s = "%s_%d" % (base, n)
        low, n = s.lower(), n + 1
    used.add(low)
    return s


def _plan(nodes, rel_dir, segs, dm_parent, files, sm):
    """Turn the DataModel tree into (file list, Rojo sourcemap) in one pass, so
    the paths on disk and the instance names in sourcemap.json cannot drift."""
    used = set()
    for node in _as_list(nodes):
        name = _safe_name(node.get("n"), used)
        cls = node.get("c") or "Folder"
        kids = _as_list(node.get("k"))
        is_script = bool(node.get("s"))
        seg = list(segs) + [int(node.get("i") or 0)]
        dm = (dm_parent + "." + name) if dm_parent else name
        rel = (rel_dir + "/" + name) if rel_dir else name
        entry = {"name": name, "className": cls}
        if kids:
            sub = []
            _plan(kids, rel, seg, dm, files, sub)
            entry["children"] = sub
        if is_script:
            fn = _INIT.get(cls, "init.luau") if kids else (name + _EXT.get(cls, ".luau"))
            path = rel + "/" + fn if kids else rel + _EXT.get(cls, ".luau")
            files.append({"kind": "file", "path": path, "class": cls,
                          "segs": seg, "name": node.get("n"), "dm": dm})
            entry["filePaths"] = [path]
        else:
            files.append({"kind": "dir", "path": rel, "class": cls,
                          "segs": seg, "name": node.get("n"), "dm": dm})
        sm.append(entry)


def _sha(text):
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()


def _under(root, rel):
    return os.path.join(root, rel.replace("/", os.sep))


def _read(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


def _meta_path(root):
    return os.path.join(root, ".zeroscript-export.json")


def _load_meta(root):
    try:
        with open(_meta_path(root), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def tool_export(a):
    try:
        s = _pick_studio(a.get("studio_id"))
    except BridgeError as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
    root = os.path.abspath(str(a.get("dir") or EXPORT_DIR))
    dry = a.get("dry_run") is True

    try:
        r = _call_ok("execute_luau", {"studio_id": s["id"], "datamodel_type": "Edit",
                                      "code": _EXPORT_TREE_CODE}, 120000)
        data = json.loads(r.get("text") or "{}")
    except (BridgeError, ValueError) as e:
        return json.dumps({"ok": False, "error": "could not walk the place: %s" % e},
                          ensure_ascii=False)

    files, sm = [], []
    _plan(_as_list(data.get("root")), "src", [], "", files, sm)
    scripts = [f for f in files if f["kind"] == "file"]
    if not scripts:
        return json.dumps({"ok": False, "error": "this place has no scripts to export"},
                          ensure_ascii=False)
    if len(scripts) > MAX_EXPORT_SCRIPTS:
        return json.dumps({"ok": False, "error": "%d scripts; the cap is %d - narrow with a "
                            "child place" % (len(scripts), MAX_EXPORT_SCRIPTS)},
                          ensure_ascii=False)

    failed = []
    for i in range(0, len(scripts), _FETCH_BATCH):
        batch = scripts[i:i + _FETCH_BATCH]
        # A Lua literal, not JSON: json.dumps([[1, 4]]) emits `[[1, 4]]`, which
        # Lua reads as a LONG STRING, so the script would ipairs a string.
        segs_lua = "{" + ",".join(
            "{" + ",".join(str(int(x)) for x in b["segs"]) + "}" for b in batch) + "}"
        code = _EXPORT_FETCH_CODE.replace("__PATHS__", segs_lua)
        try:
            fr = _call_ok("execute_luau", {"studio_id": s["id"],
                                           "datamodel_type": "Edit", "code": code},
                          120000)
            rows = _as_list(json.loads(fr.get("text") or "[]"))
        except (BridgeError, ValueError) as e:
            failed += ["%s (%s)" % (b["dm"], str(e)[:70]) for b in batch]
            continue
        for b, row in zip(batch, rows):
            if isinstance(row, dict) and not row.get("e"):
                b["source"] = row.get("s") or ""
            else:
                failed.append(b["dm"])
    scripts = [f for f in scripts if "source" in f]
    if not scripts:
        return json.dumps({"ok": False,
                           "error": "could not read any script source out of Studio: %s"
                                    % ("; ".join(failed[:3]) or "no scripts found")},
                          ensure_ascii=False)

    added, changed, removed = [], [], []
    same = 0
    for f in scripts:
        old = _read(_under(root, f["path"]))
        if old is None:
            added.append(f)
        elif old != f["source"]:
            changed.append(f)
        else:
            same += 1
    keep = set(f["path"] for f in scripts)
    src_dir = os.path.join(root, "src")
    if os.path.isdir(src_dir):
        for dirpath, _dirs, names in os.walk(src_dir):
            for n in names:
                if not n.endswith((".luau", ".lua")):
                    continue
                p = os.path.relpath(os.path.join(dirpath, n), root).replace(os.sep, "/")
                if p not in keep:
                    removed.append(p)

    if not dry:
        os.makedirs(root, exist_ok=True)
        for f in scripts:
            ap = _under(root, f["path"])
            os.makedirs(os.path.dirname(ap), exist_ok=True)
            with open(ap, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(f["source"])
        for p in removed:
            try:
                os.remove(_under(root, p))
            except OSError:
                pass
        tops = sorted(set(f["path"].split("/")[1] for f in scripts))
        project = {"name": re.sub(r"[^A-Za-z0-9_-]", "_", s.get("name") or "Place"),
                   "tree": {"$className": "DataModel"}}
        for t in tops:
            project["tree"][t] = {"$path": "src/" + t}
        with open(os.path.join(root, "default.project.json"), "w", encoding="utf-8") as fh:
            json.dump(project, fh, indent=2)
        with open(os.path.join(root, "sourcemap.json"), "w", encoding="utf-8") as fh:
            json.dump({"name": project["name"], "className": "DataModel",
                       "children": sm}, fh, indent=1)
        with open(os.path.join(root, ".luaurc"), "w", encoding="utf-8") as fh:
            json.dump({"languageMode": "nonstrict"}, fh, indent=2)
        meta = {
            "tool": "export_place", "version": VERSION,
            "place": s.get("name"), "studio_id": s.get("id"),
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "scripts_total": len(scripts),
            "files": [{"dm": f["dm"], "file": f["path"], "class": f["class"],
                       "bytes": len(f["source"]), "sha1": _sha(f["source"])}
                      for f in scripts],
        }
        with open(_meta_path(root), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=1)

    verb = "would export" if dry else "exported"
    out = ["export_place: %s %d script(s) -> %s  (%s)"
           % (verb, len(scripts), os.path.relpath(root, HERE), s.get("name")),
           "  %d new, %d changed, %d unchanged, %d deleted from disk%s"
           % (len(added), len(changed), same, len(removed),
              "  (dry run - nothing written)" if dry else "")]
    for f in (changed + added)[:14]:
        out.append("  %s %s  (%d line(s))" % ("CHG" if f in changed else "ADD",
                                              f["dm"], f["source"].count("\n") + 1))
    if len(added) + len(changed) > 14:
        out.append("  ... %d more" % (len(added) + len(changed) - 14))
    for p in removed[:6]:
        out.append("  DEL %s" % p)
    if failed:
        out.append("  SKIP %d script(s) could not be read: %s"
                   % (len(failed), "; ".join(failed[:3])))
    if not dry:
        def _count(nodes):
            return sum(1 + _count(n.get("children") or []) for n in nodes)
        out.append("  project: %s + sourcemap.json  (%d instance(s))"
                   % (os.path.relpath(os.path.join(root, "default.project.json"), HERE),
                      _count(sm)))
        out.append("NEXT: luau_check {path: \"%s\"} now resolves requires and game.* "
                   "through the sourcemap. Re-export after changing scripts."
                   % _under(root, scripts[0]["path"] if scripts else "src"))
    return json.dumps({"ok": True, "dir": root, "added": len(added),
                       "changed": len(changed), "unchanged": same,
                       "removed": removed, "failed": failed,
                       "changed_files": [f["dm"] for f in changed],
                       "text": "\n".join(out)}, ensure_ascii=False)


# ── module graph over the export ────────────────────────────────────────────
_REQ_FIND = re.compile(r"\brequire\b")
_CALL_SEG = re.compile(r"\s*:\s*(?:WaitForChild|FindFirstChild)\s*\(\s*[\"']([^\"']+)[\"']\s*\)")


def _require_args(text):
    """Every argument of require(...) in a file, as raw source expressions."""
    out = []
    for m in _REQ_FIND.finditer(text):
        i = m.end()
        rest = text[i:i + 400]
        s = rest.lstrip()
        if s.startswith("("):
            depth, buf, quote = 0, [], None
            for ch in s:
                if quote:
                    buf.append(ch)
                    if ch == quote:
                        quote = None
                    continue
                if ch in "\"'":
                    quote = ch
                    buf.append(ch)
                elif ch == "(":
                    depth += 1
                    if depth == 1:
                        continue
                    buf.append(ch)
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        break
                    buf.append(ch)
                elif ch == "\n":
                    break
                else:
                    buf.append(ch)
            out.append("".join(buf).strip())
        elif s[:1] in "\"'":
            q = s[0]
            j = s.find(q, 1)
            out.append(s[:j + 1] if j > 0 else s)
    return [r for r in out if r]


def _norm_ref(ref):
    ref = _CALL_SEG.sub(r".\1", ref)
    ref = ref.strip().strip("\"'")
    return re.sub(r"\s+", "", ref)


def _resolve(ref, dm, by_dm):
    """Best-effort instance path for a require() expression, or (None, why)."""
    if not ref:
        return None, "empty"
    if ref.startswith(("rbxassetid://", "http", "asset")):
        return None, "external"
    if ref.startswith("game:"):
        m = re.match(r"game:GetService\(\s*[\"']([^\"']+)[\"']", ref)
        if not m:
            return None, "dynamic"
        rest = ref[m.end():].lstrip(")")
        return (m.group(1) + rest).lstrip("."), "ok"
    if ref.startswith("game."):
        return ref[5:], "ok"
    if ref.startswith("script"):
        parts = dm.split(".") if dm else []
        rest = ref[len("script"):]
        while rest.startswith(".Parent"):
            parts = parts[:-1]
            rest = rest[len(".Parent"):]
        rest = rest.lstrip(".")
        return (".".join(parts + ([rest] if rest else [])), "ok")
    if ref.startswith(("\"", "'")):
        return None, "string path"
    return None, "dynamic"


def tool_map(a):
    root = os.path.abspath(str(a.get("dir") or EXPORT_DIR))
    meta = _load_meta(root)
    if not meta or not meta.get("files"):
        return json.dumps({"ok": False, "error": "no export at %s - run export_place first"
                            % os.path.relpath(root, HERE)}, ensure_ascii=False)
    by_dm = {}
    for f in meta["files"]:
        by_dm[f["dm"].lower()] = f
    edges, extern, dynamic = {}, [], []
    for f in meta["files"]:
        text = _read(_under(root, f["file"])) or ""
        deps = set()
        for raw in _require_args(text):
            ref = _norm_ref(raw)
            target, why = _resolve(ref, f["dm"], by_dm)
            hit = by_dm.get((target or "").lower())
            if why == "ok" and hit:
                deps.add(hit["dm"])
            elif why == "external":
                extern.append({"from": f["dm"], "ref": ref[:80]})
            else:
                dynamic.append({"from": f["dm"], "ref": ref[:80], "why": why})
        edges[f["dm"]] = sorted(deps)

    focus = str(a.get("path") or "").strip()
    if focus:
        key = focus.lower()
        node = by_dm.get(key)
        if not node:
            for k in by_dm:
                if k.endswith(key):
                    node = by_dm[k]
                    break
        if not node:
            return json.dumps({"ok": False, "error": "no script matching %s in the export"
                                % focus}, ensure_ascii=False)
        dm = node["dm"]
        used_by = sorted(k for k, v in edges.items() if dm in v)
        body = _read(_under(root, node["file"])) or ""
        out = ["script_map: %s  (%d line(s))" % (dm, body.count("\n") + 1),
               "  file: %s" % node["file"],
               "  requires %d:" % len(edges.get(dm) or [])]
        out += ["    -> " + d for d in (edges.get(dm) or [])] or ["    (none)"]
        out.append("  required by %d:" % len(used_by))
        out += ["    <- " + d for d in used_by] or ["    (nothing - entry point or dead)"]
        bad = [d for d in dynamic if d["from"] == dm]
        for d in bad[:8]:
            out.append("  ?    %s  (%s)" % (d["ref"], d["why"]))
        return json.dumps({"ok": True, "path": dm, "requires": edges.get(dm) or [],
                           "required_by": used_by, "text": "\n".join(out)},
                          ensure_ascii=False)

    # whole-graph summary + cycles
    seen, stack, cycles = set(), set(), []

    def walk(n, trail):
        if n in trail:
            cycles.append(trail[trail.index(n):] + [n])
            return
        if n in seen:
            return
        seen.add(n)
        for d in edges.get(n) or []:
            walk(d, trail + [n])

    for n in edges:
        walk(n, [])
    orphans = [n for n in edges if not edges[n] and
               not any(n in v for v in edges.values())]
    total = sum(len(v) for v in edges.values())
    out = ["script_map: %d script(s), %d resolved require(s), %d external, %d dynamic"
           % (len(edges), total, len(extern), len(dynamic))]
    if cycles:
        out.append("  CYCLES %d (require loops stall at runtime):" % len(cycles))
        for c in cycles[:6]:
            out.append("    " + " -> ".join(c))
    else:
        out.append("  no require cycles")
    if orphans:
        out.append("  no requires and nothing requires them (%d): %s"
                   % (len(orphans), ", ".join(orphans[:8])))
    return json.dumps({"ok": True, "scripts": len(edges), "requires": total,
                       "cycles": cycles[:20], "external": len(extern),
                       "dynamic": dynamic[:20], "text": "\n".join(out)},
                      ensure_ascii=False)


def tool_tests(a):
    try:
        s = _pick_studio(a.get("studio_id"))
    except BridgeError as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
    path = str(a.get("path") or "").strip()
    if path:
        targets = [path]
    else:
        pat = str(a.get("match") or "spec").lower()
        try:
            r = _call_ok("execute_luau", {"studio_id": s["id"], "datamodel_type": "Edit",
                                          "code": _FIND_TESTS_CODE.replace("__PAT__", json.dumps(pat))},
                         120000)
            targets = json.loads(r.get("text") or "[]")
        except (BridgeError, ValueError) as e:
            return json.dumps({"ok": False, "error": "could not find tests: %s" % e},
                              ensure_ascii=False)
    if not targets:
        return json.dumps({"ok": True, "verdict": "no tests found",
                           "text": "run_tests: no ModuleScript name matches %r. Name a test "
                                   "module *Spec / *Test, or pass path=." % (a.get("match") or "spec")},
                          ensure_ascii=False)
    targets = targets[:40]
    try:
        r = _call_ok("execute_luau", {"studio_id": s["id"], "datamodel_type": "Edit",
                                      # {"a","b"} - JSON's ["a"] is not a Lua
                                      # expression, it is an index.
                                      "code": _RUN_TESTS_CODE.replace(
                                          "__PATHS__",
                                          "{" + json.dumps(targets)[1:-1] + "}")}, 120000)
    except BridgeError as e:
        return json.dumps({"ok": False, "error": "could not run tests: %s" % e},
                          ensure_ascii=False)
    raw = r.get("text") or ""
    try:
        rows = _as_list(json.loads(raw))
    except ValueError:
        # execute_luau returned prose, not a table: almost always a module that
        # errors or yields while loading. Show it instead of "Expecting value".
        return json.dumps({"ok": False,
                           "error": "the test runner did not return results: %s"
                                    % raw.strip()[:400]}, ensure_ascii=False)
    passed = failed = 0
    out = ["run_tests: %d module(s)" % len(rows)]
    for row in rows:
        if row.get("error"):
            failed += 1
            out.append("  ERROR %s  %s" % (row.get("path"), str(row["error"])[:180]))
            continue
        cases = _as_list(row.get("cases"))
        bad = [c for c in cases if not c.get("ok")]
        passed += len(cases) - len(bad)
        failed += len(bad)
        if not cases:
            out.append("  EMPTY %s  (returned no test functions)" % row.get("path"))
        elif bad:
            out.append("  FAIL  %s  %d/%d" % (row.get("path"), len(bad), len(cases)))
            for c in bad[:4]:
                out.append("        %s: %s" % (c.get("name"), str(c.get("error"))[:160]))
        else:
            out.append("  PASS  %s  %d case(s)" % (row.get("path"), len(cases)))
    verdict = ("FAILED %d case(s)" % failed if failed else
               ("all %d case(s) passed" % passed if passed else "no cases ran"))
    out.insert(0, "run_tests: %s" % verdict)
    return json.dumps({"ok": failed == 0, "verdict": verdict, "passed": passed,
                       "failed": failed, "text": "\n".join(out)}, ensure_ascii=False)


_FIND_TESTS_CODE = r'''
local pat = __PAT__
local out = {}
for _, d in ipairs(game:GetDescendants()) do
	if d:IsA("ModuleScript") then
		local n = string.lower(d.Name)
		local parent = d.Parent
		local inTests = parent and string.find(string.lower(parent.Name), "test") ~= nil
		if pat == "" or string.find(n, pat, 1, true) or inTests then
			table.insert(out, d:GetFullName())
		end
	end
end
return out
'''

_RUN_TESTS_CODE = r'''
local function get(path)
	local inst = game
	for seg in string.gmatch(path, "[^%.]+") do
		inst = inst:FindFirstChild(seg)
		if not inst then return nil end
	end
	return inst
end
local out = {}
for _, path in ipairs(__PATHS__) do
	local inst = get(path)
	if not inst then
		table.insert(out, { path = path, error = "missing" })
	else
		local ok, mod = pcall(require, inst)
		if not ok then
			table.insert(out, { path = path, error = tostring(mod) })
		else
			local res = { path = path, cases = {} }
			if type(mod) == "function" then
				local o, e = pcall(mod)
				table.insert(res.cases, { name = "module", ok = o, error = (not o) and tostring(e) or nil })
			elseif type(mod) == "table" then
				local ran = false
				for name, fn in pairs(mod) do
					if type(fn) == "function" then
						ran = true
						local o, e = pcall(fn)
						table.insert(res.cases, { name = tostring(name), ok = o,
							error = (not o) and tostring(e) or nil })
					end
				end
				if not ran then res.error = "module returned a table with no functions" end
			else
				res.error = "module returned " .. type(mod)
			end
			table.insert(out, res)
		end
	end
end
return out
'''


# ── geometry sanity check ───────────────────────────────────────────────────
_MODEL_CODE = r'''
local function get(path)
	local inst = game
	for seg in string.gmatch(path, "[^%.]+") do
		inst = inst:FindFirstChild(seg)
		if not inst then return nil end
	end
	return inst
end
local target = __PATH__
local m = get(target)
if not m then return { ok = false, error = "no instance at " .. target } end
local parts = {}
for _, d in ipairs(m:GetDescendants()) do
	if d:IsA("BasePart") and not d:IsA("Terrain") then table.insert(parts, d) end
end
if #parts == 0 then return { ok = false, error = "no BasePart inside " .. target } end
local min = Vector3.new(math.huge, math.huge, math.huge)
local max = Vector3.new(-math.huge, -math.huge, -math.huge)
local unanchored, nocollide, massless, locked, zero = 0, 0, 0, 0, 0
for _, p in ipairs(parts) do
	local lo, hi = p.Position - p.Size / 2, p.Position + p.Size / 2
	min = Vector3.new(math.min(min.X, lo.X), math.min(min.Y, lo.Y), math.min(min.Z, lo.Z))
	max = Vector3.new(math.max(max.X, hi.X), math.max(max.Y, hi.Y), math.max(max.Z, hi.Z))
	if not p.Anchored then unanchored += 1 end
	if not p.CanCollide then nocollide += 1 end
	if p.Massless then massless += 1 end
	if p.Locked then locked += 1 end
	if p.Size.X <= 0 or p.Size.Y <= 0 or p.Size.Z <= 0 then zero += 1 end
end
local center = (min + max) / 2
local size = max - min
-- A part with no support within 2 studs is either decorative (fine, e.g. a sign)
-- or geometry that will fall the moment physics runs. Report, do not fail.
local params = RaycastParams.new()
params.FilterType = Enum.RaycastFilterType.Exclude
params.FilterDescendantsInstances = { m }
local floating = 0
for _, p in ipairs(parts) do
	if p.Anchored then
		local origin = p.Position - Vector3.new(0, p.Size.Y / 2 + 0.05, 0)
		local hit = workspace:Raycast(origin, Vector3.new(0, -2.5, 0), params)
		if not hit then floating += 1 end
	end
end
local pivot = m:GetPivot().Position
local out = {
	parts = #parts,
	size = { size.X, size.Y, size.Z },
	center = { center.X, center.Y, center.Z },
	minY = min.Y, maxY = max.Y,
	pivotOffset = (pivot - center).Magnitude,
	primaryPart = m.PrimaryPart and m.PrimaryPart.Name or nil,
	unanchored = unanchored, nocollide = nocollide, massless = massless,
	locked = locked, zeroSize = zero, floating = floating,
}
return out
'''


def _nums(v):
    """A list of numbers from a Luau array that may have arrived as {"1": x}."""
    if isinstance(v, dict):
        try:
            return [v[k] for k in sorted(v, key=lambda x: int(x))]
        except (TypeError, ValueError):
            return [x for x in v.values() if isinstance(x, (int, float))]
    if isinstance(v, list):
        return v
    return []


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def tool_model(a):
    try:
        s = _pick_studio(a.get("studio_id"))
    except BridgeError as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
    path = str(a.get("path") or "").strip()
    if not path:
        return json.dumps({"ok": False, "error": "pass path (e.g. Workspace.MyModel)"},
                          ensure_ascii=False)
    try:
        r = _call_ok("execute_luau", {"studio_id": s["id"], "datamodel_type": "Edit",
                                      "code": _MODEL_CODE.replace(
                                          "__PATH__", json.dumps(path))}, 120000)
        d = json.loads(r.get("text") or "{}")
    except (BridgeError, ValueError) as e:
        return json.dumps({"ok": False, "error": "model_check failed: %s" % e},
                          ensure_ascii=False)
    if not d.get("ok", True) or d.get("error"):
        return json.dumps({"ok": False, "error": d.get("error") or "no data"},
                          ensure_ascii=False)
    n = d.get("parts") or 0
    problems, notes = [], []
    if d.get("zeroSize"):
        problems.append("%d part(s) have a zero-size axis (invisible/wedged)"
                        % d["zeroSize"])
    if d.get("minY") is not None and d["minY"] < -50:
        problems.append("the model is below y=-50 (minY %.1f) - it fell out of the "
                        "place" % d["minY"])
    if not d.get("primaryPart"):
        notes.append("no PrimaryPart: SetPrimaryPartCFrame/pivot moves will use the "
                     "bounds centre, which drifts")
    if _num(d.get("pivotOffset")) > 1:
        notes.append("pivot is %.1f studs from the bounds centre"
                     % _num(d.get("pivotOffset")))
    if d.get("unanchored"):
        notes.append("%d of %d part(s) unanchored - they will move under physics"
                     % (d["unanchored"], n))
    if d.get("nocollide") == n:
        problems.append("every part has CanCollide=false - players walk through it")
    elif d.get("nocollide"):
        notes.append("%d part(s) CanCollide=false" % d["nocollide"])
    if d.get("floating"):
        notes.append("%d anchored part(s) have no support within 2.5 studs"
                     % d["floating"])
    verdict = "defects found" if problems else ("ok with notes" if notes else "ok")
    sx, sy, sz = (_nums(d.get("size")) + [0, 0, 0])[:3]
    cx, cy, cz = (_nums(d.get("center")) + [0, 0, 0])[:3]
    out = ["model_check: %s  (%s)" % (verdict, path),
           "  %d part(s), %.1f x %.1f x %.1f studs, centre (%.1f, %.1f, %.1f)"
           % (n, sx, sy, sz, cx, cy, cz),
           "  y %.1f .. %.1f, anchored %d/%d, CanCollide %d/%d"
           % (d.get("minY") or 0, d.get("maxY") or 0, n - (d.get("unanchored") or 0), n,
              n - (d.get("nocollide") or 0), n)]
    for p in problems:
        out.append("  ERR  " + p)
    for nt in notes:
        out.append("  NOTE " + nt)
    return json.dumps({"ok": not problems, "verdict": verdict, "text": "\n".join(out),
                       "stats": d}, ensure_ascii=False)


DISPATCH = {"studio_state": tool_state, "studio_shot": tool_shot,
            "playtest": tool_playtest, "audit_place": tool_audit,
            "export_place": tool_export, "script_map": tool_map,
            "model_check": tool_model, "run_tests": tool_tests}

TOOLS = [
    {
        "name": "studio_state",
        "description": ("Which Roblox Studio + place is open, what state it is in, and the "
                        "studio_id to use. Call this ONCE at the start of a session instead "
                        "of guessing ids or calling list_roblox_studios yourself; it tells "
                        "you when several places are open (then you must pick one)."),
        "inputSchema": {
            "type": "object",
            "properties": {"studio_id": {"type": "string",
                                         "description": "Pick a specific Studio when several are open."}},
        },
    },
    {
        "name": "studio_shot",
        "description": ("Screenshot what Studio currently shows (edit view or play view) and "
                        "return it as an image. Use it to check your own work: a built model, "
                        "lighting, a UI layout, or why play mode looks wrong. Optional camera "
                        "position/look_at move the capture camera for a specific angle."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "studio_id": {"type": "string", "description": "Default: the only open Studio."},
                "camera_position": {"type": "array", "items": {"type": "number"},
                                    "description": "[x, y, z] camera position for the capture."},
                "look_at_position": {"type": "array", "items": {"type": "number"},
                                     "description": "[x, y, z] point to look at."},
            },
        },
    },
    {
        "name": "playtest",
        "description": ("Run the game: start play mode, wait, collect the console output, take a "
                        "screenshot, then ALWAYS stop play mode. Returns a verdict, the error/"
                        "warning lines, the console tail and the screenshot. Use this instead of "
                        "calling start_stop_play/get_console_output/screen_capture one by one - "
                        "it cannot leave Studio stuck in play mode. Do not use it for a quick "
                        "look; studio_shot is cheaper."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "seconds": {"type": "number",
                            "description": "How long to let the game run before reading the console. Default 8, max 60."},
                "studio_id": {"type": "string", "description": "Default: the only open Studio."},
                "capture": {"type": "boolean",
                            "description": "Take a screenshot during play. Default true."},
            },
        },
    },
    {
        "name": "audit_place",
        "description": ("Check EVERY script in the place at once (lint + type check) and report "
                        "which ones have real errors. Duplicate scripts (a free model pasted "
                        "many times) are checked once and the copy count is shown. Findings the "
                        "checker cannot resolve - module paths like game.ReplicatedStorage.Shared "
                        "and Roblox API members missing from the definitions - are counted "
                        "separately and are NOT errors: do not 'fix' them. Use this at the start "
                        "of work on an existing place, and after a big refactor, instead of "
                        "calling luau_check script by script."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "studio_id": {"type": "string", "description": "Default: the only open Studio."},
                "path_prefix": {"type": "string",
                                "description": "Only check scripts whose DataModel path starts with this, e.g. 'ServerScriptService'."},
                "max_scripts": {"type": "integer",
                                "description": "Cap on scripts checked. Default 60, max 400."},
                "include_style": {"type": "boolean",
                                  "description": "List per-script warning/style counts too. Default false."},
            },
        },
    },
    {
        "name": "export_place",
        "description": ("Copy every script in the open place to disk as a Rojo tree "
                        "(place/src/...) plus sourcemap.json and default.project.json. This is "
                        "what makes luau_check able to see across files: with the export in "
                        "place, requires and game.ReplicatedStorage.* resolve instead of being "
                        "reported as unresolved. It also gives you git diff (what changed) and "
                        "git checkout (undo) for scripts, which Studio alone does not. "
                        "Read-only with respect to the place. Re-run it after editing scripts; "
                        "dry_run=true reports the changes without writing."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "studio_id": {"type": "string", "description": "Default: the only open Studio."},
                "dir": {"type": "string", "description": "Target folder. Default place/ next to the servers."},
                "dry_run": {"type": "boolean",
                            "description": "Only report what would change since the last export."},
            },
        },
    },
    {
        "name": "script_map",
        "description": ("The module graph of the exported place: what each script requires, what "
                        "requires it, unresolved/string requires, and require cycles (which "
                        "stall at runtime). Pass path to focus on one script before editing it, "
                        "so you change every caller. Reads the export, not Studio - run "
                        "export_place first. Identifies dead entry points too."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string",
                         "description": "Focused view: a DataModel path or a suffix like 'ShopController'."},
                "dir": {"type": "string", "description": "Export folder. Default place/."},
            },
        },
    },
    {
        "name": "model_check",
        "description": ("Measure a model you built and report real geometry defects: zero-size "
                        "parts, the model sitting below the world, every part CanCollide=false, "
                        "plus notes for missing PrimaryPart, pivot far from the bounds centre, "
                        "unanchored parts and anchored parts with no support under them. Use it "
                        "right after generate_procedural_model / a build script instead of "
                        "eyeballing a screenshot."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "DataModel path of the model, e.g. Workspace.House."},
                "studio_id": {"type": "string", "description": "Default: the only open Studio."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "run_tests",
        "description": ("Run Luau test modules that live IN the place and report pass/fail per "
                        "case. A test module is a ModuleScript returning a table of functions "
                        "(or a single function); each is pcall'd, so one failure does not stop "
                        "the rest. Finds *Spec/*Test modules and anything under a Tests folder, "
                        "or pass path. Runs in Edit mode, no playtest needed - the fastest way "
                        "to check economy/math/state code after a change."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string",
                         "description": "One ModuleScript path to run instead of discovery."},
                "match": {"type": "string",
                          "description": "Name substring for discovery. Default 'spec'."},
                "studio_id": {"type": "string", "description": "Default: the only open Studio."},
            },
        },
    },
]


# ── JSON-RPC ────────────────────────────────────────────────────────────────
def _send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _text(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}


def _handle(msg):
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}
    if not method:
        return
    if method == "initialize":
        _send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": params.get("protocolVersion") or "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "zeroscript-studio-ops", "version": VERSION},
        }})
        return
    if method.startswith("notifications/"):
        return
    if method == "ping":
        _send({"jsonrpc": "2.0", "id": mid, "result": {}})
        return
    if method == "tools/list":
        _send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        return
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        fn = DISPATCH.get(name)
        if fn is None:
            _send({"jsonrpc": "2.0", "id": mid,
                   "error": {"code": -32602, "message": "unknown tool '%s'" % name}})
            return
        try:
            payload = json.loads(fn(args if isinstance(args, dict) else {}))
        except BridgeError as e:
            payload = {"ok": False, "error": str(e)}
        except Exception as e:
            payload = {"ok": False, "error": "internal error: %s" % e}
        content = []
        text = payload.pop("text", None)
        if text:
            content.append({"type": "text", "text": text})
        content += payload.pop("images", []) or []
        content.append({"type": "text",
                        "text": json.dumps(payload, ensure_ascii=False)[:12000]})
        _send({"jsonrpc": "2.0", "id": mid,
               "result": {"content": content, "isError": not payload.get("ok", True)}})
        return
    if mid is not None:
        _send({"jsonrpc": "2.0", "id": mid,
               "error": {"code": -32601, "message": "method not found: %s" % method}})


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        try:
            _handle(msg)
        except Exception as e:
            mid = msg.get("id")
            if mid is not None:
                try:
                    _send({"jsonrpc": "2.0", "id": mid, "error": {
                        "code": -32603, "message": str(e)}})
                except Exception:
                    pass


if __name__ == "__main__":
    main()
