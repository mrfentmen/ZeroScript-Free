#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""skills_mcp.py - a local library of GAME-BUILDING skills for every agent tab.

Why this exists: Roblox's own `create_skill` writes to the user's Roblox account
and its 16 built-ins cover debugging/profiling/docs but none of them cover
*building* (level design, UI, Luau conventions, networking, data stores). Good
game-building skill packs already exist on GitHub; this server serves them from
disk, so every tab - DeepSeek, Qwen, GLM, whatever - can read the same playbooks
without publishing anything anywhere.

It reads plain markdown, so a pack is installed by dropping it in:

    skills/library/<name>/SKILL.md        (+ optional references/*.md)
    skills/<anything>.md                  (your own one-file skills)

No npm, no pip, stdlib only. Add it to config.json beside "roblox" and "tasks":

    "skills": { "command": "skills_mcp.py", "args": [] }

Cost control is the whole point of the three tools:
  game_skills        one line per skill  (~1k chars total) - safe to call every session
  game_skill         the body of ONE skill (~4-12k chars) - call only when building
  game_skill_search  grep across every skill, returns lines not files
Loading a 51k-char built-in Studio skill into a chat is 13k tokens; a targeted
section read below is usually a few hundred.

Env: ZS_SKILLS_DIR (library root), ZS_SKILL_MAX_CHARS (per-read cap, 40000).
"""

import json
import os
import re
import sys

VERSION = "1.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("ZS_SKILLS_DIR") or os.path.join(HERE, "skills")
try:
    MAX_CHARS = int(os.environ.get("ZS_SKILL_MAX_CHARS") or 40000)
except ValueError:
    MAX_CHARS = 40000

_FM = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)


# ── discovery / parsing ─────────────────────────────────────────────────────
def _clip(text, n):
    text = str(text or "")
    if len(text) <= n:
        return text
    return text[:n] + "\n\n[... %d chars cut. Read a section instead: " \
                      "game_skill {name, section: \"...\"}]" % (len(text) - n)


def _frontmatter(raw):
    """Return (meta, body). Tolerates a missing or malformed header."""
    m = _FM.match(raw)
    if not m:
        return {}, raw
    meta = {}
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, raw[m.end():]


def _index():
    """Every skill on disk: [{'name','file','dir','refs'}]. Cheap - 20-200 dirs."""
    out = []
    lib = os.path.join(ROOT, "library")
    if os.path.isdir(lib):
        for name in sorted(os.listdir(lib)):
            d = os.path.join(lib, name)
            f = os.path.join(d, "SKILL.md")
            if os.path.isfile(f):
                out.append({"name": name, "file": f, "dir": d})
    try:
        entries = sorted(os.listdir(ROOT))
    except OSError:
        entries = []
    for fn in entries:
        f = os.path.join(ROOT, fn)
        if os.path.isfile(f) and fn.lower().endswith(".md"):
            out.append({"name": os.path.splitext(fn)[0], "file": f, "dir": None})
    for s in out:
        s["refs"] = _refs(s["dir"])
    return out


def _refs(d):
    """Reference files shipped beside a SKILL.md (name relative to the skill)."""
    if not d:
        return []
    base = os.path.join(d, "references")
    found = []
    if os.path.isdir(base):
        for dirpath, _dirs, files in os.walk(base):
            for fn in files:
                if fn.lower().endswith(".md"):
                    found.append(os.path.relpath(os.path.join(dirpath, fn), d))
    return sorted(found)[:40]


def _find(name):
    """Resolve a skill by exact name, else unique case-insensitive prefix."""
    name = str(name or "").strip()
    if not name:
        return None, "name is required"
    items = _index()
    for s in items:
        if s["name"] == name:
            return s, None
    low = name.lower()
    hits = [s for s in items if s["name"].lower() == low]
    if not hits:
        hits = [s for s in items if s["name"].lower().startswith(low)]
    if len(hits) == 1:
        return hits[0], None
    names = ", ".join(s["name"] for s in (hits or items))
    return None, ("no skill '%s'. Available: %s" % (name, names) if not hits
                  else "ambiguous '%s': %s" % (name, ", ".join(s["name"] for s in hits)))


def _blocks(body):
    """Split markdown into ('## heading', block) chunks, keeping the preamble."""
    out, cur, buf = [], "（intro）", []
    for line in body.splitlines():
        if re.match(r"^#{2,3}\s+\S", line):
            out.append((cur, "\n".join(buf).strip()))
            cur, buf = line.lstrip("#").strip(), [line]
        else:
            buf.append(line)
    out.append((cur, "\n".join(buf).strip()))
    return [(h, b) for h, b in out if b]


# ── tools ───────────────────────────────────────────────────────────────────
def tool_skills(a):
    q = str(a.get("filter") or "").strip().lower()
    rows = []
    for s in _index():
        try:
            with open(s["file"], "r", encoding="utf-8") as f:
                raw = f.read()
        except OSError:
            continue
        meta, body = _frontmatter(raw)
        desc = meta.get("description") or ""
        if q and q not in (s["name"] + " " + desc).lower():
            continue
        rows.append({
            "name": s["name"],
            "chars": len(body),
            "about": re.sub(r"\s+", " ", desc)[:200] or "（no description）",
            "references": s["refs"] or None,
        })
    return json.dumps({
        "ok": True, "count": len(rows), "root": ROOT, "skills": rows,
        "hint": ("Read ONE with game_skill {name} before a substantial build - "
                 "not all of them. These are game-building playbooks (level design, "
                 "UI, Luau, networking, data stores), separate from Roblox's own "
                 "list_skills. Use game_skill_search to find the right one by topic."),
    }, ensure_ascii=False)


def tool_skill(a):
    s, err = _find(a.get("name"))
    if err:
        return json.dumps({"ok": False, "error": err}, ensure_ascii=False)
    rel = str(a.get("file") or "").strip()
    path = s["file"]
    if rel:
        target = os.path.normpath(os.path.join(s["dir"] or ROOT, rel))
        base = os.path.normpath(s["dir"] or ROOT)
        if not target.startswith(base + os.sep) or not os.path.isfile(target):
            return json.dumps({
                "ok": False,
                "error": "no reference file '%s'. This skill ships: %s"
                         % (rel, ", ".join(s["refs"]) or "（no references）"),
            }, ensure_ascii=False)
        path = target
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
    except OSError as e:
        return json.dumps({"ok": False, "error": "cannot read: %s" % e}, ensure_ascii=False)
    meta, body = _frontmatter(raw)

    section = str(a.get("section") or "").strip().lower()
    if section:
        blocks = _blocks(body)
        want = [p.strip() for p in section.split(",") if p.strip()]
        hit = [(h, b) for h, b in blocks
               if any(w in h.lower() for w in want)]
        if not hit:
            return json.dumps({
                "ok": False,
                "error": "no section matching '%s'. Sections: %s"
                         % (section, "; ".join(h for h, _ in blocks[1:])),
            }, ensure_ascii=False)
        body = "\n\n".join(b for _h, b in hit)

    head = "SKILL: %s  (%d chars%s)\n%s\n\n" % (
        s["name"], len(body), ", reference file" if rel else "",
        ("— " + meta["description"]) if meta.get("description") else "")
    refs = ("\n\nReference files available via game_skill {name, file: \"...\"}: "
            + ", ".join(s["refs"])) if s["refs"] and not rel else ""
    return json.dumps({"ok": True, "name": s["name"],
                       "text": _clip(head + body, MAX_CHARS) + refs},
                      ensure_ascii=False)


def tool_search(a):
    q = str(a.get("query") or "").strip()
    if len(q) < 2:
        return json.dumps({"ok": False, "error": "query must be at least 2 chars"},
                          ensure_ascii=False)
    try:
        limit = max(1, min(int(a.get("limit") or 40), 200))
    except (TypeError, ValueError):
        limit = 40
    only, _ = _find(a.get("skill")) if a.get("skill") else (None, None)
    rx = re.compile(re.escape(q), re.I)
    hits, scanned = [], 0
    for s in ([only] if only else _index()):
        paths = [s["file"]] + [os.path.join(s["dir"], r) for r in s["refs"]] if s["dir"] else [s["file"]]
        for p in paths:
            try:
                with open(p, "r", encoding="utf-8") as f:
                    lines = f.read().splitlines()
            except OSError:
                continue
            scanned += 1
            for i, line in enumerate(lines, 1):
                if rx.search(line):
                    hits.append("%s%s:%d: %s" % (
                        s["name"], "/" + os.path.basename(p) if p != s["file"] else "",
                        i, line.strip()[:220]))
                    if len(hits) >= limit:
                        break
            if len(hits) >= limit:
                break
        if len(hits) >= limit:
            break
    return json.dumps({
        "ok": True, "query": q, "files_scanned": scanned, "returned": len(hits),
        "matches": hits,
        "hint": ("Then read the whole thing with game_skill {name: \"...\"} or just the "
                 "matching section."),
    }, ensure_ascii=False)


DISPATCH = {"game_skills": tool_skills, "game_skill": tool_skill,
            "game_skill_search": tool_search}

TOOLS = [
    {
        "name": "game_skills",
        "description": ("List the local GAME-BUILDING skill library: one line per skill "
                        "with its size and what it covers. Cheap - call it at the start "
                        "of a build session or when unsure which playbook fits. These are "
                        "markdown playbooks on disk (level design, UI, Luau conventions, "
                        "networking, data stores, physics, security), NOT Roblox's built-in "
                        "list_skills and NOT anything published to an account."),
        "inputSchema": {
            "type": "object",
            "properties": {"filter": {"type": "string",
                                      "description": "Only skills whose name or description contains this, e.g. 'ui'."}},
        },
    },
    {
        "name": "game_skill",
        "description": ("Read one skill's body - the actual playbook: API rules, code "
                        "patterns, pitfalls. Pass `section` to pull only the part you need "
                        "(much cheaper than the whole file). Read a skill BEFORE building "
                        "that kind of thing, and follow it instead of inventing conventions."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Skill name from game_skills, e.g. roblox-world-building. Exact or unique prefix."},
                "section": {"type": "string",
                            "description": "Only return headings containing this (comma = any of). Omit for the whole skill."},
                "file": {"type": "string",
                         "description": "Read a listed reference file instead, e.g. references/lighting.md."},
            },
            "required": ["name"],
        },
    },
    {
        "name": "game_skill_search",
        "description": ("Search every skill and reference file for a word or API name and "
                        "get matching lines with file:line. Use this when you do not know "
                        "which skill covers a topic (e.g. 'RemoteEvent', 'TweenService', "
                        "'DataStore'), then open the skill it points at."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Literal, case-insensitive text to find."},
                "skill": {"type": "string", "description": "Restrict to one skill."},
                "limit": {"type": "integer", "description": "Max matching lines. Default 40."},
            },
            "required": ["query"],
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
        return  # a response to something we never send
    if method == "initialize":
        _send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": params.get("protocolVersion") or "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "zeroscript-skills", "version": VERSION},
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
        if not isinstance(args, dict):
            _send({"jsonrpc": "2.0", "id": mid, "error": {
                "code": -32602, "message": "arguments must be an object"}})
            return
        try:
            _send({"jsonrpc": "2.0", "id": mid, "result": _text(fn(args))})
        except Exception as e:  # never kill the server over one bad call
            _send({"jsonrpc": "2.0", "id": mid,
                   "result": _text("ERROR in %s: %s" % (name, e), True)})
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
