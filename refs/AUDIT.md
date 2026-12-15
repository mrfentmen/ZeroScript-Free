# Place-wide Luau audit — 25 scripts / 5,094 lines

Method: every `LuaSourceContainer` under `game` was read with `script_read` and passed to
`luau_check` (luau-lsp for types, selene for lints) individually. Nothing was written, formatted,
or moved. Raw output: `refs/audit.json`; deduped per-script counts: `refs/audit-summary.json`.

## Headline

| | |
|---|---|
| Scripts scanned | 25 (5,094 lines) |
| Raw findings | 372 |
| Resolution artifacts (not real) | 266 |
| Actionable | 92 — 33 type, 29 unused symbols, 30 style |
| Scripts with type errors | 11 |
| Scripts with nothing actionable | 7 |

## Why 266 findings are artifacts

The checker was given one file at a time, with no sourcemap, so
`game.ReplicatedStorage.Shared.Config.GameConfig` cannot be resolved from inside a script.
luau-lsp then treats the require as unknown / `Instance` and repeats the failure at every
property access on it:

```
TypeError: Unknown require: game/ReplicatedStorage/Shared/Config/GameConfig
TypeError: Key 'Shared' not found in external type 'ReplicatedStorage'
TypeError: Value of type 'Instance?' could be nil
TypeError: Key 'Text' not found in external type 'Instance'
```

Same root cause every time; all of it disappears with a Rojo-style sourcemap
(`default.project.json` + scripts on disk). Until then **cross-module type checking is not
happening** — each file is checked against itself and the Roblox API only.

## Per-script results

| Script | Lines | Type | Unused | Style |
|---|---|---|---|---|
| Services.FruitService | 358 | 12 | 3 | 4 |
| Services.PlayerService | 136 | 6 | 1 | 2 |
| ClientModules.ShopController | 358 | 4 | 0 | 0 |
| Services.PlotService | 274 | 3 | 2 | 0 |
| Services.MonetizationService | 131 | 2 | 1 | 0 |
| ClientBootstrap | 94 | 1 | 2 | 0 |
| ClientModules.HUDController | 247 | 1 | 1 | 2 |
| ServerBootstrap | 167 | 1 | 0 | 1 |
| Shared.Config.FruitConfig | 160 | 1 | 0 | 0 |
| Shared.Config.MonetizationConfig | 57 | 1 | 0 | 0 |
| Shared.Modules.FruitVisual | 151 | 1 | 0 | 0 |
| World.WorldBuilder | 501 | 0 | 14 | 2 |
| Services.DataService | 314 | 0 | 2 | 9 |
| Services.AreaService | 151 | 0 | 1 | 1 |
| ClientModules.NotificationController | 102 | 0 | 1 | 1 |
| Services.CurrencyService | 125 | 0 | 1 | 0 |
| ClientModules.EffectsController | 158 | 0 | 0 | 6 |
| Shared.Config.UpgradeConfig | 102 | 0 | 0 | 2 |
| Services.UpgradeService | 147 | 0 | 0 | 0 |
| Shared.Config.GameConfig | 43 | 0 | 0 | 0 |
| Shared.Config.AreaConfig | 64 | 0 | 0 | 0 |
| Shared.Modules.SharedUtility | 60 | 0 | 0 | 0 |
| Shared.Modules.Janitor | 1000 | 0 | 0 | 0 |
| Shared.Modules.Janitor.FastDefer | 34 | 0 | 0 | 0 |
| Shared.Modules.Janitor.Promise | 160 | 0 | 0 | 0 |

## Type findings worth reading

**FruitService (12)** — L101/105/350/352 `Key '_handleTouch' not found in table 'FruitService'`,
L128 `_serverBoostMultiplier` likewise. Not require artifacts: `FruitService` is a file-local table
and the checker says those fields were never assigned on it. If they are attached in a way the
checker cannot see (metatable, computed key), ignore; otherwise the first fruit touch is
“attempt to call a nil value”. L263 `Type 'number' does not have key 'Character'` and L280
`Expected 'Player', got 'number'` read like a loop index and a `Player` being crossed. L164/165
`number | unknown` is an unannotated config lookup. L318 accepts `Instance?` where `Folder` is
expected.

**PlayerService (6)** — L78/79/84/85/90/91 `Expected type table, got 'nil'`: a config value read
and then indexed without a guard.

**ShopController (4)** — L160, L281 dereference a `Frame?`; L210 passes `Instance?` where
`TextButton` is required; L293 compares `"StarterMeadow"` with `"TropicalBeach"` through an
`*error-type*` branch (area union not narrowed).

**PlotService (3)** — L124 `Instance?` used as `Folder`; L127/128 table-typed nil.

**MonetizationService (2)** — L115/118 `Player?` passed where `Player` is required.

**ClientBootstrap (1)** — L75 “Function only returns 1 value, but 2 are required here”.

**ServerBootstrap (1)** — L142 a profile table (Capacity/Cash/Inventory/…) passed where `nil` is
expected; likely a callback signature mismatch.

**FruitConfig (1)** — L121 `<` on a value with no type annotation.

**MonetizationConfig (1)** — L53 `Expected '{+ Id: T +}', but got 'nil'`; most likely a gamepass
entry missing its `Id`.

**FruitVisual (1)** — L145 `BasePart?` vs `(BasePart | Instance)?`.

**HUDController (1)** — L65 `Key 'PlayerGui' not found in external type 'Player'`.
`Player.PlayerGui` is real API, so this is a gap in the generated definitions, not the script.

## Unused symbols (29)

`WorldBuilder` 14 (`makeWedge` plus thirteen loop indices `i`), `FruitService` 3 (`gemHolder`,
`goldenTimer`, `base`), `PlotService` 2, `ClientBootstrap` 2 (`player`, `attempt`),
`DataService` 2, `PlayerService` 1 (`Players`), `MonetizationService` 1 (`CurrencyService`),
`HUDController` 1 (`PANEL_LIGHT`), `NotificationController` 1 (`camera`),
`CurrencyService` 1 (`SharedUtility`), `AreaService` 1.

## Style (30)

`multiple_statements` (one per line): DataService 9, EffectsController 6, FruitService 4,
PlayerService 2, WorldBuilder 2, HUDController 2, UpgradeConfig 2, ServerBootstrap 1,
AreaService 1, NotificationController 1. `roblox_manual_fromscale`: HUDController L184,
NotificationController L55. `empty_if`: EffectsController L149. Cosmetic — `luau_format` rewrites
the fromScale cases in place.

## Caveat on this run

The audit was captured from the game place (`studio dedc9cc7…`). The Studio instance connected now
(`23370645…`, “Place1”, `PlaceId 0`) has an **empty** `ServerScriptService` and `ReplicatedStorage`
and 49 scripts that are all a Pirate Cannon free model in `Workspace` — a different place. The
flagged lines therefore could not be reopened and read; the per-line claims come from the checker's
output. Re-run after reopening the game place to confirm them.
