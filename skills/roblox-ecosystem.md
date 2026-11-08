---
name: roblox-ecosystem
description: What actually exists in the Roblox open-source ecosystem, and which parts an in-Studio agent can use versus what needs a human. Covers networking (Red, Zap, ByteNet, Blink), data (ProfileStore, Lapis, Lyra), UI (Fusion, React Lua, Vide, fluid), ECS (Jecs, Matter, ECR), utility (Janitor, Signal, Promise, t), frameworks (Knit, Nevermore, Flamework), admin (Cmdr, Adonis) and the disk tooling (Rojo, Wally, Lune). Read when choosing an architecture or when the user names a library.
---

# The Roblox OSS ecosystem — and what you can really use

Compiled from `sebattfg/awesome-roblox` and `sebattfg/awesome-roblox-1` (clones live in
`refs/`). Those lists are link catalogues, not code: this file is the part that changes
what you *do* when building inside a place.

## The rule that decides everything

There are three tiers, and confusing them is the fastest way to ship broken code:

1. **Runs in the place as source** — a Luau module you can reimplement, or that the user
   inserts into ReplicatedStorage. You may use it only if the module actually exists in
   the tree (`search_game_tree` / `script_read` proves it).
2. **Studio plugin** — human-only. A browser-driven agent cannot install or run plugins,
   and cannot click Studio menus. Recommend, never assume.
3. **Disk tooling** — needs a terminal and a project folder. The user can run it; you
   cannot (no shell, no filesystem reach into the place). Do not plan around it silently.

**Never `require` a package because it is popular.** `require(game.ReplicatedStorage.Packages.Red)`
is a hallucination unless `search_game_tree` shows `Packages.Red`. If it is missing, either
reimplement the small piece inline or tell the user which plugin/package to install.

## Networking (client ↔ server)

- **Red** / **Zap** — small, typed, fast remote abstractions; the common modern choice.
- **ByteNet** — binary serialisation for high-frequency data; bigger setup.
- **Blink** — IDL compiler on top of buffer networking; needs a build step.
- **RbxNet** — older, multi-language, heavier.

Default advice when none is installed: plain `RemoteEvent` with **server-side validation**
is fine and easier to verify. Do not add a networking framework to a two-remote game.

## Data / persistence

- **ProfileStore** — periodic save + session locking; the safest drop-in for player data.
- **Lapis**, **Lyra**, **DataKeep**, **DocumentService** — same problem space, different APIs.
- Raw `DataStoreService` is acceptable for a prototype, but must handle: retries,
  `UpdateAsync` for concurrent writes, and binding to `Players.PlayerRemoving` +
  `game:BindToClose`.

Warning that matters more than the choice: DataStores **do not work in an unpublished
place**. If the console says "You must publish this place", the code is fine — the place
is not published. Do not "fix" it by wrapping in pcall and calling it a day.

## UI

- **Fusion** — reactive/declarative; components are plain functions over state.
- **React Lua** (Roact successor) — React model, heavier, needs a reconciler.
- **Vide** — reactive, lighter than React.
- **fluid** — declarative UI framework.
- **Iris** — immediate-mode, best for debug/dev tools, not player UI.

With no library present, build with `Instance.new` + a `UIGridLayout`/`UIListLayout` and keep
a single module that owns each screen. Do not mix hand-built UI with a framework halfway.

## ECS

**Jecs** (fast, portable), **Matter** (batteries included), **ECR** (sparse-set), **Replecs**
(replication on top of Jecs). Use ECS only for many homogeneous entities (bullets, crowds,
particles). For a handful of systems it is pure overhead — say so instead of forcing it.

## Utility — small enough to reimplement

These are usually vendored rather than required. If a place lacks them, writing 40–80 lines
inline is better than a dependency the user cannot install:

- **Janitor / Maid** — cleanup of connections/instances on destruction.
- **Signal** — a lightweight custom event (when `BindableEvent` is too slow/awkward).
- **Promise** — async composition; Luau's `task` + coroutines cover most cases now.
- **t** — runtime type checker for untrusted input (good at remote boundaries).

## Frameworks (only with a build pipeline)

**Knit** (services/controllers), **Nevermore** (large module ecosystem), **Aero**, **Flamework**
(roblox-ts only), **Prvd 'M Wrong**. All assume a project layout, usually Wally + Rojo. In a
single-place project with no build step, adopting one mid-way costs more than it saves.
Flamework/roblox-ts absolutely require the TypeScript toolchain — never suggest them for a
place that is edited directly in Studio.

## Admin / commands

**Cmdr**, **Adonis**, **Kohl's Admin**, **Nexus-Admin**, **Conch**. If the user asks for admin
commands, build a small server-side allowlist (`UserId` set, checked server-side, never a
client flag). Do not paste a full admin system into a live game: they ship chat commands,
HTTP hooks and permission models the user did not ask for.

## Player-facing UI components

**TopbarPlus** (topbar buttons), **Satchel** / **Purse** / **Neobar** (backpack replacements),
**ZonePlus** (region detection), **Lydie** / **OnyxUI** (Fusion component kits).
These are inserted as models/source by the user; until then, build the simple version.

## Disk tooling the human can install (not you)

**Rojo**, **Argon**, **Lync** (file sync) · **Wally**, **pesde** (packages) · **Rokit**, **Foreman**
(toolchains) · **Lune**, **darklua**, **roblox-ts** (build/transform) · **Mantle** (Open Cloud
deploy) · **Moonwave** (docs). Already installed in this workspace: `selene`, `stylua`,
`luau-lsp` — use `luau_check` / `luau_format`, not a framework, for correctness.

Studio plugins (F3X, Studio Build Suite, Archimedes, RigEdit, GUI Builder, flipbook, UI Labs…)
are **human-only**. Mention them for a workflow problem; never claim to have used one.

## Where to look things up

`create.roblox.com/docs` (API reference), `devforum.roblox.com` (real-world fixes), the
Roblox Lua style guide (tabs, double quotes — matches `stylua.toml` here), and
`robloxapi.github.io/ref` for exhaustive class/property listings. For anything about the
engine's current behaviour, check the docs instead of trusting memory: APIs get deprecated
(`wait`, `BodyVelocity`, legacy Chat are all gone).

## Anti-patterns this file exists to prevent

- Requiring a library that is not in the tree.
- Recommending roblox-ts/Flamework to a place with no build step.
- Adding ECS/a networking framework to a small game.
- "Fixing" DataStore errors caused by an unpublished place.
- Dropping an admin system or a whole repo into someone's live game.
- Claiming a Studio plugin was used, or that a disk tool ran.
