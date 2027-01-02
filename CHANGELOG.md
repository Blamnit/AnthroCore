# Changelog

All notable changes to **AnthroCore** are documented in this file.

Target runtime: **Fallout 4 `1.10.163` (OG / Downgraded, F4SE `0.6.23` + Address Library)**.

---

## [0.1.3] — Testing Pre-Release (`testing` branch)

### Fixed
- **Runtime headgear `ARMA` `DNAM` priority inversion (`RaceRegistry.cpp`, `tools/refit_headgear.py`):** In Fallout 4, lower `DNAM` priority wins slot ties (`0` beats `1`). Removed the `+1` priority bump in `refit_headgear.py` and updated `RaceRegistry::LinkRefittedHeadgearManifests()` to clamp injected `ARMA` priority `<= HumanRace`'s priority (`0` on vanilla headgear) in memory using unsigned `uint8_t` comparison — automatically fixing existing `v0.1.2` headgear refit ESPs with no xEdit edits or rebuild required. *(Thanks to Blazze69 for isolating this behavior.)*
- **Multi-addon `iAddonIndex` preservation (`RaceRegistry.cpp`):** Captures `insertIdx` and `iAddonIndex` strictly from a `HumanRace` `modelArray` entry overlapping the headgear biped slots, preventing multi-addon outfits (`index > 0`) from having their index clobbered.
- **Vanilla MQ101 / Start Me Up mirror teardown timing (`RacePicker.cpp`):** Raised the alternate-start hijack timeout in `Stage::kWaitAfterMirrorClose` from `2.0s` to `8.0s` of unpaused gameplay (pausing elapsed time while Pause/Loading/MessageBox/Console menus are open) so vanilla `MQ101PlayerScript::OnGetUp` (~`3.6–4.5s`) finishes normally. Still hands off immediately when `TerminalMenu` opens or the player leaves Pre-War Sanctuary, with a late-completion recovery guard if `Tutorial >= 2025` arrives after heavy script lag.
- **Non-destructive MO2 deployment (`tools/deploy_anthrocore.py`):** Replaced `shutil.rmtree` with in-place file copying and preserved user-edited `AnthroCore.ini`.

### Added
- **Headgear equip diagnostics (`RuntimeController.cpp`):** Logs a live `ARMO diag:` dump of `armo->modelArray` (indices, FormIDs, `formRace`, priorities, biped slots, and `MOD2`/`MOD3` paths) whenever `Unrefitted headgear` triggers.
- Bumped `ENGINE_CACHE_VERSION` to `0.1.3-v1`.

---

## [0.1.2] — Pre-RC

### Added
- **Interactive 3D Headgear Refitter & Fit Preview GUI (`Tools/AnthroCore_HeadgearRefitter.exe`, `tools/refit_headgear_gui.py`):**
  - Standalone zero-install Windows executable (no Python environment required) plus public Python source scripts.
  - Auto-detects portable and global MO2 instances (standalone or launched through MO2 USVFS), Vortex/manual Data folders, `discovered_races.json`, and includes one-click **Scan MO2 Mods for Races** and **Scan Mods for Headwear** auto-gatherers (plus an **Include Vanilla + GOTY DLCs** toggle).
  - Live 3D turntable preview (Tab 2) with per-race and global tweak presets: X/Y/Z offsets, **Symmetrical Eye Distance**, **Back Tuck**, scale, snout push, and clearance, plus **Build This Item (Protected)** / **Unprotect** and **incremental dirty-only batch rebuilds** (`.anthrocore_build_cache.json`).
- **Alternate-Start & Hybrid-Hijack Species Picker (`RacePicker.cpp`):** Supports alternate-start mods including SKK Fast Start and Synthetic Player by waiting for setup terminals/fades/Sanctuary exit before prompting.
- **Split release packaging (`tools/deploy_anthrocore.py`):** Generates separate `Core` (`AnthroCore.dll` + scripts) and optional `HeadgearRefitter` (`EXE` + Python scripts) archives.
- **Missing-plugin warning (`RaceRegistry.cpp`):** Logs a warning if a headgear manifest references an ESL/ESP not enabled in the active load order.
- **Documentation (`README.md`):** Added upfront AI-assisted development disclosure, mod author opt-out instructions, bulk headgear refitter scope caveat, and credits to Blazze69.

