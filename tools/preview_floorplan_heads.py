"""
tools/preview_floorplan_heads.py

Renders a static preview of all 6 character head sprites placed across rooms
(post room-pick state), with Diane speaking (shape D) to validate the
real lip PNG overlay system at floor plan scale.

Usage:
    .venv/bin/python tools/preview_floorplan_heads.py
Output:
    output/floorplan_heads_preview.png
"""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image

from renderer.composite import FRAME_WIDTH, FRAME_HEIGHT, _draw_speaker_glow, _load_lips
from renderer.floorplan import (
    HEAD_DIAMETER, _LIP_Y_FRAC, SPEAKING_SCALE,
    load_floor_plan, make_head_sprites, _load_background,
    _draw_name_label, _apply_floor_plan_lip,
)

ASSETS = ROOT / "assets"
OUTPUT = ROOT / "output"
OUTPUT.mkdir(exist_ok=True)

# ── Load assets ───────────────────────────────────────────────────────────────
layout = load_floor_plan(ASSETS)
lips   = _load_lips(ASSETS)
bg     = _load_background(ASSETS)

names = ["bianca", "cassandra", "diane", "madison", "petra", "vivienne"]
sprite_map = make_head_sprites(names, ASSETS, HEAD_DIAMETER)

canvas = bg.copy()

# Post room-pick assignment (matches girls_trip.yaml: feud pair → ocean_view_suite,
# others → solo rooms in order). Diane speaking (shape D).
SPEAKER = "diane"
SHAPE   = "D"

placements = [
    # (name, room_key, slot_idx)
    ("bianca",    "ocean_view_suite", 0),
    ("cassandra", "ocean_view_suite", 1),
    ("diane",     "garden_room",      0),
    ("madison",   "bunk_room",        0),
    ("petra",     "pool_cabana",      0),
    ("vivienne",  "reading_nook",     0),
]

# Draw from back to front (lower y first)
placed = []
for name, room_key, slot_idx in placements:
    room = layout.rooms.get(room_key)
    if not room:
        print(f"WARNING: room {room_key!r} not in layout")
        continue
    dx, dy = room.slots[slot_idx] if slot_idx < len(room.slots) else (0, 0)
    cx = room.cx + dx
    cy = room.cy + dy
    placed.append((name, cx, cy))

placed.sort(key=lambda x: x[2])  # sort by cy ascending (back-to-front)

for name, cx, cy in placed:
    is_speaking = (name == SPEAKER)
    diam = int(HEAD_DIAMETER * SPEAKING_SCALE) if is_speaking else HEAD_DIAMETER

    sprite, mouth_y_frac = sprite_map.get(name, (None, _LIP_Y_FRAC))

    if is_speaking:
        _draw_speaker_glow(canvas, cx, cy, diam // 2 + 10, frame=0)

    if sprite is not None:
        s = sprite if sprite.size[0] == diam else sprite.resize((diam, diam), Image.LANCZOS)
        canvas.paste(s, (cx - diam // 2, cy - diam // 2), s)

        if is_speaking:
            _apply_floor_plan_lip(canvas, cx, cy, diam, SHAPE, mouth_y_frac, lips, sprite)

    _draw_name_label(canvas, name, cx, cy, diam)

out = OUTPUT / "floorplan_heads_preview.png"
canvas.convert("RGB").save(str(out))
print(f"Saved: {out}")
