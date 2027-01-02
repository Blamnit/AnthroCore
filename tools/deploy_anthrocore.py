#!/usr/bin/env python3
"""
Deploy AnthroCore (F4SE DLL + optional headgear patch) cleanly into MO2 and/or a distributable ZIP.
Non-destructive: stages cleanly without modifying existing race mods.
"""
from __future__ import annotations

import argparse
import os
import shutil
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DLL_SRC = os.path.join(ROOT, "f4se_plugin", "build", "AnthroCore.dll")
EXE_SRC = os.path.join(ROOT, "releases", "AnthroCore_HeadgearRefitter.exe")
INI_SRC = os.path.join(ROOT, "f4se_plugin", "AnthroCore.ini")
SCRIPTS_SRC = os.path.join(ROOT, "scripts")
README_SRC = os.path.join(ROOT, "README.md")
LICENSE_SRC = os.path.join(ROOT, "LICENSE")
REQ_SRC = os.path.join(ROOT, "requirements.txt")
TOOLS_DIR = os.path.join(ROOT, "tools")
TOOL_SCRIPTS = (
    "refit_headgear_gui.py",
    "refit_headgear.py",
    "anthro_anatomy.py",
    "nif_tool.py",
    "fo4_nif_mesh.py",
    "prep_dual_body.py",
)
MO2_DST_DEFAULT = os.path.join(os.environ.get("MO2_MODS_DIR", r"C:\Modding\MO2\mods"), "AnthroCore")