### Changed & Fixed
- **Top-of-list `ARMA` injection (`RaceRegistry.cpp`):** Injects custom-race headgear `ARMA`s strictly above `HumanRace` (and below any pre-existing hand-crafted custom-race `ARMA`s) in `TESObjectARMO::modelArray` so races using `HumanRace` as `armorParentRace` resolve custom refits properly.
- **Conforming rigid flat-lens eyewear & smooth straps (`tools/refit_headgear.py`):**
  - Solves directly against each race's facial surface for optimal symmetrical V-wrap yaw, brow-to-cheek pitch, and front-bezel seating depth while keeping glass lenses and front bezels rigid and planar.
  - Clamps strap rotation lever arm at cup back, disables closed-hood baffle splitting (`allow_baffle=False`), restricts strap collision to horizontal XY expansion (`horizontal_only=True`), and measures eye-height temple width (`temple_hw`) instead of lower cheek width to eliminate strap distortion and side wings.
  - Welds embedded helmet/gasmask glass panes to their supporting eyecups while separating standalone goggles frames in combo NIFs.
  - Filters out non-humanoid creature/robot `ARMA`s (e.g., `HandyRace`, `FeralGhoulRace`, `SentryBotRace`) even when `HumanRace` was accidentally left in `RNAM`.
  - Fixed collared helmet neck distortion via medial head+neck spine collision and neck Z-damping; stripped floating head whiskers/eyelashes and interior mouth/eye cavities before segmentation; normalized rotated inverse-bind NIFs; excluded protruding ears from hat/hood refitting.
- **Pre-RC ESL plugin compliance (`tools/refit_headgear.py`):** Emits FO4 `1.10.163`-compatible `HEDR 0.95` ESL-flagged (`0x0200`) `ARMA`-only plugins with canonically sorted `MAST` tables, guaranteed `MOD2`/`MOD3` paths, and full FormID remapping (`NAM0`–`NAM3`, `MO2S`/`MO3S`, `SNDD`, `ONAM`).

---

## [0.1.1]

### Added
- **Zero-config NAF / AAF compatibility & Compatibility Audit (`RaceRegistry.cpp`, `MenuFrameworkUI.cpp`):**
  - Ensures `ActorTypeHuman` and `ActorTypeNPC` keywords are present in memory on all discovered playable custom races.
  - Auto-generates `Data/NAF/AnthroCore_raceData.xml` and `Data/AAF/AnthroCore_raceData.xml` when NAF/AAF directories are present.
  - Added **Compatibility Audit** tab to the optional [F4SE Menu Framework](https://www.nexusmods.com/fallout4/mods/105090) panel scanning non-Bethesda `BGSListForm` race lists and Quest Papyrus scripts, plus runtime player gib-readiness status.
- **Zero-conflict runtime headgear `ARMA` linker (`RaceRegistry.cpp`, `tools/refit_headgear.py`):** Links refitted `TESObjectARMA` records into `TESObjectARMO::modelArray` in memory at `kGameDataReady` from `Data/F4SE/Plugins/AnthroCore/headgear/*.txt` with zero `ARMO` plugin overrides.
- **In-game Menu Framework UI & Papyrus API (`MenuFrameworkUI.cpp`, `scripts/AnthroCore_Native.psc`):** Added Settings & Tools, Discovered Races, and Compatibility Audit panels plus `AnthroCore_Native.OpenSpeciesPicker()`.
- **Duplicate-race disambiguation (`RacePicker.cpp`):** Appends source plugin stem when multiple mods define races with the same display name.
- **Post-mirror Spouse LooksMenu & Body-tab camera swing (`RacePicker.cpp`):** Optional post-player spouse customization in `FreeCameraState` with live head-tracking, regular standing pose, and smooth 3/4 full-body camera swing on the Body tab.
- **Face-overlay refitter (`tools/refit_face_overlays.py`).**

### Changed & Fixed
- Replaced console `setrace` with synchronous native `Actor::SwitchRace` + headpart alignment/auditing and F4SE `.f4se` cosave (`'ANTH'`) persistence with Power Armor-safe `originalRace` handling.
- Added native scrollable `MessageBoxMenu` expansion for arbitrarily large race lists.
- Added Main Menu warning when conflicting Player/Spouse override ESPs are active.
- Trimmed unused runtime NIF parser and dead tail-sway stubs; parked per-race height scaling and BodySlide offsets behind opt-in INI toggles (`false` by default).

---

## [0.1.0] — Initial Release

### Added
- **Zero-config, race-agnostic F4SE plugin (`AnthroCore.dll`):**
  - Automatic `TESDataHandler` discovery of playable adult custom humanoid races on `skeleton.nif` (zero per-race JSON required) and `discovered_races.json` export.
  - Slot-agnostic skin tail auto-hiding in Power Armor and on torso-gibbed/disintegrated actors (`RuntimeController.cpp`).
  - MQ101 post-mirror Nate & Nora species picker (`RacePicker.cpp`).
  - Compiled-in Mod Author Opt-Out registry (`AuthorOptOut.h`).
- **Offline geometry & body toolkit (`tools/`):**
  - `anthro_anatomy.py` — Pure geometry-driven head/eye/snout/cranium/ear segmentation across loose files and BA2 archives.
  - `prep_dual_body.py` — Gib-ready `CBBE Body Reduced` / `Fusion Girl Reduced` auditor & builder preserving `7/25` `BSSubIndexTriShape` partitions and optional `BODYTRI` wiring.
  - `build_body_offsets.py` & `deploy_anthrocore.py` — Optional BodyGen offset generator and MO2/ZIP deployment packager.
- **Reproducible CI (`windows-latest`):** GitHub Actions MSVC C++23 build workflow (`.github/workflows/build.yml`) with `CommonLibF4` C++23 compatibility fix.
