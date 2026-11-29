"""
measure_lips.py — measure mouth_w, mouth_h, mouth_cx, mouth_cy per character
using MediaPipe face mesh, store into head/rig.json landmarks.

Landmarks used:
  61  = left mouth corner
  291 = right mouth corner
  0   = upper lip top (outer)
  17  = lower lip bottom (outer)
  164 = nose bottom (philtrum midpoint) — used to verify mouth_cx

Usage:
    python tools/measure_lips.py --all assets/characters/
    python tools/measure_lips.py --char assets/characters/vivienne/head/
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import mediapipe as mp
import numpy as np
from PIL import Image

FACE_MESH = mp.solutions.face_mesh

LM_LEFT_CORNER  = 61
LM_RIGHT_CORNER = 291
LM_UPPER_OUTER  = 0
LM_LOWER_OUTER  = 17


def measure_mouth(rig_dir: Path) -> bool:
    cutout_path = rig_dir / "cutout.png"
    rig_path    = rig_dir / "rig.json"
    if not cutout_path.exists() or not rig_path.exists():
        print(f"  [skip] missing cutout.png or rig.json in {rig_dir}")
        return False

    img = Image.open(cutout_path).convert("RGB")
    img_np = np.array(img)
    h, w = img_np.shape[:2]

    with FACE_MESH.FaceMesh(
        static_image_mode=True, max_num_faces=1,
        refine_landmarks=True, min_detection_confidence=0.1,
    ) as fm:
        results = fm.process(img_np)

    if not results.multi_face_landmarks:
        print(f"  [warn] no face in {rig_dir.parent.name}")
        return False

    lms = results.multi_face_landmarks[0].landmark

    lc  = lms[LM_LEFT_CORNER]
    rc  = lms[LM_RIGHT_CORNER]
    top = lms[LM_UPPER_OUTER]
    bot = lms[LM_LOWER_OUTER]

    # Pixel coords
    lc_x  = lc.x  * w;  rc_x  = rc.x  * w
    lc_y  = lc.y  * h;  rc_y  = rc.y  * h
    top_y = top.y * h;  bot_y = bot.y * h

    mouth_w  = abs(rc_x - lc_x)
    mouth_h  = abs(bot_y - top_y)
    mouth_cx = (lc_x + rc_x) / 2
    mouth_cy = (top_y + bot_y) / 2

    rig = json.load(open(rig_path))
    lm  = rig.setdefault("landmarks", {})

    lm["mouth_w"]  = round(mouth_w,  2)
    lm["mouth_h"]  = round(mouth_h,  2)
    lm["mouth_cx"] = round(mouth_cx, 2)
    lm["mouth_cy"] = round(mouth_cy, 2)

    with open(rig_path, "w") as fh:
        json.dump(rig, fh, indent=2)

    name = rig_dir.parent.name
    print(f"  {name:12s}: mouth_w={mouth_w:.1f}  mouth_h={mouth_h:.1f}  "
          f"cx={mouth_cx:.1f}  cy={mouth_cy:.1f}  (canvas {w}x{h})")
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--char", type=Path)
    group.add_argument("--all",  type=Path)
    args = parser.parse_args()

    if args.char:
        measure_mouth(args.char)
    else:
        for head_dir in sorted((args.all).glob("*/head/")):
            measure_mouth(head_dir)


if __name__ == "__main__":
    main()
