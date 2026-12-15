---
tags: [systems, backlog]
---

# Backlog

Source of truth is `zeroscript-free/TODO.md` in the repo; this note is the part
an agent needs before choosing work. Ordered by value, not by tool count.

## P0 — blocks real building

- **`apply_place`** — the push half of `export_place`, so a script edited in
  `place/src` can go back into Studio without a manual copy-paste.
- **Instance CRUD pack** — create/rename/reparent/delete/clone in one call
  instead of hand-writing `execute_luau` for each.
- **Attributes and tags pack** — read/write attributes and CollectionService
  tags, which is how most gameplay systems are wired.
- **Undo waypoints** — a named `ChangeHistoryService` marker before a bulk edit
  so a bad generation can be rolled back in one step.

## P1 — speed

- Split `playtest` into start / eval / stop so an agent can inspect mid-run.
- Continuous `logs` (tail console + client output without polling).
- `perf_check` — instance count, triangle count, script time, memory.
- Installable `scaffold` packs (obby, tycoon, round-based, sim).
- TestEZ runner beside the existing `run_tests`.

## P2 — later

Terrain, `ui_build`, viewport picking, UI diff, collision checks, place
lifecycle, DataStore peek, gated publish, audio, `get_selection`.

## Deliberately not doing

Native window control, free-form input injection, device emulation. Each one is
either unreachable from the bridge or turns a tool call into an unreliable UI
automation, and none of them are needed to build a game.

Related: [[Studio/System Map]] · [[Studio/Known Issues]]
