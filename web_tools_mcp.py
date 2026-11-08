#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""web_tools_mcp.py - read documentation pages the chat model cannot open.

Why this exists: several supported providers (notably Qwen and GLM) have no web
access inside a ZeroScript session, and the ones that do answer from a search
snippet rather than the page. Roblox API pages, luau-lsp release notes and
library READMEs are exactly where the correct names live, so "read this URL" is
a real capability gap, not a nicety.

web_read fetches a page and returns readable text. Modern docs sites render with
JavaScript, so an empty HTTP body falls back to headless Chrome (already on this
machine for the extension) using a throwaway profile - it never touches the
user's own browser session or cookies.

    config.json:  "web": { "command": "web_tools_mcp.py", "args": [] }

stdlib only; newline-delimited JSON-RPC 2.0 on stdin/stdout.
"""

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

VERSION = "1.0.0"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
HTTP_TIMEOUT = 20
BROWSER_TIMEOUT = 45
MAX_BYTES = 4 * 1024 * 1024
MAX_CHARS = 40000
CHROME_PATHS = [
    os.environ.get("ZS_CHROME"),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "google-chrome",
    "chromium",
    "chrome",
]

_REMOVABLE = re.compile(
    r"(?is)<(script|style|noscript|svg|template|iframe|canvas)\b[^>]*>.*?</\1>")
_COMMENTS = re.compile(r"(?s)<!--.*?-->")
_BLOCK = re.compile(
    r"(?i)</?(p|div|section|article|header|footer|li|tr|h[1-6]|br|pre|blockquote"
    r"|table|ul|ol|nav|main|aside|dd|dt|figure|figcaption)\b[^>]*>")
_TAG = re.compile(r"(?s)<[^>]+>")
_TITLE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")
_DESC = re.compile(
    r"(?is)<meta[^>]+name=[\"']description[\"'][^>]+content=[\"']([^\"']*)[\"']")


def _err(msg, **extra):
    out = {"ok": False, "error": msg}
    out.update(extra)
    return json.dumps(out, ensure_ascii=False)


def _chrome():
    for c in CHROME_PATHS:
        if not c:
            continue
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
        p = shutil.which(c)
        if p:
            return p
    return None


def _fetch_http(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.8",
        # No gzip: urllib does not decompress for us, and a gzip body would be
        # reported as an empty page.
        "Accept-Encoding": "identity",
    })
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        raw = r.read(MAX_BYTES)
        ctype = (r.headers.get("Content-Type") or "").lower()
        final = r.geturl() or url
    charset = "utf-8"
    m = re.search(r"charset=([\w-]+)", ctype)
    if m:
        charset = m.group(1)
    try:
        return raw.decode(charset, "replace"), final, ctype
    except LookupError:
        return raw.decode("utf-8", "replace"), final, ctype


def _fetch_browser(url):
    exe = _chrome()
    if not exe:
        return None, ("no Chrome/Chromium found - set ZS_CHROME to the binary, or the "
                      "page needs a browser this machine does not have")
    tmp = tempfile.mkdtemp(prefix="zs-web-")
    base = [exe, "--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage",
            "--hide-scrollbars", "--no-first-run", "--no-default-browser-check",
            "--user-data-dir=" + tmp, "--virtual-time-budget=10000", "--dump-dom"]
    for head in ("--headless=new", "--headless"):
        try:
            p = subprocess.run(base[:1] + [head] + base[1:] + [url],
                               capture_output=True, text=True,
                               timeout=BROWSER_TIMEOUT)
            if p.stdout and len(p.stdout.strip()) > 200:
                return p.stdout, None
        except subprocess.TimeoutExpired:
            return None, "the page took longer than %ss to render" % BROWSER_TIMEOUT
        except OSError as e:
            return None, "could not start the browser: %s" % e
    return None, "the browser returned an empty page"


def _readable(raw):
    title = ""
    m = _TITLE.search(raw)
    if m:
        title = html.unescape(_TAG.sub("", m.group(1))).strip()
    desc = ""
    d = _DESC.search(raw)
    if d:
        desc = html.unescape(d.group(1)).strip()
    text = _COMMENTS.sub(" ", raw)
    text = _REMOVABLE.sub(" ", text)
    text = _BLOCK.sub("\n", text)
    text = _TAG.sub(" ", text)
    text = html.unescape(text)
    lines, blank = [], 0
    for ln in text.splitlines():
        ln = re.sub(r"[ \t\r\f\v]+", " ", ln).strip()
        if not ln or set(ln) <= set("|-=_*·•"):
            blank += 1
            if blank > 1 and lines and lines[-1] != "":
                lines.append("")
            continue
        blank = 0
        lines.append(ln)
    out = "\n".join(lines).strip()
    out = re.sub(r"\n{3,}", "\n\n", out)
    return title, desc, out


def tool_read(a):
    url = str(a.get("url") or "").strip()
    if not url:
        return _err("pass url")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        cap = int(a.get("max_chars") or 12000)
    except (TypeError, ValueError):
        cap = 12000
    cap = max(500, min(cap, MAX_CHARS))
    mode = str(a.get("mode") or "auto").lower()
    if mode not in ("auto", "http", "browser"):
        mode = "auto"

    raw, final, why = "", url, None
    ctype = ""
    if mode in ("auto", "http"):
        try:
            raw, final, ctype = _fetch_http(url)
        except urllib.error.HTTPError as e:
            why = "HTTP %s from %s" % (e.code, url)
            if e.code in (403, 405, 429):
                mode = "auto"  # bot wall: a real browser may still get through
        except Exception as e:
            why = "request failed: %s" % e

    title, desc, text = _readable(raw) if raw else ("", "", "")
    if mode in ("auto", "browser") and (len(text) < 500 or mode == "browser"):
        raw_b, why_b = _fetch_browser(url)
        if raw_b:
            title_b, desc_b, text_b = _readable(raw_b)
            if len(text_b) > len(text):
                title, desc, text, why = title_b or title, desc_b or desc, text_b, None
        elif why is None:
            why = why_b

    if not text.strip():
        return _err(why or "the page returned no readable text (it may be an image, "
                           "a PDF or behind a login)", url=final)

    body = text[:cap]
    truncated = len(text) > len(body)
    head = "web_read: %s" % (title or "(no title)")
    meta = "%s | %s | %d chars%s" % (final, ctype or "html", len(text),
                                     " (truncated to %d)" % cap if truncated else "")
    return json.dumps({
        "ok": True, "url": final, "title": title, "description": desc,
        "chars": len(text), "truncated": truncated,
        "text": head + "\n" + meta + "\n\n" + body,
    }, ensure_ascii=False)


DISPATCH = {"web_read": tool_read}

TOOLS = [
    {
        "name": "web_read",
        "description": ("Fetch a web page and return its readable text (title + body). Use it "
                        "when you need the exact API name, symbol, option or release note from "
                        "a real page instead of guessing - Roblox docs, GitHub READMEs and "
                        "changelogs. It renders JavaScript-heavy pages through a headless "
                        "browser when the plain HTTP body is empty. Read-only; does not touch "
                        "the user's browser session. Prefer one page you actually need over "
                        "crawling."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Full http(s) URL."},
                "max_chars": {"type": "integer",
                              "description": "Text budget returned. Default 12000, max 40000."},
                "mode": {"type": "string", "enum": ["auto", "http", "browser"],
                         "description": "auto tries HTTP then the browser. Default auto."},
            },
            "required": ["url"],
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
            "serverInfo": {"name": "zeroscript-web", "version": VERSION},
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
                    _send({"jsonrpc": "2.0", "id": mid, "error": {
                        "code": -32603, "message": str(e)}})
                except Exception:
                    pass


if __name__ == "__main__":
    main()
