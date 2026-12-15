# Backlog — what other Roblox MCPs ship that we don't

Derived from a tool-by-tool comparison against Roblox's built-in StudioMCP, `forgestudioapp/robloxstudio-mcp` (51 tools), `EL4CTEO/rbx-studio-mcp` (35) and `Meganugger/roblox-studio-mcp` (68), on 2026-11-08. Our live surface at that time: 57 tools (36 inherited from Roblox's server + 21 of ours).

Ordering is by value to a browser-driven agent, not by their tool count.

## P0 — closes a loop we already advertise

- [ ] **`apply_place` — the push half of `export_place`.**
  Read `place/src`, diff against the export manifest, write changes back to Studio, wrap the whole batch in one `ChangeHistoryService` waypoint, refuse files edited on both sides, handle rename/delete. Today the export is one-way: editing `place/src/...` changes nothing in the game, which makes "git diff / git checkout undo" a half-truth.
  *Reference: `sync pull/push/watch` in EL4CTEO.*

- [ ] **Instance CRUD pack** — `instance_create`, `instance_modify`, `instance_delete`, `instance_reparent`, `instance_bulk`, `property_get`/`property_set`.
  Everything is reachable through `execute_luau`, but each is a hand-written script and the model gets property types subtly wrong. ~20 of forge's 51 tools collapse into these six.
  *Reference: forge's Instance Management (8) + Properties (5).*

- [ ] **`attributes` / `tags` pack** — get/set/delete attribute, add/remove tag, `get_tagged` (CollectionService).
  No Studio-side way to read attributes today without an inspect + Luau call.
  *Reference: forge (8 tools).*

- [ ] **Undo waypoints on every mutation.** `ChangeHistoryService:TryBeginRecording/FinishRecording` around each agent action so a 20-part build is one Ctrl+Z.
  *Reference: forge, Meganugger.*

## P1 — makes gameplay testable

- [ ] **Split `playtest` into `playtest_start` / `playtest_eval` (server|client) / `playtest_stop`.**
  Today's `playtest` is one-shot: start → wait N → screenshot → always stop. It answers "did it crash", not "walk to the shop and buy something". Keep the current behaviour as `playtest_smoke`.
  *Reference: Meganugger multi-peer eval, EL4CTEO `target="client"`.*

- [ ] **`logs` — continuous console capture with filters** (message type, source, Luau stack traces, since-timestamp) instead of a single tail.

- [ ] **`perf_check`** — `Stats` memory, physics FPS, frame time, part count, plus a `debug.profilebegin` sample. Answers "why is it laggy" without a MicroProfiler UI.
  *Reference: EL4CTEO `performance op=microprofile`.*

- [ ] **`scaffold`** — turn the skill library into installable code packs (shop, DataStore profile, round system, leaderboard, remotes), one idempotent call each. Our `skills/` is prose playbooks, not drop-in code.
  *Reference: Meganugger's 13 production scaffolds.*

- [ ] **TestEZ / Jest-Lua aware runner.** `run_tests` currently pcalls returned functions — a smoke harness, not a real test framework. Needs discovery of `*.spec.luau`, `expect()` support and a pass/fail tree.

## P2 — convenience, lower urgency

- [ ] **Terrain wrappers** — fill block, fill sphere, clear region, list materials.
- [ ] **`ui_build`** — declarative UI tree → instances with correct UDim2, since models are bad at layout maths.
  *Reference: forge `create_ui`.*
- [ ] **`viewport`** — pick what is under a screen coordinate, UI snapshot + compare (visual regression).
  *Reference: EL4CTEO `viewport op=pick/uisnap`, `handles`.*
- [ ] **`collision`** — raycast/blockcast/spherecast queries and "what did this part hit".
- [ ] **Place lifecycle** — `create_place` from template (baseplate/flat/empty), `open_place`, `list_places`, `save_project`.
  *Reference: Meganugger v3.0.0 native layer.*
- [ ] **Datastore peek** — read a key/scope from Studio edit mode with API access on.
  *Reference: EL4CTEO `datastore target=live`.*
- [ ] **`publish`** — upload a place version, universe info, restart servers, MessagingService. Must be opt-in behind a flag and default to `Saved` (not `Published`). Partly reachable today through Roblox's `open_cloud_invoke`, but raw.
- [ ] **Audio tools** — insert/play/stop sounds, list audio assets.
- [ ] **`get_selection`** — build around what the user has selected in Studio.
- [ ] **Cursor/selection highlights** — show the agent's target in the viewport so the user can see what is about to change.

## Deliberately not doing

- **Native window control** (launch/close/focus Studio, OS keystrokes, Ctrl+S). Requires OS-level input injection; a loopback bridge driven by a web page is the wrong place for it. `ChangeHistoryService` gives us undo without it.
- **Free-form keyboard/mouse injection** — only the playtest input tools, which are sandboxed in the client DataModel.
- **Device emulation** — a Studio UI setting with no stable scriptable API; revisit if Roblox exposes one.

## Already covered, do not rebuild

Script read/search/grep/edit, tree exploration, instance inspection, `execute_luau`, screenshots, play toggle, console tail, mesh/material/scene/avatar/animation generation, asset search + insert, image upload, docs fetch, skills. Our differentiators: whole-place type-check audit, sourcemap-aware checking, module graph, geometry checks, Rojo export, multi-tab task queue, game-building skill library.
