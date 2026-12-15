# Studio plugin checklist (human-only)

The browser agent **cannot install or drive these** — it has no Studio UI access and no
filesystem. This list is for *you*, distilled from `sebattfg/awesome-roblox-1` and
`sebattfg/awesome-roblox`. Install from the Creator Store or the GitHub link; check the
"last updated" date first, several of these are 2013-era and only work because nothing
they touch has changed.

## Building geometry (biggest time saver)

| Plugin | What it saves you | Where |
|---|---|---|
| **F3X Building Tools** | Full build suite: weld, scale, rotate, paint, mirror, materials | GitHub `F3XTeam/RBX-Building-Tools` (also a Creator Store entry) |
| **Studio Build Suite (SBS)** | Precise move/resize/rotate with numeric grids | Creator Store: `Studio Build Suite` |
| **Archimedes Two** | Drag-out primitives, cylinders, wedges, spiral stairs | Creator Store: `Archimedes Two` |
| **Stravant set** (ResizeAlign, EdgeAlign, MaterialFlip, Model Reflect) | Snapping pieces together, flipping materials, mirroring | Creator Store, search "Stravant" |
| **Beveler** | Rounded edges on parts without CSG fiddling | Creator Store: `Beveler` |
| **CSG Primitives / CSG Curve Cutter** | Cut and shape with real solids | Creator Store |
| **Model Resize / Ultimate Model Stretch** | Scale whole models on one axis | Creator Store |
| **Fence Creator, Tree Generator, Waterfall Generator** | Instant environment props | Creator Store |

## Terrain and lighting

- **Terraingle** — terrain brush workflow from Databrain; old but still used.
- **Databrain's Volumetric Lighting** — god-rays look without hand-placing beams.
- **Light Editor** — place and tune lights in bulk.
- Prefer the engine's own `Terrain:FillBlock/FillRegion` and `Atmosphere`/`LightingStyle`
  for anything the agent builds — those are scriptable, the plugins are not.

## UI

- **Gui Designer** / **GUI Builder** — visual layout for ScreenGuis.
- **flipbook** (GitHub `flipbook-labs/flipbook`) — Storybook for UI components; pairs with
  Fusion/React Lua component work.
- **UI Labs** (GitHub `PepeElToro41/ui-labs`) — Storybook-style preview inside Studio.

## Rigging, animation, characters

- **RigEdit** — create and edit animation rigs.
- **Load Character** — drop a player character into the place for testing.
- **Mannequin Maker** — poseable dummy for animation previews.
- **Cutscene Editor** — camera/keyframe sequences without scripting them.

## Workflow / QA

- **Lines Of Code** — script size sanity check.
- **Tag Editor** — bulk CollectionService tags (matches `CollectionService` patterns the
  agent writes).
- **ROBLOX Studio Mod Manager** / **Roblox Studio Mod Manager** — fast flags and branch
  overrides; only if you know what you are changing.
- **BTRoblox** — browser-side quality of life for the website (not Studio).

## What not to install

- Admin systems from a plugin or a random model (Adonis/Kohl's are server packages, not
  plugins) — they add chat commands and HTTP hooks you did not ask for.
- Anything asking for "script injection" or `loadstring` permissions.
- Abandoned 2013 plugins whose whole job is now a built-in Studio tool (e.g. old terrain
  plugins) — they mostly add bugs.

## How this pairs with the agent

The agent builds with `execute_luau` / `multi_edit`, which is precise but literal: no
visual snapping, no drag-out shapes. Use plugins for **art and layout passes**, then let
the agent script behaviour on top. `studio_shot` is how it checks the result, so anything
you place by hand is visible to it on the next call.
