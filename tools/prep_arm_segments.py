#!/usr/bin/env python3
"""
Create shared upper arm overlay PNGs from one character's body rig parts.

The body rig is a T-pose (arms extended horizontally). Rotating the upper arm
parts ~88° drops them to the hanging position used in the seated table scene.

Output files (placed in assets/arms/):
    arm_upper_front_right.png   -- character's right upper arm (image-left in T-pose)
    arm_upper_front_left.png    -- character's left  upper arm (image-right in T-pose)

These PNGs are shared by ALL characters. South Park / paper-cutout style means
segments just touch at joints — exact arm shape varies little between chars.

Usage:
    python tools/prep_arm_segments.py [--char bianca] [--assets assets/] [--out assets/arms/]

Naming convention (matches composite.py arm_states keys):
    "right" = character's anatomical right = image left in T-pose = rig part upper_arm_l
    "left"  = character's anatomical left  = image right in T-pose = rig part upper_arm_r
"""
from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image


def prep_upper_arms(
    char: str = "bianca",
    assets_dir: Path = Path("assets"),
    out_dir: Path | None = None,
) -> None:
    out_dir = out_dir or (assets_dir / "arms")
    out_dir.mkdir(parents=True, exist_ok=True)

    body_parts = assets_dir / "characters" / char / "body" / "parts"
    if not body_parts.exists():
        raise FileNotFoundError(f"Body parts dir not found: {body_parts}")

    # Rotation mapping:
    #   upper_arm_l (image left = char's RIGHT):  rotate -88° (CW in PIL's convention)
    #   upper_arm_r (image right = char's LEFT):  rotate +88° (CCW)
    # PIL rotate: positive degrees = counter-clockwise.
    # T-pose arms extend horizontally; rotating -88 drops char's-right arm downward,
    # rotating +88 drops char's-left arm downward.
    for rig_name, rot_deg, out_name in [
        ("upper_arm_l", -88, "arm_upper_front_right"),
        ("upper_arm_r",  88, "arm_upper_front_left"),
    ]:
        src = body_parts / f"{rig_name}.png"
        if not src.exists():
            print(f"  SKIP {src} — not found")
            continue

        img = Image.open(src).convert("RGBA")
        rotated = img.rotate(rot_deg, expand=True, resample=Image.BICUBIC)
        bbox = rotated.getbbox()
        if not bbox:
            print(f"  SKIP {rig_name} — no opaque pixels after rotation")
            continue
        cropped = rotated.crop(bbox)

        out_path = out_dir / f"{out_name}.png"
        cropped.save(out_path)
        print(f"  {src.name} {img.size}  →  rotate {rot_deg:+}°  →  {cropped.size}  →  {out_path.name}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--char",   default="bianca",
                    help="Source character for upper arm PNGs (default: bianca)")
    ap.add_argument("--assets", default="assets", type=Path,
                    help="Assets root directory (default: assets/)")
    ap.add_argument("--out",    default=None, type=Path,
                    help="Output directory (default: assets/arms/)")
    args = ap.parse_args()
    prep_upper_arms(args.char, args.assets, args.out)
    print("Done.")


if __name__ == "__main__":
    main()
