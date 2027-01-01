#!/usr/bin/env python3
"""
AnthroCore — Opt-In, Race-Agnostic LooksMenu (F4EE) BodyGen Offset Generator.

Generates native LooksMenu BodyGen INI files:
  F4SE/Plugins/F4EE/BodyGen/<RacePlugin>/templates.ini
  F4SE/Plugins/F4EE/BodyGen/<RacePlugin>/morphs.ini

Why native LooksMenu BodyGen?
  - Applies additive BodySlide slider offsets per race (`All|Female|<RaceEDID>=...`)
    across BOTH naked bodies (carrying BODYTRI) AND all BodySlide-built outfits!
  - Works simultaneously across CBBE / CBBE Reduced, Fusion Girl Reduced, and BodyTalk
    (f4ee cleanly ignores slider names absent from a given body's .tri).
  - Supports drop-in standard BodySlide XML presets (`presets/<RaceEDID>.xml`) to override
    any race with exact hand-sculpted sliders, while auto-matching unknown races by
    semantic species archetypes (and leaving unrecognized races untouched).
  - 100% optional & non-destructive: uninstall the generated F4EE/BodyGen folder anytime.
"""
from __future__ import annotations

import argparse
import os
import sys
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Sequence, Tuple

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from anthro_anatomy import (  # noqa: E402
    FO4_DATA_DEFAULT,
    VirtualAssetResolver,
    discover_races_in_plugin,
)

# Multi-body semantic archetypes (CBBE/Reduced + Fusion Girl Reduced + BodyTalk sliders)
# Values are FO4 f4ee floats (1.0 = BodySlide 100%)
ARCHETYPE_TEMPLATES: Dict[str, Dict[str, List[Tuple[str, float]]]] = {
    "bruin": {
        "female": [
            ("ShoulderWidth", 0.50), ("ChestWidth", 0.40), ("ChestDepth", 0.30),
            ("BigTorso", 0.35), ("Back", 0.30), ("Arms", 0.35), ("ForearmSize", 0.30),
            ("MuscularArms", 0.45), ("MuscularLegs", 0.40), ("ChubbyWaist", 0.25),
            ("WideWaistLine", 0.35), ("Thighs", 0.30), ("CalfSize", 0.25), ("Hips", 0.25),
            # Fusion Girl Reduced equivalents
            ("Shoulders", 0.45), ("UpperTorso", 0.35), ("Biceps", 0.35),
            ("Forearms", 0.30), ("TorsoMuscles", 0.40), ("Calves", 0.25),
        ],
        "male": [
            ("ShoulderWidth", 0.55), ("ChestWidth", 0.45), ("MuscleArms", 0.50),
            ("MuscleChest", 0.45), ("MuscleLegs", 0.45), ("WaistWidth", 0.35), ("Thighs", 0.35),
        ],
    },
    "petite": {
        "female": [
            ("ShoulderWidth", -0.35), ("ChestWidth", -0.25), ("Arms", -0.25),
            ("LegsThin", 0.35), ("SlimThighs", 0.35), ("Waist", 0.20), ("BreastsSmall", 0.20),
            ("Shoulders", -0.35), ("UpperTorso", -0.25), ("Thighs", -0.25),
        ],
        "male": [
            ("ShoulderWidth", -0.30), ("ChestWidth", -0.25), ("WaistWidth", -0.20), ("Thighs", -0.20),
        ],
    },
    "plush": {
        "female": [
            ("ChubbyWaist", 0.30), ("ChubbyArms", 0.20), ("ChubbyLegs", 0.25),
            ("Belly", 0.18), ("Hips", 0.25), ("RoundAss", 0.25), ("ForearmSize", 0.15),
            ("Waist", -0.20), ("Thighs", 0.20), ("Butt", 0.25),
        ],
        "male": [
            ("WaistWidth", 0.25), ("Belly", 0.25), ("Thighs", 0.20),
        ],
    },
    "curvy": {
        "female": [
            ("ShoulderWidth", -0.20), ("Waist", 0.20), ("Hips", 0.40),
            ("HipUpperWidth", 0.30), ("BigButt", 0.35), ("ChubbyButt", 0.25), ("Thighs", 0.30),
            ("Shoulders", -0.20), ("Butt", 0.35),
        ],
        "male": [
            ("ShoulderWidth", -0.15), ("Thighs", 0.25), ("WaistWidth", 0.10),
        ],
    },
    "slender": {
        "female": [
            ("ShoulderWidth", -0.15), ("LegsThin", 0.30), ("SlimThighs", 0.30),
            ("TummyTuck", 0.25), ("Arms", -0.15), ("Shoulders", -0.15),
        ],
        "male": [
            ("WaistWidth", -0.20), ("Thighs", -0.15),
        ],
    },
    "athletic": {
        "female": [
            ("ShoulderWidth", 0.20), ("MuscularArms", 0.30), ("MuscularLegs", 0.30),
            ("MuscularButt", 0.25), ("TummyTuck", 0.20),
            ("Shoulders", 0.20), ("TorsoMuscles", 0.25),
        ],
        "male": [
            ("ShoulderWidth", 0.25), ("MuscleArms", 0.35), ("MuscleChest", 0.30), ("MuscleLegs", 0.30),
        ],
    },
}

