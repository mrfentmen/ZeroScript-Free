---
tags: [systems, architecture]
---

# System map

How a browser chat tab reaches Roblox Studio, and where each capability lives.

```
browser tab (chat model)
  └─ extension content script  (zeroscript-extension/core/main.js)
       └─ background service worker  ── ws://127.0.0.1:17613 ──┐
                                                               │
                                                    bridge.py (MCP client)
                                                       ├─ roblox   → launch_studio_mcp.py
                                                       ├─ studio   → studio_ops_mcp.py
                                                       ├─ luau     → luau_tools_mcp.py
                                                       ├─ tasks    → task_queue_mcp.py
                                                       ├─ skills   → skills_mcp.py
                                                       ├─ web      → web_tools_mcp.py
                                                       └─ notes    → vault_mcp.py  (this vault)
```

## Servers

| Server | Owns | Key tools |
|---|---|---|
| `roblox` | Roblox's own Studio MCP | `execute_luau`, `multi_edit`, `script_read`, `inspect_instance`, `search_assets`, `insert_asset`, `playtest` |
| `studio` | our higher-level place ops | `studio_state`, `audit_place`, `model_check`, `export_place`, `script_map`, `run_tests`, `generate_model`, `generate_material` |
| `luau` | selene / StyLua / luau-lsp | `luau_check`, `luau_format`, `luau_types` |
| `tasks` | the shared board | `task_post`, `task_claim`, `task_complete`, `task_notes` |
| `skills` | game-building playbooks | `game_skills`, `game_skill`, `game_skill_search` |
| `web` | pages the chat model can't open | `web_read` |
| `notes` | this vault | `vault_search`, `vault_read`, `vault_write`, `vault_links`, `vault_graph`, `vault_list` |

## Facts worth knowing

- **`studio_id` is required by every Roblox tool** but the bridge fills it in
  automatically when exactly one Studio is attached. You only need to pass it
  when several places are open.
- **Two path dialects.** `multi_edit` / `inspect_instance` take dot-paths
  (`ServerScriptService.SmokeModule`); `script_read` takes slashes
  (`ServerScriptService/SmokeModule`). They do not accept each other's form.
- **Studio closed ≠ tool failure.** Every Roblox tool then returns
  "No Roblox Studio instances are connected"; the extension now shows that as a
  real error instead of a success.
- **`config.json` is read at bridge launch.** A hand-added server needs
  `restart_mcp`, which re-reads it.

Related: [[Studio/Known Issues]] · [[Studio/Backlog]]
