#!/usr/bin/env python3
"""
AnthroCore Headgear Refitter — Interactive Desktop GUI.
Wraps tools/refit_headgear.py with:
  - Tab 1 (Batch Refitter): Zero-conflict ESL + F4SE manifest builder & ZIP packager
  - Tab 2 (Preview & Tweak Fit): Interactive 3D shaded turntable preview for any Head NIF +
    specific or random Vanilla/DLC/Modded headwear with live offset/scale/snout/clearance sliders
Zero external dependencies beyond Python's standard Tkinter + NumPy.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import math
import os
import queue
import random
import shutil
import struct
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
import traceback
import zipfile
import numpy as np

IS_FROZEN = getattr(sys, "frozen", False)
TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(sys.executable) if IS_FROZEN else os.path.dirname(TOOLS_DIR)
REFITTER_SCRIPT = os.path.join(TOOLS_DIR, "refit_headgear.py")

if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

from anthro_anatomy import VirtualAssetResolver, discover_races_in_plugin, extract_nif_vertices_headspace
import refit_headgear as rh


def detect_fo4_data() -> str:
    """Auto-detect Fallout 4 Data folder from Windows registry or common Steam paths."""
    if sys.platform == "win32":
        try:
            import winreg
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                for sub in (
                    r"SOFTWARE\WOW6432Node\Bethesda Softworks\Fallout4",
                    r"SOFTWARE\Bethesda Softworks\Fallout4",
                ):
                    try:
                        with winreg.OpenKey(hive, sub) as k:
                            inst, _ = winreg.QueryValueEx(k, "Installed Path")
                            cand = os.path.join(inst, "Data")
                            if os.path.isdir(cand):
                                return cand
                    except OSError:
                        pass
        except Exception:
            pass

    for cand in (
        r"C:\Program Files (x86)\Steam\steamapps\common\Fallout 4\Data",
        r"C:\SteamLibrary\steamapps\common\Fallout 4\Data",
        r"D:\SteamLibrary\steamapps\common\Fallout 4\Data",
        r"E:\SteamLibrary\steamapps\common\Fallout 4\Data",
    ):
        if os.path.isdir(cand):
            return cand
    return ""


def _decode_mo2_ini_val(val: str) -> str:
    v = val.strip()
    if v.startswith("@ByteArray(") and v.endswith(")"):
        v = v[len("@ByteArray("):-1]
    return v.replace("\\\\", "\\")


def _parse_mo2_ini(ini_path: str) -> dict:
    """Parse a portable or global ModOrganizer.ini (Qt format) without external deps."""
    inst_dir = os.path.dirname(os.path.abspath(ini_path))
    raw: dict[str, str] = {}
    try:
        with open(ini_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith(("#", ";", "[")) or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                raw[k.strip().lower()] = _decode_mo2_ini_val(v)
    except OSError:
        return {}

    base_dir = raw.get("base_directory", "") or inst_dir
    base_dir = os.path.normpath(base_dir.replace("/", os.sep))

    def resolve_dir(key: str, default_sub: str) -> str:
        val = raw.get(key, "")
        if not val:
            return os.path.join(base_dir, default_sub)
        val = val.replace("%BASE_DIR%", base_dir).replace("/", os.sep)
        return os.path.normpath(val)

    mods_dir = resolve_dir("mod_directory", "mods")
    ow_dir = resolve_dir("overwrite_directory", "overwrite")
    prof_dir = resolve_dir("profiles_directory", "profiles")
    game_path = os.path.normpath(raw.get("gamepath", "").replace("/", os.sep)) if raw.get("gamepath") else ""
    game_data = os.path.join(game_path, "Data") if game_path and os.path.isdir(os.path.join(game_path, "Data")) else ""
    return {
        "ini_path": ini_path,
        "inst_dir": inst_dir,
        "base_dir": base_dir,
        "mods_dir": mods_dir if os.path.isdir(mods_dir) else "",
        "overwrite_dir": ow_dir if os.path.isdir(ow_dir) else "",
        "profiles_dir": prof_dir if os.path.isdir(prof_dir) else "",
        "selected_profile": raw.get("selected_profile", ""),
        "game_path": game_path,
        "game_data": game_data,
        "game_name": raw.get("gamename", ""),
    }


def _is_fo4_mo2_instance(info: dict) -> bool:
    if not info:
        return False
    gn = info.get("game_name", "").lower()
    gp = info.get("game_path", "").lower()
    if "vr" in gn or "vr" in os.path.basename(gp):
        return False
    if "fallout 4" in gn or "fallout4" in gn:
        return True
    if os.path.basename(gp) in ("fallout 4", "fallout4"):
        return True
    gd = info.get("game_data", "")
    return bool(gd and os.path.isfile(os.path.join(gd, "Fallout4.esm")))


def _detect_live_mo2_launch() -> tuple[bool, str]:
    """
    Detect whether this process was launched through Mod Organizer 2 on Windows:
      1) Checks if MO2's USVFS hook DLL (usvfs_x64.dll / usvfs_x86.dll) is loaded in-process.
      2) Walks Win32 parent processes to locate a running ModOrganizer.exe ancestor and its directory.
    Returns (via_mo2, mo2_exe_dir).
    """
    if sys.platform != "win32":
        return False, ""

    usvfs_loaded = False
    mo2_dir = ""
    try:
        k32 = ctypes.windll.kernel32
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE
        for dll in ("usvfs_x64.dll", "usvfs_x86.dll"):
            if k32.GetModuleHandleW(dll):
                usvfs_loaded = True
                break
    except Exception:
        pass

    try:
        TH32CS_SNAPPROCESS = 0x00000002
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = ctypes.windll.kernel32
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap and snap != wintypes.HANDLE(-1).value:
            try:
                pe = PROCESSENTRY32W()
                pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                proc_map: dict[int, tuple[int, str]] = {}
                if k32.Process32FirstW(snap, ctypes.byref(pe)):
                    while True:
                        proc_map[int(pe.th32ProcessID)] = (int(pe.th32ParentProcessID), pe.szExeFile)
                        if not k32.Process32NextW(snap, ctypes.byref(pe)):
                            break
                cur = os.getpid()
                seen: set[int] = set()
                for _ in range(8):
                    if cur in seen or cur not in proc_map:
                        break
                    seen.add(cur)
                    ppid, _name = proc_map[cur]
                    if ppid in proc_map and proc_map[ppid][1].lower() == "modorganizer.exe":
                        hproc = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, ppid)
                        if hproc:
                            try:
                                buf = ctypes.create_unicode_buffer(1024)
                                sz = wintypes.DWORD(1024)
                                if k32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)) and buf.value:
                                    mo2_dir = os.path.dirname(os.path.abspath(buf.value))
                            finally:
                                k32.CloseHandle(hproc)
                        break
                    cur = ppid
            finally:
                k32.CloseHandle(snap)
    except Exception:
        pass

    return (usvfs_loaded or bool(mo2_dir)), mo2_dir


def _read_mo2_current_instance() -> str:
    """Read MO2's active global instance name from HKCU registry if present."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg
        for sub in (r"Software\Mod Organizer Team\Mod Organizer", r"Software\Mod Organizer Team\Mod Organizer 2"):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
                    val, _ = winreg.QueryValueEx(k, "CurrentInstance")
                    if isinstance(val, str) and val.strip():
                        return val.strip()
            except OSError:
                pass
    except Exception:
        pass
    return ""


def _esp_has_race_grup(esp_path: str) -> bool:
    """Ultra-fast (<0.2ms) top-level GRUP header check: returns True iff plugin defines a RACE group."""
    try:
        with open(esp_path, "rb") as f:
            hdr = f.read(24)
            if len(hdr) < 24 or hdr[:4] != b"TES4":
                return False
            tes4_sz = struct.unpack_from("<I", hdr, 4)[0]
            pos = 24 + tes4_sz
            f.seek(0, os.SEEK_END)
            end = f.tell()
            while pos + 24 <= end:
                f.seek(pos)
                gh = f.read(24)
                if len(gh) < 24:
                    break
                sig = gh[:4]
                sz = struct.unpack_from("<I", gh, 4)[0]
                if sig == b"GRUP":
                    if gh[8:12] == b"RACE":
                        return True
                    if sz < 24:
                        break
                    pos += sz
                else:
                    pos += 24 + sz
    except OSError:
        pass
    return False