ARCHETYPE_RULES = [
    ("bruin", ("bear", "bruin", "boar", "razorback", "hog", "bull", "bison")),
    ("petite", ("opossum", "possum", "mouse", "rat", "squirrel", "rabbit", "bunny", "bat", "marten", "mink", "weasel")),
    ("plush", ("raccoon", "badger", "beaver", "groundhog", "woodchuck", "wolverine", "otter")),
    ("curvy", ("skunk",)),
    ("slender", ("deer", "elk", "horse", "equine", "cheetah", "fox", "vulpine")),
    ("athletic", ("lion", "tiger", "jaguar", "cougar", "leopard", "wolf", "lupine", "hyena", "dobermann", "gshep", "hellhound")),
]


def infer_archetype(race_edid: str) -> str:
    el = race_edid.lower()
    for arch, tokens in ARCHETYPE_RULES:
        if any(tok in el for tok in tokens):
            return arch
    return "neutral"


def parse_bodyslide_xml(xml_path: str) -> Optional[List[Tuple[str, float]]]:
    """Parse a standard BodySlide XML preset (<SetSlider name=... value=.../>) into f4ee floats."""
    if not os.path.isfile(xml_path):
        return None
    tree = ET.parse(xml_path)
    root = tree.getroot()
    big: Dict[str, float] = {}
    small: Dict[str, float] = {}
    for elem in root.iter("SetSlider"):
        nm = elem.attrib.get("name", "").strip()
        val_s = elem.attrib.get("value", "").strip()
        if not nm or not val_s:
            continue
        try:
            v = float(val_s) / 100.0
        except ValueError:
            continue
        if elem.attrib.get("size", "big").lower() == "small":
            small[nm] = v
        else:
            big[nm] = v
    chosen = big if big else small
    return [(k, v) for k, v in chosen.items() if abs(v) >= 1e-3]


def format_template_line(name: str, sliders: Sequence[Tuple[str, float]], scale: float, variance: float) -> str:
    parts = []
    for sname, raw_v in sliders:
        v = max(-2.0, min(2.0, raw_v * scale))
        if abs(v) < 1e-3:
            continue
        if variance > 1e-4:
            lo = max(-2.0, v - variance)
            hi = min(2.0, v + variance)
            parts.append(f"{sname}@{lo:.2f}:{hi:.2f}")
        else:
            parts.append(f"{sname}@{v:.2f}")
    return f"{name}=" + ", ".join(parts)


