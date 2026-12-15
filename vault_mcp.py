#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""vault_mcp.py - the shared note vault (Obsidian) every agent tab can read/write.

Why this exists: the agents share a Studio and a task board, but not *knowledge*.
A decision made in one tab ("the obby uses a 4-stud grid") dies with that tab, and
the next agent re-derives it, or contradicts it. Obsidian vaults are just folders
of markdown with [[wikilinks]], so the vault can be the shared brain: a human can
open it in Obsidian and read the same notes the agents wrote, live.

There is no Obsidian API involved - this server reads and writes .md files
directly, which is exactly how Obsidian itself works. Anything written while the
app is open appears in it immediately.

    config.json:  "notes": { "command": "vault_mcp.py", "args": [] }

Vault root: ZS_VAULT (default: ./vault next to this file). stdlib only;
newline-delimited JSON-RPC 2.0 on stdin/stdout.

Tools, cheapest first - a whole vault does not fit in a chat window:
  vault_search  query/tag/folder -> matching notes with the lines that matched
  vault_read    ONE note, or one ## section of it, capped
  vault_list    the file tree as note names (no bodies)
  vault_links   one note's outgoing links, backlinks, unresolved links, tags
  vault_graph   the whole link graph: hubs, orphans, broken links
  vault_write   create / append / overwrite a note (also creates folders)
