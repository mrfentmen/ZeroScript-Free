#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""task_queue_mcp.py - one shared task board for several ZeroScript agent tabs.

Why this exists: the bridge already multiplexes any number of browser tabs onto
one Roblox Studio, but the tabs cannot talk to each other. Two agents told to
"build the obby" will both build it, or silently overwrite each other, because
neither can see what the other is doing. This server gives them ONE small,
atomic place to coordinate: post work, claim it, do it, complete it, leave notes.

It is a plain MCP stdio server - newline-delimited JSON-RPC 2.0 on stdin/stdout,
standard library only, no install step. Add it to config.json beside "roblox":

    "tasks": { "command": "task_queue_mcp.py", "args": [] }

The bridge holds a single pipe per server and serialises calls on it, so every
read-modify-write below is atomic with respect to the other tabs.

State lives in task_queue.json next to this file (override with
ZS_TASK_QUEUE_FILE). A claim expires after ZS_TASK_TTL_MIN minutes (default 45)
so a tab that is closed mid-task cannot deadlock the board forever.
"""

import json
import os
import sys
import threading
import time

VERSION = "1.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.environ.get("ZS_TASK_QUEUE_FILE") or os.path.join(HERE, "task_queue.json")
try:
    CLAIM_TTL_MIN = float(os.environ.get("ZS_TASK_TTL_MIN") or 45)
except ValueError:
    CLAIM_TTL_MIN = 45.0
MAX_TASKS = 300
MAX_NOTES = 400

_lock = threading.Lock()


# ── state ───────────────────────────────────────────────────────────────────
def _now():
    return time.time()


def _iso(ts=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts if ts else _now()))


def _clip(value, n):
    return str("" if value is None else value).strip()[:n]


def _state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError("state is not an object")
    except (OSError, ValueError):
        d = {}
    d.setdefault("next_task", 1)
    d.setdefault("next_note", 1)
    if not isinstance(d.get("tasks"), list):
        d["tasks"] = []
    if not isinstance(d.get("notes"), list):
        d["notes"] = []
    return d


def _save(d):
    """Atomic write: a crash mid-write must never truncate the board."""
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, STATE_PATH)


def _note(d, agent, text, task_id=None):
    nid = d["next_note"]
    d["next_note"] = nid + 1
    d["notes"].append({"id": nid, "at": _iso(), "agent": _clip(agent, 60) or "system",
                       "task_id": task_id, "text": _clip(text, 1200)})
    if len(d["notes"]) > MAX_NOTES:
        del d["notes"][: len(d["notes"]) - MAX_NOTES]
    return nid


def _sweep(d):
    """Return expired claims to the pool so a closed tab cannot deadlock us."""
    ttl = max(CLAIM_TTL_MIN, 0) * 60.0
    now = _now()
    for t in d["tasks"]:
        if t.get("status") != "claimed":
            continue
        ts = t.get("claimed_ts") or 0
        if not ts or now - ts > ttl:
            who = t.get("claimed_by") or "unknown"
            t["status"] = "open"
            t["claimed_by"] = None
            t["claimed_ts"] = None
            t["claimed_at"] = None
            _note(d, "system",
                  "claim by %s expired after %.0f min - task #%s is open again"
                  % (who, ttl / 60.0, t.get("id")), t.get("id"))


def _counts(d):
    out = {"open": 0, "claimed": 0, "done": 0}
    for t in d["tasks"]:
        s = t.get("status")
        if s in out:
            out[s] += 1
    return out


def _find(d, task_id):
    for t in d["tasks"]:
        if t.get("id") == task_id:
            return t
    return None


def _public(t):
    keys = ("id", "title", "detail", "role", "priority", "status", "created_by",
            "created_at", "claimed_by", "claimed_at", "result", "completed_at")
    return {k: t.get(k) for k in keys if t.get(k) not in (None, "")}


def _ok(obj):
    obj["ok"] = True
    return json.dumps(obj)


def _err(msg, **extra):
    out = {"ok": False, "error": msg}
    out.update(extra)
    return json.dumps(out)


def _int(value, default=None, lo=None, hi=None):
    if value in (None, ""):
        return default, None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None, "must be a number"
    if lo is not None and n < lo:
        n = lo
    if hi is not None and n > hi:
        n = hi
    return n, None


# ── tools ───────────────────────────────────────────────────────────────────
def tool_post_task(a):
    title = _clip(a.get("title"), 300)
    if not title:
        return _err("title is required")
    role = _clip(a.get("role"), 40).lower()
    prio = _clip(a.get("priority"), 10).lower()
    if prio not in ("low", "normal", "high"):
        prio = "normal"
    with _lock:
        d = _state()
        _sweep(d)
        tid = d["next_task"]
        d["next_task"] = tid + 1
        task = {
            "id": tid, "title": title, "detail": _clip(a.get("detail"), 4000),
            "role": role, "priority": prio,
            "created_by": _clip(a.get("created_by"), 60) or "unknown",
            "created_at": _iso(), "created_ts": _now(),
            "status": "open", "claimed_by": None, "claimed_at": None,
            "claimed_ts": None, "result": None, "completed_at": None,
        }
        d["tasks"].append(task)
        if len(d["tasks"]) > MAX_TASKS:
            # Drop the oldest FINISHED task only - never unclaimed work.
            for i, t in enumerate(d["tasks"]):
                if t.get("status") == "done":
                    del d["tasks"][i]
                    break
        _note(d, task["created_by"], "posted task #%d: %s" % (tid, title), tid)
        _save(d)
    return _ok({"task": _public(task), "counts": _counts(d),
                "hint": "Another agent can now claim it with team_claim_task."})


def tool_claim_task(a):
    agent = _clip(a.get("agent"), 60)
    if not agent:
        return _err('agent is required - pass the name you were given, e.g. "builder"')
    role = _clip(a.get("role"), 40).lower()
    want_id, bad = _int(a.get("task_id"))
    if bad:
        return _err("task_id " + bad)
    with _lock:
        d = _state()
        _sweep(d)
        target = None
        if want_id is not None:
            target = _find(d, want_id)
            if target is None:
                return _err("there is no task #%d" % want_id, counts=_counts(d))
            if target.get("status") == "claimed":
                return _err("task #%d is already claimed by %s"
                            % (want_id, target.get("claimed_by") or "someone"),
                            task=_public(target), counts=_counts(d))
            if target.get("status") == "done":
                return _err("task #%d is already done" % want_id,
                            task=_public(target), counts=_counts(d))
        else:
            rank = {"high": 0, "normal": 1, "low": 2}
            cands = [t for t in d["tasks"] if t.get("status") == "open" and
                     (not role or (t.get("role") or "").lower() in ("", role))]
            cands.sort(key=lambda t: (rank.get(t.get("priority"), 1), t.get("id") or 0))
            target = cands[0] if cands else None
            if target is None:
                return _ok({"task": None, "counts": _counts(d),
                            "hint": ("Nothing open for role '%s'. Post work with "
                                     "team_post_task, or claim with a different role."
                                     % role) if role else
                                    "The board has no open task. Post one with team_post_task."})
        target["status"] = "claimed"
        target["claimed_by"] = agent
        target["claimed_at"] = _iso()
        target["claimed_ts"] = _now()
        _note(d, agent, "claimed task #%d" % target["id"], target["id"])
        _save(d)
    return _ok({"task": _public(target), "counts": _counts(d),
                "hint": "You own this task now. Do the work, then call "
                        "team_complete_task with its id. If you cannot finish it, "
                        "call team_release_task so someone else can."})


def tool_complete_task(a):
    agent = _clip(a.get("agent"), 60)
    if not agent:
        return _err('agent is required - pass the name you were given')
    tid, bad = _int(a.get("task_id"))
    if bad or tid is None:
        return _err("task_id is required and must be a number")
    with _lock:
        d = _state()
        _sweep(d)
        t = _find(d, tid)
        if t is None:
            return _err("there is no task #%d" % tid, counts=_counts(d))
        if t.get("status") == "done":
            return _err("task #%d is already done%s"
                        % (tid, (" by " + t["claimed_by"]) if t.get("claimed_by") else ""),
                        task=_public(t))
        owner = t.get("claimed_by")
        if owner and owner != agent:
            return _err("task #%d is claimed by %s, not %s - do not do other agents' "
                        "work; ask them to release it if it is abandoned"
                        % (tid, owner, agent), task=_public(t))
        t["status"] = "done"
        t["claimed_by"] = t.get("claimed_by") or agent
        t["result"] = _clip(a.get("result") or a.get("summary"), 4000)
        t["completed_at"] = _iso()
        _note(d, agent, "completed task #%d%s"
              % (tid, (": " + t["result"][:200]) if t["result"] else ""), tid)
        _save(d)
    return _ok({"task": _public(t), "counts": _counts(d),
                "hint": "Claim the next one with team_claim_task when you are ready."})


def tool_release_task(a):
    agent = _clip(a.get("agent"), 60)
    if not agent:
        return _err('agent is required - pass the name you were given')
    tid, bad = _int(a.get("task_id"))
    if bad or tid is None:
        return _err("task_id is required and must be a number")
    with _lock:
        d = _state()
        _sweep(d)
        t = _find(d, tid)
        if t is None:
            return _err("there is no task #%d" % tid)
        if t.get("status") != "claimed":
            return _err("task #%d is %s, not claimed" % (tid, t.get("status")),
                        task=_public(t))
        if (t.get("claimed_by") or "") != agent:
            return _err("task #%d belongs to %s, not %s"
                        % (tid, t.get("claimed_by") or "nobody", agent), task=_public(t))
        reason = _clip(a.get("reason"), 300)
        t["status"] = "open"
        t["claimed_by"] = None
        t["claimed_at"] = None
        t["claimed_ts"] = None
        _note(d, agent, "released task #%d%s" % (tid, (": " + reason) if reason else ""), tid)
        _save(d)
    return _ok({"task": _public(t), "counts": _counts(d),
                "hint": "It is open again for any agent."})


def tool_list_tasks(a):
    status = _clip(a.get("status"), 10).lower() or "all"
    limit, _ = _int(a.get("limit"), 40, 1, 200)
    with _lock:
        d = _state()
        _sweep(d)
        _save(d)  # persist anything the sweep changed
        items = d["tasks"]
        if status in ("open", "claimed", "done"):
            items = [t for t in items if t.get("status") == status]
        items = items[-limit:]
        out = [_public(t) for t in items]
        counts = _counts(d)
    return _ok({"counts": counts, "returned": len(out), "tasks": out,
                "hint": "Open tasks are unowned. Use team_claim_task before editing "
                        "the place; never work on a task another agent claimed."})


def tool_post_note(a):
    agent = _clip(a.get("agent"), 60)
    text = _clip(a.get("text"), 1200)
    if not agent:
        return _err('agent is required - pass the name you were given')
    if not text:
        return _err("text is required")
    tid, _ = _int(a.get("task_id"))
    with _lock:
        d = _state()
        nid = _note(d, agent, text, tid)
        _save(d)
    return _ok({"note_id": nid,
                "hint": "Notes are the only way to tell the other tabs something. "
                        "Post one when you finish something a reviewer should know about."})


def tool_read_notes(a):
    limit, _ = _int(a.get("limit"), 30, 1, 200)
    since, _ = _int(a.get("since_id"), 0, 0, None)
    tid, _ = _int(a.get("task_id"))
    with _lock:
        d = _state()
        items = [n for n in d["notes"] if (n.get("id") or 0) > (since or 0)]
        if tid is not None:
            items = [n for n in items if n.get("task_id") == tid]
        items = items[-limit:]
    return _ok({"count": len(items), "notes": items})


DISPATCH = {
    "team_post_task": tool_post_task,
    "team_claim_task": tool_claim_task,
    "team_complete_task": tool_complete_task,
    "team_release_task": tool_release_task,
    "team_list_tasks": tool_list_tasks,
    "team_post_note": tool_post_note,
    "team_read_notes": tool_read_notes,
}

_AGENT_DESC = ("Your agent name, e.g. \"builder\" or \"reviewer\". Always the same "
               "value for a whole session - it is how ownership is tracked.")

TOOLS = [
    {
        "name": "team_post_task",
        "description": ("Put one unit of work on the SHARED board so another agent tab "
                        "can pick it up. Use this instead of doing work that is not yours, "
                        "and instead of telling the user to relay messages between tabs. "
                        "Keep each task small enough to finish and verify in one go "
                        "(one script, one system, one bug)."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short imperative title, e.g. \"Add a spawn pad to the obby\"."},
                "detail": {"type": "string", "description": "What 'done' means: files/instances to touch, expected behaviour, how to verify."},
                "role": {"type": "string", "description": "Only an agent claiming this role may take it (e.g. builder, reviewer, playtester). Omit for anyone."},
                "priority": {"type": "string", "enum": ["low", "normal", "high"], "description": "Claim order, highest first. Default normal."},
                "created_by": {"type": "string", "description": _AGENT_DESC},
            },
            "required": ["title"],
        },
    },
    {
        "name": "team_claim_task",
        "description": ("Atomically take the next open task (highest priority first) or one "
                        "specific task id, and become its owner. Call this BEFORE editing "
                        "anything in Studio. If it returns task=null there is no work for you "
                        "and you should stop rather than invent some."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": _AGENT_DESC},
                "role": {"type": "string", "description": "Only consider tasks whose role matches this. Omit to accept any."},
                "task_id": {"type": "integer", "description": "Claim this exact task instead of the next open one."},
            },
            "required": ["agent"],
        },
    },
    {
        "name": "team_complete_task",
        "description": ("Mark a task you own as done, with a short result the other tabs can "
                        "read. Only the owning agent may complete it. Always call this when "
                        "the work is actually finished and verified in Studio - a task left "
                        "claimed blocks the board until its claim expires."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": _AGENT_DESC},
                "task_id": {"type": "integer", "description": "The task you claimed."},
                "result": {"type": "string", "description": "What you changed and how you verified it (instance paths, script names, test output)."},
            },
            "required": ["agent", "task_id"],
        },
    },
    {
        "name": "team_release_task",
        "description": ("Give a task you claimed back to the board because you cannot finish "
                        "it (blocked, wrong role, out of scope, Studio error you cannot fix). "
                        "Releasing is correct behaviour; leaving it claimed is not."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": _AGENT_DESC},
                "task_id": {"type": "integer", "description": "The task you claimed."},
                "reason": {"type": "string", "description": "Why you are handing it back."},
            },
            "required": ["agent", "task_id"],
        },
    },
    {
        "name": "team_list_tasks",
        "description": ("Read the shared board: every task with its status, owner and result, "
                        "plus open/claimed/done counts. Call this first in a session to see "
                        "what exists before posting duplicates."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["all", "open", "claimed", "done"], "description": "Filter by status. Default all."},
                "limit": {"type": "integer", "description": "Max tasks to return, newest last. Default 40."},
            },
        },
    },
    {
        "name": "team_post_note",
        "description": ("Leave a message for the other agent tabs on the shared log: what you "
                        "changed, what you found, what they must not touch. Notes are the only "
                        "channel between tabs."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": _AGENT_DESC},
                "text": {"type": "string", "description": "The note. Be specific: instance paths, script names, decisions."},
                "task_id": {"type": "integer", "description": "Attach the note to a task, if it is about one."},
            },
            "required": ["agent", "text"],
        },
    },
    {
        "name": "team_read_notes",
        "description": ("Read the shared log, oldest first in the returned window. Use it to "
                        "see what the other tabs did since your last turn."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "How many of the newest notes. Default 30."},
                "since_id": {"type": "integer", "description": "Only notes after this id - pass the highest id you have already read."},
                "task_id": {"type": "integer", "description": "Only notes about this task."},
            },
        },
    },
]


# ── JSON-RPC ────────────────────────────────────────────────────────────────
def _send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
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
            "serverInfo": {"name": "zeroscript-task-queue", "version": VERSION},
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
            text = fn(args)
            _send({"jsonrpc": "2.0", "id": mid, "result": _text(text)})
        except Exception as e:  # never kill the server over one bad call
            _send({"jsonrpc": "2.0", "id": mid,
                   "result": _text("ERROR in %s: %s" % (name, e), True)})
        return
    if mid is not None:
        _send({"jsonrpc": "2.0", "id": mid,
               "error": {"code": -32601, "message": "method not found: %s" % method}})


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # Python 3.7+
    except Exception:
        pass
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue  # stray non-JSON on stdin: ignore rather than die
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
