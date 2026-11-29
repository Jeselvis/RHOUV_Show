"""
calibrate_scene.py — detect chair positions in a scene background and produce
a calibration JSON that composite.py uses for character placement.

Primary method: pixel color analysis (fast, no API key needed).
Optional override: vision LLM for cases where color analysis fails.

After generating any new table background, run:
    python tools/calibrate_scene.py --scene assets/scenes/table.png

Output: assets/scenes/table_calibration.json

Usage:
    python tools/calibrate_scene.py --scene assets/scenes/table.png
    python tools/calibrate_scene.py --scene assets/scenes/table.png --backend gemini
    python tools/calibrate_scene.py --scene assets/scenes/table.png --dry-run
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path

import numpy as np
from PIL import Image


# ── Pixel-analysis calibration (primary, no API needed) ───────────────────────

def _find_clusters(hits: list[int], gap: int = 30) -> list[tuple[int, int]]:
    """Group adjacent x values into (start, end) clusters."""
    if not hits:
        return []
    clusters, cur = [], [hits[0]]
    for x in hits[1:]:
        if x - cur[-1] <= gap:
            cur.append(x)
        else:
            clusters.append((cur[0], cur[-1]))
            cur = [x]
    clusters.append((cur[0], cur[-1]))
    return clusters


def calibrate_pixels(image_path: Path) -> dict:
    """Detect chair positions by scanning for upholstery colors."""
    img = Image.open(image_path).convert("RGB")
    arr = np.array(img)
    h, w = arr.shape[:2]

    # ── Far-side chair backs ─────────────────────────────────────────────────
    # Chair backs visible in upper-mid frame (y=220-400)
    chair_band = arr[220:400, :, :]
    hits = []
    for x in range(0, w, 3):
        col = chair_band[:, x, :]
        # Chair upholstery: warm tan/pink, R>G>B, all channels >60
        mask = (col[:,0] > 80) & (col[:,1] > 50) & (col[:,2] > 40) & \
               (col[:,0] > col[:,1]) & (col[:,0] - col[:,2] > 15) & \
               (col[:,0] < 220)  # not pure white
        if mask.sum() > 20:
            hits.append(x)

    clusters = _find_clusters(hits)
    far_chairs = sorted([(s+e)//2 for s,e in clusters if e-s > 20])  # filter tiny artifacts

    # Need exactly 4 far-side chairs — take the 4 most prominent
    if len(far_chairs) > 4:
        # Keep 4 most centered clusters (skip edge artifacts)
        far_chairs = far_chairs[len(far_chairs)//2-2 : len(far_chairs)//2+2]
    while len(far_chairs) < 4:
        # Fallback: evenly distribute across table area
        gap = w // 5
        far_chairs = [gap, gap*2, gap*3, gap*4]

    # ── Table surface y (far side) ────────────────────────────────────────────
    # Tablecloth: cream/off-white. Scan center column downward for first cream band.
    center_col = arr[:, w//2, :]
    for y in range(300, h):
        r, g, b = center_col[y]
        if r > 180 and g > 170 and b > 140 and abs(int(r)-int(g)) < 30:
            far_table_y = y
            break
    else:
        far_table_y = 440

    # ── Chair seat y ─────────────────────────────────────────────────────────
    # Seat upholstery at sides (x=60-120, x=1160-1220): pinkish-mauve band
    side_col = arr[:, 90, :]
    chair_seat_y = far_table_y + 120  # fallback
    for y in range(far_table_y, min(h, far_table_y + 200)):
        r, g, b = side_col[y]
        # Seat upholstery in this palette: ~(70, 42, 46) mauve-pink
        if 50 < r < 120 and 20 < g < 80 and 20 < b < 80 and r > g and abs(int(g)-int(b)) < 20:
            chair_seat_y = y
            break

    # ── End chair x positions ─────────────────────────────────────────────────
    # Look for chair body pixels in the leftmost and rightmost columns
    left_col  = arr[400:600, :200, :]
    right_col = arr[400:600, -200:, :]
    end_left_x  = 90
    end_right_x = w - 90

    # Find leftmost cluster of chair color in left region
    for x in range(50, 200, 5):
        col = left_col[:, x, :]
        mask = (col[:,0] > 80) & (col[:,0] > col[:,2]) & (col[:,0] < 220)
        if mask.sum() > 10:
            end_left_x = x
            break

    for x in range(199, 50, -5):
        col = right_col[:, x, :]
        mask = (col[:,0] > 80) & (col[:,0] > col[:,2]) & (col[:,0] < 220)
        if mask.sum() > 10:
            end_right_x = w - 200 + x
            break

    # End chair seats are lower in frame than far_table_y (they're closer to camera).
    # Scan from y=450 downward at the extreme left column (x=90) for the cushion color.
    end_seat_y = far_table_y + 220  # default if not detected
    scan_start = max(far_table_y + 80, 450)
    for y_s in range(scan_start, min(h - 10, 680)):
        r, g, b = int(arr[y_s, 90, 0]), int(arr[y_s, 90, 1]), int(arr[y_s, 90, 2])
        # Chair seat upholstery has purple/pink bias: b >= g (unlike wall which has b < g)
        if 55 < r < 130 and b >= g and r > g:
            end_seat_y = y_s
            break

    # far_char_y: bottom of char image anchored so waist=far_table_y
    # At scale 0.50, body rig ~442px tall; waist at 55% = 243px from top
    # char_bottom = far_table_y + (1-0.55)*442 = far_table_y + 199
    far_char_y = far_table_y + 200

    # End chairs: waist also at far_table_y (they're at table-end depth, same as far side)
    # end_chair_y drives the waist-mount, clip_y = far_table_y clips their lower body
    result = {
        "far_chair_x":       far_chairs[:4],
        "far_table_y":       far_table_y,
        "far_char_y":        far_char_y,
        "end_chair_left_x":  end_left_x,
        "end_chair_right_x": end_right_x,
        "end_chair_y":       far_table_y,        # waist at same table level as far-side
        "end_clip_y":        far_table_y,        # clip end chars at table surface
        "chair_seat_y":      end_seat_y,
        "far_scale":         0.50,
        "end_scale":         0.44,               # end chairs slightly smaller (perspective)
        "_method":           "pixel",
    }
    print(f"  Pixel analysis: chairs at x={far_chairs[:4]}  table_y={far_table_y}  seat_y={chair_seat_y}")
    return result


CALIBRATION_PROMPT = """You are analyzing a restaurant dining room background image for a 2D animation pipeline.

