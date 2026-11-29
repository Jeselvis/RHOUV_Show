"""
floorplan.py — Girls Trip floor plan compositor.

Renders top-down blueprint view of the vacation house. Characters are
120px circular head sprites that move between rooms and lip-sync while
speaking. Blueprint background (navy blue, white lines) from
assets/floor_plan/background.png.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import yaml
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from renderer.composite import (
    FRAME_WIDTH, FRAME_HEIGHT, FPS, _draw_speaker_glow,
    SHAPE_TO_LIP, LIP_W_SCALE, LIP_H_SCALE, _LIP_SHAPE_BOOST,
    _sample_skin, _load_lips,
)
from renderer.lipsync import MouthCue, shape_at_frame
from renderer.parse import AnimationCue, DialogueLine, NarratorCaption, Scene

# ─── Constants ────────────────────────────────────────────────────────────────

HEAD_DIAMETER   = 60     # px; speaking = 1.15×, moving = 0.9×
SPEAKING_SCALE  = 1.15
MOVING_SCALE    = 0.90
MOVE_FRAMES     = 18     # 0.75 s movement at 24 fps (smoothstep eased)
GAP_FRAMES      = 7      # silence gap between lines (matches encode.py 300ms gap)
CLUSTER_OFFSET  = 80     # px spacing between adjacent chars; total spread = CLUSTER_OFFSET*(n-1). >= HEAD_DIAMETER.

# Crop enclosing full building footprint in the 1280×720 resized frame.
# Original background.png is 2560×1440; _load_background() resizes to 1280×720 first,
# then crops this region and rescales to 1280×720 for the compositor.
# y2=560 clips decorative brick steps below the entrance foyer.
# 16:9 maintained: width=889, height=500 → uniform scale sx=sy≈1.44.
# Room coordinates in layout.yaml are in this pre-crop 1280×720 space.
_BG_CROP = (90, 60, 979, 560)   # (x1, y1, x2, y2) in 1280×720 source-frame coords


def _bg_transform(x: int, y: int) -> tuple[int, int]:
    """Transform a pre-crop source-frame coord → cropped output-frame coord."""
    x1, y1, x2, y2 = _BG_CROP
    sx = FRAME_WIDTH  / (x2 - x1)
    sy = FRAME_HEIGHT / (y2 - y1)
    return int((x - x1) * sx), int((y - y1) * sy)

# MediaPipe pose model (same cache as composite.py / photo2rig)
_POSE_MODEL_PATH = Path.home() / ".cache" / "photo2rig" / "pose_landmarker_full.task"

# MediaPipe landmark indices (BlazePose)
_LM_LEFT_EYE   = 2
_LM_RIGHT_EYE  = 5
_LM_MOUTH_L    = 9
_LM_MOUTH_R    = 10

# Label typography
_LABEL_FONT_SIZE   = 18    # pt / px for name labels
_LABEL_COLOR       = (255, 220, 100)   # warm gold, readable on navy blueprint
_LABEL_SHADOW      = (10,  20,  60, 180)  # dark navy shadow for legibility
_LABEL_Y_OFFSET    = 10    # px gap between circle bottom and label top

# Mouth Y fallback if per-char MediaPipe detection fails
_LIP_Y_FRAC = 0.71

# ─── Lazy singletons ──────────────────────────────────────────────────────────

_landmarker = None


def _get_landmarker():
    global _landmarker
    if _landmarker is None:
        from mediapipe.tasks.python import vision
        from mediapipe.tasks.python.core.base_options import BaseOptions
        opts = vision.PoseLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(_POSE_MODEL_PATH)),
            num_poses=1,
        )
        _landmarker = vision.PoseLandmarker.create_from_options(opts)
    return _landmarker


_label_font: ImageFont.FreeTypeFont | None = None
_label_font_tried = False


def _get_label_font() -> ImageFont.FreeTypeFont | None:
    """Load a nice italic font for name labels. Falls back to PIL default."""
    global _label_font, _label_font_tried
    if _label_font_tried:
        return _label_font
    _label_font_tried = True
    candidates = [
        "/System/Library/Fonts/Supplemental/Arial Italic.ttf",
        "/System/Library/Fonts/Supplemental/Georgia.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-BoldItalic.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-BoldOblique.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                _label_font = ImageFont.truetype(path, _LABEL_FONT_SIZE)
                return _label_font
            except Exception:
                pass
    return None   # PIL default


# ─── Data classes ─────────────────────────────────────────────────────────────

@dataclass
class RoomPosition:
    cx: int
    cy: int
    label: str
    slots: list[tuple[int, int]] = field(default_factory=lambda: [(0, 0)])
    # output-frame door/hallway waypoint; movement routes through here
    entry: tuple[int, int] | None = None


@dataclass
class FloorPlanLayout:
    rooms: dict[str, RoomPosition]


@dataclass
class CharacterMarker:
    name: str
    room: str                             # current room slug
    pos: tuple[int, int]                  # current pixel position (animated)
    sprite: Image.Image | None = None     # cached HEAD_DIAMETER circular sprite
    mouth_y_frac: float = _LIP_Y_FRAC    # per-char mouth Y (fraction of circle height)
    slot_idx: int = 0                     # which slot in current room this char occupies
    # Movement state
    _from_pos: tuple[int, int] | None = field(default=None, repr=False)
    _target_pos: tuple[int, int] | None = field(default=None, repr=False)
    _target_room: str | None = field(default=None, repr=False)
    _move_frame: int = field(default=0, repr=False)
    _move_total: int = field(default=0, repr=False)

    @property
    def is_moving(self) -> bool:
        return self._move_frame > 0 and self._target_pos is not None

    @property
    def move_progress(self) -> float:
        if self._move_total == 0:
            return 1.0
        return self._move_frame / self._move_total


# ─── Floor plan layout ────────────────────────────────────────────────────────

def _compute_slots(n_max: int, out_w: int, out_h: int) -> list[tuple[int, int]]:
    """Auto-compute n_max non-overlapping slot positions within a room.

    n_max=1 → [(0,0)] (centered).
    n_max>1 → grid that fits within out_w × out_h with head-sized margins.
    Slots are (dx, dy) offsets in OUTPUT-frame pixels from room centre.
    """
    if n_max <= 1:
        return [(0, 0)]

    min_step = int(HEAD_DIAMETER * 1.05)   # minimum centre-to-centre (5% gap)
    pref_step = int(HEAD_DIAMETER * 1.20)  # preferred spacing
    margin = HEAD_DIAMETER // 2 + 4
    avail_w = max(min_step, out_w - 2 * margin)
    avail_h = max(min_step, out_h - 2 * margin)

    # Columns: as many as fit at preferred spacing, up to n_max
    max_cols = max(1, min(n_max, avail_w // min_step))
    if n_max <= max_cols:
        cols, rows = n_max, 1          # all in one row
    else:
        cols = max(1, min(max_cols, math.ceil(math.sqrt(n_max))))
        rows = math.ceil(n_max / cols)

    col_step = min(pref_step, avail_w // max(1, cols - 1)) if cols > 1 else 0
    row_step = min(pref_step, avail_h // max(1, rows - 1)) if rows > 1 else 0

    slots: list[tuple[int, int]] = []
    for r in range(rows):
        for c in range(cols):
            if len(slots) >= n_max:
                break
            dx = int((c - (cols - 1) / 2) * col_step)
            dy = int((r - (rows - 1) / 2) * row_step)
            slots.append((dx, dy))
    return slots


def _measure_room(
    gray: np.ndarray,
    seed_x: int,
    seed_y: int,
    max_radius: int = 350,
    wall_threshold: int = 160,
) -> tuple[int, int, int, int]:
    """BFS flood-fill from (seed_x, seed_y) to measure a room's interior pixels.

    gray:         H×W float32 grayscale of the cropped output frame (0–255).
                  Bright pixels (> wall_threshold) are walls/text; dark = interior.
    max_radius:   clip fill to this Manhattan distance from seed (prevents escaping
                  through open doorways into adjacent spaces).
    Returns (centroid_x, centroid_y, interior_width, interior_height) in output px.
    Centroid and bounding-box are computed at the 5th–95th percentile of flooded
    pixels so text characters and thin doorway arms don't skew the result.
    """
    from collections import deque
    H, W = gray.shape

    # Nudge seed off bright wall/text pixels
    sx, sy = seed_x, seed_y
    if gray[sy, sx] > wall_threshold:
        nudged = False
        for r in range(1, 80):
            for dy in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    if abs(dx) == r or abs(dy) == r:
                        ny, nx = sy + dy, sx + dx
                        if 0 <= ny < H and 0 <= nx < W and gray[ny, nx] <= wall_threshold:
                            sx, sy = nx, ny
                            nudged = True
                            break
                if nudged:
                    break
            if nudged:
                break

    visited = np.zeros((H, W), dtype=bool)
    visited[sy, sx] = True
    q: deque[tuple[int, int]] = deque([(sx, sy)])
    xs: list[int] = [sx]
    ys: list[int] = [sy]

    while q:
        x, y = q.popleft()
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx, ny = x + dx, y + dy
            if (
                0 <= nx < W
                and 0 <= ny < H
                and not visited[ny, nx]
                and gray[ny, nx] <= wall_threshold
                and abs(nx - seed_x) <= max_radius
                and abs(ny - seed_y) <= max_radius
            ):
                visited[ny, nx] = True
                q.append((nx, ny))
                xs.append(nx)
                ys.append(ny)

    if len(xs) < 10:
        return seed_x, seed_y, 100, 100  # fallback

    xa = np.array(xs, dtype=np.int32)
    ya = np.array(ys, dtype=np.int32)
    # Percentile-trim to exclude doorway explorations / text artefacts
    x1p = int(np.percentile(xa, 5));  x2p = int(np.percentile(xa, 95))
    y1p = int(np.percentile(ya, 5));  y2p = int(np.percentile(ya, 95))
    centroid_x = (x1p + x2p) // 2
    centroid_y = (y1p + y2p) // 2
    return centroid_x, centroid_y, x2p - x1p, y2p - y1p


def load_floor_plan(assets_dir: Path) -> FloorPlanLayout:
    """Load room layout, auto-measuring room bounds from background image pixels.

    x/y in layout.yaml are seed points (anywhere inside the room) in pre-crop
    1280×720 source-frame coords.  _load_background() crops+scales the image;
    _measure_room() BFS-flood-fills from the seed to find the actual room centroid
    and interior dimensions — no manual w/h needed.
    max_slots controls slot count; _compute_slots() arranges them to fit.
    """
    # Load cropped background once to extract pixel-level room geometry
    bg = _load_background(assets_dir)
    gray = np.array(bg.convert("L"), dtype=np.float32)  # H×W in output-frame coords

    layout_path = assets_dir / "floor_plan" / "layout.yaml"
    with open(layout_path) as f:
        raw = yaml.safe_load(f)

    # Scale factor for source-frame distances → output-frame pixels
    _x1, _y1, _x2, _y2 = _BG_CROP
    _src_scale = FRAME_WIDTH / (_x2 - _x1)   # sx ≈ sy ≈ 1.44

    rooms = {}
    for slug, data in raw["rooms"].items():
        seed_x, seed_y = _bg_transform(data["x"], data["y"])

        # max_radius: 40% of shorter room dimension in output px.
        # Keeps BFS inside the room — doorways are further from room centre
        # than 40% of the room's own interior extent.
        hint_w = data.get("w", 150)
        hint_h = data.get("h", 100)
        max_r = max(25, int(min(hint_w, hint_h) * 0.40 * _src_scale))

        # Measure actual room interior from background pixels (centroid only)
        cx, cy, w_bfs, h_bfs = _measure_room(gray, seed_x, seed_y, max_radius=max_r)

        # Room size for slot layout: take the larger of BFS-measured and YAML hint.
        # BFS is clipped by max_r so often underestimates; YAML gives the true bounds.
        w_out = max(w_bfs, int(hint_w * _src_scale))
        h_out = max(h_bfs, int(hint_h * _src_scale))

        entry_raw = data.get("entry")
        entry = (
            _bg_transform(int(entry_raw[0]), int(entry_raw[1]))
            if entry_raw else None
        )

        n_max = data.get("max_slots", 1)
        slots = _compute_slots(n_max, w_out, h_out)

        print(
            f"[floorplan] {slug}: "
            f"seed=({seed_x},{seed_y}) → centroid=({cx},{cy}) "
            f"size={w_out}×{h_out}  slots={slots}"
        )

        rooms[slug] = RoomPosition(
            cx=cx, cy=cy, label=data["label"], slots=slots, entry=entry
        )
    return FloorPlanLayout(rooms=rooms)


def _load_background(assets_dir: Path) -> Image.Image:
    """Load floor plan background, cropped to remove blank navy borders."""
    bg_path = assets_dir / "floor_plan" / "background.png"
    if not bg_path.exists():
        raise FileNotFoundError(f"Floor plan background not found: {bg_path}")
    full = (
        Image.open(bg_path)
        .convert("RGBA")
        .resize((FRAME_WIDTH, FRAME_HEIGHT), Image.LANCZOS)
    )
    x1, y1, x2, y2 = _BG_CROP
    return full.crop((x1, y1, x2, y2)).resize(
        (FRAME_WIDTH, FRAME_HEIGHT), Image.LANCZOS
    )


# ─── Head sprites ─────────────────────────────────────────────────────────────

def _detect_face_crop(img: Image.Image) -> tuple[int, int, int, float] | None:
    """Return (cx, cy, radius, mouth_y_frac) for a tight face+hair crop.

    Circle goes from hair top → chin. Neck is BELOW the circle bottom.
    mouth_y_frac: mouth Y position as fraction of circle height (0=top, 1=bottom).
    Falls back to geometric heuristic on failure.
    """
    W, H = img.size
    try:
        import mediapipe as mp
        mp_img = mp.Image(
            image_format=mp.ImageFormat.SRGB,
            data=np.array(img.convert("RGB")),
        )
        result = _get_landmarker().detect(mp_img)
        if result.pose_landmarks:
            lm = result.pose_landmarks[0]
            left_eye  = lm[_LM_LEFT_EYE]
            right_eye = lm[_LM_RIGHT_EYE]
            mouth_l   = lm[_LM_MOUTH_L]
            mouth_r   = lm[_LM_MOUTH_R]

            eye_y    = (left_eye.y + right_eye.y) / 2 * H
            mouth_y  = (mouth_l.y + mouth_r.y) / 2 * H
            face_cx  = (left_eye.x + right_eye.x) / 2 * W
            eye_to_mouth = mouth_y - eye_y

            if eye_to_mouth > 5:
                hair_top = eye_y - eye_to_mouth * 1.90
                chin_y   = mouth_y + eye_to_mouth * 0.55

                cy     = (hair_top + chin_y) / 2
                radius = (chin_y - hair_top) / 2

                eye_half_w = abs(right_eye.x - left_eye.x) * W * 1.6
                radius = max(radius, eye_half_w)

                # Mouth Y as fraction of the circle (0=top, 1=bottom)
                circle_top    = cy - radius
                circle_bottom = cy + radius
                mouth_y_frac  = (mouth_y - circle_top) / (circle_bottom - circle_top)
                mouth_y_frac  = max(0.5, min(0.92, mouth_y_frac))

                return (int(face_cx), int(cy), int(radius), round(mouth_y_frac, 3))
    except Exception:
        pass

    # Heuristic fallback
    r = int(H * 0.14)
    return (W // 2, r, r, _LIP_Y_FRAC)


def _make_head_sprite(seated_img: Image.Image, diameter: int) -> tuple[Image.Image, float]:
    """Circular crop: face + hair only. Chin at circle bottom — no neck.

    Returns (sprite_image, mouth_y_frac) where mouth_y_frac is the mouth's
    position as a fraction of the circle height (used for per-char lip overlay).
    """
    W, H = seated_img.size
    det = _detect_face_crop(seated_img)
    if det:
        cx, cy, radius, mouth_y_frac = det
    else:
        cx, cy, radius, mouth_y_frac = W // 2, int(H * 0.14), int(H * 0.14), _LIP_Y_FRAC

    left   = max(0, cx - radius)
    top    = max(0, cy - radius)
    right  = min(W, cx + radius)
    bottom = min(H, cy + radius)

    cropped = seated_img.crop((left, top, right, bottom))
    cropped = cropped.resize((diameter, diameter), Image.LANCZOS)

    aa = 4
    mask_aa = Image.new("L", (diameter * aa, diameter * aa), 0)
    ImageDraw.Draw(mask_aa).ellipse(
        [0, 0, diameter * aa - 1, diameter * aa - 1], fill=255
    )
    mask = mask_aa.resize((diameter, diameter), Image.LANCZOS)

    result = Image.new("RGBA", (diameter, diameter), (0, 0, 0, 0))
    if cropped.mode != "RGBA":
        cropped = cropped.convert("RGBA")
    result.paste(cropped, (0, 0), mask)
    return result, mouth_y_frac


def make_head_sprites(
    names: list[str],
    assets_dir: Path,
    diameter: int = HEAD_DIAMETER,
) -> dict[str, tuple[Image.Image, float]]:
    """Load seated portrait for each name, detect face, return {name: (sprite, mouth_y_frac)}."""
    chars_root = assets_dir / "characters"
    name_to_dir: dict[str, Path] = {}
    if chars_root.exists():
        for d in chars_root.iterdir():
            if d.is_dir():
                name_to_dir[d.name.lower()] = d

    sprites: dict[str, tuple[Image.Image, float]] = {}
    for name in names:
        char_dir = name_to_dir.get(name.lower())
        if not char_dir:
            first = name.split()[0].lower()
            for k, v in name_to_dir.items():
                if first in k or k in first:
                    char_dir = v
                    break
        if not char_dir:
            print(f"[floorplan] WARNING: no char dir for {name!r}")
            continue
        seated_path = char_dir / "seated.png"
        if not seated_path.exists():
            print(f"[floorplan] WARNING: no seated.png for {name!r}")
            continue
        img = Image.open(seated_path).convert("RGBA")
        sprite, mouth_y_frac = _make_head_sprite(img, diameter)
        sprites[name] = (sprite, mouth_y_frac)
        print(f"[floorplan] head sprite: {name} ({diameter}px, mouth_y={mouth_y_frac:.3f})")
    return sprites


# ─── Frame helpers ────────────────────────────────────────────────────────────

def _smoothstep(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _lerp_pos(a: tuple[int, int], b: tuple[int, int], t: float) -> tuple[int, int]:
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t))


def _cluster_offsets(names: list[str]) -> dict[str, tuple[int, int]]:
    """Horizontal + slight vertical stagger so heads in same room don't overlap."""
    n = len(names)
    if n <= 1:
        return {name: (0, 0) for name in names}
    offsets = {}
    for i, name in enumerate(names):
        dx = int(CLUSTER_OFFSET * (i - (n - 1) / 2.0))
        dy = int(6 * (i % 2))
        offsets[name] = (dx, dy)
    return offsets