"""

import json
import os
import re
import sys
import time

VERSION = "1.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.environ.get("ZS_VAULT") or os.path.join(HERE, "vault"))
try:
    MAX_CHARS = int(os.environ.get("ZS_VAULT_MAX_CHARS") or 40000)
except ValueError:
    MAX_CHARS = 40000

# Obsidian's own metadata folders are not notes; walking them wastes every call.
SKIP_DIRS = {".obsidian", ".trash", ".git", ".smart-env", "node_modules", ".venv"}
MAX_GRAPH_NOTES = 500
MAX_GRAPH_EDGES = 3000

_FM = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_WIKILINK = re.compile(r"(!?)\[\[([^\]\|#]+)(?:#[^\]\|]*)?(?:\|([^\]]*))?\]\]")
_INLINE_TAG = re.compile(r"(?<![\w/])#([A-Za-z][\w/-]*)")
_FENCE = re.compile(r"(?ms)^```.*?^```")
_INLINE_CODE = re.compile(r"`[^`\n]*`")


def _err(msg, **extra):
    out = {"ok": False, "error": msg}
    out.update(extra)
    return json.dumps(out, ensure_ascii=False)


def _clip(text, n):
    text = str(text or "")
    if len(text) <= n:
        return text
    return text[:n] + "\n\n[... %d chars cut. Read a section instead: " \
                      "vault_read {note, section}]" % (len(text) - n)


# ── paths ───────────────────────────────────────────────────────────────────
def _rel(path):
    return os.path.relpath(path, ROOT).replace(os.sep, "/")


def _norm(name):
    """Vault-relative path from model input, or None if it escapes the vault."""
    name = str(name or "").strip().strip('"').strip("'").lstrip("/")
    if not name:
        return None
    full = os.path.abspath(os.path.join(ROOT, name))
    if full != ROOT and not full.startswith(ROOT + os.sep):
        return None
    return _rel(full)


def _notes():
    out = []
    if not os.path.isdir(ROOT):
        return out
    for dirpath, dirs, files in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs
                         if d not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(files):
            if not fn.lower().endswith(".md"):
                continue
            abs_p = os.path.join(dirpath, fn)
            try:
                st = os.stat(abs_p)
            except OSError:
                continue
            out.append({"rel": _rel(abs_p), "abs": abs_p,
                        "stem": os.path.splitext(fn)[0],
                        "mtime": st.st_mtime, "size": st.st_size})
    out.sort(key=lambda n: n["rel"].lower())
    return out


def _resolve(name, notes=None):
    """Find a note in the folder (Obsidian-style: exact path, then basename)."""
    notes = notes if notes is not None else _notes()
    rel = _norm(name)
    if rel is None:
        return None
    rel = rel if rel.lower().endswith(".md") else rel + ".md"
    by_rel = {n["rel"].lower(): n for n in notes}
    hit = by_rel.get(rel.lower())
    if hit:
        return hit
    # Obsidian links carry no folder, so [[Schemas]] must find Notes/Schemas.md.
    stem = os.path.splitext(os.path.basename(rel))[0].lower()
    hits = [n for n in notes if n["stem"].lower() == stem]
    if len(hits) == 1:
        return hits[0]
    if hits:
        # Ambiguous: prefer the shortest path, which is what Obsidian displays.
        return min(hits, key=lambda n: (n["rel"].count("/"), n["rel"].lower()))
    suffix = "/" + rel.lower()
    hits = [n for n in notes if ("/" + n["rel"].lower()).endswith(suffix)]
    return hits[0] if len(hits) == 1 else None


def _read(note):
    try:
        with open(note["abs"], "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError as e:
        raise RuntimeError("could not read %s: %s" % (note["rel"], e))


# ── parsing ─────────────────────────────────────────────────────────────────
def _frontmatter(raw):
    m = _FM.match(raw)
    if not m:
        return {}, raw
    meta = {}
    for line in m.group(1).splitlines():
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        k, v = line.split(":", 1)
        meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, raw[m.end():]


def _no_code(body):
    """Blank out fenced blocks and inline code spans, keeping every line number.

    Obsidian does not link or tag inside code: `[[Home]]` written as an example
    must not become a real edge, or the graph fills with phantom notes.
    """
    body = _FENCE.sub(lambda m: "\n" * m.group(0).count("\n"), body)
    return _INLINE_CODE.sub(lambda m: " " * len(m.group(0)), body)


def _tags(meta, body):
    out = set()
    fm = meta.get("tags") or meta.get("tag") or ""
    for t in re.split(r"[,\s]+", fm.strip("[]")):
        t = t.strip().strip('"').strip("'").lstrip("#")
        if t:
            out.add(t)
    for ln in _no_code(body).splitlines():
        if _HEADING.match(ln):
            continue  # "# Title" is a heading, not a tag
        for m in _INLINE_TAG.finditer(ln):
            out.add(m.group(1))
    return sorted(out)


def _links(body):
    out = []
    for i, ln in enumerate(_no_code(body).splitlines(), 1):
        for m in _WIKILINK.finditer(ln):
            out.append({"target": m.group(2).strip(), "line": i,
                        "alias": (m.group(3) or "").strip(),
                        "embed": m.group(1) == "!"})
    return out


def _section(body, wanted):
    """The text under a heading (until the next heading of the same level)."""
    want = str(wanted).strip().lstrip("#").strip().lower()
    lines = body.splitlines()
    start = level = None
    for i, ln in enumerate(lines):
        m = _HEADING.match(ln)
        if not m:
            continue
        if start is None:
            if m.group(2).strip().lower() == want or want in m.group(2).strip().lower():
                start, level = i, len(m.group(1))
        elif len(m.group(1)) <= level:
            return "\n".join(lines[start:i]).strip()
    if start is None:
        return None
    return "\n".join(lines[start:]).strip()


def _fmt_time(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


# ── tools ───────────────────────────────────────────────────────────────────
def tool_search(a):
    query = str(a.get("query") or "").strip()
    tag = str(a.get("tag") or "").strip().lstrip("#").lower()
    folder = str(a.get("folder") or "").strip().strip("/")
    try:
        limit = int(a.get("limit") or 25)
    except (TypeError, ValueError):
        limit = 25
    limit = max(1, min(limit, 200))
    try:
        per = int(a.get("lines_per_note") or 3)
    except (TypeError, ValueError):
        per = 3
    per = max(1, min(per, 20))
    terms = [t for t in re.split(r"\s+", query.lower()) if t]

    notes = _notes()
    if not notes:
        return _err("the vault is empty - write a note first, or set ZS_VAULT",
                    vault=ROOT)

    hits = []
    for n in notes:
        if folder and not n["rel"].lower().startswith(folder.lower() + "/"):
            continue
        raw = _read(n)
        meta, body = _frontmatter(raw)
        if tag:
            tags = [t.lower() for t in _tags(meta, body)]
            if not any(t == tag or t.startswith(tag + "/") for t in tags):
                continue
        if terms:
            low = raw.lower()
            if not all(t in low for t in terms):
                continue
        matched = []
        for i, ln in enumerate(body.splitlines(), 1):
            if terms and not any(t in ln.lower() for t in terms):
                continue
            if not terms:
                continue
            matched.append({"line": i, "text": ln.strip()[:240]})
            if len(matched) >= per:
                break
        hits.append({"note": n["rel"], "modified": _fmt_time(n["mtime"]),
                     "lines": len(body.splitlines()), "matches": matched,
                     "tags": _tags(meta, body)[:8]})
        if len(hits) >= limit:
            break

    if not hits:
        return json.dumps({"ok": True, "count": 0, "hits": [],
                           "text": "no note matched%s%s" % (
                               " query=%r" % query if query else "",
                               " tag=%r" % tag if tag else "")},
                          ensure_ascii=False)

    out = ["%d note(s)%s:" % (len(hits),
                              " for %r" % query if query else
                              " tagged %r" % tag if tag else "")]
    for h in hits:
        out.append("\n%s  (%s, %d lines)" % (h["note"], h["modified"], h["lines"]))
        for m in h["matches"]:
            out.append("  %d: %s" % (m["line"], m["text"]))
    return json.dumps({"ok": True, "count": len(hits), "hits": hits,
                       "text": "\n".join(out)}, ensure_ascii=False)


def tool_read(a):
    name = a.get("note") or a.get("path") or a.get("name")
    if not name:
        return _err("note is required",
                    hint="vault path, e.g. 'Studio/System Map'")
    notes = _notes()
    note = _resolve(name, notes)
    if note is None:
        near = [n["rel"] for n in notes
                if os.path.splitext(os.path.basename(n["rel"]))[0].lower()
                == os.path.splitext(os.path.basename(str(name)))[0].lower()][:5]
        # The extension only re-shapes single-line "X is not available" text, so
        # echo the bare name: a slash would make the whole message unshaped and
        # the model would read this failure as successful tool output.
        return _err("note %r is not available" % os.path.basename(str(name)),
                    hint="vault_list shows every note", did_you_mean=near,
                    vault=ROOT)
    try:
        cap = int(a.get("max_chars") or 12000)
    except (TypeError, ValueError):
        cap = 12000
    cap = max(500, min(cap, MAX_CHARS))

    raw = _read(note)
    meta, body = _frontmatter(raw)
    section = a.get("section")
    if section:
        part = _section(body, section)
        if part is None:
            heads = [m.group(2).strip() for m in
                     (_HEADING.match(ln) for ln in body.splitlines()) if m]
            return _err("no section %r in %s" % (section, note["rel"]),
                        sections=heads[:40])
        body = part

    body = _clip(body, cap)
    head = "%s  (%d lines, modified %s)%s" % (
        note["rel"], len(raw.splitlines()), _fmt_time(note["mtime"]),
        "  tags: " + ", ".join(_tags(meta, body)) if _tags(meta, body) else "")
    return json.dumps({"ok": True, "note": note["rel"], "modified": _fmt_time(note["mtime"]),
                       "tags": _tags(meta, body), "frontmatter": meta,
                       "chars": len(raw), "text": head + "\n\n" + body},
                      ensure_ascii=False)


def tool_list(a):
    folder = str(a.get("folder") or "").strip().strip("/")
    try:
        limit = int(a.get("limit") or 200)
    except (TypeError, ValueError):
        limit = 200
    limit = max(1, min(limit, 2000))
    notes = _notes()
    if folder:
        notes = [n for n in notes
                 if n["rel"].lower().startswith(folder.lower() + "/")]
    if not notes:
        return _err("no notes%s" % (" under %r" % folder if folder else ""),
                    vault=ROOT)
    shown = notes[:limit]
    lines = ["%d note(s)%s:" % (len(notes),
                                " under %s/" % folder if folder else " in the vault")]
    for n in shown:
        lines.append("  %-48s %s" % (n["rel"], _fmt_time(n["mtime"])))
    return json.dumps({"ok": True, "count": len(notes),
                       "notes": [{"note": n["rel"], "modified": _fmt_time(n["mtime"]),
                                  "chars": n["size"]} for n in shown],
                       "text": "\n".join(lines)}, ensure_ascii=False)


def tool_links(a):
    name = a.get("note") or a.get("path")
    if not name:
        return _err("note is required")
    notes = _notes()
    note = _resolve(name, notes)
    if note is None:
        return _err("note %r is not available" % os.path.basename(str(name)))
    raw = _read(note)
    meta, body = _frontmatter(raw)

    out_links, unresolved = [], []
    for ln in _links(body):
        tgt = _resolve(ln["target"], notes)
        item = {"target": ln["target"], "line": ln["line"]}
        if ln["alias"]:
            item["alias"] = ln["alias"]
        if tgt:
            item["note"] = tgt["rel"]
            out_links.append(item)
        else:
            unresolved.append(item)

    back = []
    stem = note["stem"].lower()
    rel_no_ext = os.path.splitext(note["rel"])[0].lower()
    for other in notes:
        if other["rel"] == note["rel"]:
            continue
        for ln in _links(_frontmatter(_read(other))[1]):
            t = ln["target"].lower()
            if t == stem or t == rel_no_ext or t.endswith("/" + stem):
                back.append({"note": other["rel"], "line": ln["line"]})
                break

    tags = _tags(meta, body)
    lines = ["%s" % note["rel"],
             "  out:        %d" % len(out_links),
             "  backlinks:  %d" % len(back),
             "  unresolved: %d" % len(unresolved),
             "  tags:       %s" % (", ".join(tags) if tags else "-")]
    for b in back[:25]:
        lines.append("  <- %s:%d" % (b["note"], b["line"]))
    for o in out_links[:25]:
        lines.append("  -> %s:%d" % (o["note"], o["line"]))
    for u in unresolved[:25]:
        lines.append("  ?  %s:%d (no such note)" % (u["target"], u["line"]))
    return json.dumps({"ok": True, "note": note["rel"], "out": out_links,
                       "backlinks": back, "unresolved": unresolved, "tags": tags,
                       "text": "\n".join(lines)}, ensure_ascii=False)


def tool_graph(a):
    notes = _notes()
    if not notes:
        return _err("the vault is empty", vault=ROOT)
    by_stem = {}
    for n in notes:
        by_stem.setdefault(n["stem"].lower(), []).append(n)

    edges, unresolved, degree = [], [], {}
    for n in notes:
        body = _frontmatter(_read(n))[1]
        seen = set()
        for ln in _links(body):
            low = ln["target"].strip().lower()
            cands = by_stem.get(os.path.basename(low), [])
            tgt = cands[0] if len(cands) == 1 else None
            if tgt is None:
                tgt = _resolve(ln["target"], notes)
            if tgt is None:
                if low not in seen:
                    unresolved.append({"from": n["rel"], "target": ln["target"]})
                    seen.add(low)
                continue
            if tgt["rel"] == n["rel"]:
                continue
            edges.append({"from": n["rel"], "to": tgt["rel"]})
            degree[n["rel"]] = degree.get(n["rel"], 0) + 1
            degree[tgt["rel"]] = degree.get(tgt["rel"], 0) + 1

    notes = notes[:MAX_GRAPH_NOTES]
    edges = edges[:MAX_GRAPH_EDGES]
    linked = {e["from"] for e in edges} | {e["to"] for e in edges}
    orphans = [n["rel"] for n in notes if n["rel"] not in linked]
    hubs = sorted(degree.items(), key=lambda kv: -kv[1])[:10]

    lines = ["vault: %d note(s), %d link(s), %d broken" % (
                 len(notes), len(edges), len(unresolved)),
             "hubs:"]
    for rel, d in hubs:
        lines.append("  %-44s %d" % (rel, d))
    if orphans:
        lines.append("orphans (nothing links to them):")
        for rel in orphans[:20]:
            lines.append("  " + rel)
    for u in unresolved[:20]:
        lines.append("broken: %s -> [[%s]]" % (u["from"], u["target"]))
    return json.dumps({"ok": True, "notes": [n["rel"] for n in notes],
                       "edges": edges, "orphans": orphans,
                       "broken": unresolved, "hubs": hubs,
                       "text": "\n".join(lines)}, ensure_ascii=False)


def tool_write(a):
    name = a.get("note") or a.get("path")
    content = a.get("content")
    if not name:
        return _err("note is required",
                    hint="vault path, e.g. 'Studio/Obby grid'")
    if content is None:
        return _err("content is required", hint="the markdown body")
    rel = _norm(name)
    if rel is None:
        return _err("path is invalid",
                    hint="it must stay inside the vault", note=str(name))
    if not rel.lower().endswith(".md"):
        rel += ".md"
    mode = str(a.get("mode") or "create").lower()
    if mode not in ("create", "append", "overwrite", "prepend"):
        return _err("mode is invalid",
                    hint="create, append, prepend or overwrite")
    if mode in ("append", "overwrite", "prepend") and not os.path.isfile(
            os.path.join(ROOT, rel)):
        mode = "create"  # appending to nothing is just writing it

    abs_p = os.path.join(ROOT, rel)
    existed = os.path.isfile(abs_p)
    if mode == "create" and existed:
        return _err("note %r is not available" % os.path.basename(rel),
                    hint="mode=append to add to it, mode=overwrite to replace it",
                    chars=os.path.getsize(abs_p))
    try:
        os.makedirs(os.path.dirname(abs_p) or ROOT, exist_ok=True)
        body = str(content)
        if mode in ("append", "prepend"):
            with open(abs_p, "r", encoding="utf-8", errors="replace") as f:
                old = f.read()
            sep = "" if not old or old.endswith("\n") else "\n"
            body = (old + sep + body) if mode == "append" else (body + sep + old)
        tmp = abs_p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, abs_p)
    except OSError as e:
        return _err("could not write %s: %s" % (rel, e))

    return json.dumps({"ok": True, "note": rel, "mode": mode,
                       "created": not existed, "chars": len(body),
                       "text": "%s %s (%d chars)%s" % (
                           "wrote" if existed else "created", rel, len(body),
                           "" if existed else " - open Obsidian to see it")},
                      ensure_ascii=False)


DISPATCH = {
    "vault_search": tool_search,
    "vault_read": tool_read,
    "vault_list": tool_list,
    "vault_links": tool_links,
    "vault_graph": tool_graph,
    "vault_write": tool_write,
}

TOOLS = [
    {
        "name": "vault_search",
        "description": (
            "Search the shared markdown vault (the Obsidian notes the team and every "
            "agent write to). Returns matching note paths plus the exact lines that "
            "matched, so you can decide what to read. All space-separated query terms "
            "must appear in a note. Use it BEFORE building: earlier decisions, naming "
            "conventions and asset/ID lists live here. Cheap; safe to call often."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Words to find (all must match)."},
                "tag": {"type": "string", "description": "Only notes with this tag, e.g. 'systems'."},
                "folder": {"type": "string", "description": "Only notes under this folder."},
                "limit": {"type": "integer", "description": "Max notes returned. Default 25."},
                "lines_per_note": {"type": "integer",
                                   "description": "Matching lines shown per note. Default 3."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "vault_read",
        "description": (
            "Read one vault note, or one section of it. Reading a whole large note is "
            "expensive - pass section to get just that heading's text. Returns the "
            "markdown body, tags and frontmatter."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "note": {"type": "string",
                         "description": "Vault path or bare note name, e.g. 'Studio/System Map'."},
                "section": {"type": "string",
                            "description": "Heading to return instead of the whole note."},
                "max_chars": {"type": "integer", "description": "Body cap. Default 12000."},
            },
            "required": ["note"],
        },
    },
    {
        "name": "vault_list",
        "description": (
            "List vault notes as paths with timestamps, no bodies. Cheap way to see what "
            "knowledge already exists before searching."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "Limit to this folder."},
                "limit": {"type": "integer", "description": "Max notes. Default 200."},
            },
        },
    },
    {
        "name": "vault_links",
        "description": (
            "One note's [[wikilinks]]: what it points at, which notes point back at it, "
            "links to notes that do not exist yet (good candidates to write), and its "
            "tags. Use it to find the surrounding knowledge instead of guessing names."),
        "inputSchema": {
            "type": "object",
            "properties": {"note": {"type": "string", "description": "Vault path or note name."}},
            "required": ["note"],
        },
    },
    {
        "name": "vault_graph",
        "description": (
            "The whole vault as a link graph: note paths, edges, hubs (most connected), "
            "orphans and broken links. One call to understand the shape of the team's "
            "knowledge before planning a large piece of work."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "vault_write",
        "description": (
            "Create, append to, prepend to or overwrite a vault note (folders are created "
            "automatically). Write decisions, conventions, asset/ID inventories and "
            "handoffs here so another tab - or the human in Obsidian - inherits them. "
            "Link related notes with [[Double Brackets]] so the graph stays connected. "
            "mode=create fails if the note exists; appending is how you add a section."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "note": {"type": "string", "description": "Vault path, e.g. 'Studio/Obby grid'."},
                "content": {"type": "string", "description": "Markdown to write."},
                "mode": {"type": "string", "enum": ["create", "append", "prepend", "overwrite"],
                         "description": "Default create. append is the safe default for adding."},
            },
            "required": ["note", "content"],
        },
    },
]


# ── JSON-RPC ────────────────────────────────────────────────────────────────
def _send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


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
            "serverInfo": {"name": "zeroscript-vault", "version": VERSION},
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
        except Exception as e:
            payload = {"ok": False, "error": "internal error: %s" % e}
        _send({"jsonrpc": "2.0", "id": mid, "result": {
            "content": [{"type": "text", "text": payload.get("text")
                         or payload.get("error") or "no result"}],
            "isError": not payload.get("ok"),
        }})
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
                    _send({"jsonrpc": "2.0", "id": mid,
                           "error": {"code": -32603, "message": str(e)}})
                except Exception:
                    pass


if __name__ == "__main__":
    main()
