---
name: project-stack
description: The conventions of THIS place (Fruit Collector) - vanilla service modules booted by ServerBootstrap, config in ReplicatedStorage.Shared.Config, remotes in Shared.Remotes, Strict Luau, Janitor for cleanup. Read before adding a system, service, remote or tunable so new code matches the existing code instead of introducing a second architecture.
---

# This project's stack — follow it, do not replace it

Place: **Fruit Collector** (Place1). It is a single-place, vanilla-Luau codebase. There is
no Rojo, no Wally, no Knit, no roblox-ts, no ECS. Adding any of those mid-project costs
more than it saves, so **new code extends this layout** — it does not introduce a second one.

## Layout (verified in the tree)

```
ServerScriptService
  ServerBootstrap        Script, the ONLY server entry point
  Services/              DataService, PlayerService, CurrencyService, PlotService,
                         FruitService, UpgradeService, AreaService, MonetizationService
  World/WorldBuilder     builds the map, plots and fruit spawn points
ReplicatedStorage
  Shared/Config          GameConfig, FruitConfig, AreaConfig, UpgradeConfig, MonetizationConfig
  Shared/Modules         SharedUtility, FruitVisual, Janitor (installed 2026-11)
  Shared/Remotes         RemoteEvents: UpdateHUD, NotifyPlayer, ...
```

## The rules that match the existing code

1. **`--!strict` at the top of every module.** Existing services annotate returns
   (`function PlayerService.getCapacity(profile: any): number`) and table types
   (`local playerReady: {[Player]: boolean} = {}`). Match that; `luau_check` enforces it.
2. **Services are plain tables.** `local PlayerService = {}` … `return PlayerService`.
   Functions are `function PlayerService.foo(...)`. No classes, no DI container.
3. **One entry point.** A new service is `require`d and started in `ServerBootstrap`, in
   dependency order (world → plots → data → monetization → fruit → areas). Never start a
   service from another service's module scope.
4. **Numbers live in Config.** Tuning values (costs, speeds, counts, rates) go in the
   matching `Shared/Config` module, not as literals inside logic. `GameConfig` already
   holds `StartingCash`, `CollectRadius`, `PlotCount`, `AutoSaveInterval`, retry counts.
5. **Client never drives state.** Client → server goes through a RemoteEvent in
   `Shared.Remotes`; the server re-validates distance/ownership/amount and rate-limits it.
   Server → client pushes (`UpdateHUD:FireClient(player, {...})`) carry display data only.
6. **Cleanup uses Janitor.** `require(game.ReplicatedStorage.Shared.Modules.Janitor)`,
   one Janitor per player/plot/system lifetime, `:Add(connection | instance | function)`,
   `:Destroy()` on teardown. Do not leave `:Connect` calls unmanaged in per-player code.
7. **Prints are prefixed**: `print("[FruitCollector] Server starting...")`,
   `print("[FruitCollector] World built with N fruit spawn points")`. Same for handlers.
8. **Data changes are versioned.** `GameConfig.DataStoreName` /
   `GameConfig.DataVersion` exist, and `AllowInMemoryFallback` is deliberate: when
   DataStore is unavailable the game keeps playing on a temporary profile and must
   **never** write it back over real data. Any schema change bumps `DataVersion` and
   gets a migration in `DataService`.

## Adding things — the checklist

- **New system** → `Services/<Name>Service` module + `require` + start in `ServerBootstrap`
  in the right order + a config block if it has tunables + a Remotes entry if the client
  needs to see anything.
- **New player-facing stat** → derive it from config in `PlayerService`, push it in
  `pushFullState` (`ServerBootstrap`), and include it in the `UpdateHUD` payload. Do not
  add a second "state sync" remote.
- **New UI** → the client reads `UpdateHUD`; do not add per-frame remotes.
- **New content** (fruit, area, upgrade) → add an entry to the matching Config and let the
  existing service iterate it. Do not hardcode a second fruit table.
- **New asset-heavy feature** → remember DataStore needs a published place; Studio-only
  playtests will log the "must publish" warning and that is not a bug.

## What not to do here

- Do not rewrite `ServerBootstrap` into Knit/Flamework services.
- Do not add `Red`/`Zap`/`ByteNet` when `RemoteEvent` + validation is already the pattern.
- Do not introduce ECS for plots/fruit — there are dozens, not thousands.
- Do not rename or restructure `Shared/*`: three other systems require those paths.
- Do not touch `DataService` save/load semantics without a version bump and a migration.

## Verify before claiming done

`luau_check` the new code → fix findings → `playtest {seconds}` and read the console
(`[FruitCollector]` lines are the game's own; `Asset is not approved` and
`[robloxstudio-mcp]` lines are engine noise) → `studio_shot` if it is visual.