def detect_mo2_environment(fo4_data: str) -> dict:
    """
    Auto-detect Mod Organizer 2 environment (Portable OR Global, launched via MO2 USVFS OR standalone).
    Zero hardcoded personal paths. Priority:
      1) Live parent ModOrganizer.exe (portable ModOrganizer.ini OR active registry CurrentInstance)
      2) Executable / script ancestor walk (e.g. <MO2>/mods/AnthroCore/Tools/AnthroCore_HeadgearRefitter.exe)
      3) Global %LOCALAPPDATA%/ModOrganizer/* Fallout 4 instances (preferring CurrentInstance / newest manifest)
    """
    via_mo2, mo2_parent_dir = _detect_live_mo2_launch()
    cur_inst = _read_mo2_current_instance()
    local_app = os.environ.get("LOCALAPPDATA", "")
    mo2_global_root = os.path.join(local_app, "ModOrganizer") if local_app else ""

    instances: list[tuple[int, dict]] = []  # (priority_rank_lower_is_better, parsed_info)
    seen_inis: set[str] = set()

    def add_ini(ini_path: str, prio: int):
        if not ini_path or not os.path.isfile(ini_path):
            return
        key = os.path.normcase(os.path.abspath(ini_path))
        if key in seen_inis:
            return
        seen_inis.add(key)
        info = _parse_mo2_ini(ini_path)
        if _is_fo4_mo2_instance(info):
            instances.append((prio, info))

    # 1) Live ModOrganizer.exe parent folder (Portable MO2 when portable.txt present or no global CurrentInstance)
    is_portable_live = bool(
        mo2_parent_dir
        and (
            os.path.isfile(os.path.join(mo2_parent_dir, "portable.txt"))
            or not cur_inst
            or cur_inst.lower() == "portable"
        )
    )
    if mo2_parent_dir:
        add_ini(os.path.join(mo2_parent_dir, "ModOrganizer.ini"), prio=1 if is_portable_live else 2)

    # 2) Active MO2 registry CurrentInstance (Global MO2)
    if cur_inst and cur_inst.lower() != "portable" and mo2_global_root:
        add_ini(os.path.join(mo2_global_root, cur_inst, "ModOrganizer.ini"), prio=1 if (via_mo2 and not is_portable_live) else 2)

    # 3) Ancestor directory walk from our executable/script (detects <MO2>/mods/AnthroCore/Tools/...)
    fallback_mods_dir = ""
    start_dir = os.path.dirname(os.path.abspath(sys.executable if IS_FROZEN else __file__))
    cur_d = start_dir
    for _ in range(6):
        add_ini(os.path.join(cur_d, "ModOrganizer.ini"), prio=3)
        if not fallback_mods_dir and os.path.basename(cur_d).lower() == "mods" and os.path.isdir(cur_d):
            # Confirm it looks like an MO2 mods folder (sibling subdirs with meta.ini or AnthroCore)
            try:
                for sub in os.listdir(cur_d):
                    sp = os.path.join(cur_d, sub)
                    if os.path.isdir(sp) and os.path.isfile(os.path.join(sp, "meta.ini")):
                        fallback_mods_dir = os.path.normpath(cur_d)
                        break
            except OSError:
                pass
        parent = os.path.dirname(cur_d)
        if parent == cur_d:
            break
        cur_d = parent

    # 4) All other global MO2 Fallout 4 instances in %LOCALAPPDATA%\ModOrganizer
    if mo2_global_root and os.path.isdir(mo2_global_root):
        try:
            for inst in os.listdir(mo2_global_root):
                add_ini(os.path.join(mo2_global_root, inst, "ModOrganizer.ini"), prio=5)
        except OSError:
            pass

    instances.sort(key=lambda x: (x[0], -(os.path.getmtime(x[1]["ini_path"]) if os.path.isfile(x[1]["ini_path"]) else 0)))
    chosen = instances[0][1] if instances else {}
    mo2_mods = chosen.get("mods_dir", "") or fallback_mods_dir
    mo2_ow = chosen.get("overwrite_dir", "")
    mo2_base = chosen.get("base_dir", "")
    mo2_game_data = chosen.get("game_data", "")

    # Gather candidate discovered_races.json locations across USVFS/Data + all detected FO4 MO2 instances
    effective_data = mo2_game_data if (via_mo2 and mo2_game_data) else (fo4_data or mo2_game_data)
    json_cands: list[tuple[int, float, str, str]] = []  # (boost, mtime, path, mods_dir)
    seen_j: set[str] = set()

    def add_json(jpath: str, mdir: str, boost: int = 0):
        if not jpath or not os.path.isfile(jpath):
            return
        jk = os.path.normcase(os.path.abspath(jpath))
        if jk in seen_j:
            return
        seen_j.add(jk)
        json_cands.append((boost, os.path.getmtime(jpath), os.path.normpath(jpath), mdir))

    if effective_data and os.path.isdir(effective_data):
        add_json(
            os.path.join(effective_data, "F4SE", "Plugins", "AnthroCore", "discovered_races.json"),
            mo2_mods,
            boost=1 if via_mo2 else 0,
        )
    if fo4_data and os.path.isdir(fo4_data):
        add_json(
            os.path.join(fo4_data, "F4SE", "Plugins", "AnthroCore", "discovered_races.json"),
            mo2_mods,
            boost=1 if via_mo2 else 0,
        )
    for _prio, info in instances:
        ow = info.get("overwrite_dir", "")
        md = info.get("mods_dir", "") or mo2_mods
        if ow:
            add_json(os.path.join(ow, "F4SE", "Plugins", "AnthroCore", "discovered_races.json"), md)
        if md:
            add_json(os.path.join(md, "AnthroCore", "F4SE", "Plugins", "AnthroCore", "discovered_races.json"), md)
    if fallback_mods_dir:
        add_json(os.path.join(fallback_mods_dir, "AnthroCore", "F4SE", "Plugins", "AnthroCore", "discovered_races.json"), fallback_mods_dir)

    json_cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
    discovered_json = json_cands[0][2] if json_cands else ""
    if not mo2_mods and json_cands:
        mo2_mods = json_cands[0][3]

    return {
        "via_mo2": via_mo2,
        "mo2_base": mo2_base,
        "mo2_mods": mo2_mods,
        "mo2_overwrite": mo2_ow,
        "mo2_profiles": chosen.get("profiles_dir", ""),
        "mo2_profile": chosen.get("selected_profile", ""),
        "mo2_game_data": mo2_game_data,
        "discovered_json": discovered_json,
    }


def detect_discovered_json_and_mo2_mods(fo4_data: str) -> tuple[str, str]:
    """Compatibility wrapper returning (discovered_races.json path, MO2 mods folder)."""
    env = detect_mo2_environment(fo4_data)
    return env["discovered_json"], env["mo2_mods"]


