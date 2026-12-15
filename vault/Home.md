---
tags: [meta]
---

# ZeroScript vault

This folder is the shared brain for the agent tabs **and** you. It is a normal
Obsidian vault: markdown files and `[[wikilinks]]`. Nothing here is generated —
the agents write it through the `vault_*` tools, and Obsidian shows the result
live because it is the same files on disk.

## How the agents use it

| Tool | When |
|---|---|
| `vault_search` | before building anything — earlier decisions live here |
| `vault_list` | cheap look at what knowledge exists |
| `vault_read` | one note, or one `##` section of it |
| `vault_links` | what this note connects to, and what links back |
| `vault_graph` | hubs, orphans, broken links — the shape of the whole vault |
| `vault_write` | record decisions, conventions, inventories, handoffs |

## Rules that keep it useful

1. **One note, one subject.** `Obby grid` not `misc notes`.
2. **Link with `[[Double Brackets]]`** so the graph stays connected.
   A link to a note that does not exist yet is a valid to-do: `vault_graph`
   reports it as broken, and writing the note fixes it.
3. **Append, don't overwrite.** `mode=append` keeps history; `mode=overwrite`
   throws away what another tab learned.
4. **Facts, not narration.** "Grid is 4 studs, origin at (0, 0, 0)" beats
   "I built the obby carefully."
5. **IDs and names verbatim.** Asset IDs, tag names, script paths — copy them
   exactly so another agent can use them without re-searching.

## Start here

- [[Studio/System Map]] — bridge, MCP servers, what each tool can do
- [[Studio/Known Issues]] — the defects the smoke tests found and what fixed them
- [[Studio/Backlog]] — what is missing, in priority order
