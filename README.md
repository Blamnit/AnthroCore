# AnthroCore — Race-Agnostic Fallout 4 Anthro Runtime & Toolset

`AnthroCore` is an open-source, zero-config, race-agnostic F4SE plugin and offline geometry toolkit for **Fallout 4** (`1.10.163+`). It works automatically across **any** custom playable humanoid/anthro race mod without requiring per-race JSON definitions.

---

## Current Scope

### 1. `AnthroCore.dll` (`f4se_plugin/`)
Native C++23 / CommonLibF4 F4SE plugin:
- **Zero-Config Race Discovery (`RaceRegistry`)** — At `kGameDataReady`, scans `TESDataHandler` for all playable adult custom races on `skeleton.nif`, auto-detects auxiliary tail biped slots from `SkinNaked`, and writes a lightweight `discovered_races.json` manifest (plugin, EditorID, FormID, Head/Eyes NIF paths, tail slots) for offline refitter tools.
- **MQ101 Post-Mirror Nate & Nora Species Picker + Spouse Customization (`RacePicker`)** — Shows a blocking heads-up at Mirror #1, warns at the Main Menu if conflicting Player/Spouse override ESPs are active, prompts for Player and Spouse species separately via native scrollable `MessageBoxMenu` dialogs (`BSScrollingList`, with 4-button fallback), switches races synchronously via native `Actor::SwitchRace` with headpart alignment & auditing, reopens clean centered post-mirror `LooksMenu` (with smooth Body-tab 3/4 camera swing), and offers optional post-player Spouse customization in collision-free `FreeCameraState` with live head-tracking and regular standing pose. Persists chosen species in the F4SE `.f4se` cosave (`'ANTH'`) with Power Armor-safe `originalRace` handling and revert protection. Also callable anytime via `AnthroCore_Native.OpenSpeciesPicker()`.
- **Zero-Conflict Runtime Headgear ARMA Linker (`RaceRegistry`)** — Reads `Data/F4SE/Plugins/AnthroCore/headgear/*.txt` manifests at `kGameDataReady` and appends pre-baked refitted `TESObjectARMA` records directly onto each `TESObjectARMO::modelArray` in memory — requiring **zero `ARMO` overrides** (zero conflicts with UFO4P, ECO, NEO, FallUI, or armor mods, zero localized `.STRINGS` issues, and automatic respect for hand-crafted author refits).
- **Slot-Agnostic Tail Lifecycle & Unrefitted Headgear Logger (`RuntimeController`)** — Automatically hides skin tails inside Power Armor (`PowerArmor::ActorInPowerArmor`), hides lingering tails on torso-gibbed/disintegrated actors, restores cleanly otherwise, and logs any worn headgear still falling back to `HumanRace` so offline refitters can target modded hats and helmets.
- **Papyrus Native API (`AnthroCore_Native`)** — Exposes `IsLoaded`, `GetDiscoveredRaceCount`, `IsAnthroActor`, `GetPrimaryTailSlot`, `SetTailHidden`, `OpenSpeciesPicker`, `ClearSavedSpecies`, plus parked build-profile query bindings.
- **Zero-Config Default** — Optional `AnthroCore.ini` (`Data/F4SE/Plugins/AnthroCore/AnthroCore.ini`) is only needed to toggle individual behaviors or exclude specific race EditorIDs.

### 2. Offline Race-Agnostic Python Toolset (`tools/`)
Requires Python 3.10+ and `numpy` (`pip install -r requirements.txt`):
- **`tools/anthro_anatomy.py`** — Zero-config race & landmark extractor for any ESP + loose/BA2 `Head.nif`, `Eyes.nif`, `Mouth.nif`, `Head.tri`, and `SkinNaked`.
- **`tools/refit_headgear.py`** — Offline headgear, eyewear, bandana, gas mask, and helmet refitter. Uses `HEAD` bone skin weights + 3D snout-envelope masking to keep chest/shoulder drapes pinned and hood rims natural, welds small accessory shapes (eyeglass lenses, helmet headlamps) to their parent frames/shells, preserves 100% of original BGSM/texture paths & DLC Material Swaps (`MSWP`), deduplicates across identical head geometries & source NIFs, and emits strictly ESL-flagged (`0x0200`) ARMA-only plugin(s) plus a runtime linker manifest.
- **`tools/prep_dual_body.py`** — Dual-body (`CBBE Body Reduced` + `Fusion Girl Reduced`) & gibbing readiness auditor/builder preserving `7/25` `BSSubIndexTriShape` limb dismemberment partitions, `0.000mm` neck-seam alignment, and optional `BODYTRI` morph wiring.
- **`tools/deploy_anthrocore.py`** — Packages the compiled DLL + optional headgear pack for MO2 or ZIP distribution.

---

## Parked / Future Features

The following features are **intentionally parked / on hold** for now (scaffolding may exist in the repo, disabled by default):
- **Per-Race Height Scaling & BodySlide/BodyGen Offsets** *(Parked)* — `BodyBuildManager` (`EnableRaceHeightScaling`, `OverrideBakedRaceHeights`, `EnableRaceBodyOffsets`) and `tools/build_body_offsets.py` remain disabled by default and on hold while core runtime and refitting features are finalized.
- **Offline Hair Refitter** *(Future)* — Planned sibling to `tools/refit_headgear.py` built on `tools/anthro_anatomy.py`.
- **Optional Soft-Dependency F4SE Menu Framework Panel** *(Future)* — Planned zero-hard-dependency in-game UI for live toggles and mid-game species picking.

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

## For Mod Authors (Opt-Out)
If you are a custom race author and prefer that `AnthroCore` not interact with your plugin or race(s), open an issue or pull request to add your plugin filename or EditorID prefix to the compiled-in registry at `f4se_plugin/src/AuthorOptOut.h`.

## License
MIT — see [LICENSE](LICENSE).
