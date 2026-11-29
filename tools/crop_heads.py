"""
crop_heads.py — auto-crop character photos to head+shoulders using MediaPipe face mesh.

Detects the face bounding box from 468 landmarks, adds configurable padding,
then saves a tight crop suitable for photo2rig.py --mode head.

Usage:
    python tools/crop_heads.py --input raw/cropped/ --output raw/head_crops/
    python tools/crop_heads.py --input raw/cropped/vivienne.png --output raw/head_crops/
"""
from __future__ import annotations

import argparse
from pathlib import Path

import mediapipe as mp
import numpy as np
from PIL import Image

FACE_MESH = mp.solutions.face_mesh

# Padding as fraction of face bounding box
PAD_TOP    = 0.5   # above forehead (hair)
PAD_SIDES  = 0.3   # left/right of face
PAD_BOTTOM = 0.4   # below chin (neck)


MP_FACE_DETECT = mp.solutions.face_detection


def _bbox_from_mesh(img_np: np.ndarray) -> tuple | None:
    """Try face mesh landmarks. Returns (x1,y1,x2,y2) in pixels or None."""
    h, w = img_np.shape[:2]
    with FACE_MESH.FaceMesh(
        static_image_mode=True, max_num_faces=1,
        refine_landmarks=True, min_detection_confidence=0.1,
    ) as fm:
        results = fm.process(img_np)
    if not results.multi_face_landmarks:
        return None
    lms = results.multi_face_landmarks[0].landmark
    xs = [lm.x * w for lm in lms]
    ys = [lm.y * h for lm in lms]
    return min(xs), min(ys), max(xs), max(ys)


def _bbox_from_detection(img_np: np.ndarray) -> tuple | None:
    """Try simple face detection as fallback. Returns (x1,y1,x2,y2) or None."""
    h, w = img_np.shape[:2]
    with MP_FACE_DETECT.FaceDetection(min_detection_confidence=0.1) as fd:
        results = fd.process(img_np)
    if not results.detections:
        return None
    bb = results.detections[0].location_data.relative_bounding_box
    x1 = bb.xmin * w
    y1 = bb.ymin * h
    x2 = x1 + bb.width * w
    y2 = y1 + bb.height * h
    return x1, y1, x2, y2


def crop_head(img_path: Path, output_path: Path) -> bool:
    img = Image.open(img_path).convert("RGB")
    img_np = np.array(img)
    h, w = img_np.shape[:2]

    bbox = _bbox_from_mesh(img_np) or _bbox_from_detection(img_np)

    if bbox is None:
        print(f"  [warn] no face in {img_path.name} — fixed 38% crop")
        crop_h = int(h * 0.38)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        img.crop((0, 0, w, crop_h)).save(output_path)
        return False

    fx1, fy1, fx2, fy2 = bbox
    face_w = fx2 - fx1
    face_h = fy2 - fy1

    x1 = max(0, int(fx1 - face_w * PAD_SIDES))
    x2 = min(w, int(fx2 + face_w * PAD_SIDES))
    y1 = max(0, int(fy1 - face_h * PAD_TOP))
    y2 = min(h, int(fy2 + face_h * PAD_BOTTOM))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.crop((x1, y1, x2, y2)).save(output_path)
    print(f"  {img_path.name}: {w}x{h} → {x2-x1}x{y2-y1} (face y={int(fy1)}-{int(fy2)})")
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input",  required=True, type=Path, help="Image file or directory of PNGs")
    parser.add_argument("--output", required=True, type=Path, help="Output file or directory")
    parser.add_argument("--pad-top",    type=float, default=PAD_TOP)
    parser.add_argument("--pad-sides",  type=float, default=PAD_SIDES)
    parser.add_argument("--pad-bottom", type=float, default=PAD_BOTTOM)
    args = parser.parse_args()

    # Override module-level padding constants if flags passed
    if args.pad_top    != PAD_TOP:    globals()["PAD_TOP"]    = args.pad_top
    if args.pad_sides  != PAD_SIDES:  globals()["PAD_SIDES"]  = args.pad_sides
    if args.pad_bottom != PAD_BOTTOM: globals()["PAD_BOTTOM"] = args.pad_bottom

    if args.input.is_file():
        out = args.output if args.output.suffix else args.output / args.input.name
        crop_head(args.input, out)
    else:
        images = [
            p for p in sorted(args.input.glob("**/*.png"))
            if not p.name.startswith("._") and "-side" not in p.name
        ]
        print(f"Found {len(images)} images in {args.input}")
        for img_path in images:
            crop_head(img_path, args.output / img_path.name)


if __name__ == "__main__":
    main()