def _pack_zip(src_dir: str, zip_path: str):
    os.makedirs(os.path.dirname(os.path.abspath(zip_path)), exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for r, _, fs in os.walk(src_dir):
            for fn in sorted(fs):
                full = os.path.join(r, fn)
                zf.write(full, os.path.relpath(full, src_dir).replace("\\", "/"))
    with zipfile.ZipFile(zip_path, "r") as zf:
        assert zf.testzip() is None
    print(f"Packaged ZIP -> {zip_path} ({os.path.getsize(zip_path)/1024:.1f} KB)")


def deploy(
    include_ini: bool,
    headgear_dir: str,
    mo2_dst: str,
    zip_path: str,
    include_exe: bool = True,
    exe_zip_path: str = "",
):
    assert os.path.isfile(DLL_SRC), f"Missing compiled DLL: {DLL_SRC}"
    stage = os.path.join(ROOT, "work", "_stage_deploy")
    if os.path.exists(stage):
        shutil.rmtree(stage)

    f4se_dir = os.path.join(stage, "F4SE", "Plugins")
    os.makedirs(f4se_dir, exist_ok=True)
    shutil.copy2(DLL_SRC, os.path.join(f4se_dir, "AnthroCore.dll"))
    if include_ini and os.path.isfile(INI_SRC):
        cfg_dir = os.path.join(f4se_dir, "AnthroCore")
        os.makedirs(cfg_dir, exist_ok=True)
        shutil.copy2(INI_SRC, os.path.join(cfg_dir, "AnthroCore.ini"))
    if os.path.isdir(SCRIPTS_SRC):
        shutil.copytree(SCRIPTS_SRC, os.path.join(stage, "Scripts"), dirs_exist_ok=True)
    if include_exe and os.path.isfile(EXE_SRC):
        tools_dst = os.path.join(stage, "Tools")
        os.makedirs(tools_dst, exist_ok=True)
        shutil.copy2(EXE_SRC, os.path.join(tools_dst, "AnthroCore_HeadgearRefitter.exe"))
    if os.path.isfile(README_SRC):
        shutil.copy2(README_SRC, os.path.join(stage, "README.md"))
    if os.path.isfile(LICENSE_SRC):
        shutil.copy2(LICENSE_SRC, os.path.join(stage, "LICENSE"))

    if headgear_dir and os.path.isdir(headgear_dir):
        for root_d, _, files in os.walk(headgear_dir):
            for fn in files:
                src = os.path.join(root_d, fn)
                rel = os.path.relpath(src, headgear_dir)
                dst = os.path.join(stage, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)

    if mo2_dst:
        # Non-destructive in-place deploy: never rmtree(mo2_dst) so a locked file (e.g. an open
        # Refitter EXE) can NEVER half-wipe F4SE/Plugins/AnthroCore.dll or Scripts/, and user
        # configs/logs inside the MO2 mod folder are always preserved.
        os.makedirs(mo2_dst, exist_ok=True)
        for root_d, _, files in os.walk(stage):
            for fn in files:
                src = os.path.join(root_d, fn)
                rel = os.path.relpath(src, stage)
                dst = os.path.join(mo2_dst, rel)
                if fn.lower() == "anthrocore.ini" and os.path.isfile(dst):
                    continue  # Preserve user-edited AnthroCore.ini
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
        meta_path = os.path.join(mo2_dst, "meta.ini")
        if not os.path.isfile(meta_path):
            with open(meta_path, "w", encoding="utf-8") as f:
                f.write(
                    "[General]\nmodid=0\nversion=0.1.3\ncategory=\"-1,\"\n"
                    "comments=AnthroCore — Race-Agnostic Fallout 4 Anthro Runtime & Headgear Framework\n"
                )
        print(f"Deployed MO2 mod (in-place) -> {mo2_dst}")

    if zip_path:
        _pack_zip(stage, zip_path)

    shutil.rmtree(stage)

    if exe_zip_path:
        assert os.path.isfile(EXE_SRC), f"Missing standalone refitter EXE: {EXE_SRC}"
        exe_stage = os.path.join(ROOT, "work", "_stage_deploy_exe")
        if os.path.exists(exe_stage):
            shutil.rmtree(exe_stage)
        tools_out = os.path.join(exe_stage, "Tools")
        os.makedirs(tools_out, exist_ok=True)
        shutil.copy2(EXE_SRC, os.path.join(tools_out, "AnthroCore_HeadgearRefitter.exe"))
        for sname in TOOL_SCRIPTS:
            sp = os.path.join(TOOLS_DIR, sname)
            if os.path.isfile(sp):
                shutil.copy2(sp, os.path.join(tools_out, sname))
        if os.path.isfile(REQ_SRC):
            shutil.copy2(REQ_SRC, os.path.join(tools_out, "requirements.txt"))
        if os.path.isfile(README_SRC):
            shutil.copy2(README_SRC, os.path.join(exe_stage, "README.md"))
        if os.path.isfile(LICENSE_SRC):
            shutil.copy2(LICENSE_SRC, os.path.join(exe_stage, "LICENSE"))
        _pack_zip(exe_stage, exe_zip_path)
        shutil.rmtree(exe_stage)


def main():
    ap = argparse.ArgumentParser(description="Deploy AnthroCore to MO2 / ZIP")
    ap.add_argument("--include-ini", action="store_true", help="Include sample AnthroCore.ini")
    ap.add_argument("--no-exe", action="store_true", help="Omit Tools/AnthroCore_HeadgearRefitter.exe from the main ZIP")
    ap.add_argument("--headgear-dir", default="", help="Optional refit_headgear.py output folder to bundle")
    ap.add_argument("--mo2", action="store_true", help="Deploy to MO2 mods/AnthroCore")
    ap.add_argument("--mo2-dst", default=MO2_DST_DEFAULT, help="Override MO2 destination directory")
    ap.add_argument("--zip", dest="zip_path", default="", help="Optional main ZIP output path")
    ap.add_argument("--exe-zip", dest="exe_zip_path", default="", help="Optional standalone Headgear Refitter EXE ZIP output path")
    args = ap.parse_args()
    deploy(
        args.include_ini,
        args.headgear_dir,
        args.mo2_dst if args.mo2 else "",
        args.zip_path,
        include_exe=not args.no_exe,
        exe_zip_path=args.exe_zip_path,
    )


if __name__ == "__main__":
    main()
