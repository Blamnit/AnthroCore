# AnthroCore — Race-Agnostic Fallout 4 Anthro Runtime & Toolset

`AnthroCore` is an open-source, zero-config, race-agnostic F4SE plugin and offline geometry toolkit for **Fallout 4 (`1.10.163` OG / Downgraded, F4SE 0.6.23 + Address Library)**. It works automatically across **any** custom playable humanoid/anthro race mod without requiring per-race JSON definitions.

---

## Current Scope

### 1. `AnthroCore.dll` (`f4se_plugin/`)
Native C++23 / CommonLibF4 F4SE plugin:
- **Zero-Config Race Discovery & NAF/AAF Compatibility (`RaceRegistry`)** — At `kGameDataReady`, scans `TESDataHandler` for all playable adult custom races on `skeleton.nif`, ensures `ActorTypeHuman`/`ActorTypeNPC` keywords are present in memory, auto-generates `Data/NAF/AnthroCore_raceData.xml` and `Data/AAF/AnthroCore_raceData.xml` when NAF/AAF is present, auto-detects auxiliary tail biped slots from `SkinNaked`, and writes `discovered_races.json` for offline refitter tools.
- **MQ101 & Alternate-Start Species Picker + Spouse Customization (`RacePicker`)** — Supports both vanilla Pre-War Sanctuary (Nate & Nora mirror sequence + optional post-player Spouse customization in `FreeCameraState` with live head-tracking and regular standing pose) and alternate-start / hybrid-hijack mods (including SKK Fast Start / Synthetic Player — waits until character setup completes and Sanctuary exits before prompting). Displays plugin names to disambiguate duplicate race names, switches races synchronously via native `Actor::SwitchRace` with headpart auditing, and persists species in the F4SE `.f4se` cosave (`'ANTH'`) with Power Armor-safe `originalRace` handling. Also callable anytime via `AnthroCore_Native.OpenSpeciesPicker()` or the Menu Framework panel.
- **Zero-Conflict Runtime Headgear ARMA Linker (`RaceRegistry`)** — Reads `Data/F4SE/Plugins/AnthroCore/headgear/*.txt` manifests at `kGameDataReady` and injects pre-baked refitted `TESObjectARMA` records into each `TESObjectARMO::modelArray` strictly **above** `HumanRace` (and strictly **below** any pre-existing hand-crafted custom-race ARMAs) — requiring **zero `ARMO` overrides** (zero conflicts with UFO4P, ECO, NEO, FallUI, or armor mods, zero localized `.STRINGS` issues, and full compatibility with races using `HumanRace` as `armorParentRace`).
- **Optional Soft-Dependency F4SE Menu Framework Panel (`MenuFrameworkUI`)** — Automatically registers an in-game `AnthroCore` menu when [F4SE Menu Framework](https://www.nexusmods.com/fallout4/mods/105090) is installed (zero hard dependency): live toggles, mid-game species picker, live player gibbability status, discovered-race overview, and a **Compatibility Audit** tab scanning non-Bethesda `BGSListForm` race allowlists and bound Quest Papyrus scripts for missing custom-race coverage.
- **Slot-Agnostic Tail Lifecycle & Unrefitted Headgear Logger (`RuntimeController`)** — Automatically hides skin tails inside Power Armor (`PowerArmor::ActorInPowerArmor`), hides lingering tails on torso-gibbed/disintegrated actors, restores cleanly otherwise, and logs any worn headgear still falling back to `HumanRace` so offline refitters can target modded hats and helmets.
- **Papyrus Native API (`AnthroCore_Native`)** — Exposes `IsLoaded`, `GetDiscoveredRaceCount`, `IsAnthroActor`, `GetPrimaryTailSlot`, `SetTailHidden`, `OpenSpeciesPicker`, `ClearSavedSpecies`, plus parked build-profile query bindings.
- **Zero-Config Default** — Optional `AnthroCore.ini` (`Data/F4SE/Plugins/AnthroCore/AnthroCore.ini`) is only needed to toggle individual behaviors or exclude specific race EditorIDs.

### 2. Offline Race-Agnostic Headgear Refitter GUI & Toolset (`tools/`)
Ships as a standalone zero-install Windows executable (`Tools/AnthroCore_HeadgearRefitter.exe`) or runnable directly from source with Python 3.10+ and `numpy` (`pip install -r requirements.txt`):
- **`tools/refit_headgear_gui.py` / `AnthroCore_HeadgearRefitter.exe`** — Interactive desktop GUI with zero-click MO2 (portable & global) and Fallout 4 Data auto-detection, live `discovered_races.json` import / fast MO2 race scanner, one-click **Scan Mods for Headwear** auto-gatherer (detects active modded headwear plugins while skipping override-only patches like UFO4P/ECO, with an interactive review checklist), interactive 3D Z-buffer fit preview & **global or per-race live tweak sliders** (including symmetrical **Eye Distance**, **Back Tuck**, and JSON preset Save/Load), **individual single-item builds protected from future batch overwrites**, **incremental dirty-only rebuilds** (only refits what changed instead of starting from scratch), live per-item progress bar + ETA, and direct MO2 mod output with auto-generated `meta.ini`.
- **`tools/anthro_anatomy.py`** — Zero-config race & landmark extractor for any ESP + loose/BA2 `Head.nif`, `Eyes.nif`, `Mouth.nif`, `Head.tri`, and `SkinNaked` (including strict midline crown detection, upright & side-drooping ear segmentation, and outer-shell extraction).
- **`tools/refit_headgear.py`** — Offline headgear, eyewear, bandana, gas mask, and helmet refitter. Features dynamic eye-level vertical alignment for high-set heads (FFO/K9/Felines) and lower-set heads alike, rigid flat-lens eyewear fitting (including automatic goggle sub-shape detection on combo hats/masks) with symmetrical Eye Distance spread, outer-shell cavity & whisker stripping, outer-driven inner linings, medial head+neck spine collision & throat/collar baffle protection, skeleton-driven creature/robot ARMA filtering, inverse-bind transform normalization for rotated vanilla NIFs, multi-shape accessory welding, 100% original BGSM/texture & Material Swap (`MSWP`) preservation, geometry-group deduplication, and strictly ESL-flagged (`0x0200`) ARMA-only plugin(s) + runtime linker manifest.
- **`tools/prep_dual_body.py`** — Dual-body (`CBBE Body Reduced` + `Fusion Girl Reduced`) & gibbing readiness auditor/builder preserving `7/25` `BSSubIndexTriShape` limb dismemberment partitions, `0.000mm` neck-seam alignment, and optional `BODYTRI` morph wiring.
- **`tools/deploy_anthrocore.py`** — Packages the compiled DLL + standalone Refitter EXE + optional headgear pack for MO2 or ZIP distribution.

> **Headgear Refitter Caveat:** The refitter is intended as a **bulk automated tool** — it handles the vast majority of vanilla, DLC, and modded headwear cleanly out of the box across arbitrary anthro head shapes, while letting ears poke naturally through hats and hoods. Because individual headgear meshes vary wildly in topology and rigging, occasional edge-case or unusually constructed items may still benefit from minor manual touch-ups (e.g., in Outfit Studio) — the refitted meshes are meant to get those pieces close enough that finishing edits aren't a faff.

---

## Parked / Future Features

The following features are **intentionally parked / on hold** for now (scaffolding may exist in the repo, disabled by default):
- **Per-Race Height Scaling & BodySlide/BodyGen Offsets** *(Parked)* — `BodyBuildManager` (`EnableRaceHeightScaling`, `OverrideBakedRaceHeights`, `EnableRaceBodyOffsets`) and `tools/build_body_offsets.py` remain disabled by default and on hold while core runtime and refitting features are finalized.
- **Offline Hair Refitter** *(Future)* — Planned sibling to `tools/refit_headgear.py` built on `tools/anthro_anatomy.py`.

---

## Building `AnthroCore.dll` From Source

All C++ dependencies (`CommonLibF4`, `fmt`, `spdlog`, `mmio`) are pinned to exact upstream GitHub commit hashes via CMake `FetchContent`.

### Prerequisites
- Visual Studio 2022 (MSVC v143 / C++23)
- CMake 3.21+ and Ninja

### Standalone Build (Fresh Clone)
From an **x64 Native Tools Command Prompt for VS 2022**:

```cmd
cmake -S f4se_plugin -B f4se_plugin/build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build f4se_plugin/build --parallel
```

The compiled plugin is written to `f4se_plugin/build/AnthroCore.dll`.

*(Optional for local offline rebuilds: pass `-DANTHROCORE_EXTERN_DIR=<path>` pointing to a local directory containing `fmt`, `spdlog`, `mmio`, and `CommonLibF4`.)*

### Reproducible CI Builds (Nexus Mods Verification)
Every push and release triggers `.github/workflows/build.yml` on `windows-latest`, compiling `AnthroCore.dll` from source and uploading both the packaged archive and `AnthroCore.dll.sha256` checksum for independent verification.

---

## Tooling Usage Examples

```powershell
# Audit any combination of race plugins (zero config required)
python tools\anthro_anatomy.py --esp "path\to\YourRaceMod.esp"

# Refit Vanilla + all installed DLC headgear into a zero-conflict ESL + runtime manifest
python tools\refit_headgear.py `
  --race-esp "path\to\YourRaceMod.esp" `
  --out-dir "out\headgear_patch"

# Audit & build gib-ready CBBE Body Reduced / auto-detect Fusion Girl Reduced (+ optional BODYTRI)
python tools\prep_dual_body.py `
  --mo2-mods "path\to\MO2\mods" `
  --head-nif "path\to\RaceHead.nif"
```

## AI Transparency & Mod Author Opt-Out
**Upfront disclosure:** AnthroCore's C++ plugin and Python geometry toolset were developed with AI assistance (directed, tested, and verified in-game). No AI-generated textures, meshes, or scraped mod assets are included — the offline refitter runs purely deterministic geometry math against your own locally installed files and redistributes zero Bethesda or third-party assets.

We completely understand and respect that some mod authors and players do not want AI-assisted tools interacting with their work:
- **Mod Author Opt-Out:** If you are a custom race author and prefer that `AnthroCore` not touch or interact with your plugin or race(s), open an issue/PR on GitHub (or send a message on Nexus Mods) to have your plugin filename or EditorID prefix added to the compiled-in opt-out registry at `f4se_plugin/src/AuthorOptOut.h` — honored promptly, no questions asked.
- **User-Side Exclusions:** Individual users can also exclude any race EditorID locally via `ExcludeRace = <RaceEDID>` in `Data/F4SE/Plugins/AnthroCore/AnthroCore.ini`.
- **Full Auditability:** All C++ and Python source is public under the MIT License and reproducibly compiled via GitHub Actions CI.

## Credits
- **Blazze69** — Special thanks for his foundational knowledge of Fallout 4 anthro/custom-race modding gotchas in this space (including the `HumanRace`-as-`ArmorRace` ARMA ordering quirk and invaluable feedback).
- The **F4SE Team**, **CommonLibF4**, **Address Library for F4SE Plugins**, and **F4SE Menu Framework** authors.

## License
MIT — see [LICENSE](LICENSE).
