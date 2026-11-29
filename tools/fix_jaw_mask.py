"""
fix_jaw_mask.py — constrain jaw.png to the face oval using MediaPipe face mesh.

photo2rig.py cuts jaw horizontally across the full image width, which includes
cheeks, hair, and background. This script masks jaw.png to only the face oval
polygon, so only the mouth-to-chin region moves during lip sync.

Usage:
    python tools/fix_jaw_mask.py --char assets/characters/vivienne/head/
    python tools/fix_jaw_mask.py --all assets/characters/
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

import mediapipe as mp
import numpy as np
from PIL import Image, ImageDraw

FACE_MESH = mp.solutions.face_mesh

# MediaPipe face oval landmark indices (ordered contour)
FACE_OVAL = [
    10, 109, 67, 103, 54, 21, 162, 127, 234, 93, 132, 58,
    172, 136, 150, 149, 176, 148, 152,
    377, 400, 378, 379, 365, 397, 288, 361, 323,
    454, 356, 389, 251, 284, 332, 297, 338,
]


def _face_oval_polygon(img_np: np.ndarray) -> list[tuple[int, int]] | None:
    h, w = img_np.shape[:2]
    with FACE_MESH.FaceMesh(
        static_image_mode=True, max_num_faces=1,
        refine_landmarks=True, min_detection_confidence=0.1,
    ) as fm:
        results = fm.process(img_np)
    if not results.multi_face_landmarks:
        return None
    lms = results.multi_face_landmarks[0].landmark
    return [(int(lms[i].x * w), int(lms[i].y * h)) for i in FACE_OVAL]


def fix_jaw(rig_dir: Path) -> bool:
    jaw_path   = rig_dir / "parts" / "jaw.png"
    head_path  = rig_dir / "parts" / "head.png"
    cutout_path = rig_dir / "cutout.png"

    if not jaw_path.exists():
        print(f"  [skip] no jaw.png in {rig_dir}")
        return False
    if not cutout_path.exists():
        print(f"  [skip] no cutout.png in {rig_dir}")
        return False

    cutout = Image.open(cutout_path).convert("RGBA")
    img_np = np.array(cutout.convert("RGB"))

    polygon = _face_oval_polygon(img_np)
    if polygon is None:
        print(f"  [warn] no face detected in {rig_dir.parent.name} — skipping")
        return False

    # Build face oval mask at cutout dimensions
    cw, ch = cutout.size
    oval_mask = Image.new("L", (cw, ch), 0)
    ImageDraw.Draw(oval_mask).polygon(polygon, fill=255)

    # --- Fix jaw.png ---
    import json
    rig = json.load(open(rig_dir / "rig.json"))
    jaw_meta = next((p for p in rig["parts"] if p["name"] == "jaw"), None)
    if jaw_meta is None:
        print(f"  [skip] no jaw part in rig.json")
        return False

    jx, jy = jaw_meta["x"], jaw_meta["y"]
    jaw = Image.open(jaw_path).convert("RGBA")
    jw, jh = jaw.size

    # Crop oval mask to jaw bounding box
    jaw_oval = oval_mask.crop((jx, jy, jx + jw, jy + jh))

    # Apply: set alpha to min(jaw alpha, oval mask)
    r, g, b, a = jaw.split()
    new_a = Image.fromarray(
        np.minimum(np.array(a), np.array(jaw_oval)).astype(np.uint8)
    )
    jaw_fixed = Image.merge("RGBA", (r, g, b, new_a))

    # Back up originals once
    for path in (jaw_path, head_path):
        bak = path.with_suffix(".orig.png")
        if not bak.exists():
            shutil.copy(path, bak)

    jaw_fixed.save(jaw_path)

    # --- Fix head.png: fill the oval-masked-out jaw region back into head ---
    # Pixels removed from jaw that were previously part of face need to show
    # through head so there's no hole when jaw drops.
    if head_path.exists():
        head_meta = next((p for p in rig["parts"] if p["name"] == "head"), None)
        if head_meta:
            hx, hy = head_meta["x"], head_meta["y"]
            head = Image.open(head_path).convert("RGBA")
            hw, hh = head.size

            # Pixels in jaw that were masked OUT (jaw original alpha > 0, oval mask = 0)
            orig_jaw_a  = np.array(a)
            oval_arr    = np.array(jaw_oval)
            removed_mask = (orig_jaw_a > 0) & (oval_arr == 0)

            # For those pixels, borrow from cutout (they belong to cheeks/hair)
            cutout_region = cutout.crop((jx, jy, jx + jw, jy + jh))
            cutout_arr    = np.array(cutout_region)

            # Paste removed pixels onto head canvas at correct offset
            head_canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            head_canvas.paste(head, (hx, hy))

            jaw_region_arr = np.zeros((jh, jw, 4), dtype=np.uint8)
            jaw_region_arr[removed_mask] = cutout_arr[removed_mask]
            jaw_patch = Image.fromarray(jaw_region_arr)
            head_canvas.paste(jaw_patch, (jx, jy), jaw_patch)

            head_fixed = head_canvas.crop((hx, hy, hx + hw, hy + hh))
            head_fixed.save(head_path)

    print(f"  ✓ {rig_dir.parent.name}: jaw masked to face oval")
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--char", type=Path, help="Single head rig dir (e.g. assets/characters/vivienne/head/)")
    group.add_argument("--all",  type=Path, help="Characters root dir (e.g. assets/characters/)")
    args = parser.parse_args()

    if args.char:
        fix_jaw(args.char)
    else:
        for head_dir in sorted((args.all).glob("*/head/")):
            fix_jaw(head_dir)


if __name__ == "__main__":
    main()
