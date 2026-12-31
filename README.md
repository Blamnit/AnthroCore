# AnthroCore — Race-Agnostic Fallout 4 Anthro Runtime & Toolset

`AnthroCore` is an open-source, zero-config, race-agnostic F4SE plugin and deterministic geometry toolkit for **Fallout 4** (`1.10.163+`). It works automatically across **any** custom playable humanoid/anthro race mod without requiring per-race JSON definitions.

## Features

### 1. `AnthroCore.dll` (`f4se_plugin/`)
Native C++23 / CommonLibF4 F4SE plugin:
- **Zero-Config Race & NIF Anatomy Discovery** (`RaceRegistry` + `NifAnatomy`) — At `kGameDataReady`, scans `TESDataHandler` for all playable adult custom races on `skeleton.nif`, reads each race's `Head.nif` & `Eyes.nif` via `BSResourceNiBinaryStream` (supports loose files and `.ba2` archives), and extracts eye centers, cranium dome, snout envelope, ear clouds, and auxiliary tail biped slots.
- **Non-Clobbering Universal `ARMA` Auto-Whitelist** — Appends discovered custom races to `HumanRace`-only `TESObjectARMA` records so modded clothing/armor never turns invisible, while skipping any `ARMO` that already carries a dedicated race-specific refit.
- **Slot-Agnostic Tail Lifecycle** (`RuntimeController`) — Auto-detects each race's tail biped slot(s) from `SkinNaked`, hides skin tails inside Power Armor (`PowerArmor::ActorInPowerArmor`), hides lingering tails on torso-gibbed/disintegrated actors, and restores cleanly otherwise.
- **Papyrus Native API (`AnthroCore_Native`)** — Exposes `IsLoaded`, `GetDiscoveredRaceCount`, `GetPatchedArmaCount`, `IsAnthroActor`, `GetSnoutLength`, `GetEyeHeightZ`, `GetPrimaryTailSlot`, and `SetTailHidden`.
- **Zero-Config Default** — Optional `AnthroCore.ini` (`Data/F4SE/Plugins/AnthroCore/AnthroCore.ini`) is only needed to toggle individual behaviors or exclude specific race EditorIDs.

### 2. Race-Agnostic Python Toolset (`tools/`)
Requires Python 3.10+ and `numpy` (`pip install -r requirements.txt`):
- **`tools/anthro_anatomy.py`** — Zero-config race & landmark extractor for any ESP + loose/BA2 `Head.nif`, `Eyes.nif`, `Mouth.nif`, `Head.tri`, and `SkinNaked`.
- **`tools/refit_headgear.py`** — Race-agnostic headgear, eyewear, bandana, gas mask, and helmet refitter. Preserves original BGSM/texture paths (zero texture redistribution), skips existing race-specific refits, computes post-refit clearance QA, and emits an ESL-flagged patch ESP (`AnthroCore_HeadgearRefits.esp`).
- **`tools/prep_dual_body.py`** — Dual-body (`CBBE Body Reduced` + `Fusion Girl Lite`) & gibbing readiness auditor/builder preserving full `7/25` `BSSubIndexTriShape` limb dismemberment partitions and `0.000mm` neck-seam alignment.
- **`tools/deploy_anthrocore.py`** — Packages the compiled DLL + optional headgear patch for MO2 or ZIP distribution.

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

# Refit vanilla/DLC/modded headgear into an ESL-flagged patch
python tools\refit_headgear.py `
  --race-esp "path\to\YourRaceMod.esp" `
  --out-dir "out\headgear_patch"

# Audit & build gib-ready CBBE Body Reduced / auto-detect Fusion Girl Lite
python tools\prep_dual_body.py `
  --mo2-mods "path\to\MO2\mods" `
  --head-nif "path\to\RaceHead.nif"
```

## License
MIT — see [LICENSE](LICENSE).
