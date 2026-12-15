#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""luau_tools_mcp.py - lint, format and type-check Luau before a playtest.

Why this exists: the agent writes Luau into Studio through execute_luau /
multi_edit and only discovers it was wrong when the game is played. These three
CLIs close that loop in about a second, without a Studio round trip:

    selene     linter  - undefined globals, unused vars, shadowing, bad Roblox API use
    stylua     formatter - deterministic style, also proves the code PARSES
    luau-lsp   type check - needs Roblox API definitions (see below)

The scripts being checked usually live INSIDE the place, not on disk, so every
tool accepts `code` (a string, e.g. what script_read returned) as well as `path`.

Install once (Homebrew):
    brew install selene stylua luau-lsp

Type checking is skipped, with an explicit reason, until Roblox API definitions
exist. Drop a globalTypes.d.luau next to this file (or point ZS_LUAU_DEFS at one)
and `luau_check` starts running luau-lsp too. Without them selene's
std="roblox" still catches unknown globals and most API typos.

stdlib only; newline-delimited JSON-RPC 2.0 on stdin/stdout.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

VERSION = "1.1.0"
HERE = os.path.dirname(os.path.abspath(__file__))
# A place exported by studio_ops' export_place: src/ tree + sourcemap.json.
EXPORT_DIR = os.path.join(HERE, "place")

# The bridge inherits PATH from whatever shell launched it, which on macOS often
# lacks Homebrew for GUI-launched processes. Look there too before giving up.
EXTRA_PATH = [os.path.join(HERE, "bin"), "/opt/homebrew/bin", "/usr/local/bin",
              os.path.expanduser("~/.cargo/bin")]
MAX_CODE = 400000
RUN_TIMEOUT = 25

SELENE_TOML = 'std = "roblox"\n'
DEF_NAMES = ("globalTypes.d.luau", "globalTypes.d.lua")