def generate_bodygen_files(
    race_esps: Sequence[str],
    asset_roots: Sequence[str],
    out_dir: str,
    preset_dir: str = "",
    scale: float = 1.0,
    variance: float = 0.06,
    skip_existing_bodygen: bool = True,
) -> dict:
    resolver = VirtualAssetResolver(asset_roots)
    by_plugin: Dict[str, Dict[str, set]] = {}

    for ep in race_esps:
        fps = discover_races_in_plugin(ep, resolver)
        for fp in fps:
            by_plugin.setdefault(fp.plugin, {}).setdefault(fp.race_edid, set()).add(fp.gender)

    written: List[str] = []
    assignments: List[dict] = []
    skipped_plugins: List[str] = []

    for plugin_name, race_map in sorted(by_plugin.items()):
        if skip_existing_bodygen:
            existing_rel = os.path.join("F4SE", "Plugins", "F4EE", "BodyGen", plugin_name, "morphs.ini")
            has_existing = any(
                os.path.isfile(os.path.join(r, existing_rel))
                for r in asset_roots
                if os.path.abspath(r) != os.path.abspath(out_dir)
            )
            if has_existing:
                skipped_plugins.append(plugin_name)
                continue

        plugin_dir = os.path.join(out_dir, "F4SE", "Plugins", "F4EE", "BodyGen", plugin_name)
        templates_lines: List[str] = [
            f"# AnthroCore Opt-In BodyGen Templates for {plugin_name}",
            f"# scale={scale:.2f}, variance=+-{variance:.2f} (CBBE/Reduced + Fusion Girl Reduced + BodyTalk)",
        ]
        morphs_lines: List[str] = [
            f"# AnthroCore Opt-In BodyGen Race Assignments for {plugin_name}",
        ]
        emitted_templates = set()

        for race_edid in sorted(race_map.keys()):
            # Check for explicit BodySlide XML preset first
            xml_sliders = None
            if preset_dir:
                cand_xml = os.path.join(preset_dir, f"{race_edid}.xml")
                xml_sliders = parse_bodyslide_xml(cand_xml)

            if xml_sliders:
                tpl_f = f"AnthroCore_{race_edid}_F"
                tpl_m = f"AnthroCore_{race_edid}_M"
                templates_lines.append(format_template_line(tpl_f, xml_sliders, scale, variance))
                templates_lines.append(format_template_line(tpl_m, xml_sliders, scale, variance))
                morphs_lines.append(f"All|Female|{race_edid}={tpl_f}")
                morphs_lines.append(f"All|Male|{race_edid}={tpl_m}")
                assignments.append(dict(plugin=plugin_name, race=race_edid, source="xml_preset", archetype=race_edid))
                continue

            arch = infer_archetype(race_edid)
            if arch == "neutral":
                assignments.append(dict(plugin=plugin_name, race=race_edid, source="neutral", archetype="neutral"))
                continue

            tpl_f = f"AnthroCore_{arch}_F"
            tpl_m = f"AnthroCore_{arch}_M"
            if tpl_f not in emitted_templates:
                templates_lines.append(format_template_line(tpl_f, ARCHETYPE_TEMPLATES[arch]["female"], scale, variance))
                emitted_templates.add(tpl_f)
            if tpl_m not in emitted_templates:
                templates_lines.append(format_template_line(tpl_m, ARCHETYPE_TEMPLATES[arch]["male"], scale, variance))
                emitted_templates.add(tpl_m)

            morphs_lines.append(f"All|Female|{race_edid}={tpl_f}")
            morphs_lines.append(f"All|Male|{race_edid}={tpl_m}")
            assignments.append(dict(plugin=plugin_name, race=race_edid, source="archetype", archetype=arch))

        if len(morphs_lines) > 1:
            os.makedirs(plugin_dir, exist_ok=True)
            tp = os.path.join(plugin_dir, "templates.ini")
            mp = os.path.join(plugin_dir, "morphs.ini")
            open(tp, "w", encoding="utf-8", newline="\r\n").write("\n".join(templates_lines) + "\n")
            open(mp, "w", encoding="utf-8", newline="\r\n").write("\n".join(morphs_lines) + "\n")
            written.extend([tp, mp])

    return {"files_written": written, "assignments": assignments, "skipped_plugins": skipped_plugins}


def main():
    ap = argparse.ArgumentParser(description="Generate opt-in LooksMenu BodyGen per-race offsets")
    ap.add_argument("--race-esp", action="append", required=True, help="Race plugin ESP(s) to scan")
    ap.add_argument("--asset-root", action="append", default=[], help="Extra loose/BA2 asset folders")
    ap.add_argument("--fo4-data", default=FO4_DATA_DEFAULT)
    ap.add_argument("--preset-dir", default="", help="Optional folder of BodySlide <RaceEDID>.xml presets")
    ap.add_argument("--scale", type=float, default=1.0, help="Global strength multiplier (default 1.0)")
    ap.add_argument("--variance", type=float, default=0.06, help="Per-NPC organic range +-delta (0 for exact)")
    ap.add_argument("--force-overwrite-bodygen", action="store_true", help="Generate even if a race mod already ships its own F4EE/BodyGen/<plugin>/morphs.ini")
    ap.add_argument("--out-dir", required=True, help="Output folder (will contain F4SE/Plugins/F4EE/BodyGen/...)")
    args = ap.parse_args()

    roots = list(args.asset_root)
    for ep in args.race_esp:
        d = os.path.dirname(os.path.abspath(ep))
        if d not in roots:
            roots.append(d)
    if os.path.isdir(args.fo4_data) and args.fo4_data not in roots:
        roots.append(args.fo4_data)

    res = generate_bodygen_files(
        args.race_esp, roots, args.out_dir,
        preset_dir=args.preset_dir, scale=args.scale, variance=args.variance,
        skip_existing_bodygen=not args.force_overwrite_bodygen,
    )
    print(f"Generated {len(res['files_written'])} LooksMenu BodyGen INI file(s) for {len(res['assignments'])} race(s):")
    for sp in res["skipped_plugins"]:
        print(f"  [SKIPPED] {sp} (already ships its own F4EE/BodyGen/{sp}/morphs.ini)")
    for a in res["assignments"]:
        print(f"  [{a['plugin']:22s}] {a['race']:24s} -> {a['archetype']:10s} ({a['source']})")


if __name__ == "__main__":
    main()