def _assign_slot(
    name: str,
    room_key: str,
    room: RoomPosition,
    markers: dict[str, CharacterMarker],
) -> tuple[int, tuple[int, int]]:
    """Return (slot_idx, (cx, cy)) for the next free slot in room.

    Slots already taken by other characters currently assigned to this room
    are skipped. If all slots are occupied, overflows at the last slot + offset.
    """
    occupied = {
        m.slot_idx
        for m in markers.values()
        if m.room == room_key and m.name != name
    }
    for i, (dx, dy) in enumerate(room.slots):
        if i not in occupied:
            return i, (room.cx + dx, room.cy + dy)
    # All defined slots taken — overflow past last slot
    i = len(room.slots)
    last_dx, last_dy = room.slots[-1] if room.slots else (0, 0)
    return i, (room.cx + last_dx + 25, room.cy + last_dy)


def _draw_pool_effect(canvas: Image.Image, cx: int, cy: int, frame: int) -> None:
    """Blue water ellipse + ripple rings behind character in pool."""
    draw = ImageDraw.Draw(canvas, "RGBA")
    ew, eh = 82, 30
    draw.ellipse(
        [cx - ew // 2, cy + 14, cx + ew // 2, cy + 14 + eh],
        fill=(100, 180, 255, 120),
    )
    for i in range(3):
        r = int(46 + 14 * math.sin(frame * 0.3 + i * 1.2))
        alpha = max(0, 90 - i * 24)
        draw.ellipse(
            [cx - r, cy - r // 3 + 14, cx + r, cy + r // 3 + 32],
            outline=(100, 180, 255, alpha),
            width=2,
        )


def _draw_name_label(
    canvas: Image.Image, name: str, cx: int, cy: int, diam: int
) -> None:
    """Draw a fancy italic gold name tag below the character's head circle."""
    draw = ImageDraw.Draw(canvas, "RGBA")
    font = _get_label_font()

    # First name only (keeps it compact)
    label = name.split()[0]

    if font:
        bbox = font.getbbox(label)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    else:
        tw, th = len(label) * 7, 12   # rough fallback

    tx = cx - tw // 2
    ty = cy + diam // 2 + _LABEL_Y_OFFSET

    # Shadow pass (offset 1px right+down, dark navy semi-transparent)
    draw.text((tx + 1, ty + 1), label, font=font, fill=_LABEL_SHADOW)
    # Main text in warm gold
    draw.text((tx, ty), label, font=font, fill=_LABEL_COLOR)


def _apply_floor_plan_lip(
    canvas: Image.Image,
    cx: int, cy: int, diam: int,
    shape: str,
    mouth_y_frac: float,
    lips: dict[str, Image.Image],
    sprite: Image.Image | None = None,
) -> None:
    """Apply real lip PNG overlay to head at floor-plan scale.

    Same system as composite.py close-up/lobby: skin-tone ellipse erases
    the frozen mouth, then the lip PNG is pasted at the detected mouth position.
    head_w_sc = diam because the circle IS the face crop (no portrait padding).
    """
    if shape in ("X", "A"):
        return
    lip_img = lips.get(shape) or lips.get("X")
    if not lip_img:
        return

    head_w_sc = float(diam)
    lip_w     = max(6, int(head_w_sc * 0.25 * LIP_W_SCALE))
    lip_h     = max(3, int(head_w_sc * 0.09 * LIP_H_SCALE * _LIP_SHAPE_BOOST.get(shape, 1.0)))
    lip_split = int(lip_h * 0.65)   # 65% of lip image above mouth line

    circle_top = cy - diam // 2
    mouth_fy   = circle_top + int(diam * mouth_y_frac)
    mx = cx - lip_w // 2
    my = mouth_fy - lip_split + 2   # slight nudge down

    # Skin tone: sample from sprite at mouth position (or use neutral fallback)
    if sprite is not None:
        sx = diam // 2
        sy = max(0, min(diam - 1, int(diam * mouth_y_frac)))
        skin_color = _sample_skin(sprite, sx, sy)
    else:
        skin_color = (200, 165, 140)

    ImageDraw.Draw(canvas).ellipse([mx, my, mx + lip_w, my + lip_h], fill=skin_color)
    lip_scaled = lip_img.resize((lip_w, lip_h), Image.LANCZOS)
    canvas.paste(lip_scaled, (mx, my), lip_scaled)


# ─── Frame compositor ─────────────────────────────────────────────────────────

def _composite_floor_plan_frame(
    bg: Image.Image,
    markers: dict[str, CharacterMarker],
    layout: FloorPlanLayout,
    frame: int,
    speaking: str | None,
    mouth_shape: str,
    lips: dict[str, Image.Image],
) -> Image.Image:
    canvas = bg.copy().convert("RGBA")

    # Draw from back (lower y) to front (higher y) for natural overlap
    sorted_markers = sorted(markers.values(), key=lambda m: m.pos[1])

    for marker in sorted_markers:
        cx, cy = marker.pos   # slot position baked into marker.pos — no cluster offset
        is_speaking = (marker.name == speaking)

        # Diameter: smaller while moving, larger while speaking
        if marker.is_moving:
            diam = int(HEAD_DIAMETER * MOVING_SCALE)
        elif is_speaking:
            diam = int(HEAD_DIAMETER * SPEAKING_SCALE)
        else:
            diam = HEAD_DIAMETER

        # Pool water effect (drawn behind head)
        if marker.room == "pool":
            _draw_pool_effect(canvas, cx, cy, frame)

        # Speaker glow halo (drawn behind head)
        if is_speaking:
            _draw_speaker_glow(canvas, cx, cy, diam // 2 + 10, frame)

        # Head sprite
        sprite = marker.sprite
        if sprite is not None:
            if sprite.size[0] != diam:
                sprite = sprite.resize((diam, diam), Image.LANCZOS)

            # Travel tilt
            if marker.is_moving:
                tilt = math.sin(marker.move_progress * math.pi) * 8.0
                if abs(tilt) > 0.5:
                    sprite = sprite.rotate(
                        tilt, expand=False, resample=Image.BICUBIC
                    )

            px, py = cx - diam // 2, cy - diam // 2
            canvas.paste(sprite, (px, py), sprite)

            # Lip overlay while speaking (per-char mouth Y, real lip PNGs)
            if is_speaking:
                _apply_floor_plan_lip(
                    canvas, cx, cy, diam, mouth_shape, marker.mouth_y_frac,
                    lips, marker.sprite,
                )

        # Name label (follows character)
        _draw_name_label(canvas, marker.name, cx, cy, diam)

    return canvas


def _write_frame(canvas: Image.Image, path: Path) -> None:
    if canvas.mode == "RGBA":
        canvas = canvas.convert("RGB")
    canvas.save(str(path), format="PNG")


# ─── Main compositor ──────────────────────────────────────────────────────────

def composite_floor_plan_scene(
    scene: Scene,
    lipsync_results: list[tuple[DialogueLine, Path, list[MouthCue]]],
    assets_dir: Path,
    output_dir: Path,
    start_frame: int = 0,
) -> list[Path]:
    """Render floor plan scene to PNG frames. Returns list of frame paths written.

    Event ordering (answer 5):
      - room_pick / room_move cue  → animate character moving to target room
      - room_pick_talk dialogue    → if speaker is NOT in prev-speaker's room,
                                     first walk speaker there, then render speech
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    # ── Setup ────────────────────────────────────────────────────────────────
    layout = load_floor_plan(assets_dir)
    lips   = _load_lips(assets_dir)

    bg = _load_background(assets_dir)

    # Collect all character names from scene events
    all_names: list[str] = []
    seen: set[str] = set()
    for event in scene.events:
        name = None
        if isinstance(event, AnimationCue) and event.cue_type in ("room_pick", "room_move"):
            name = event.speaker
        elif isinstance(event, DialogueLine):
            name = event.speaker
        if name and name not in seen:
            all_names.append(name)
            seen.add(name)

    sprite_map = make_head_sprites(all_names, assets_dir, HEAD_DIAMETER)

    # Build lipsync lookup by DialogueLine object identity
    lipsync_map: dict[int, list[MouthCue]] = {
        id(line): cues for line, _audio, cues in lipsync_results
    }

    # Starting position — everyone in common area before room_pick events fire
    start_room_key = "common_area" if "common_area" in layout.rooms else "entrance"
    start_room = layout.rooms.get(start_room_key) or RoomPosition(
        cx=530, cy=400, label="Common Area"
    )
    markers: dict[str, CharacterMarker] = {}
    for i, name in enumerate(all_names):
        sprite, mouth_y_frac = sprite_map.get(name, (None, _LIP_Y_FRAC))
        idx = i % len(start_room.slots)
        dx, dy = start_room.slots[idx]
        markers[name] = CharacterMarker(
            name=name,
            room=start_room_key,
            pos=(start_room.cx + dx, start_room.cy + dy),
            sprite=sprite,
            mouth_y_frac=mouth_y_frac,
            slot_idx=idx,
        )

    frame_paths: list[Path] = []
    current_frame = start_frame
    prev_speaker: str | None = None   # used for walk-to-target logic

    # ── Frame-write helpers ───────────────────────────────────────────────────

    def write_frame(speaking: str | None, cues: list[MouthCue] | None, f_in_line: int) -> None:
        nonlocal current_frame
        shape = "X"
        if cues:
            shape = shape_at_frame(cues, f_in_line, FPS)
        img = _composite_floor_plan_frame(
            bg, markers, layout, current_frame, speaking, shape, lips
        )
        path = output_dir / f"frame_{current_frame:06d}.png"
        _write_frame(img, path)
        frame_paths.append(path)
        current_frame += 1

    def render_static(n: int, speaking: str | None, cues: list[MouthCue] | None) -> None:
        for f in range(n):
            write_frame(speaking, cues, f)

    def animate_move(name: str, target_room: str) -> None:
        """Animate character from current room to target_room via door waypoints.

        Path: current_slot → from_room.entry → to_room.entry → target_slot
        Characters exit through their room door, cross corridors, enter via target door.
        Frames distributed proportionally by segment distance; total capped at 3×MOVE_FRAMES.
        """
        if target_room not in layout.rooms:
            print(f"[floorplan] WARNING: room {target_room!r} not in layout, skipping move")
            return
        if name not in markers:
            return
        marker = markers[name]
        if marker.room == target_room:
            return

        from_room_obj = layout.rooms.get(marker.room)
        to_room_obj   = layout.rooms[target_room]

        # Assign target slot before animation starts
        slot_idx, target_slot = _assign_slot(name, target_room, to_room_obj, markers)

        # Build waypoint list: start → from_door → to_door → dest_slot
        waypoints: list[tuple[int, int]] = [marker.pos]
        if from_room_obj and from_room_obj.entry:
            waypoints.append(from_room_obj.entry)
        if to_room_obj.entry:
            waypoints.append(to_room_obj.entry)
        waypoints.append(target_slot)

        # Deduplicate consecutive identical points
        deduped: list[tuple[int, int]] = [waypoints[0]]
        for wp in waypoints[1:]:
            if wp != deduped[-1]:
                deduped.append(wp)
        waypoints = deduped

        if len(waypoints) < 2:
            marker.room     = target_room
            marker.slot_idx = slot_idx
            marker.pos      = target_slot
            return

        # Distribute total frames proportionally across segments by Euclidean distance
        seg_dists = [
            max(1.0, math.hypot(
                waypoints[i + 1][0] - waypoints[i][0],
                waypoints[i + 1][1] - waypoints[i][1],
            ))
            for i in range(len(waypoints) - 1)
        ]
        total_dist   = sum(seg_dists)
        total_frames = max(MOVE_FRAMES, int(total_dist * MOVE_FRAMES / 300))
        total_frames = min(total_frames, MOVE_FRAMES * 3)   # hard cap

        seg_frames = [max(1, round(total_frames * d / total_dist)) for d in seg_dists]
        seg_frames[-1] = max(1, total_frames - sum(seg_frames[:-1]))

        marker._move_total  = total_frames
        global_fi           = 0

        for seg_a, seg_b, n_frames in zip(waypoints, waypoints[1:], seg_frames):
            for sf in range(n_frames):
                t = _smoothstep((sf + 1) / n_frames)
                marker.pos         = _lerp_pos(seg_a, seg_b, t)
                marker._move_frame = global_fi + sf + 1
                write_frame(None, None, 0)   # no lip sync while walking
            global_fi += n_frames

        # Arrived
        marker.room        = target_room
        marker.slot_idx    = slot_idx
        marker.pos         = target_slot
        marker._move_frame = 0
        marker._target_pos = None
        marker._target_room = None

    # ── Event loop ───────────────────────────────────────────────────────────

    for event in scene.events:

        # ── Room movement cue ─────────────────────────────────────────────
        if isinstance(event, AnimationCue) and event.cue_type in ("room_pick", "room_move"):
            name = event.speaker or ""
            # room_pick: target is event.room; room_move: could be event.room or content
            target_room = event.room or event.content or ""
            if name and target_room:
                animate_move(name, target_room)

        # ── Dialogue line ──────────────────────────────────────────────────
        elif isinstance(event, DialogueLine):
            speaker = event.speaker or ""

            # Answer 5: if speaker is in a different room than the previous speaker,
            # walk them to the previous speaker's room before speaking.
            if (
                prev_speaker
                and prev_speaker != speaker
                and prev_speaker in markers
                and speaker in markers
            ):
                prev_room = markers[prev_speaker].room
                my_room   = markers[speaker].room
                if (
                    prev_room != my_room
                    and prev_room not in ("entrance",)   # don't chase into entrance
                    and prev_room in layout.rooms
                ):
                    animate_move(speaker, prev_room)

            # Render speech frames
            cues = lipsync_map.get(id(event))
            if cues:
                total_frames = int(max(c.timestamp for c in cues) * FPS) + 1
            else:
                word_count   = len(event.text.split())
                total_frames = max(24, int(word_count * FPS / 3))

            render_static(total_frames, speaker if speaker else None, cues)
            render_static(GAP_FRAMES, None, None)   # silence gap

            if speaker:
                prev_speaker = speaker

        # ── Narrator caption ──────────────────────────────────────────────
        elif isinstance(event, NarratorCaption):
            render_static(72, None, None)   # 3 s hold

    return frame_paths