# ── helpers ─────────────────────────────────────────────────────────────────
def _which(name):
    p = shutil.which(name)
    if p:
        return p
    for d in EXTRA_PATH:
        cand = os.path.join(d, name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _safe_name(name):
    """A bare file name for the scratch copy of the source.

    `name` is a LABEL, not a path: audit_place hands over a DataModel path such
    as "ServerScriptService/ShopService". Joining that straight into the temp
    dir made open() fail with ENOENT (no such subdirectory there), and the
    audit reported the script as unchecked - the whole place audited as "0
    scripts" while one was silently skipped.
    """
    base = os.path.basename(str(name or "").replace("\\", "/")) or "snippet.luau"
    return base if base.endswith((".lua", ".luau")) else base + ".luau"


def _run(argv, stdin_text=None, cwd=None):
    """(rc, stdout, stderr). Never raises: a missing CLI is a finding, not a crash."""
    try:
        p = subprocess.run(argv, input=stdin_text, capture_output=True, text=True,
                           timeout=RUN_TIMEOUT, cwd=cwd)
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired:
        return -9, "", "timed out after %ss" % RUN_TIMEOUT
    except OSError as e:
        return -1, "", str(e)


def _err(msg, **extra):
    out = {"ok": False, "error": msg}
    out.update(extra)
    return json.dumps(out, ensure_ascii=False)


def _ok(obj):
    obj["ok"] = True
    return json.dumps(obj, ensure_ascii=False)


def _line_col(text, offset):
    offset = max(0, min(offset, len(text)))
    line = text.count("\n", 0, offset) + 1
    col = offset - (text.rfind("\n", 0, offset) + 1) + 1
    return line, col


def _source(a):
    """Resolve `code` or `path` into (code, display_name, search_dir, error)."""
    code = a.get("code")
    path = str(a.get("path") or "").strip()
    if code is None and not path:
        return None, None, None, "pass `code` (the Luau source) or `path` (a .luau/.lua file)"
    if code is None:
        if not os.path.isfile(path):
            return None, None, None, "no such file: %s" % path
        try:
            with open(path, "r", encoding="utf-8") as f:
                code = f.read()
        except OSError as e:
            return None, None, None, "cannot read %s: %s" % (path, e)
        name = os.path.basename(path)
    else:
        code = str(code)
        name = os.path.basename(path) if path else "snippet.luau"
    if len(code) > MAX_CODE:
        return None, None, None, ("source is %d chars; the cap is %d - check one "
                                  "script at a time" % (len(code), MAX_CODE))
    if not code.strip():
        return None, None, None, "source is empty"
    search = os.path.dirname(os.path.abspath(path)) if path else HERE
    return code, name, search, None


def _defs(search):
    """Roblox API definitions for luau-lsp, or None."""
    env = os.environ.get("ZS_LUAU_DEFS")
    cands = [env] if env else []
    cands += [os.path.join(search, n) for n in DEF_NAMES]
    cands += [os.path.join(HERE, n) for n in DEF_NAMES]
    cands += [os.path.join(HERE, ".luau-lsp", n) for n in DEF_NAMES]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def _find_project(start):
    """Nearest ancestor directory holding an export's sourcemap.json."""
    if not start:
        return None
    d = os.path.abspath(start)
    if os.path.isfile(d):
        d = os.path.dirname(d)
    for _ in range(8):
        if os.path.isfile(os.path.join(d, "sourcemap.json")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def _project_cfg(search, name):
    """Walk up from the source looking for a real selene/stylua config."""
    d = search
    for _ in range(6):
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


# ── selene ──────────────────────────────────────────────────────────────────
_SELENE_LINE = re.compile(
    r"^(?P<file>[^:]+):(?P<line>\d+):(?P<col>\d+):\s*(?:\[(?P<code>[^\]]+)\])?\s*"
    r"(?P<sev>error|warning|advice)\s*\[(?P<code2>[^\]]+)\]:\s*(?P<msg>.*)$", re.I)


def _selene(code, name, search):
    exe = _which("selene")
    if not exe:
        return None, "selene is not installed (brew install selene)"
    cfg = _project_cfg(search, "selene.toml")
    tmp = tempfile.mkdtemp(prefix="zs-luau-")
    try:
        src = os.path.join(tmp, _safe_name(name))
        with open(src, "w", encoding="utf-8") as f:
            f.write(code)
        argv = [exe, "--display-style=json2", "--no-summary"]
        if cfg:
            argv += ["--config", cfg]
        else:
            argv += ["--config", os.path.join(tmp, "selene.toml")]
            with open(os.path.join(tmp, "selene.toml"), "w", encoding="utf-8") as f:
                f.write(SELENE_TOML)
        rc, out, err = _run(argv + [src], cwd=tmp)
        if rc != 0 and ("unexpected argument" in err or "invalid value" in err):
            argv.remove("--display-style=json2")  # older selene: text output
            rc, out, err = _run(argv + [src], cwd=tmp)
        if rc in (-1, -9):
            return None, "selene failed to run: %s" % (err or out)
        findings = _parse_selene(out, err, code)
        if not findings and rc not in (0, 1):
            # A config/std error must never be reported as "clean".
            return None, "selene could not check this: %s" % (err or out).strip()[:400]
        return findings, None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _parse_selene(out, err, code):
    findings = []

    def add(d):
        if not isinstance(d, dict):
            return
        sev = str(d.get("severity") or "warning").lower()
        label = d.get("primary_label") or {}
        span = label.get("span") or {}
        line, col = _line_col(code, int(span.get("start") or 0))
        findings.append({
            "tool": "selene", "severity": sev, "line": line, "col": col,
            "code": d.get("code") or "",
            "message": (d.get("message") or label.get("message") or "").strip(),
        })

    # selene's json2 style is JSONL: one diagnostic object per LINE (verified on
    # 0.32.0). Parsing the whole stdout as one document silently returned "clean"
    # for broken code, which is the worst possible failure mode.
    saw_json = False
    for ln in out.splitlines():
        ln = ln.strip()
        if not ln.startswith("{"):
            continue
        try:
            add(json.loads(ln))
            saw_json = True
        except ValueError:
            continue
    if saw_json:
        return findings

    # Other versions emit a single JSON array.
    try:
        data = json.loads(out.strip())
        for d in data if isinstance(data, list) else [data]:
            add(d)
        return findings
    except (ValueError, TypeError):
        pass
    for ln in (out + "\n" + err).splitlines():
        m = _SELENE_LINE.match(ln.strip())
        if not m:
            continue
        findings.append({
            "tool": "selene", "severity": m.group("sev").lower(),
            "line": int(m.group("line")), "col": int(m.group("col")),
            "code": m.group("code2") or "", "message": m.group("msg").strip(),
        })
    return findings


# ── luau-lsp ────────────────────────────────────────────────────────────────
_LSP_LINE = re.compile(
    r"^(?P<file>.+?)[\(:](?P<line>\d+)[,:](?P<col>\d+)\)?:\s*"
    r"(?:(?P<sev>Error|Warning|Information):\s*)?(?P<msg>.+)$")


def _lsp(code, name, search, project=None, real_path=None):
    """Type-check one file. With `project` (an export_place folder) luau-lsp gets
    the DataModel through sourcemap.json, so `game.ReplicatedStorage.X` resolves
    instead of being reported as a missing key on DataModel."""
    exe = _which("luau-lsp")
    if not exe:
        return None, ("luau-lsp is not installed - there is no Homebrew formula; download "
                      "luau-lsp-macos.zip from github.com/JohnnyMorganz/luau-lsp/releases "
                      "and put the binary at bin/luau-lsp next to this server")
    defs = _defs(search)
    if not defs:
        return None, ("no Roblox API definitions found - put globalTypes.d.luau next to "
                      "luau_tools_mcp.py or set ZS_LUAU_DEFS to enable type checking")
    tmp = tempfile.mkdtemp(prefix="zs-luau-")
    try:
        src = os.path.join(tmp, _safe_name(name))
        with open(src, "w", encoding="utf-8") as f:
            f.write(code)
        argv = [exe, "analyze", "--definitions=" + defs]
        cwd = tmp
        if project:
            smap = os.path.join(project, "sourcemap.json")
            if os.path.isfile(smap):
                argv.append("--sourcemap=" + smap)
            luarc = os.path.join(project, ".luaurc")
            if os.path.isfile(luarc):
                argv.append("--base-luaurc=" + luarc)
            cwd = project
        else:
            luarc = _project_cfg(search, ".luaurc")
            if luarc:
                argv.append("--base-luaurc=" + luarc)
        # Analyzing the real file (not a temp copy) is what lets `script.Parent`
        # and relative requires resolve against the sourcemap.
        argv.append(real_path or src)
        rc, out, err = _run(argv, cwd=cwd)
        if rc == -1 or rc == -9:
            return None, "luau-lsp failed to run: %s" % (err or out)
        findings = []
        for ln in (out + "\n" + err).splitlines():
            m = _LSP_LINE.match(ln.strip())
            if not m:
                continue
            findings.append({
                "tool": "luau-lsp",
                "severity": (m.group("sev") or "Error").lower(),
                "line": int(m.group("line")), "col": int(m.group("col")),
                "code": "", "message": m.group("msg").strip(),
            })
        return findings, None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── what the checker cannot see ─────────────────────────────────────────────
# luau-lsp checks one file at a time with no sourcemap, so it cannot know that
# game.ReplicatedStorage.Shared.Config.GameConfig is a ModuleScript, and it gets
# no DataModel tree, so script.Parent.Foo looks like a typo. It reports those,
# then repeats the failure at every read through them. None of it is a defect --
# the file runs. Counting them as errors made the verdict say "ERRORS - do not
# playtest yet" on working code (measured: 266 of 372 findings on one place, and
# an 86-line free model came back with 13 "errors" that were all this), which
# sends the agent off "fixing" code that was never wrong.
_UNRESOLVED_ALWAYS = (
    re.compile(r"Unknown require"),
    # Child/field access on an Instance: the checker gets no DataModel tree, so
    # script.Parent.Foo, FindFirstChild(...).Position and game.Debris all "fail"
    # while working perfectly at runtime.
    re.compile(r"not found in external type '(Instance|LuaSourceContainer|DataModel|ReplicatedStorage)'"),
    # A real Roblox member the definitions file we ship is missing.
    re.compile(r"Key 'PlayerGui' not found in external type 'Player'"),
    re.compile(r"Unknown type 'Promise\.TypedPromise'"),
)
# Real risks and lsp opinions that must stay visible but must never block a run:
# nil-possible Instances are the normal Roblox idiom (script.Parent), and a
# deprecated call still works.
_ADVISORY = (
    re.compile(r"Value of type 'Instance\?' could be nil"),
    re.compile(r"DeprecatedApi|is deprecated"),
    # luau-lsp raises its own style lints as errors. Dead locals, same-line
    # statements and implicit returns do not stop a game from running, so they
    # must not turn a playtest into "blocked". Real TypeError:s stay errors.
    re.compile(r"^(LocalUnused|FunctionUnused|ImportUnused|Shadowing|SameLineStatement"
               r"|ImplicitReturn|ComparisonPrecedence|MultipleStatements|UnreachableCode"
               r"|ForRange|UnbalancedAssignment)\b"),
)


def classify(findings):
    """Mark each finding: did the checker actually see the code it is judging?

    Two adjustments, both measured on a real place:
      * `unresolved` = a module path / DataModel / definitions gap, not a defect.
        Callers must keep these out of the pass/fail decision.
      * advisory errors (nil-possible Instance, deprecated API) are demoted to
        warnings so "ERRORS - do not playtest yet" only ever means real errors.
    """
    out = []
    for f in findings:
        g = dict(f)
        msg = g.get("message") or ""
        g["unresolved"] = any(p.search(msg) for p in _UNRESOLVED_ALWAYS)
        if (not g["unresolved"] and g.get("severity") == "error"
                and any(p.search(msg) for p in _ADVISORY)):
            g["severity"] = "warning"
            g["advisory"] = True
        out.append(g)
    return out


# ── tools ───────────────────────────────────────────────────────────────────
_SEV_ORDER = {"error": 0, "warning": 1, "advice": 2, "information": 3}


def tool_check(a):
    code, auto_name, search, bad = _source(a)
    if bad:
        return _err(bad)
    name = str(a.get("name") or auto_name)
    # Sourcemap: explicit, or the nearest export, or place/ next to this server.
    project = str(a.get("project") or "").strip() or None
    if not project:
        path = str(a.get("path") or "").strip()
        project = _find_project(os.path.dirname(os.path.abspath(path)) if path else None)
    if not project and os.path.isfile(os.path.join(EXPORT_DIR, "sourcemap.json")):
        project = EXPORT_DIR
    real_path = None
    path = str(a.get("path") or "").strip()
    if project and path and os.path.isfile(path):
        ap = os.path.abspath(path)
        if ap.startswith(os.path.abspath(project) + os.sep):
            real_path = ap
    findings, skipped = [], []

    sel, why = _selene(code, name, search)
    if why:
        skipped.append({"tool": "selene", "why": why})
    else:
        findings += sel or []

    lsp, why = _lsp(code, str(name), search, project=project, real_path=real_path)
    if why:
        skipped.append({"tool": "luau-lsp", "why": why})
    else:
        findings += lsp or []

    findings.sort(key=lambda f: (f["line"], f["col"]))
    findings = classify(findings)
    errors = [f for f in findings if f["severity"] == "error" and not f["unresolved"]]
    warns = [f for f in findings if f["severity"] == "warning" and not f["unresolved"]]
    style = [f for f in findings if not f["unresolved"]
             and f["severity"] not in ("error", "warning")]
    unresolved = [f for f in findings if f["unresolved"]]

    if errors:
        verdict = "ERRORS - do not playtest yet"
    elif warns:
        verdict = "warnings only - safe to run, but fix the cheap ones"
    elif unresolved:
        verdict = "clean - only unresolved references (not defects)"
    else:
        verdict = "clean"

    counts = "%d line(s), %d error(s), %d warning(s)" % (
        code.count("\n") + 1, len(errors), len(warns))
    if style:
        counts += ", %d style" % len(style)
    if unresolved:
        counts += ", %d unresolved (not counted)" % len(unresolved)
    lines = ["luau_check: %s" % verdict, counts]
    if project:
        lines.append("sourcemap: %s  (game.* and requires resolve)"
                     % os.path.relpath(os.path.join(project, "sourcemap.json"), HERE))
    for f in findings[:60]:
        tag = "UNRES" if f["unresolved"] else f["severity"].upper()[:5]
        lines.append("  %-5s %-9s line %d:%d  %-22s %s" % (
            tag, f["tool"], f["line"], f["col"],
            (f["code"] or "-")[:22], f["message"][:220]))
    if len(findings) > 60:
        lines.append("  ... %d more (fix these first)" % (len(findings) - 60))
    for s in skipped:
        lines.append("  skipped %s: %s" % (s["tool"], s["why"]))
    if errors:
        lines.append("HINT: fix the errors, call luau_check again, then playtest.")
    elif warns:
        lines.append("HINT: warnings are usually real (unused var, shadowing, unknown "
                     "global). Fix them before adding more code on top.")
    if unresolved:
        lines.append("NOTE: UNRES lines are module paths / API members the checker cannot "
                     "see (no sourcemap). They are NOT defects - do not 'fix' them and do "
                     "not block a playtest on them.")
    return json.dumps({"ok": not errors, "verdict": verdict, "text": "\n".join(lines),
                       "findings": findings, "unresolved": len(unresolved),
                       "sourcemap": project, "skipped": skipped},
                      ensure_ascii=False)


def tool_format(a):
    code, auto_name, search, bad = _source(a)
    if bad:
        return _err(bad)
    exe = _which("stylua")
    if not exe:
        return _err("stylua is not installed (brew install stylua)")
    name = str(a.get("name") or auto_name)
    if not name.endswith((".lua", ".luau")):
        name += ".luau"

    argv = [exe, "--stdin-filepath", name, "-"]
    if a.get("indent") in ("tabs", "spaces"):
        argv[1:1] = ["--indent-type", a["indent"]]
    try:
        width = int(a.get("column_width") or 0)
        if width >= 60:
            argv[1:1] = ["--column-width", str(width)]
    except (TypeError, ValueError):
        pass
    cfg = _project_cfg(search, ".stylua.toml") or _project_cfg(search, "stylua.toml")
    if cfg:
        argv[1:1] = ["--config-path", cfg]

    rc, out, err = _run(argv, stdin_text=code, cwd=search)
    if rc != 0 or not out.strip():
        msg = (err or out).strip() or "stylua exited %d" % rc
        return json.dumps({
            "ok": False, "error": "StyLua could not format this - it usually means a "
                                  "syntax error: " + msg[:600],
        }, ensure_ascii=False)

    unchanged = out == code
    wrote = None
    path = str(a.get("path") or "").strip()
    if a.get("write") and path:
        if not path.endswith((".lua", ".luau")):
            return _err("refusing to write: path must end in .lua or .luau")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(out)
            wrote = path
        except OSError as e:
            return _err("formatted, but could not write %s: %s" % (path, e), formatted=out)

    return _ok({
        "changed": not unchanged,
        "wrote": wrote,
        "formatted": out,
        "note": ("identical to the input" if unchanged else
                 "re-indented/re-spaced only - StyLua never changes behaviour"),
    })


def tool_status(a):
    rows = {}
    for b in ("selene", "stylua", "luau-lsp"):
        p = _which(b)
        ver = None
        if p:
            rc, out, err = _run([p, "--version"], )
            ver = (out or err).strip().splitlines()[0][:80] if (out or err) else "?"
        rows[b] = {"installed": bool(p), "path": p, "version": ver}
    defs = _defs(HERE)
    project = _find_project(HERE) or (
        EXPORT_DIR if os.path.isfile(os.path.join(EXPORT_DIR, "sourcemap.json")) else None)
    return _ok({
        "binaries": rows,
        "sourcemap": project,
        "sourcemap_note": ("luau_check resolves requires and game.* through the exported "
                           "place; re-run export_place after changing scripts" if project
                           else "no export found - every cross-file reference is reported as "
                                "UNRES. Run export_place (studio server) to fix that"),
        "definitions": defs or None,
        "selene_config": _project_cfg(HERE, "selene.toml"),
        "stylua_config": (_project_cfg(HERE, ".stylua.toml")
                           or _project_cfg(HERE, "stylua.toml")),
        "modes": ("luau_check runs selene always; luau-lsp runs only when definitions "
                  "exist. luau_format needs only stylua."),
        "hint": ("Missing pieces: brew install selene stylua. luau-lsp has no formula - "
                 "drop the release binary at bin/luau-lsp. Type checking also needs "
                 "globalTypes.d.luau next to this server (or ZS_LUAU_DEFS); until then "
                 "every luau_check result says so and only linting runs."),
    })


DISPATCH = {"luau_check": tool_check, "luau_format": tool_format,
            "luau_status": tool_status}

TOOLS = [
    {
        "name": "luau_check",
        "description": ("Lint (and type-check, when Roblox definitions exist) Luau BEFORE "
                        "you playtest it. Catches undefined globals, typos in API names, "
                        "unused/shadowed variables, bad Roblox calls. Pass the exact source "
                        "you are about to run - the `code` you would give execute_luau, or "
                        "the full file content you are about to write with multi_edit. "
                        "Returns a verdict plus line:col findings. ok=false only for real "
                        "code errors; lines tagged UNRES are module-path/definition gaps "
                        "(the checker cannot see across files) and must not be 'fixed' or "
                        "treated as blocking."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "The Luau source to check."},
                "path": {"type": "string", "description": "A .luau/.lua file to check instead of `code`. A file inside the exported place resolves requires and game.*."},
                "name": {"type": "string", "description": "File name used in diagnostics (e.g. ShopServer.luau). Optional."},
                "project": {"type": "string", "description": "Export folder to resolve modules through. Default: the nearest sourcemap.json, then place/."},
            },
        },
    },
    {
        "name": "luau_format",
        "description": ("Format Luau with StyLua and get the exact text back, so every script "
                        "you write shares one style. Also a fast syntax check: if the code "
                        "does not parse, this fails with the reason. Does NOT change "
                        "behaviour, only spacing/indentation. Do not reformat a file you were "
                        "not asked to touch."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "The Luau source to format."},
                "path": {"type": "string", "description": "A .luau/.lua file to format instead of `code`."},
                "write": {"type": "boolean", "description": "With `path`: write the result back to disk. Default false."},
                "indent": {"type": "string", "enum": ["tabs", "spaces"], "description": "Override indentation."},
                "column_width": {"type": "integer", "description": "Override the wrap width (StyLua default 120)."},
            },
        },
    },
    {
        "name": "luau_status",
        "description": ("Are selene / stylua / luau-lsp installed, which versions, and is a "
                        "Roblox definitions file available? Call this once if luau_check "
                        "reports a skipped tool, instead of guessing."),
        "inputSchema": {"type": "object", "properties": {}},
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
            "serverInfo": {"name": "zeroscript-luau-tools", "version": VERSION},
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
        except Exception as e:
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