The image is {w}x{h} pixels. I need to place animated characters at the dining chairs.

Identify and return the following as JSON (integers, pixel coordinates):

{{
  "far_chair_x": [x1, x2, x3, x4],   // x pixel centers of the 4 chair backs on the FAR side of the table, left to right
  "far_table_y": 440,                   // y coordinate of the table surface on the far side (where far-side chars' waist clips)
  "far_char_y": 575,                    // y where far-side characters should be mounted (bottom of torso at table line)
  "end_chair_left_x": 95,              // x center of the left end chair (at the head of the table, turned sideways)
  "end_chair_right_x": 1185,           // x center of the right end chair
  "end_chair_y": 565,                  // y of the seat-back junction for end chairs (where neck/torso base mounts)
  "end_clip_y": 462,                   // y below which end-chair chars are hidden (table end surface level)
  "chair_seat_y": 565,                 // y where the chair seat surface is (hip level)
  "far_scale": 0.50,                   // suggested character scale for far-side (0.40-0.60 range)
  "end_scale": 0.46                    // suggested scale for end chairs
}}

Rules:
- Measure from TOP-LEFT of image (y increases downward)
- far_chair_x: exactly 4 values, x centers of the 4 chair backs behind the table
- far_table_y: the y level of the table surface on the far side — where a seated person's waist would align
- end chairs are at the LEFT and RIGHT ends of the table, turned to face inward
- If end chairs are not clearly visible, estimate based on table width
- Return ONLY the JSON object, no explanation, no markdown fences
"""


def _encode_image(path: Path) -> str:
    with open(path, "rb") as f:
        return base64.standard_b64encode(f.read()).decode("utf-8")


def _call_anthropic(image_path: Path, prompt: str) -> str:
    import anthropic
    b64 = _encode_image(image_path)
    ext = image_path.suffix.lstrip(".")
    media = f"image/{ext if ext != 'jpg' else 'jpeg'}"
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    msg = client.messages.create(
        model="claude-opus-4-8",
        max_tokens=1024,
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media, "data": b64}},
                {"type": "text", "text": prompt},
            ],
        }],
    )
    return msg.content[0].text


def _call_openai(image_path: Path, prompt: str) -> str:
    from openai import OpenAI
    b64 = _encode_image(image_path)
    ext = image_path.suffix.lstrip(".")
    media = f"image/{ext if ext != 'jpg' else 'jpeg'}"
    kwargs = {"api_key": os.environ["OPENAI_API_KEY"]}
    if "OPENAI_API_BASE" in os.environ:
        kwargs["base_url"] = os.environ["OPENAI_API_BASE"]
    client = OpenAI(**kwargs)
    model = os.environ.get("OPENAI_MODEL", "gpt-4o")
    resp = client.chat.completions.create(
        model=model,
        max_tokens=1024,
        messages=[{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": f"data:{media};base64,{b64}"}},
                {"type": "text", "text": prompt},
            ],
        }],
    )
    return resp.choices[0].message.content


def _call_gemini(image_path: Path, prompt: str) -> str:
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    with open(image_path, "rb") as f:
        img_bytes = f.read()
    ext = image_path.suffix.lstrip(".")
    media = f"image/{ext if ext != 'jpg' else 'jpeg'}"
    resp = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=[
            types.Part.from_bytes(data=img_bytes, mime_type=media),
            prompt,
        ],
    )
    return resp.text


BACKENDS = {
    "anthropic": _call_anthropic,
    "openai":    _call_openai,
    "gemini":    _call_gemini,
}

# Default calibration matching current TABLE_A_SLOTS — used as fallback
DEFAULT_CALIBRATION = {
    "far_chair_x": [425, 587, 747, 842],
    "far_table_y": 440,
    "far_char_y": 600,
    "end_chair_left_x": 95,
    "end_chair_right_x": 1185,
    "end_chair_y": 565,
    "end_clip_y": 462,
    "chair_seat_y": 565,
    "far_scale": 0.50,
    "end_scale": 0.46,
}


def calibrate(scene_path: Path, backend: str | None = None) -> dict:
    """Calibrate scene. Uses pixel analysis unless --backend is specified."""
    if backend is None or backend == "pixels":
        return calibrate_pixels(scene_path)

    # LLM override
    img = Image.open(scene_path)
    w, h = img.size
    prompt = CALIBRATION_PROMPT.format(w=w, h=h)
    print(f"  Sending {scene_path.name} ({w}x{h}) to {backend}…")
    fn = BACKENDS.get(backend)
    if fn is None:
        raise ValueError(f"Unknown backend {backend!r}. Valid: {list(BACKENDS)}")

    raw = fn(scene_path, prompt).strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
    data = json.loads(raw)
    return {**DEFAULT_CALIBRATION, **data, "_method": backend}


def main() -> None:
    parser = argparse.ArgumentParser(description="Calibrate scene background — find chair positions via vision LLM")
    parser.add_argument("--scene", required=True, type=Path, help="Background PNG to calibrate")
    parser.add_argument("--backend", default=None, choices=["pixels"] + list(BACKENDS),
                        help="pixels (default, no API) | anthropic | openai | gemini")
    parser.add_argument("--dry-run", action="store_true", help="Print calibration without saving")
    args = parser.parse_args()

    if not args.scene.exists():
        print(f"ERROR: {args.scene} not found")
        return

    cal = calibrate(args.scene, args.backend)

    out_path = args.scene.with_suffix("").with_suffix("").parent / (args.scene.stem + "_calibration.json")
    # e.g. assets/scenes/table.png → assets/scenes/table_calibration.json

    print(f"\nCalibration result:")
    print(json.dumps(cal, indent=2))

    if not args.dry_run:
        with open(out_path, "w") as f:
            json.dump(cal, f, indent=2)
        print(f"\nSaved → {out_path}")
    else:
        print("\n[dry-run] not saved")


if __name__ == "__main__":
    main()
