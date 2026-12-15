---
tags: [systems, bugs, verified]
---

# Known issues (found by live testing, fixed)

Everything below was reproduced against a live Studio place, not guessed. Keep
the entry if it could bite again; delete it only when the fix is structural.

## Fixed

- **Offline Studio reported as success.** The extension only recognised two
  refusal wordings; the real one is `No Roblox Studio instances are connected`.
  Models got a green chip and kept building on nothing. All four shapes now
  become errors.
- **1.5s retry tax when Studio is closed.** The bridge's transient-blip matcher
  also matched the permanent "no instances" message. Retries now only happen
  when a Studio was attached: offline calls dropped from ~1500ms to ~1ms.
- **`restart_mcp` never re-read `config.json`** — added servers (e.g. `web`)
  stayed invisible until a full bridge restart. `reload_config()` is now part
  of the restart path.
- **`script_read` rejected paths `multi_edit` had just used.** Dot vs slash
  dialects. `script_read` takes slashes only.
- **`audit_place` silently audited zero scripts.** `luau_check` joined a
  DataModel path into its temp dir, so `open()` hit ENOENT. Fixed with a
  basename-safe scratch name.
- **`model_check` counted Terrain as a part**, so a 512×20×512 baseplate read
  as "2 parts, below y=-50, fell out of the place". Terrain is excluded now.
- **`Missing required argument: X` arrived as `ok:true`.** Roblox returns
  parameter errors as text; the extension now shapes them into errors.
- **20 orphan `StudioMCP` processes** accumulated across restarts; a bridge
  restart collapses them to one.

## Open

- `playtest`, the AI generators (they spend real asset credits), `insert_asset`,
  `subagent`, and player input/navigation are **not** exercised by the smoke
  harness — they mutate or spend.
- No macOS headless Studio exists. Testing uses a generated minimal baseplate
  and a backgrounded launch (`open -g`).

Related: [[Studio/System Map]] · [[Studio/Backlog]]