def _full_tris(verts: np.ndarray, tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Keep 100% of triangles (zero decimation holes) for crisp pixel-exact Z-buffer rendering."""
    return verts, tris


def _extract_headgear_tris_hs(nif_bytes: bytes) -> tuple[np.ndarray, np.ndarray]:
    """Extract combined head-space vertices & triangles from a headgear NIF for 3D preview."""
    nf = rh.NifFile(nif_bytes)
    all_v, all_t = [], []
    v_off = 0
    for i in range(nf.num_blocks):
        if nf.block_type(i) in ("BSTriShape", "BSSubIndexTriShape"):
            ts = rh.parse_trishape(nf, i)
            if ts["num_verts"] == 0 or not ts["tris"]:
                continue
            v = np.asarray(ts["verts"], dtype=np.float32)
            M_xf, off_xf = rh.detect_shape_headspace_xform(nf, ts, v)
            v = (v @ M_xf.T) + off_xf[None, :]
            t = np.asarray(ts["tris"], dtype=np.int32) + v_off
            all_v.append(v)
            all_t.append(t)
            v_off += len(v)
    if not all_v:
        return np.zeros((0, 3), dtype=np.float32), np.zeros((0, 3), dtype=np.int32)
    return np.vstack(all_v), np.vstack(all_t)


def _load_headgear_catalog(fo4_data: str, extra_gear_esps: list[str]) -> tuple[list[dict], VirtualAssetResolver]:
    """Scan Vanilla + DLCs + optional modded gear ESPs to build a previewable headgear catalog."""
    gear_esps = list(extra_gear_esps)
    if not gear_esps and os.path.isdir(fo4_data):
        for esm in rh.BETHESDA_GEAR_ESMS:
            p = os.path.join(fo4_data, esm)
            if os.path.isfile(p):
                gear_esps.append(p)

    roots = []
    for ep in gear_esps:
        d = os.path.dirname(os.path.abspath(ep))
        if d not in roots:
            roots.append(d)
    if os.path.isdir(fo4_data) and fo4_data not in roots:
        roots.append(fo4_data)

    resolver = VirtualAssetResolver(roots)
    arma_by_key: dict[tuple[str, int], dict] = {}
    items: list[dict] = []

    # Pass 1: gather ARMAs (including RNAM & Additional Races so Dogmeat/creature ARMAs are skipped)
    for ep in gear_esps:
        if not os.path.isfile(ep):
            continue
        pname = os.path.basename(ep)
        masters, by_sig = rh.scan_plugin_records_with_flags(ep, {b"ARMA"})
        for fid, (_rflags, subs) in by_sig.get(b"ARMA", {}).items():
            own, lfid = rh.owner_and_local(fid, masters, pname)
            bod2 = 0
            rnam = 0
            adds: list[int] = []
            mod2 = mod3 = ""
            edid = ""
            for s, d in subs:
                if s == b"EDID":
                    edid = d.rstrip(b"\x00").decode("latin1", errors="ignore")
                elif s == b"BOD2" and len(d) >= 4:
                    bod2 = struct.unpack_from("<I", d, 0)[0]
                elif s == b"RNAM" and len(d) == 4:
                    rnam = struct.unpack_from("<I", d, 0)[0]
                elif s == b"MODL" and len(d) == 4:
                    adds.append(struct.unpack_from("<I", d, 0)[0])
                elif s == b"MOD2":
                    mod2 = d.rstrip(b"\x00").decode("latin1", errors="ignore")
                elif s == b"MOD3":
                    mod3 = d.rstrip(b"\x00").decode("latin1", errors="ignore")
            is_human = (rnam == rh.HUMAN_RACE_FID) or (rh.HUMAN_RACE_FID in adds)
            arma_by_key[(own.lower(), lfid)] = {
                "edid": edid, "bod2": bod2, "mod2": mod2, "mod3": mod3, "is_human": is_human,
            }

    # Pass 2: gather playable human headgear ARMOs (exact parity with refit_headgear.py filters)
    seen_edids: set[str] = set()
    for ep in gear_esps:
        if not os.path.isfile(ep):
            continue
        pname = os.path.basename(ep)
        masters, by_sig = rh.scan_plugin_records_with_flags(ep, {b"ARMO"})
        for fid, (rflags, subs) in by_sig.get(b"ARMO", {}).items():
            if rflags & 0x00000004:  # Non-Playable
                continue
            edid = ""
            bod2 = 0
            modls: list[int] = []
            is_pa = False
            for s, d in subs:
                if s == b"EDID":
                    edid = d.rstrip(b"\x00").decode("latin1", errors="ignore")
                elif s == b"BOD2" and len(d) >= 4:
                    bod2 = struct.unpack_from("<I", d, 0)[0]
                elif s == b"MODL" and len(d) >= 4:
                    modls.append(struct.unpack_from("<I", d, 0)[0])
                elif s == b"KWDA":
                    for off in range(0, len(d) - 3, 4):
                        kw = struct.unpack_from("<I", d, off)[0]
                        if (kw & 0x00FFFFFF) == 0x0004D8A1:
                            is_pa = True
            # Skip Power Armor, non-headgear, and full-body outfits (Slot 33 = 0x00000008)
            if is_pa or not (bod2 & rh.HEADGEAR_SLOT_MASK) or (bod2 & 0x00000008) or not edid or edid in seen_edids:
                continue
            el = edid.lower()
            if any(b in el for b in ("skin", "powerarmor", "armor_power", "pa_", "pipboy", "creature", "supermutant", "ghoul", "robot_body", "dummy", "test", "donotplace", "wig")):
                continue
            for mf in modls:
                own, lfid = rh.owner_and_local(mf, masters, pname)
                ad = arma_by_key.get((own.lower(), lfid))
                if not ad or not ad["is_human"] or (ad["bod2"] & 0x00000008):
                    continue
                nif_rel = ad["mod3"] or ad["mod2"]
                if not nif_rel:
                    continue
                seen_edids.add(edid)
                items.append({
                    "label": f"{edid}  [{pname}]",
                    "edid": edid,
                    "plugin": pname,
                    "bod2": bod2 | ad["bod2"],
                    "nif_rel": nif_rel,
                })
                break

    items.sort(key=lambda x: x["edid"].lower())
    return items, resolver


def _discover_heads_from_race_esps(race_esps: list[str], fo4_data: str) -> list[dict]:
    """Auto-discover Female & Male custom head NIFs (loose or inside BA2s) from Race ESP(s)."""
    if not race_esps:
        return []
    roots: list[str] = []
    for ep in race_esps:
        d = os.path.dirname(os.path.abspath(ep))
        if d not in roots:
            roots.append(d)
    if os.path.isdir(fo4_data) and fo4_data not in roots:
        roots.append(fo4_data)

    resolver = VirtualAssetResolver(roots)
    heads: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for ep in race_esps:
        if not os.path.isfile(ep):
            continue
        pname = os.path.basename(ep)
        try:
            fps = discover_races_in_plugin(ep, resolver)
        except Exception:
            continue
        for fp in fps:
            if not fp.head_nif:
                continue
            sex_lbl = fp.gender.capitalize() if fp.gender else "Any"
            key = (fp.race_edid.lower(), sex_lbl)
            if key in seen:
                continue
            hraw = resolver.read_bytes(fp.head_nif, prefix="meshes")
            if not hraw:
                continue
            eraw = resolver.read_bytes(fp.eyes_nif, prefix="meshes") if fp.eyes_nif else None
            seen.add(key)
            heads.append({
                "label": f"{fp.race_edid} ({sex_lbl})  [{pname}]",
                "edid": fp.race_edid,
                "sex": sex_lbl,
                "plugin": pname,
                "head_nif": fp.head_nif,
                "head_bytes": hraw,
                "eyes_bytes": eraw,
            })
    heads.sort(key=lambda x: (x["edid"].lower(), x["sex"]))
    return heads


class HeadgearRefitGUI(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("AnthroCore — Headgear Refitter & Fit Preview")
        self.geometry("960x740")
        self.minsize(860, 660)

        style = ttk.Style(self)
        for theme in ("vista", "clam", "default"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break

        self._cancel_event = threading.Event()
        self._log_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._running = False

        # Batch tab state (auto-detect FO4 Data & MO2 mods folder immediately)
        init_fo4 = detect_fo4_data()
        self._mo2_env = detect_mo2_environment(init_fo4)
        if self._mo2_env["mo2_game_data"] and (self._mo2_env["via_mo2"] or not init_fo4):
            init_fo4 = self._mo2_env["mo2_game_data"]
        self.fo4_data_var = tk.StringVar(value=init_fo4)
        self.mo2_mods_var = tk.StringVar(value=self._mo2_env["mo2_mods"])
        self.patch_name_var = tk.StringVar(value="AnthroCore_HeadgearRefits")
        self._last_patch_name = self.patch_name_var.get()

        if self._mo2_env["mo2_mods"]:
            default_out = os.path.join(self._mo2_env["mo2_mods"], self._last_patch_name)
        elif IS_FROZEN:
            default_out = os.path.join(REPO_ROOT, self._last_patch_name)
        else:
            default_out = os.path.join(REPO_ROOT, "work", self._last_patch_name)
        self.out_dir_var = tk.StringVar(value=default_out)
        self.patch_name_var.trace_add("write", self._on_patch_name_changed)
        self.clean_out_var = tk.BooleanVar(value=True)
        self.make_zip_var = tk.BooleanVar(value=False)
        self.apply_tweaks_to_batch_var = tk.BooleanVar(value=True)

        self.cat_eyewear = tk.BooleanVar(value=True)
        self.cat_mask = tk.BooleanVar(value=True)
        self.cat_hat = tk.BooleanVar(value=True)
        self.cat_helmet = tk.BooleanVar(value=True)

        self._race_esps: list[str] = []
        self._gear_esps: list[str] = []

        # Preview & Tweak tab state
        self.head_nif_var = tk.StringVar(value="")
        self.gear_select_var = tk.StringVar(value="")
        self.show_vanilla_var = tk.BooleanVar(value=False)
        self.preview_qa_var = tk.StringVar(value="Select a target Head .nif and a headwear item to preview fit.")

        self.tw_ox = tk.DoubleVar(value=0.0)
        self.tw_oy = tk.DoubleVar(value=0.0)
        self.tw_oz = tk.DoubleVar(value=0.0)
        self.tw_scale = tk.DoubleVar(value=1.0)
        self.tw_snout = tk.DoubleVar(value=1.0)
        self.tw_clear = tk.DoubleVar(value=0.0)

        self._catalog: list[dict] = []
        self._detected_heads: list[dict] = []
        self._resolver: VirtualAssetResolver | None = None
        self._head_bytes: bytes | None = None
        self._head_mesh: tuple[np.ndarray, np.ndarray] | None = None
        self._refitter: rh.AgnosticHeadgearRefitter | None = None
        self._gear_bytes: bytes | None = None
        self._gear_meta: dict = {"bod2": rh.SLOT_HEADTOP, "edid": "PreviewGear"}
        self._orig_gear_mesh: tuple[np.ndarray, np.ndarray] | None = None
        self._fit_gear_mesh: tuple[np.ndarray, np.ndarray] | None = None
        self._fit_pen_mask: np.ndarray | None = None

        # 3D Orbit camera state (radians)
        self._cam_yaw = math.radians(32.0)
        self._cam_pitch = math.radians(10.0)
        self._cam_zoom = 1.0
        self._drag_last: tuple[int, int] | None = None
        self._tweak_after_id: str | None = None
        self._photo_ref: tk.PhotoImage | None = None
        self._hq_after_id: str | None = None

        self._build_ui()
        self.after(100, self._poll_log_queue)
        self.after(200, self._auto_import_on_startup)

    # ------------------------------------------------------------------ UI Construction
    def _build_ui(self):
        outer = ttk.Frame(self, padding=8)
        outer.pack(fill=tk.BOTH, expand=True)

        hdr = ttk.Frame(outer)
        hdr.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(hdr, text="AnthroCore Headgear Refitter", font=("Segoe UI", 14, "bold")).pack(side=tk.LEFT)
        ttk.Label(
            hdr,
            text="Zero-conflict ESL + F4SE manifest builder & interactive 3D fit preview",
            foreground="#555555",
        ).pack(side=tk.LEFT, padx=(12, 0), pady=(4, 0))

        self.nb = ttk.Notebook(outer)
        self.nb.pack(fill=tk.BOTH, expand=True)

        self.tab_batch = ttk.Frame(self.nb, padding=8)
        self.tab_preview = ttk.Frame(self.nb, padding=8)
        self.nb.add(self.tab_batch, text="  1. Batch Refitter  ")
        self.nb.add(self.tab_preview, text="  2. Preview & Tweak Fit  ")

        self._build_batch_tab(self.tab_batch)
        self._build_preview_tab(self.tab_preview)

    def _build_batch_tab(self, root: ttk.Frame):
        # 1. Fallout 4 Data & Auto-Detected MO2 Mods Folder
        f_data = ttk.LabelFrame(root, text="1. Game & Mod Manager Folders", padding=8)
        f_data.pack(fill=tk.X, pady=4)

        d_row1 = ttk.Frame(f_data)
        d_row1.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(d_row1, text="Fallout 4 Data:", width=16).pack(side=tk.LEFT)
        ttk.Entry(d_row1, textvariable=self.fo4_data_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        ttk.Button(d_row1, text="Browse...", command=self._browse_fo4_data).pack(side=tk.LEFT)

        d_row2 = ttk.Frame(f_data)
        d_row2.pack(fill=tk.X)
        mo2_lbl = "MO2 Mods Folder:"
        ttk.Label(d_row2, text=mo2_lbl, width=16).pack(side=tk.LEFT)
        ttk.Entry(d_row2, textvariable=self.mo2_mods_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.mo2_badge_lbl = ttk.Label(
            d_row2,
            text=("(via MO2)" if self._mo2_env.get("via_mo2") and self._mo2_env.get("mo2_mods")
                  else ("(auto-detected)" if self._mo2_env.get("mo2_mods") else "(optional)")),
            foreground=("#2e7d32" if self._mo2_env.get("mo2_mods") else "#666666"),
            font=("Segoe UI", 8, "bold" if self._mo2_env.get("via_mo2") else "normal"),
        )
        self.mo2_badge_lbl.pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(d_row2, text="Browse...", command=self._browse_mo2_mods).pack(side=tk.LEFT)

        # 2. Target Race Plugins
        f_race = ttk.LabelFrame(root, text="2. Target Custom Race Plugin(s) (.esp / .esm / .esl)", padding=8)
        f_race.pack(fill=tk.BOTH, expand=False, pady=4)

        r_list_frame = ttk.Frame(f_race)
        r_list_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 8))
        self.race_listbox = tk.Listbox(r_list_frame, height=5, selectmode=tk.EXTENDED)
        r_scroll = ttk.Scrollbar(r_list_frame, orient=tk.VERTICAL, command=self.race_listbox.yview)
        self.race_listbox.config(yscrollcommand=r_scroll.set)
        self.race_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        r_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        r_btns = ttk.Frame(f_race)
        r_btns.pack(side=tk.RIGHT, fill=tk.Y)
        ttk.Button(r_btns, text="Add Race ESP...", width=24, command=self._add_race_esps).pack(pady=1)
        ttk.Button(r_btns, text="Import discovered_races.json", width=24, command=self._import_discovered_json).pack(pady=1)
        ttk.Button(r_btns, text="Scan MO2 Mods for Races", width=24, command=self._scan_mo2_mods_for_races).pack(pady=1)
        ttk.Button(r_btns, text="Remove Selected", width=24, command=self._remove_selected_races).pack(pady=1)
        ttk.Button(r_btns, text="Clear All", width=24, command=self._clear_races).pack(pady=1)

        # 3. Headgear Scope & Optional Modded Gear ESPs
        f_gear = ttk.LabelFrame(
            root,
            text="3. Headgear Sources (leave list empty for Vanilla + all installed GOTY DLCs)",
            padding=8,
        )
        f_gear.pack(fill=tk.X, pady=4)

        cats = ttk.Frame(f_gear)
        cats.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(cats, text="Categories:").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Checkbutton(cats, text="Eyewear (Glasses/Goggles)", variable=self.cat_eyewear).pack(side=tk.LEFT, padx=6)
        ttk.Checkbutton(cats, text="Masks / Bandanas", variable=self.cat_mask).pack(side=tk.LEFT, padx=6)
        ttk.Checkbutton(cats, text="Hats / Hoods", variable=self.cat_hat).pack(side=tk.LEFT, padx=6)
        ttk.Checkbutton(cats, text="Full Helmets", variable=self.cat_helmet).pack(side=tk.LEFT, padx=6)

        g_row = ttk.Frame(f_gear)
        g_row.pack(fill=tk.X)
        self.gear_listbox = tk.Listbox(g_row, height=3, selectmode=tk.EXTENDED)
        g_scroll = ttk.Scrollbar(g_row, orient=tk.VERTICAL, command=self.gear_listbox.yview)
        self.gear_listbox.config(yscrollcommand=g_scroll.set)
        self.gear_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        g_scroll.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 8))

        g_btns = ttk.Frame(g_row)
        g_btns.pack(side=tk.RIGHT, fill=tk.Y)
        ttk.Button(g_btns, text="Add Gear ESP...", width=18, command=self._add_gear_esps).pack(pady=2)
        ttk.Button(g_btns, text="Remove Selected", width=18, command=self._remove_selected_gear).pack(pady=2)

        # 4. Output Settings
        f_out = ttk.LabelFrame(root, text="4. Output Folder & Packaging", padding=8)
        f_out.pack(fill=tk.X, pady=4)

        o_row1 = ttk.Frame(f_out)
        o_row1.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(o_row1, text="Output Folder:", width=14).pack(side=tk.LEFT)
        ttk.Entry(o_row1, textvariable=self.out_dir_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        ttk.Button(o_row1, text="Browse...", command=self._browse_out_dir).pack(side=tk.LEFT)

        o_row2 = ttk.Frame(f_out)
        o_row2.pack(fill=tk.X)
        ttk.Label(o_row2, text="Patch Name:", width=14).pack(side=tk.LEFT)
        ttk.Entry(o_row2, textvariable=self.patch_name_var, width=26).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Checkbutton(o_row2, text="Clean output first", variable=self.clean_out_var).pack(side=tk.LEFT, padx=5)
        ttk.Checkbutton(o_row2, text="Also create .zip", variable=self.make_zip_var).pack(side=tk.LEFT, padx=5)
        ttk.Checkbutton(o_row2, text="Apply Preview Tweaks", variable=self.apply_tweaks_to_batch_var).pack(side=tk.LEFT, padx=5)

        # Action bar
        actions = ttk.Frame(root)
        actions.pack(fill=tk.X, pady=6)
        self.btn_run = ttk.Button(actions, text="Build Headgear Refit Pack", command=self._start_build)
        self.btn_run.pack(side=tk.LEFT, ipadx=12, ipady=4)
        self.btn_cancel = ttk.Button(actions, text="Cancel", command=self._cancel_build, state=tk.DISABLED)
        self.btn_cancel.pack(side=tk.LEFT, padx=8, ipadx=6, ipady=4)
        ttk.Button(actions, text="Open Output Folder", command=self._open_out_dir).pack(side=tk.RIGHT, ipadx=6, ipady=4)

        self.progress = ttk.Progressbar(actions, mode="indeterminate", length=200)
        self.progress.pack(side=tk.RIGHT, padx=(6, 12))
        self.progress_lbl = ttk.Label(actions, text="", font=("Consolas", 9))
        self.progress_lbl.pack(side=tk.RIGHT, padx=(4, 2))

        # Log output
        f_log = ttk.LabelFrame(root, text="Build Log & QA Summary", padding=6)
        f_log.pack(fill=tk.BOTH, expand=True, pady=(2, 0))
        self.log_text = scrolledtext.ScrolledText(
            f_log, height=9, state=tk.DISABLED, font=("Consolas", 9), wrap=tk.WORD
        )
        self.log_text.pack(fill=tk.BOTH, expand=True)
        self._append_log("Ready. Add race ESP(s) (or import discovered_races.json), optionally test fit in Tab 2, and click Build.\n")

    def _build_preview_tab(self, root: ttk.Frame):
        # Top selection bars
        sel = ttk.LabelFrame(root, text="Preview Meshes", padding=8)
        sel.pack(fill=tk.X, pady=(0, 6))

        r1 = ttk.Frame(sel)
        r1.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(r1, text="Target Head Mesh:", width=16).pack(side=tk.LEFT)
        self.head_combo = ttk.Combobox(r1, textvariable=self.head_nif_var, state="readonly")
        self.head_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.head_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_detected_head_selected())
        ttk.Button(r1, text="Auto-Detect Heads", command=self._auto_detect_heads_ui).pack(side=tk.LEFT, padx=2)
        ttk.Button(r1, text="Browse Head .nif...", command=self._browse_head_nif).pack(side=tk.LEFT, padx=(2, 0))

        r2 = ttk.Frame(sel)
        r2.pack(fill=tk.X)
        ttk.Label(r2, text="Headwear Item:", width=16).pack(side=tk.LEFT)
        self.gear_combo = ttk.Combobox(r2, textvariable=self.gear_select_var, state="readonly")
        self.gear_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.gear_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_catalog_gear_selected())
        ttk.Button(r2, text="Load Catalog", command=self._load_catalog_ui).pack(side=tk.LEFT, padx=2)
        ttk.Button(r2, text="Random", command=self._pick_random_gear).pack(side=tk.LEFT, padx=2)
        ttk.Button(r2, text="Browse Gear .nif...", command=self._browse_gear_nif).pack(side=tk.LEFT, padx=(2, 0))

        # Split area: Left 3D Canvas | Right Tweak Sliders
        body = ttk.Frame(root)
        body.pack(fill=tk.BOTH, expand=True)

        left = ttk.Frame(body)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 8))

        cam_bar = ttk.Frame(left)
        cam_bar.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(cam_bar, text="View (drag to orbit, scroll to zoom):").pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(cam_bar, text="Front", width=7, command=lambda: self._set_cam(0, 8)).pack(side=tk.LEFT, padx=2)
        ttk.Button(cam_bar, text="3/4", width=7, command=lambda: self._set_cam(35, 10)).pack(side=tk.LEFT, padx=2)
        ttk.Button(cam_bar, text="Side", width=7, command=lambda: self._set_cam(90, 6)).pack(side=tk.LEFT, padx=2)
        ttk.Button(cam_bar, text="Back", width=7, command=lambda: self._set_cam(180, 10)).pack(side=tk.LEFT, padx=2)
        ttk.Checkbutton(
            cam_bar, text="Show Unfitted Overlay", variable=self.show_vanilla_var, command=self._render_3d
        ).pack(side=tk.RIGHT)

        self.canvas = tk.Canvas(left, bg="#181c24", highlightthickness=1, highlightbackground="#3a4252")
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind("<ButtonPress-1>", self._on_canvas_press)
        self.canvas.bind("<B1-Motion>", self._on_canvas_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_canvas_release)
        self.canvas.bind("<MouseWheel>", self._on_canvas_wheel)
        self.canvas.bind("<Configure>", lambda _e: self._schedule_hq_render(80))

        qa_bar = ttk.Label(left, textvariable=self.preview_qa_var, font=("Consolas", 9), padding=(2, 4))
        qa_bar.pack(fill=tk.X)

        # Right panel: Tweak sliders
        right = ttk.LabelFrame(body, text="Fit Tweaks (Live Preview)", padding=10, width=315)
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)

        self._tweak_labels: list[tuple[tk.DoubleVar, ttk.Label, str]] = []
        slider_specs = [
            ("Offset X (Left / Right)", self.tw_ox, -3.0, 3.0, "{:+.2f}"),
            ("Offset Y (Back / Fwd)", self.tw_oy, -4.0, 4.0, "{:+.2f}"),
            ("Offset Z (Down / Up)", self.tw_oz, -4.0, 4.0, "{:+.2f}"),
            ("Scale Multiplier", self.tw_scale, 0.80, 1.25, "{:.2f}x"),
            ("Snout Push Mult", self.tw_snout, 0.00, 1.50, "{:.2f}x"),
            ("Extra Clearance", self.tw_clear, -0.30, 1.20, "{:+.2f}"),
        ]
        for title, var, lo, hi, fmt_s in slider_specs:
            row_hdr = ttk.Frame(right)
            row_hdr.pack(fill=tk.X, pady=(6, 0))
            ttk.Label(row_hdr, text=title).pack(side=tk.LEFT)
            val_lbl = ttk.Label(row_hdr, text=fmt_s.format(var.get()), font=("Consolas", 9, "bold"))
            val_lbl.pack(side=tk.RIGHT)
            self._tweak_labels.append((var, val_lbl, fmt_s))
            sc = ttk.Scale(
                right, from_=lo, to=hi, variable=var, orient=tk.HORIZONTAL,
                command=lambda _v, v=var, l=val_lbl, f=fmt_s: self._on_tweak_changed(v, l, f),
            )
            sc.pack(fill=tk.X, pady=(0, 2))

        ttk.Separator(right, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=10)
        ttk.Checkbutton(
            right, text="Apply these tweaks to Batch Build", variable=self.apply_tweaks_to_batch_var
        ).pack(anchor=tk.W, pady=(0, 8))
        ttk.Button(right, text="Reset Tweaks to Default", command=self._reset_tweaks).pack(fill=tk.X, pady=2)

        legend = (
            "\nColor Legend:\n"
            "  Warm Clay  = Target Head\n"
            "  Teal Blue  = Refitted Headwear\n"
            "  Bright Red = Clipping / Penetration\n"
            "  Orange     = Unfitted Original (opt.)"
        )
        ttk.Label(right, text=legend, foreground="#555555", justify=tk.LEFT, font=("Segoe UI", 8)).pack(
            anchor=tk.W, pady=(8, 0)
        )

    # ------------------------------------------------------------------ Preview & Tweak Logic
    def _current_tweaks(self) -> dict:
        return {
            "offset_x": round(float(self.tw_ox.get()), 3),
            "offset_y": round(float(self.tw_oy.get()), 3),
            "offset_z": round(float(self.tw_oz.get()), 3),
            "scale_mult": round(float(self.tw_scale.get()), 3),
            "snout_mult": round(float(self.tw_snout.get()), 3),
            "clearance_add": round(float(self.tw_clear.get()), 3),
        }

    def _on_tweak_changed(self, var: tk.DoubleVar, lbl: ttk.Label, fmt_s: str):
        lbl.config(text=fmt_s.format(var.get()))
        if self._tweak_after_id is not None:
            self.after_cancel(self._tweak_after_id)
        self._tweak_after_id = self.after(90, self._run_live_preview_refit)

    def _reset_tweaks(self):
        self.tw_ox.set(0.0)
        self.tw_oy.set(0.0)
        self.tw_oz.set(0.0)
        self.tw_scale.set(1.0)
        self.tw_snout.set(1.0)
        self.tw_clear.set(0.0)
        for var, lbl, fmt_s in self._tweak_labels:
            lbl.config(text=fmt_s.format(var.get()))
        self._run_live_preview_refit()

    def _browse_head_nif(self):
        init_d = self.mo2_mods_var.get().strip() or self.fo4_data_var.get().strip() or None
        p = filedialog.askopenfilename(
            title="Select Target Anthro Head .nif",
            initialdir=init_d if init_d and os.path.isdir(init_d) else None,
            filetypes=[("NIF Meshes", "*.nif"), ("All Files", "*.*")],
        )
        if not p:
            return
        self.load_head_nif(p)

    def load_head_bytes(self, raw: bytes, label: str, eyes_raw: bytes | None = None):
        try:
            hv, _hn, ht = extract_nif_vertices_headspace(raw)
            self._head_bytes = raw
            self._head_mesh = _full_tris(hv, ht)
            self._refitter = rh.AgnosticHeadgearRefitter(raw, eyes_raw, tweaks=self._current_tweaks())
            self.head_nif_var.set(label)
            seg = self._refitter.seg
            self.preview_qa_var.set(
                f"Head loaded ({label}): snout_y={seg['snout_tip_y']:.1f}, crown_z={seg['crown_z']:.1f}, "
                f"back_y={seg['back_y']:.1f}, ears={'yes' if seg['has_protruding_ears'] else 'no'}"
            )
            if self._gear_bytes is not None:
                self._run_live_preview_refit()
            else:
                self._render_3d()
        except Exception as e:
            messagebox.showerror("Head NIF Error", f"Failed to load Head NIF:\n{e}")

    def load_head_nif(self, path: str):
        try:
            raw = open(path, "rb").read()
        except Exception as e:
            messagebox.showerror("Head NIF Error", f"Failed to read Head NIF:\n{e}")
            return
        self.load_head_bytes(raw, os.path.basename(path))

    def _auto_detect_heads_ui(self, silent: bool = False):
        if not self._race_esps:
            if not silent:
                messagebox.showinfo(
                    "Auto-Detect Heads",
                    "Add one or more Race ESP(s) (or import discovered_races.json) on Tab 1 first.",
                )
            return
        self.preview_qa_var.set("Auto-detecting custom head meshes from Race ESP(s)...")
        self.update_idletasks()
        heads = _discover_heads_from_race_esps(self._race_esps, self.fo4_data_var.get().strip())
        self._detected_heads = heads
        self.head_combo["values"] = [h["label"] for h in heads]
        if heads:
            self.head_combo.current(0)
            self._on_detected_head_selected()
            if not silent:
                self._append_log(f"Auto-detected {len(heads)} head mesh(es) for 3D preview.\n")
        elif not silent:
            self.preview_qa_var.set("No custom head meshes found in the selected Race ESP(s).")

    def _on_detected_head_selected(self):
        idx = self.head_combo.current()
        if idx < 0 or idx >= len(self._detected_heads):
            return
        h = self._detected_heads[idx]
        self.load_head_bytes(h["head_bytes"], h["label"], h.get("eyes_bytes"))

    def _load_catalog_ui(self):
        fo4_data = self.fo4_data_var.get().strip()
        if not fo4_data or not os.path.isdir(fo4_data):
            messagebox.showerror("Missing Folder", "Set a valid Fallout 4 Data folder on Tab 1 first.")
            return
        self.preview_qa_var.set("Scanning Vanilla + DLC headgear catalog...")
        self.update_idletasks()
        try:
            self._catalog, self._resolver = _load_headgear_catalog(fo4_data, self._gear_esps)
            self.gear_combo["values"] = [it["label"] for it in self._catalog]
            self.preview_qa_var.set(f"Loaded {len(self._catalog)} headgear items. Pick one or click Random.")
        except Exception as e:
            messagebox.showerror("Catalog Error", f"Failed to scan headgear catalog:\n{e}")

    def _ensure_catalog(self) -> bool:
        if self._catalog and self._resolver is not None:
            return True
        self._load_catalog_ui()
        return bool(self._catalog and self._resolver is not None)

    def _on_catalog_gear_selected(self):
        idx = self.gear_combo.current()
        if idx < 0 or idx >= len(self._catalog) or self._resolver is None:
            return
        it = self._catalog[idx]
        raw = self._resolver.read_bytes(it["nif_rel"], prefix="meshes")
        if not raw:
            messagebox.showwarning("Mesh Not Found", f"Could not resolve mesh:\n{it['nif_rel']}")
            return
        self._gear_bytes = raw
        self._gear_meta = {"bod2": it["bod2"], "edid": it["edid"]}
        ov, ot = _extract_headgear_tris_hs(raw)
        self._orig_gear_mesh = _full_tris(ov, ot)
        self._run_live_preview_refit()

    def _pick_random_gear(self):
        if not self._ensure_catalog():
            return
        for _ in range(12):
            idx = random.randrange(len(self._catalog))
            it = self._catalog[idx]
            raw = self._resolver.read_bytes(it["nif_rel"], prefix="meshes") if self._resolver else None
            if raw:
                self.gear_combo.current(idx)
                self._gear_bytes = raw
                self._gear_meta = {"bod2": it["bod2"], "edid": it["edid"]}
                ov, ot = _extract_headgear_tris_hs(raw)
                self._orig_gear_mesh = _full_tris(ov, ot)
                self._run_live_preview_refit()
                return
        messagebox.showwarning("Random Headwear", "Could not resolve a random headgear mesh from the catalog.")

    def _browse_gear_nif(self):
        init_d = self.mo2_mods_var.get().strip() or self.fo4_data_var.get().strip() or None
        p = filedialog.askopenfilename(
            title="Select Headwear .nif to Preview",
            initialdir=init_d if init_d and os.path.isdir(init_d) else None,
            filetypes=[("NIF Meshes", "*.nif"), ("All Files", "*.*")],
        )
        if not p:
            return
        try:
            raw = open(p, "rb").read()
            self._gear_bytes = raw
            self._gear_meta = {"bod2": rh.SLOT_HEADTOP, "edid": os.path.splitext(os.path.basename(p))[0]}
            self.gear_select_var.set(os.path.basename(p))
            ov, ot = _extract_headgear_tris_hs(raw)
            self._orig_gear_mesh = _full_tris(ov, ot)
            self._run_live_preview_refit()
        except Exception as e:
            messagebox.showerror("Gear NIF Error", f"Failed to load Headwear NIF:\n{e}")

    def _run_live_preview_refit(self):
        self._tweak_after_id = None
        if self._refitter is None or self._gear_bytes is None:
            self._render_3d()
            return
        tw = self._current_tweaks()
        self._refitter.offset_x = tw["offset_x"]
        self._refitter.offset_y = tw["offset_y"]
        self._refitter.offset_z = tw["offset_z"]
        self._refitter.scale_mult = tw["scale_mult"]
        self._refitter.snout_mult = tw["snout_mult"]
        self._refitter.clearance_add = tw["clearance_add"]

        try:
            out_bytes, stats = self._refitter.refit_nif_bytes(
                self._gear_bytes, self._gear_meta["bod2"], edid=self._gear_meta["edid"]
            )
            fv, ft = _extract_headgear_tris_hs(out_bytes)
            self._fit_gear_mesh = _full_tris(fv, ft)

            # Flag any OUTER-FACING triangle whose centroid is near and radially inside the skull for red highlight
            if len(ft) > 0 and len(self._refitter.skull_v) > 0:
                tri_c = fv[ft].mean(axis=1)
                v0 = fv[ft[:, 0]]
                fn = np.cross(fv[ft[:, 1]] - v0, fv[ft[:, 2]] - v0)
                fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-6)
                piv = self._refitter.head_pivot
                def _spine(p: np.ndarray) -> np.ndarray:
                    tn = rh.smoothstep(-1.0, -5.0, p[:, 2])
                    return np.stack([
                        np.zeros(len(p), dtype=np.float32),
                        (1.0 - tn) * float(piv[1]) + tn * (-0.8),
                        (1.0 - tn) * float(piv[2]) + tn * p[:, 2],
                    ], axis=1)
                sc_c = _spine(tri_c)
                rad = tri_c - sc_c
                rad_n = rad / np.maximum(np.linalg.norm(rad, axis=1, keepdims=True), 1e-6)
                is_outer_tri = np.sum(fn * rad_n, axis=1) >= -0.25
                nidx, nd2 = rh.chunked_nearest(tri_c, self._refitter.skull_v)
                c_near = self._refitter.skull_v[nidx]
                signed = np.sum((tri_c - c_near) * self._refitter.skull_n[nidx], axis=1)
                c_r = np.linalg.norm(rad, axis=1)
                c_nr = np.linalg.norm(c_near - _spine(c_near), axis=1)
                c_sph = np.linalg.norm(tri_c - piv[None, :], axis=1)
                c_deep = (
                    (c_sph < 4.8)
                    | ((tri_c[:, 2] < float(piv[2])) & (np.hypot(tri_c[:, 0], tri_c[:, 1]) < 2.6))
                    | ((tri_c[:, 2] < -1.8) & (np.hypot(tri_c[:, 0], tri_c[:, 1] + 0.8) < 3.8))
                )
                self._fit_pen_mask = is_outer_tri & (~c_deep) & (c_r < c_nr) & (np.sqrt(nd2) < 3.0) & (signed < -0.05)
            else:
                self._fit_pen_mask = None

            self.preview_qa_var.set(
                f"{self._gear_meta['edid']} | cat={stats.get('category', '?')} | "
                f"minClear={stats.get('min_clearance', 0.0):+.2f} | "
                f"pen={stats.get('pct_penetrating', 0.0):.1f}%"
            )
            self._render_3d()
        except Exception as e:
            self.preview_qa_var.set(f"Preview error: {e}")

    # ------------------------------------------------------------------ 3D Z-Buffer Software Renderer
    def _set_cam(self, yaw_deg: float, pitch_deg: float):
        self._cam_yaw = math.radians(yaw_deg)
        self._cam_pitch = math.radians(pitch_deg)
        self._render_3d(fast=False)

    def _schedule_hq_render(self, delay_ms: int = 120):
        if self._hq_after_id is not None:
            self.after_cancel(self._hq_after_id)
        self._hq_after_id = self.after(delay_ms, lambda: self._render_3d(fast=False))

    def _on_canvas_press(self, event):
        self._drag_last = (event.x, event.y)

    def _on_canvas_drag(self, event):
        if self._drag_last is None:
            return
        dx = event.x - self._drag_last[0]
        dy = event.y - self._drag_last[1]
        self._drag_last = (event.x, event.y)
        self._cam_yaw += dx * 0.012
        self._cam_pitch = max(-1.35, min(1.35, self._cam_pitch + dy * 0.012))
        self._render_3d(fast=True)

    def _on_canvas_release(self, _event):
        self._drag_last = None
        self._render_3d(fast=False)

    def _on_canvas_wheel(self, event):
        factor = 1.10 if event.delta > 0 else 0.91
        self._cam_zoom = max(0.45, min(2.8, self._cam_zoom * factor))
        self._render_3d(fast=True)
        self._schedule_hq_render(140)

    def _render_3d(self, fast: bool = False):
        self._hq_after_id = None
        self.canvas.delete("all")
        cw = max(240, self.canvas.winfo_width())
        ch = max(220, self.canvas.winfo_height())

        if self._head_mesh is None and self._fit_gear_mesh is None:
            self.canvas.create_text(
                cw // 2, ch // 2,
                text="Load a Target Head .nif and a Headwear item above\nto preview and tweak fit in 3D.",
                fill="#8892a6", font=("Segoe UI", 11), justify=tk.CENTER,
            )
            return

        # Render at 1/2 resolution during active drag for snappy orbit, full crisp resolution on release
        down = 3 if fast else 1
        rw = max(120, cw // down)
        rh_px = max(100, ch // down)

        bg = np.array([24, 28, 36], dtype=np.uint8)
        img = np.broadcast_to(bg, (rh_px, rw, 3)).copy()
        zbuf = np.full((rh_px, rw), -1e9, dtype=np.float32)

        cy, sy = math.cos(self._cam_yaw), math.sin(self._cam_yaw)
        cp, sp = math.cos(self._cam_pitch), math.sin(self._cam_pitch)
        pivot = np.array([0.0, 1.0, 3.0], dtype=np.float32)
        scale = min(rw, rh_px) * 0.036 * self._cam_zoom

        def project(v: np.ndarray) -> np.ndarray:
            p = v - pivot[None, :]
            rx = p[:, 0] * cy - p[:, 1] * sy
            ry = p[:, 0] * sy + p[:, 1] * cy
            rz = p[:, 2]
            py = ry * cp - rz * sp
            pz = ry * sp + rz * cp
            sx = rw * 0.5 - rx * scale
            sy_scr = rh_px * 0.52 - pz * scale
            return np.stack([sx, sy_scr, py], axis=1)

        light_dir = np.array([-0.35, 0.78, 0.52], dtype=np.float32)
        light_dir /= np.linalg.norm(light_dir)

        def raster_mesh(
            verts: np.ndarray,
            tris: np.ndarray,
            base_rgb: tuple[int, int, int],
            pen_mask: np.ndarray | None = None,
            z_bias: float = 0.0,
        ):
            if len(tris) == 0:
                return
            proj = project(verts)
            x0, y0, z0 = proj[tris[:, 0], 0], proj[tris[:, 0], 1], proj[tris[:, 0], 2] + z_bias
            x1, y1, z1 = proj[tris[:, 1], 0], proj[tris[:, 1], 1], proj[tris[:, 1], 2] + z_bias
            x2, y2, z2 = proj[tris[:, 2], 0], proj[tris[:, 2], 1], proj[tris[:, 2], 2] + z_bias

            area = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
            valid = np.abs(area) > (0.15 if fast else 0.20)
            idx_list = np.nonzero(valid)[0]
            if len(idx_list) == 0:
                return

            v0 = verts[tris[:, 0]]
            fn = np.cross(verts[tris[:, 1]] - v0, verts[tris[:, 2]] - v0)
            fn_len = np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-6)
            fn /= fn_len
            shade = 0.28 + 0.72 * np.abs(fn @ light_dir)

            br, bg_c, bb = base_rgb
            min_x = np.maximum(0, np.floor(np.minimum(np.minimum(x0, x1), x2)).astype(np.int32))
            max_x = np.minimum(rw - 1, np.ceil(np.maximum(np.maximum(x0, x1), x2)).astype(np.int32))
            min_y = np.maximum(0, np.floor(np.minimum(np.minimum(y0, y1), y2)).astype(np.int32))
            max_y = np.minimum(rh_px - 1, np.ceil(np.maximum(np.maximum(y0, y1), y2)).astype(np.int32))

            for i in idx_list:
                xa, xb = int(min_x[i]), int(max_x[i])
                ya, yb = int(min_y[i]), int(max_y[i])
                if xa > xb or ya > yb:
                    continue
                gx, gy = np.meshgrid(
                    np.arange(xa, xb + 1, dtype=np.float32) + 0.5,
                    np.arange(ya, yb + 1, dtype=np.float32) + 0.5,
                )
                inv_a = 1.0 / float(area[i])
                w0 = ((x1[i] - gx) * (y2[i] - gy) - (y1[i] - gy) * (x2[i] - gx)) * inv_a
                w1 = ((x2[i] - gx) * (y0[i] - gy) - (y2[i] - gy) * (x0[i] - gx)) * inv_a
                w2 = 1.0 - w0 - w1
                inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
                if not np.any(inside):
                    continue
                zz = w0 * z0[i] + w1 * z1[i] + w2 * z2[i]
                sub_z = zbuf[ya:yb + 1, xa:xb + 1]
                hit = inside & (zz > sub_z)
                if np.any(hit):
                    sub_z[hit] = zz[hit]
                    sh = float(shade[i])
                    if pen_mask is not None and pen_mask[i]:
                        col = (min(255, int(245 * sh + 30)), int(45 * sh), int(45 * sh))
                    else:
                        col = (int(br * sh), int(bg_c * sh), int(bb * sh))
                    img[ya:yb + 1, xa:xb + 1][hit] = col

        if self._head_mesh is not None:
            raster_mesh(self._head_mesh[0], self._head_mesh[1], (202, 188, 172))
        if self._fit_gear_mesh is not None:
            raster_mesh(self._fit_gear_mesh[0], self._fit_gear_mesh[1], (76, 178, 214), self._fit_pen_mask, z_bias=0.02)

        ppm = f"P6\n{rw} {rh_px}\n255\n".encode("ascii") + img.tobytes()
        photo = tk.PhotoImage(data=ppm)
        if down > 1:
            photo = photo.zoom(down, down)
        self._photo_ref = photo
        self.canvas.create_image(cw // 2, ch // 2, image=photo, anchor=tk.CENTER)

        # Optional unfitted vanilla wireframe overlay
        if self.show_vanilla_var.get() and self._orig_gear_mesh is not None:
            ov, ot = self._orig_gear_mesh
            if len(ot) > 0:
                op = project(ov) * float(down)
                step = max(1, len(ot) // 450)
                for a, b, c in ot[::step]:
                    self.canvas.create_polygon(
                        float(op[a, 0]), float(op[a, 1]),
                        float(op[b, 0]), float(op[b, 1]),
                        float(op[c, 0]), float(op[c, 1]),
                        fill="", outline="#ff9933",
                    )

    # ------------------------------------------------------------------ Batch Tab Logic
    def _append_log(self, text: str):
        self.log_text.config(state=tk.NORMAL)
        self.log_text.insert(tk.END, text)
        self.log_text.see(tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _browse_fo4_data(self):
        d = filedialog.askdirectory(title="Select Fallout 4 Data Folder", initialdir=self.fo4_data_var.get() or None)
        if d:
            self.fo4_data_var.set(d)

    def _browse_mo2_mods(self):
        d = filedialog.askdirectory(title="Select MO2 'mods' Folder", initialdir=self.mo2_mods_var.get() or None)
        if d:
            d = os.path.normpath(d)
            old_mo2 = self.mo2_mods_var.get().strip()
            self.mo2_mods_var.set(d)
            self.mo2_badge_lbl.config(text="(set)", foreground="#2e7d32")
            # Keep default output folder synced into the MO2 mods folder unless user picked a custom path
            cur_out = os.path.normpath(self.out_dir_var.get().strip()) if self.out_dir_var.get().strip() else ""
            pname = self.patch_name_var.get().strip() or "AnthroCore_HeadgearRefits"
            default_non_mo2 = os.path.normpath(os.path.join(REPO_ROOT, pname) if IS_FROZEN else os.path.join(REPO_ROOT, "work", pname))
            if (not cur_out) or cur_out.lower() == default_non_mo2.lower() or (old_mo2 and cur_out.lower() == os.path.normpath(os.path.join(old_mo2, pname)).lower()):
                self.out_dir_var.set(os.path.join(d, pname))

    def _on_patch_name_changed(self, *_args):
        new_name = self.patch_name_var.get().strip()
        old_name = self._last_patch_name
        if not new_name:
            return
        self._last_patch_name = new_name
        mo2_m = self.mo2_mods_var.get().strip()
        cur_out = self.out_dir_var.get().strip()
        if mo2_m and cur_out:
            expected_old = os.path.normcase(os.path.normpath(os.path.join(mo2_m, old_name)))
            if os.path.normcase(os.path.normpath(cur_out)) == expected_old:
                self.out_dir_var.set(os.path.join(mo2_m, new_name))

    def _browse_out_dir(self):
        init_d = self.out_dir_var.get() or self.mo2_mods_var.get() or REPO_ROOT
        if init_d and not os.path.isdir(init_d):
            init_d = os.path.dirname(init_d)
        d = filedialog.askdirectory(title="Select Output Folder", initialdir=init_d if os.path.isdir(init_d) else REPO_ROOT)
        if d:
            self.out_dir_var.set(d)

    def _add_race_esps(self):
        init_d = self.mo2_mods_var.get().strip() or self.fo4_data_var.get().strip() or None
        paths = filedialog.askopenfilenames(
            title="Select Custom Race Plugin(s)",
            initialdir=init_d if init_d and os.path.isdir(init_d) else None,
            filetypes=[("Bethesda Plugins", "*.esp *.esm *.esl"), ("All Files", "*.*")],
        )
        for p in paths:
            norm = os.path.normpath(p)
            if norm not in self._race_esps:
                self._race_esps.append(norm)
                self.race_listbox.insert(tk.END, norm)
        if paths:
            self._auto_detect_heads_ui(silent=True)

    def _import_from_json_path(self, jpath: str, known_mo2_mods: str = "", interactive: bool = True) -> int:
        try:
            with open(jpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            entries = data if isinstance(data, list) else data.get("races", [])
            plugins = sorted({r["plugin"] for r in entries if isinstance(r, dict) and r.get("plugin")})
        except Exception as e:
            if interactive:
                messagebox.showerror("Import Error", f"Could not parse JSON:\n{e}")
            return 0

        if not plugins:
            if interactive:
                messagebox.showinfo("Import", "No custom race plugins found in that JSON file.")
            return 0

        found: dict[str, str] = {}
        mo2_dir_active = known_mo2_mods or self.mo2_mods_var.get().strip()

        def scan_mo2_mods(mo2_dir: str):
            if not mo2_dir or not os.path.isdir(mo2_dir):
                return
            missing_lower = {pl.lower(): pl for pl in plugins if pl not in found}
            if not missing_lower:
                return
            for mod_name in os.listdir(mo2_dir):
                mod_path = os.path.join(mo2_dir, mod_name)
                if not os.path.isdir(mod_path):
                    continue
                for fn in os.listdir(mod_path):
                    fl = fn.lower()
                    if fl in missing_lower and os.path.isfile(os.path.join(mod_path, fn)):
                        found[missing_lower[fl]] = os.path.normpath(os.path.join(mod_path, fn))

        # Prefer physical MO2 mod paths first (so loose/BA2 head meshes resolve reliably even outside USVFS)
        if mo2_dir_active:
            scan_mo2_mods(mo2_dir_active)

        # Fallback to FO4 Data (covers Vortex, manual installs, and MO2 USVFS-virtualized plugins)
        fo4_d = self.fo4_data_var.get().strip()
        if os.path.isdir(fo4_d):
            for pl in plugins:
                if pl not in found:
                    cand = os.path.join(fo4_d, pl)
                    if os.path.isfile(cand):
                        found[pl] = os.path.normpath(cand)

        missing = [pl for pl in plugins if pl not in found]
        if missing and interactive:
            mo2_dir = filedialog.askdirectory(
                title=f"Locate MO2 'mods' folder to resolve {len(missing)} plugin(s)"
            )
            if mo2_dir:
                self.mo2_mods_var.set(os.path.normpath(mo2_dir))
                scan_mo2_mods(mo2_dir)

        added = 0
        for pl in plugins:
            p = found.get(pl)
            if p and p not in self._race_esps:
                self._race_esps.append(p)
                self.race_listbox.insert(tk.END, p)
                added += 1

        still_missing = [pl for pl in plugins if pl not in found]
        self._append_log(f"Imported {added} race plugin(s) from {jpath}.\n")
        if still_missing:
            self._append_log(f"  Could not locate: {', '.join(still_missing)}\n")
        if added > 0:
            self._auto_detect_heads_ui(silent=True)
        return added

    def _scan_mo2_mods_for_races(self, interactive: bool = True):
        """Fast scan of MO2 mods (or live USVFS Data) for plugins defining custom playable anthro races."""
        mo2_mods = self.mo2_mods_var.get().strip()
        fo4_d = self.fo4_data_var.get().strip()
        if not mo2_mods or not os.path.isdir(mo2_mods):
            if interactive:
                messagebox.showinfo(
                    "Scan MO2 Mods",
                    "Set your MO2 'mods' folder in Section 1 first (or launch this tool through MO2).",
                )
            return

        # If running through MO2 (USVFS active), check which plugins are actually active in Data
        active_vfs_plugins: set[str] | None = None
        if self._mo2_env.get("via_mo2") and fo4_d and os.path.isdir(fo4_d):
            try:
                active_vfs_plugins = {
                    fn.lower() for fn in os.listdir(fo4_d)
                    if fn.lower().endswith((".esp", ".esm", ".esl"))
                }
            except OSError:
                active_vfs_plugins = None

        bethesda_lower = {e.lower() for e in rh.BETHESDA_GEAR_ESMS}
        candidates: list[str] = []
        for mod_name in sorted(os.listdir(mo2_mods)):
            mod_path = os.path.join(mo2_mods, mod_name)
            if not os.path.isdir(mod_path):
                continue
            try:
                for fn in os.listdir(mod_path):
                    fl = fn.lower()
                    if not fl.endswith((".esp", ".esm", ".esl")) or fl in bethesda_lower:
                        continue
                    if active_vfs_plugins is not None and fl not in active_vfs_plugins:
                        continue
                    ep = os.path.normpath(os.path.join(mod_path, fn))
                    if os.path.isfile(ep) and _esp_has_race_grup(ep):
                        candidates.append(ep)
            except OSError:
                pass

        if not candidates:
            if interactive:
                self._append_log("MO2 scan: no custom RACE plugins found.\n")
            return

        roots = [os.path.dirname(p) for p in candidates]
        if fo4_d and os.path.isdir(fo4_d):
            roots.append(fo4_d)
        resolver = VirtualAssetResolver(list(dict.fromkeys(roots)))

        added = 0
        for ep in candidates:
            try:
                fps = discover_races_in_plugin(ep, resolver)
            except Exception:
                continue
            if fps and ep not in self._race_esps:
                self._race_esps.append(ep)
                self.race_listbox.insert(tk.END, ep)
                added += 1

        self._append_log(
            f"Scanned MO2 mods folder ({len(candidates)} plugin(s) with RACE records) -> added {added} custom anthro race plugin(s).\n"
        )
        if added > 0:
            self._auto_detect_heads_ui(silent=True)

    def _auto_import_on_startup(self):
        env = self._mo2_env
        if env.get("via_mo2"):
            self._append_log(f"Launched through Mod Organizer 2 (USVFS active).\n")
        if env.get("mo2_mods"):
            self._append_log(f"Auto-detected MO2 mods folder: {env['mo2_mods']}\n")
            self._append_log(f"Default output mod folder: {self.out_dir_var.get()}\n")

        jpath = env.get("discovered_json", "")
        if jpath:
            self._append_log(f"Auto-detected AnthroCore manifest: {jpath}\n")
            self._import_from_json_path(jpath, known_mo2_mods=env.get("mo2_mods", ""), interactive=False)
        elif env.get("mo2_mods"):
            self._append_log("No discovered_races.json found yet — scanning MO2 mods folder for custom race plugins...\n")
            self._scan_mo2_mods_for_races(interactive=False)

    def _import_discovered_json(self):
        env = detect_mo2_environment(self.fo4_data_var.get().strip())
        auto_json = env.get("discovered_json", "")
        auto_mods = self.mo2_mods_var.get().strip() or env.get("mo2_mods", "")
        init_dir = os.path.dirname(auto_json) if auto_json else (env.get("mo2_overwrite") or None)
        jpath = filedialog.askopenfilename(
            title="Select discovered_races.json",
            initialdir=init_dir,
            filetypes=[("JSON Files", "*.json"), ("All Files", "*.*")],
        )
        if not jpath:
            return
        self._import_from_json_path(jpath, known_mo2_mods=auto_mods, interactive=True)

    def _remove_selected_races(self):
        for idx in reversed(self.race_listbox.curselection()):
            self.race_listbox.delete(idx)
            del self._race_esps[idx]

    def _clear_races(self):
        self.race_listbox.delete(0, tk.END)
        self._race_esps.clear()

    def _add_gear_esps(self):
        init_d = self.mo2_mods_var.get().strip() or self.fo4_data_var.get().strip() or None
        paths = filedialog.askopenfilenames(
            title="Select Additional Headgear Plugin(s)",
            initialdir=init_d if init_d and os.path.isdir(init_d) else None,
            filetypes=[("Bethesda Plugins", "*.esp *.esm *.esl"), ("All Files", "*.*")],
        )
        for p in paths:
            norm = os.path.normpath(p)
            if norm not in self._gear_esps:
                self._gear_esps.append(norm)
                self.gear_listbox.insert(tk.END, norm)

    def _remove_selected_gear(self):
        for idx in reversed(self.gear_listbox.curselection()):
            self.gear_listbox.delete(idx)
            del self._gear_esps[idx]

    def _open_out_dir(self):
        d = self.out_dir_var.get().strip()
        if not d or not os.path.isdir(d):
            messagebox.showinfo("Output Folder", "Output folder does not exist yet.")
            return
        if sys.platform == "win32":
            os.startfile(d)

    def _start_build(self):
        if self._running:
            return
        fo4_data = self.fo4_data_var.get().strip()
        out_dir = self.out_dir_var.get().strip()
        patch_name = self.patch_name_var.get().strip() or "AnthroCore_HeadgearRefits"

        if not fo4_data or not os.path.isdir(fo4_data):
            messagebox.showerror("Missing Folder", "Please select a valid Fallout 4 Data folder.")
            return
        if not self._race_esps:
            messagebox.showerror("No Race Plugins", "Please add at least one custom race plugin (.esp/.esm/.esl).")
            return
        if not out_dir:
            messagebox.showerror("Missing Output", "Please specify an output folder.")
            return

        cats = []
        if self.cat_eyewear.get(): cats.append("eyewear")
        if self.cat_mask.get(): cats.append("mask")
        if self.cat_hat.get(): cats.append("hat")
        if self.cat_helmet.get(): cats.append("full_helmet")
        if not cats:
            messagebox.showerror("No Categories", "Select at least one headgear category.")
            return

        gear_esps = list(self._gear_esps)
        if not gear_esps:
            for esm in rh.BETHESDA_GEAR_ESMS:
                p = os.path.join(fo4_data, esm)
                if os.path.isfile(p):
                    gear_esps.append(p)

        race_esps = list(self._race_esps)
        roots: list[str] = []
        for ep in race_esps + gear_esps:
            d = os.path.dirname(os.path.abspath(ep))
            if d not in roots:
                roots.append(d)
        if os.path.isdir(fo4_data) and fo4_data not in roots:
            roots.append(fo4_data)

        allowed_cats = set(cats) if len(cats) < 4 else None
        tweaks = self._current_tweaks() if self.apply_tweaks_to_batch_var.get() else None

        self._cancel_event.clear()
        self._running = True
        self.btn_run.config(state=tk.DISABLED)
        self.btn_cancel.config(state=tk.NORMAL)
        self.progress.config(mode="indeterminate", value=0)
        self.progress.start(12)
        self.progress_lbl.config(text="Scanning...")
        self._append_log("\n" + "=" * 72 + "\n")
        self._append_log(f"Starting refit for {len(race_esps)} race plugin(s) -> {out_dir}\n")

        threading.Thread(
            target=self._worker,
            args=(
                race_esps,
                gear_esps,
                roots,
                out_dir,
                patch_name,
                allowed_cats,
                tweaks,
                self.clean_out_var.get(),
                self.make_zip_var.get(),
                self.mo2_mods_var.get().strip(),
            ),
            daemon=True,
        ).start()

    def _worker(
        self,
        race_esps: list[str],
        gear_esps: list[str],
        roots: list[str],
        out_dir: str,
        patch_name: str,
        allowed_cats: set[str] | None,
        tweaks: dict | None,
        clean_out: bool,
        make_zip: bool,
        mo2_mods: str,
    ):
        try:
            if clean_out and os.path.isdir(out_dir):
                shutil.rmtree(out_dir)
            os.makedirs(out_dir, exist_ok=True)

            def on_log(msg: str):
                self._log_queue.put(("log", msg))

            def on_prog(cur: int, total: int):
                self._log_queue.put(("progress", (cur, total)))

            summary = rh.build_headgear_patch(
                race_esps,
                gear_esps,
                roots,
                out_dir,
                categories=allowed_cats,
                patch_esp_base=patch_name,
                tweaks=tweaks,
                log_cb=on_log,
                progress_cb=on_prog,
                cancel_event=self._cancel_event,
            )
            self._log_queue.put(("log", "\n" + rh.format_build_summary(summary)))

            # Write a clean MO2 meta.ini when outputting directly into an MO2 mods folder
            if mo2_mods and os.path.isdir(mo2_mods):
                out_parent = os.path.normcase(os.path.normpath(os.path.dirname(os.path.abspath(out_dir))))
                mo2_norm = os.path.normcase(os.path.normpath(os.path.abspath(mo2_mods)))
                if out_parent == mo2_norm:
                    meta_p = os.path.join(out_dir, "meta.ini")
                    try:
                        with open(meta_p, "w", encoding="utf-8") as mf:
                            mf.write(
                                "[General]\nmodid=0\nversion=0.1.2\ncategory=\"-1,\"\n"
                                f"comments=AnthroCore Headgear Refits ({patch_name})\n"
                            )
                        mod_folder_name = os.path.basename(os.path.abspath(out_dir))
                        self._log_queue.put((
                            "log",
                            f"\nMO2 mod ready! Press F5 (Refresh) in Mod Organizer 2 and enable '{mod_folder_name}'.\n",
                        ))
                    except OSError:
                        pass

            if make_zip:
                zip_path = os.path.join(os.path.dirname(os.path.abspath(out_dir)), f"{patch_name}.zip")
                self._log_queue.put(("log", f"\nPackaging ZIP -> {zip_path}...\n"))
                with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                    for r, _, fs in os.walk(out_dir):
                        for fn in sorted(fs):
                            full = os.path.join(r, fn)
                            zf.write(full, os.path.relpath(full, out_dir).replace("\\", "/"))
                mb = os.path.getsize(zip_path) / (1024 * 1024)
                self._log_queue.put(("log", f"ZIP ready: {zip_path} ({mb:.2f} MB)\n"))

            self._log_queue.put(("done", "ok"))
        except InterruptedError:
            self._log_queue.put(("log", "\nBuild cancelled by user.\n"))
            self._log_queue.put(("done", "cancelled"))
        except Exception as e:
            self._log_queue.put(("log", f"\nERROR: {e}\n{traceback.format_exc()}\n"))
            self._log_queue.put(("done", f"error:{e}"))

    def _cancel_build(self):
        if self._running:
            self._cancel_event.set()
            self.btn_cancel.config(state=tk.DISABLED)
            self.progress_lbl.config(text="Cancelling...")
            self._append_log("\nCancelling build (finishing current item)...\n")

    def _poll_log_queue(self):
        try:
            while True:
                kind, payload = self._log_queue.get_nowait()
                if kind == "log":
                    self._append_log(str(payload))
                elif kind == "progress":
                    cur, total = payload  # type: ignore[misc]
                    if str(self.progress.cget("mode")) != "determinate":
                        self.progress.stop()
                        self.progress.config(mode="determinate", maximum=max(total, 1))
                    self.progress["value"] = cur
                    pct = int(100 * cur / max(total, 1))
                    self.progress_lbl.config(text=f"{cur}/{total} ({pct}%)")
                elif kind == "done":
                    self._running = False
                    self.progress.stop()
                    self.btn_run.config(state=tk.NORMAL)
                    self.btn_cancel.config(state=tk.DISABLED)
                    status = str(payload)
                    if status == "ok":
                        self.progress_lbl.config(text="Done")
                        self._append_log("\nBuild completed successfully!\n")
                        messagebox.showinfo("AnthroCore Headgear Refitter", "Headgear refit pack built successfully!")
                    elif status == "cancelled":
                        self.progress_lbl.config(text="Cancelled")
                    else:
                        self.progress_lbl.config(text="Failed")
                        messagebox.showerror("AnthroCore Headgear Refitter", f"Build failed:\n{status[6:]}")
        except queue.Empty:
            pass
        self.after(80, self._poll_log_queue)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker-cli":
        sys.argv = [sys.argv[0]] + sys.argv[2:]
        rh.main()
        sys.exit(0)
    app = HeadgearRefitGUI()
    app.mainloop()
