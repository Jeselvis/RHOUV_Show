from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import soundfile as sf
import yaml
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from renderer.bones import (
    BonePose, make_seated_poses, make_jaw_pose, jaw_pose_from_shape,
    render_posed_character,
)
from renderer.lipsync import MouthCue, shape_at_frame
from renderer.parse import AnimationCue, DialogueLine, Scene

FRAME_WIDTH = 1280
FRAME_HEIGHT = 720
FPS = 24

BOB_AMPLITUDE = 2
BOB_FREQ = 0.12          # slow breathing rhythm; bobs ~once every 8s
SCALE_SPEAKING = 1.02    # very subtle scale lift on speaker
SCALE_SILENT = 0.99      # almost same size as speaker
DESATURATE_AMOUNT = 0.15 # just a touch of colour pull-back on silent chars

# Arm overlay geometry (table scene)
LOWER_ARM_H_FRAC = 0.65  # lower arm (forearm+hand) height = chair_width * this
DRANK_FRAMES = 24        # frames to hold wineglass pose after a drank cue

ESTABLISHING_FRAMES = 36   # 1.5s silent establishing shot at scene open
_CLOSE_CROP_FRAC   = 0.50  # top 50% of portrait = head + neck + shoulders

# Close-up arm overlay geometry.
# Character faces camera: char's right = screen left; char's left = screen right.
_CLOSEUP_ARM_SH_FRAC      = 1.00   # arm height = 100% of scaled portrait height
_CLOSEUP_ARM_ENTRY_FRAC   = 0.55   # fraction of arm visible above frame bottom (rest clips below)
_CLOSEUP_ARM_RIGHT_X_FRAC = 0.22   # char's right arm (wine glass) anchored at 22% from left
_CLOSEUP_ARM_LEFT_X_FRAC  = 0.78   # char's left arm (gesture) anchored at 78% from left

# Lobby shot geometry.
_LOBBY_SPEAK_CROP_FRAC   = 0.80   # top 80% of portrait = head + torso + upper gown
_LOBBY_LISTEN_CROP_FRAC  = 0.55   # top 55% of back portrait = head + upper back
# Perspective: apparent size ∝ 1/distance from camera.
_LOBBY_CAM_TO_LISTENER_M = 1.5   # listener distance from camera (metres)
_LOBBY_CAM_TO_SPEAKER_M  = 2.0   # speaker distance from camera (metres)
_LOBBY_LISTEN_WIDTH_FRAC = 0.68  # listener (foreground) — sized so sh ≈ FRAME_HEIGHT (clips ok)
# Speaker apparent width derived from perspective ratio:
_LOBBY_SPEAK_WIDTH_FRAC  = _LOBBY_LISTEN_WIDTH_FRAC * (_LOBBY_CAM_TO_LISTENER_M / _LOBBY_CAM_TO_SPEAKER_M)  # → 0.51
_LOBBY_SPEAK_X_FRAC      = 0.05   # speaker left edge base position (shifts on camera_flip)
_LOBBY_SPEAK_X_SHIFT     = 0.03   # X nudge on camera_flip — subtle cue camera swung
_LOBBY_SPEAK_TOP_FRAC    = 0.15   # pin TOP of speaker portrait at 15% from frame top
_LOBBY_LISTEN_X_FRAC     = 0.58   # listener left edge at 58% (right side, head clips right)
_LOBBY_LISTEN_DARKEN     = 0.72   # multiply RGB by this to push listener to bg

# Non-table scene layouts: (scale, char_y, clip_y)

# SCENE_LAYOUTS: (scale, char_y, clip_y, face_pin_frac)
# face_pin_frac: fraction of frame height where face lands (seated-portrait path).
#   confessional 0.18 → face high in frame (talking-head close-up feel)
#   pre_dinner   0.42 → face mid-frame so body fills down to couch level
SCENE_LAYOUTS: dict[str, tuple] = {
    "confessional": (1.4,  620, None, 0.18),
    "pre_dinner":   (0.42, 680, None, 0.42),
    "default":      (0.42, 680, None, 0.18),
}

# Zoom-crop for specific scene modes: crop top N% of height (maintaining 16:9), scale back to full frame.
# Value = fraction of frame HEIGHT to keep (e.g. 0.73 = keep top 73%, zoom in 1.37x)
# pre_dinner removed: zoom was cropping the couch out of the background.
_SCENE_ZOOM: dict[str, float] = {}


def _zoom_crop(img: Image.Image, keep_h_frac: float) -> Image.Image:
    """Crop the top `keep_h_frac` of the image (maintaining aspect ratio) and scale back up."""
    W, H = img.size
    crop_h = int(H * keep_h_frac)
    crop_w = int(W * keep_h_frac)          # maintain 16:9: same fraction on width
    x0 = (W - crop_w) // 2
    cropped = img.crop((x0, 0, x0 + crop_w, crop_h))
    return cropped.resize((W, H), Image.LANCZOS)

# --- Receipt pop-up animation ---
_RECEIPT_SLIDE_IN  = 10
_RECEIPT_HOLD      = 36   # ~1.5s at 24fps
_RECEIPT_SLIDE_OUT = 10
_RECEIPT_TOTAL     = _RECEIPT_SLIDE_IN + _RECEIPT_HOLD + _RECEIPT_SLIDE_OUT

_receipt_badge_cache: "Image.Image | None" = None


def _make_receipt_badge(assets_dir: "Path | None" = None) -> Image.Image:
    """Build the receipt pop-up badge once and cache it.
    Loads assets/actions/receipt.png if present; falls back to PIL drawing."""
    global _receipt_badge_cache
    if _receipt_badge_cache is not None:
        return _receipt_badge_cache

    if assets_dir is not None:
        asset_path = assets_dir / "actions" / "receipt.png"
        if asset_path.exists():
            receipt = Image.open(asset_path).convert("RGBA")
            target_w = 130
            aspect = receipt.height / receipt.width
            receipt = receipt.resize((target_w, int(target_w * aspect)), Image.LANCZOS)
            # Cap height to avoid dominating the frame
            max_h = 230
            if receipt.height > max_h:
                y_off = (receipt.height - max_h) // 2
                receipt = receipt.crop((0, y_off, target_w, y_off + max_h))
            # Drop shadow
            W, H = receipt.size
            badge = Image.new("RGBA", (W + 8, H + 8), (0, 0, 0, 0))
            shadow = Image.new("RGBA", (W, H), (0, 0, 0, 100))
            badge.paste(shadow, (8, 8), receipt)
            badge.paste(receipt, (0, 0), receipt)
            _receipt_badge_cache = badge
            return badge

    # Fallback: PIL-drawn badge
    try:
        from PIL import ImageFont
        font_bold = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 30)
        font_sub  = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 16)
    except Exception:
        font_bold = ImageFont.load_default()
        font_sub  = font_bold

    W, H = 290, 90
    badge = Image.new("RGBA", (W + 5, H + 5), (0, 0, 0, 0))
    d = ImageDraw.Draw(badge)
    d.rounded_rectangle([5, 5, W + 4, H + 4], radius=12, fill=(0, 0, 0, 120))
    d.rounded_rectangle([0, 0, W - 1, H - 1], radius=12,
                        fill=(255, 252, 235, 240), outline=(190, 150, 60, 255), width=3)
    rx, ry, rw, rh = 14, 10, 32, 60
    d.rectangle([rx, ry, rx + rw, ry + rh], fill=(255, 255, 255, 255),
                outline=(180, 180, 180, 255), width=1)
    for li, ly in enumerate(range(ry + 10, ry + rh - 4, 9)):
        lw = rw - 6 if li % 2 == 0 else rw - 14
        d.line([rx + 3, ly, rx + 3 + lw, ly], fill=(160, 160, 160, 255), width=2)
    for xi in range(rx, rx + rw + 1, 4):
        yy = ry + rh + (3 if (xi // 4) % 2 == 0 else 0)
        d.line([xi, ry + rh, xi + 2, yy], fill=(255, 252, 235, 240), width=3)
    d.text((58, 14), "Receipt!", fill=(160, 30, 30, 255), font=font_bold)
    d.text((60, 52), "has been served", fill=(110, 85, 40, 255), font=font_sub)

    _receipt_badge_cache = badge
    return badge


def _apply_receipt_overlay(img: Image.Image, frames_remaining: int, assets_dir: "Path | None" = None) -> Image.Image:
    """Slide the receipt badge up from the bottom, hold, then slide it back down."""
    badge = _make_receipt_badge(assets_dir)
    bw, bh = badge.size

    target_x = 24
    target_y = FRAME_HEIGHT - bh - 18   # resting position near bottom-left

    if frames_remaining > _RECEIPT_HOLD + _RECEIPT_SLIDE_OUT:
        # Sliding IN
        t = (_RECEIPT_TOTAL - frames_remaining) / _RECEIPT_SLIDE_IN
        t = 1 - (1 - t) ** 2            # ease-out
        badge_y = int(FRAME_HEIGHT + bh - t * (FRAME_HEIGHT + bh - target_y))
    elif frames_remaining > _RECEIPT_SLIDE_OUT:
        # Holding
        badge_y = target_y
    else:
        # Sliding OUT
        t = frames_remaining / _RECEIPT_SLIDE_OUT
        t = t * t                        # ease-in
        badge_y = int(target_y + (FRAME_HEIGHT + bh - target_y) * (1 - t))

    canvas = img.convert("RGBA")
    canvas.paste(badge, (target_x, badge_y), badge)
    return canvas.convert("RGB")


# --- Fire / burn pop-up overlay ---
_BURN_SLIDE_IN  = 8
_BURN_HOLD      = 30   # ~1.25s at 24fps
_BURN_SLIDE_OUT = 8
_BURN_TOTAL     = _BURN_SLIDE_IN + _BURN_HOLD + _BURN_SLIDE_OUT
_BURN_DELTA_THRESHOLD = -10.0   # composure drop that triggers fire

_fire_sprite_cache: "Image.Image | None" = None


def _get_fire_sprite(assets_dir: Path) -> "Image.Image | None":
    global _fire_sprite_cache
    if _fire_sprite_cache is not None:
        return _fire_sprite_cache
    p = assets_dir / "actions" / "fire.png"
    if p.exists():
        _fire_sprite_cache = Image.open(p).convert("RGBA")
    return _fire_sprite_cache


def _apply_burn_overlay(img: Image.Image, frames_remaining: int, frame_num: int, assets_dir: Path) -> Image.Image:
    """Slide fire sprite up from bottom-right, flicker while held, slide back down."""
    sprite = _get_fire_sprite(assets_dir)
    if sprite is None:
        return img

    sw, sh = sprite.size

    # Per-frame flicker via sin waves — deterministic, no random state
    scale = 1.0 + 0.08 * math.sin(frame_num * 1.7)
    jitter_y = int(3 * math.sin(frame_num * 2.3 + 0.5))
    alpha_mult = 0.82 + 0.18 * abs(math.sin(frame_num * 1.1))

    fw = int(sw * scale)
    fh = int(sh * scale)
    flame = sprite.resize((fw, fh), Image.LANCZOS)

    # Modulate alpha for flicker
    r, g, b, a = flame.split()
    a = a.point(lambda x: min(255, int(x * alpha_mult)))
    flame = Image.merge("RGBA", (r, g, b, a))

    target_x = FRAME_WIDTH - fw - 24
    target_y = FRAME_HEIGHT - fh - 18   # resting position near bottom-right

    if frames_remaining > _BURN_HOLD + _BURN_SLIDE_OUT:
        t = (_BURN_TOTAL - frames_remaining) / _BURN_SLIDE_IN
        t = 1 - (1 - t) ** 2            # ease-out
        badge_y = int(FRAME_HEIGHT + fh - t * (FRAME_HEIGHT + fh - target_y))
    elif frames_remaining > _BURN_SLIDE_OUT:
        badge_y = target_y
    else:
        t = frames_remaining / _BURN_SLIDE_OUT
        t = t * t                        # ease-in
        badge_y = int(target_y + (FRAME_HEIGHT + fh - target_y) * (1 - t))

    badge_y += jitter_y

    canvas = img.convert("RGBA")
    canvas.paste(flame, (target_x, badge_y), flame)
    return canvas.convert("RGB")


@dataclass
class TableLayout:
    """All table-scene geometry derived from a small set of semantic inputs."""
    table_far_y: int          # top of tablecloth / clip y for far chars
    table_near_y: int         # bottom of tablecloth
    table_left_x: int         # table left edge
    table_right_x: int        # table right edge
    chair_height: int         # chair back height above table surface (px)
    n_far_seats: int          # number of far-side seats
    end_chair_left_x: int     # end chair left center x
    end_chair_right_x: int    # end chair right center x
    end_depth_frac: float     # 0=far edge, 1=near edge; where end chair bottom lands
    far_scale_max: float
    end_scale: float          # end chair render scale (tune to match apparent size of far chars)
    cloth_color: tuple
    cloth_edge_color: tuple
    chair_color: tuple
    chair_outline_color: tuple

    # Derived — set in __post_init__
    far_chair_top_y: int = field(init=False)
    chair_width: float = field(init=False)
    far_xs: list = field(init=False)
    end_bottom_y: int = field(init=False)

    def __post_init__(self):
        self.far_chair_top_y = self.table_far_y - self.chair_height
        self.chair_width = (self.table_right_x - self.table_left_x) / self.n_far_seats
        self.far_xs = [
            int(self.table_left_x + self.chair_width * (i + 0.5))
            for i in range(self.n_far_seats)
        ]
        self.end_bottom_y = int(
            self.table_far_y + (self.table_near_y - self.table_far_y) * self.end_depth_frac
        )


def _load_table_layout(assets_dir: Path) -> TableLayout:
    scene_path = assets_dir / "scenes" / "table_scene.json"
    if scene_path.exists():
        with open(scene_path) as f:
            c = json.load(f)
    else:
        c = {}
    return TableLayout(
        table_far_y       = c.get("table_far_y", 346),
        table_near_y      = c.get("table_near_y", 630),
        table_left_x      = c.get("table_left_x", 100),
        table_right_x     = c.get("table_right_x", 1180),
        chair_height      = c.get("chair_height", 200),
        n_far_seats       = c.get("n_far_seats", 4),
        end_chair_left_x  = c.get("end_chair_left_x", 95),
        end_chair_right_x = c.get("end_chair_right_x", 1185),
        end_depth_frac    = c.get("end_depth_frac", 0.33),
        far_scale_max     = c.get("far_scale_max", 0.85),
        end_scale         = c.get("end_scale", 0.55),
        cloth_color       = tuple(c.get("cloth_color",       [218, 212, 200])),
        cloth_edge_color  = tuple(c.get("cloth_edge_color",  [155, 148, 136])),
        chair_color       = tuple(c.get("chair_color",       [80,  35,  35])),
        chair_outline_color = tuple(c.get("chair_outline_color", [45, 15, 15])),
    )


TABLE_LAYOUT: TableLayout = _load_table_layout(Path("assets"))


def _table_char_x(slot: int, layout: TableLayout) -> int | None:
    if slot == 0:
        return layout.end_chair_left_x
    if 1 <= slot <= layout.n_far_seats:
        return layout.far_xs[slot - 1]
    if slot == layout.n_far_seats + 1:
        return layout.end_chair_right_x
    return None

BASE_SCALE = 0.42
CHAR_Y = 575

# Maps Rhubarb shapes to lip overlay file stems in assets/lips/
SHAPE_TO_LIP: dict[str, str] = {
    "X": "x-a", "A": "x-a",
    "B": "b-h", "H": "b-h",
    "C": "c-g", "G": "c-g",
    "D": "d-e", "E": "d-e",
    "F": "f",
}

# Lip overlay width as fraction of rendered head width
LIP_H_FRACTION = 0.08  # fallback height fraction; overridden by mouth_h landmark
LIP_W_SCALE = 1.1      # expand width slightly beyond corner-to-corner for full coverage
LIP_H_SCALE = 1.6      # height boosted so shapes read distinctly

# Non-linear per-shape height multiplier: closed=1.0×, open shapes exaggerated progressively.
# Applied on top of LIP_H_SCALE so contrast reads clearly without making closed mouth too big.
_LIP_SHAPE_BOOST: dict[str, float] = {
    "X": 1.0, "A": 1.0,
    "B": 1.4, "H": 1.4,
    "C": 1.8, "G": 1.8,
    "D": 2.2, "E": 2.2,
    "F": 2.6,
}


# --- Rig ---

@dataclass
class RigPart:
    name: str
    bone: str
    file: str
    x: int
    y: int
    z: int


@dataclass
class Rig:
    size: tuple[int, int]
    parts: list[RigPart]
    images: dict[str, Image.Image]
    landmarks: dict
    bones: list[dict] = field(default_factory=list)
    jaw_drop: float = 0.0  # max jaw translation px (from rig.json)


def load_rig(rig_dir: Path) -> Rig:
    with open(rig_dir / "rig.json") as fh:
        raw = json.load(fh)
    images = {
        p["name"]: Image.open(rig_dir / p["file"]).convert("RGBA")
        for p in raw["parts"]
        if (rig_dir / p["file"]).exists()
    }
    parts = sorted(
        [RigPart(name=p["name"], bone=p["bone"], file=p["file"],
                 x=p["x"], y=p["y"], z=p["z"]) for p in raw["parts"]],
        key=lambda p: p.z,
    )
    return Rig(
        size=tuple(raw["size"]),
        parts=parts,
        images=images,
        landmarks=raw.get("landmarks", {}),
        bones=raw.get("bones", []),
        jaw_drop=float(raw.get("jaw_drop", 0.0)),
    )


def _load_arms(assets_dir: Path) -> dict[str, Image.Image]:
    arms_dir = assets_dir / "arms"
    result: dict[str, Image.Image] = {}
    if not arms_dir.exists():
        return result
    for path in sorted(arms_dir.glob("arm_*.png")):
        result[path.stem] = Image.open(path).convert("RGBA")
    return result


def _paste_arm_segments(
    canvas: Image.Image,
    arms: dict[str, Image.Image],
    upper_img: "Image.Image | None",
    side: str,
    pose: str,
    shoulder_x: float,
    shoulder_y: float,
    clip_y: int,
    chair_width: float,
) -> None:
    """Paste two-segment arm anchored to a shoulder position.

    Args:
        upper_img  : character's OWN upper-arm rig part (upper_arm_l or upper_arm_r PNG).
                     Rotated on-the-fly to 15° off vertical (natural seated hang).
                     None = skip upper segment.
        side       : "right" or "left" — character's anatomical side.
                     "right" = char's right = image-left in T-pose = upper_arm_l rig part.
        pose       : lower-arm pose: "rest", "wineglass", "slap", "gesture", "pour".
        shoulder_x : frame x of shoulder pivot.
        shoulder_y : frame y of shoulder pivot.
        clip_y     : table_far_y — upper arm clips here; lower arm starts here.
        chair_width: full chair_width; lower arm scaled to LOWER_ARM_H_FRAC * chair_width.

    Paper-cutout style: segments touch at clip_y, no blending needed.
    Upper arm: shared generated PNG (arm_upper_front_{side}.png) — already vertical, no rotation.
    Lower arm: shared pose PNGs (arm_front_{side}_{pose}.png).
    """
    # -- Upper arm: shared PNG (assets/arms/arm_upper_front_*.png), shoulder → tablecloth --
    # PNG is already a hanging vertical arm — no rotation needed.
    if upper_img:
        bbox = upper_img.getbbox()
        if bbox:
            cropped = upper_img.crop(bbox)
            target_h = max(2, int(clip_y - shoulder_y))
            orig_w, orig_h = cropped.size
            arm_w = max(1, int(orig_w * target_h / orig_h))
            scaled = cropped.resize((arm_w, target_h), Image.LANCZOS)
            ux = int(shoulder_x) - arm_w // 2
            canvas.paste(scaled, (ux, int(shoulder_y)), scaled)

    # -- Lower arm: tablecloth surface downward --
    lower_key = f"arm_front_{side}_{pose}"
    lower_img = arms.get(lower_key) or arms.get(f"arm_front_{side}_rest")
    if lower_img:
        bbox = lower_img.getbbox()
        if bbox:
            cropped = lower_img.crop(bbox)
            target_h = int(chair_width * LOWER_ARM_H_FRAC)
            orig_w, orig_h = cropped.size
            arm_w = max(1, int(orig_w * target_h / orig_h))
            scaled = cropped.resize((arm_w, target_h), Image.LANCZOS)
            lx = int(shoulder_x) - arm_w // 2
            canvas.paste(scaled, (lx, clip_y), scaled)


def _load_lips(assets_dir: Path) -> dict[str, Image.Image]:
    lips_dir = assets_dir / "lips"
    result: dict[str, Image.Image] = {}
    if not lips_dir.exists():
        return result
    loaded_stems: dict[str, Image.Image] = {}
    for shape, stem in SHAPE_TO_LIP.items():
        if stem in loaded_stems:
            result[shape] = loaded_stems[stem]
            continue
        for ext in ("webp", "png"):
            p = lips_dir / f"{stem}.{ext}"
            if p.exists():
                img = Image.open(p).convert("RGBA")
                loaded_stems[stem] = img
                result[shape] = img
                break
    return result


# --- Character ---

@dataclass
class CharacterState:
    name: str
    rig: Rig        # body rig (front-facing)
    slot: int
    side_rig: "Rig | None" = None   # side profile rig for near-side silhouettes
    seated_img: "Image.Image | None" = None  # pre-rendered seated portrait (Path A)
    seated_mouth_x_frac: float = 0.50  # per-character mouth X frac (from MediaPipe, normalised to portrait width)
    seated_mouth_y_frac: float = 0.25  # per-character mouth Y frac (from MediaPipe, normalised to portrait height)
    back_img: "Image.Image | None" = None    # back-of-head portrait (rembg processed) for lobby listener


def slot_x(slot: int, n_chars: int) -> int:
    return FRAME_WIDTH // (n_chars + 1) * (slot + 1)


# --- Sprite transforms ---

def _bob(frame: int, speaking: bool) -> int:
    if not speaking:
        return 0
    return int(BOB_AMPLITUDE * math.cos(2 * math.pi * BOB_FREQ * frame / FPS))


def _scale(img: Image.Image, factor: float) -> Image.Image:
    if factor == 1.0:
        return img
    w, h = img.size
    return img.resize((int(w * factor), int(h * factor)), Image.LANCZOS)


def _draw_speaker_glow(canvas: Image.Image, cx: int, cy: int, radius: int, frame: int) -> None:
    """Soft warm backlight behind speaking character's head.

    Draws a blurred amber halo so viewers instantly spot the speaker.
    Uses canvas.paste with a grayscale mask — works on both RGB and RGBA canvases.
    """
    pulse = 0.80 + 0.20 * math.sin(frame * 0.15)   # gentle throb
    r = radius
    size = r * 4
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse(
        [r // 2, r // 2, size - r // 2, size - r // 2],
        fill=int(72 * pulse),
    )
    mask = mask.filter(ImageFilter.GaussianBlur(r * 0.65))
    warm = Image.new("RGB", (size, size), (255, 215, 70))
    gx, gy = cx - size // 2, cy - size // 2
    # PIL paste clips silently when dest partially outside canvas bounds
    canvas.paste(warm, (gx, gy), mask)


def _desaturate(img: Image.Image) -> Image.Image:
    r, g, b, a = img.split()
    gray = img.convert("RGB").convert("L")
    return Image.merge("RGBA", (
        Image.blend(r, gray, DESATURATE_AMOUNT),
        Image.blend(g, gray, DESATURATE_AMOUNT),
        Image.blend(b, gray, DESATURATE_AMOUNT),
        a,
    ))


# Cache skin color per character name — computed once from body rig at scale=1.0.
# Color doesn't change with scale; sampling at full res and proportional coords is equivalent.
_skin_color_cache: dict[str, tuple[int, int, int]] = {}


def _sample_skin(img: Image.Image, cx: int, y: int) -> tuple[int, int, int]:
    """Sample skin color from character image just above the mouth."""
    rgba = img.convert("RGBA")
    # Average a small patch; clamp coords
    x0, x1 = max(0, cx - 3), min(img.width - 1, cx + 3)
    y0, y1 = max(0, y - 2), min(img.height - 1, y + 2)
    total, count = [0, 0, 0], 0
    for px in range(x0, x1 + 1):
        for py in range(y0, y1 + 1):
            r, g, b, a = rgba.getpixel((px, py))
            if a > 128:
                total[0] += r; total[1] += g; total[2] += b
                count += 1
    if count == 0:
        return (210, 180, 155)  # generic flesh fallback
    return (total[0] // count, total[1] // count, total[2] // count)


# Shoulder y-position fraction within rig canvas (all chars roughly same height)
SHOULDER_FRAC_BODY = 0.22   # shoulder at 22% of body-rig canvas height from top
SHOULDER_FRAC_SIDE = 0.50   # shoulder at 50% of side-rig canvas height from top


def _body_shoulder_width(rig: Rig) -> float:
    """Shoulder width in rig-canvas pixels (x-span between shoulder landmarks)."""
    lm = rig.landmarks
    sl = lm.get("shoulder_l", [rig.size[0] * 0.75, 0])
    sr = lm.get("shoulder_r", [rig.size[0] * 0.25, 0])
    sl_x = sl[0] if isinstance(sl, (list, tuple)) else float(sl)
    sr_x = sr[0] if isinstance(sr, (list, tuple)) else float(sr)
    return abs(sl_x - sr_x)

SEATED_SKIP_PARTS = frozenset({
    # Lower arms replaced by arm overlay PNGs on tablecloth
    "lower_arm_near", "lower_arm_far",
    "lower_arm_l", "lower_arm_r",
    # Legs: hidden by tablecloth
    "thigh_near", "thigh_far", "thigh_l", "thigh_r",
    "shin_near", "shin_far", "shin_l", "shin_r",
    # mouth_back: head-rig-only part for jaw animation; wrong on side rigs
    "mouth_back",
    # upper_arm_near/far (side rigs): no arms in side-no-arms source → skip
    "upper_arm_near", "upper_arm_far",
})


def render_character(rig: Rig, scale: float = 1.0,
                     skip_parts: frozenset | None = None) -> Image.Image:
    w, h = rig.size
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    for part in rig.parts:
        if skip_parts and part.name in skip_parts:
            continue
        img = rig.images[part.name]
        canvas.paste(img, (part.x, part.y), img)
    if scale != 1.0:
        canvas = canvas.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
    return canvas


# --- Frame compositor ---

def composite_frame(
    background: Image.Image,
    characters: list[CharacterState],
    speaking_name: str | None,
    mouth_shape: str,
    frame: int,
    x_offsets: dict[str, int] | None = None,
    y_offsets: dict[str, int] | None = None,
    lips: dict[str, Image.Image] | None = None,
    foreground: Image.Image | None = None,
    scene_mode: str = "table",
    arms: dict[str, Image.Image] | None = None,
    arm_states: dict[str, str] | None = None,
    bg_overlay: Image.Image | None = None,
) -> Image.Image:
    canvas = background.copy().convert("RGBA")
    x_offsets = x_offsets or {}
    y_offsets = y_offsets or {}

    # bg_overlay sits behind characters (e.g. sofa behind seated chars)
    if bg_overlay is not None:
        bgo = bg_overlay.convert("RGBA")
        if bgo.size != canvas.size:
            bgo = bgo.resize(canvas.size, Image.LANCZOS)
        canvas.paste(bgo, (0, 0), bgo)

    if scene_mode == "table":
        _composite_table_a(canvas, background, characters, speaking_name, mouth_shape,
                           frame, x_offsets, y_offsets, lips, arms, arm_states)
    else:
        _layout = SCENE_LAYOUTS.get(scene_mode, SCENE_LAYOUTS["default"])
        scale, char_y, clip_y = _layout[:3]
        face_pin_frac = _layout[3] if len(_layout) > 3 else 0.18
        _composite_simple(canvas, characters, speaking_name, mouth_shape, frame,
                          x_offsets, y_offsets, lips, scale, char_y, clip_y, face_pin_frac)

    if foreground is not None:
        fg = foreground.convert("RGBA")
        if fg.size != canvas.size:
            fg = fg.resize(canvas.size, Image.LANCZOS)
        canvas.paste(fg, (0, 0), fg)

    return canvas.convert("RGB")


def _clip_char(char_img: Image.Image, y: int, clip_y: int) -> Image.Image:
    """Mask pixels below clip_y, preserving alpha above."""
    cut = clip_y - y
    if 0 < cut < char_img.height:
        _, _, _, a = char_img.split()
        mask = Image.new("L", char_img.size, 255)
        ImageDraw.Draw(mask).rectangle([0, cut, char_img.width, char_img.height], fill=0)
        char_img = char_img.copy()
        char_img.putalpha(ImageChops.multiply(a, mask))
    return char_img


def _lm_mouth_cy(lm: dict, rh: float) -> float:
    """Return mouth y in rig canvas coords. Handles old (mouth_cy) and new (mouth_y) rigs."""
    return lm.get("mouth_cy") or lm.get("mouth_y") or rh * 0.15


def _lm_mouth_cx(lm: dict, rw: float) -> float:
    """Return mouth x in rig canvas coords. Handles old (mouth_cx) and new (cx) rigs."""
    return lm.get("mouth_cx") or lm.get("cx") or rw * 0.50


def _paste_lips(canvas: Image.Image, char: CharacterState, speaking: bool,
                mouth_shape: str, lips: dict, scale: float,
                frame_x: int, frame_y: int, clip_y: int | None) -> None:
    """Composite lip overlay onto canvas using body rig landmarks."""
    lip_shape = mouth_shape if speaking else "X"
    lip_img = lips.get(lip_shape) or lips.get("X")
    if not lip_img:
        return
    lm = char.rig.landmarks
    rw, rh = char.rig.size
    mouth_cy = _lm_mouth_cy(lm, rh)
    mouth_cx = _lm_mouth_cx(lm, rw)
    head_w = lm.get("head_w", rw * 0.4)
    # mouth_w fallback: ~25% of head width is a natural mouth-to-face ratio
    lip_w = max(10, int(lm.get("mouth_w", head_w * 0.25) * scale * LIP_W_SCALE))
    lip_h = max(4,  int(lm.get("mouth_h", head_w * 0.09) * scale * LIP_H_SCALE * _LIP_SHAPE_BOOST.get(mouth_shape, 1.0)))
    mx = frame_x + int(mouth_cx * scale) - lip_w // 2
    my = frame_y + int(mouth_cy * scale) - lip_h // 2
    if clip_y is not None and my >= clip_y:
        return
    # Skin ellipse erases underlying frozen mouth.
    # Sample once at scale=1.0 and cache — color doesn't change with scale.
    if char.name not in _skin_color_cache:
        ref_img = render_character(char.rig, 1.0)
        _skin_color_cache[char.name] = _sample_skin(
            ref_img,
            int(mouth_cx),
            int(mouth_cy - lm.get("mouth_h", rh * 0.02) * 0.9),
        )
    skin_color = _skin_color_cache[char.name]
    ImageDraw.Draw(canvas).ellipse([mx, my, mx + lip_w, my + lip_h], fill=skin_color)
    lip_scaled = lip_img.resize((lip_w, lip_h), Image.LANCZOS)
    canvas.paste(lip_scaled, (mx, my), lip_scaled)


def _draw_chair_backs(canvas: Image.Image, layout: TableLayout) -> None:
    """Draw far-side chair backs. Call BEFORE rendering chars."""
    d = ImageDraw.Draw(canvas)
    cc = (*layout.chair_color, 255)
    co = (*layout.chair_outline_color, 255)
    cw = int(layout.chair_width)
    rail_h = max(16, cw // 10)
    for cx in layout.far_xs:
        x0, x1 = cx - cw // 2, cx + cw // 2
        d.rectangle([x0 + 8, layout.far_chair_top_y + rail_h, x1 - 8, layout.table_far_y],
                    fill=cc)
        d.rounded_rectangle([x0 - 4, layout.far_chair_top_y, x1 + 4,
                              layout.far_chair_top_y + rail_h + 4],
                            radius=rail_h // 2, fill=cc, outline=co, width=2)


def _draw_tablecloth(canvas: Image.Image, layout: TableLayout) -> None:
    """Draw tablecloth over lower portion. Call AFTER far chars, BEFORE end chairs."""
    d = ImageDraw.Draw(canvas)
    tl, tr = layout.table_left_x, layout.table_right_x
    splay = int((layout.table_near_y - layout.table_far_y) * 0.08)
    pts = [(tl, layout.table_far_y), (tr, layout.table_far_y),
           (tr + splay, layout.table_near_y), (tl - splay, layout.table_near_y)]
    d.polygon(pts, fill=(*layout.cloth_color, 255))
    d.line([(tl, layout.table_far_y), (tr, layout.table_far_y)],
           fill=(*layout.cloth_edge_color, 255), width=4)


# Portrait proportion estimates (waist-up, studio-shot, calibrated on actual portraits)
_PORT_MOUTH_Y_FRAC  = 0.25   # mouth at ~25% from top — fallback when FaceMesh fails
_PORT_MOUTH_X_FRAC  = 0.50   # centered
_PORT_HEAD_W_FRAC   = 0.52   # face/head width ≈ 52% of portrait width

# Reference width at which _MOUTH_CALIB offsets were measured (close-up mode target width).
# Scale cal_dx/cal_dy by (current_target_w / _CALIB_REF_W) to keep them proportional at any size.
_CALIB_REF_W = int(FRAME_WIDTH * 0.68)   # close-up: target_w = int(1280 * 0.68) = 870

# Per-character close-up lip calibration offsets (pixels at _CALIB_REF_W scale: +x=right, +y=down).
_MOUTH_CALIB: dict[str, tuple[int, int]] = {
    "bianca":    (12,   0),
    "cassandra": ( 8,  15),
    "diane":     ( 8,  20),
    "madison":   (-4,   0),
    "petra":     ( 0,  15),
    "vivienne":  ( 0,   0),
}


def _detect_seated_mouth_fracs(img: Image.Image, head_rig: "Rig | None" = None) -> tuple[float, float]:
    """Per-character mouth (x_frac, y_frac) using MediaPipe pose Tasks API on the seated portrait.

    Uses the same pose_landmarker_full.task model as photo2rig.py.
    L[9]=MOUTH_LEFT, L[10]=MOUTH_RIGHT — average gives mouth centre.
    Returns (x_frac, y_frac) normalised to portrait dimensions (0=top/left, 1=bottom/right).
    Falls back to (_PORT_MOUTH_X_FRAC, _PORT_MOUTH_Y_FRAC) on failure.

    DO NOT use the bbox+head-rig approach (uses blanket _HEAD_H_FRAC, wrong per-character).
    DO NOT use mp.solutions.face_mesh or mp.solutions.face_detection — broken in mediapipe 0.10.21.
    """
    try:
        from pathlib import Path as _Path
        import mediapipe as _mp
        from mediapipe.tasks import python as _mp_python
        from mediapipe.tasks.python import vision as _mp_vision
        import numpy as _np

        model_path = _Path.home() / ".cache" / "photo2rig" / "pose_landmarker_full.task"
        if not model_path.exists():
            return (_PORT_MOUTH_X_FRAC, _PORT_MOUTH_Y_FRAC)

        opts = _mp_vision.PoseLandmarkerOptions(
            base_options=_mp_python.BaseOptions(model_asset_path=str(model_path)),
            num_poses=1,
            min_pose_detection_confidence=0.3,
        )

        rgba = img.convert("RGBA")
        rgb = Image.new("RGB", rgba.size, (255, 255, 255))
        rgb.paste(rgba, mask=rgba.split()[3])

        with _mp_vision.PoseLandmarker.create_from_options(opts) as landmarker:
            mp_img = _mp.Image(image_format=_mp.ImageFormat.SRGB, data=_np.array(rgb))
            res = landmarker.detect(mp_img)
            if res.pose_landmarks:
                L = res.pose_landmarks[0]
                x = float((L[9].x + L[10].x) / 2)
                y = float((L[9].y + L[10].y) / 2)
                return (x, y)
    except Exception as e:
        print(f"  [warn] mouth detection failed: {e}")
    return (_PORT_MOUTH_X_FRAC, _PORT_MOUTH_Y_FRAC)


# Keep old name as alias for render.py compatibility
def _detect_seated_mouth_y_frac(img: Image.Image, head_rig: "Rig | None" = None) -> float:
    return _detect_seated_mouth_fracs(img, head_rig)[1]


def _paste_lips_seated(
    canvas: Image.Image,
    lips: dict[str, Image.Image],
    mouth_shape: str,
    img: Image.Image,          # the SCALED seated portrait
    paste_x: int,              # frame coords where portrait was pasted
    paste_y: int,
    clip_y: int,
    x_frac: float = _PORT_MOUTH_X_FRAC,
    y_frac: float = _PORT_MOUTH_Y_FRAC,
) -> None:
    """Paste Robot Chicken lip overlay at estimated mouth position in a seated portrait."""
    lip_img = lips.get(mouth_shape) or lips.get("X")
    if not lip_img:
        return

    head_w_sc = img.width * _PORT_HEAD_W_FRAC
    mouth_fx = paste_x + int(img.width  * x_frac)
    mouth_fy = paste_y + int(img.height * y_frac)
    if mouth_fy >= clip_y:
        return

    lip_w = max(10, int(head_w_sc * 0.25 * LIP_W_SCALE))
    lip_h = max(4,  int(head_w_sc * 0.09 * LIP_H_SCALE * _LIP_SHAPE_BOOST.get(mouth_shape, 1.0)))
    lip_split = int(lip_h * 0.65)  # fraction of lip image above detected mouth line

    # Erase frozen mouth with a skin-toned ellipse
    skin_color = _sample_skin(img, int(img.width * x_frac), int(img.height * y_frac))
    mx = mouth_fx - lip_w // 2
    my = mouth_fy - lip_split + 4  # +4px nudge down
    ImageDraw.Draw(canvas).ellipse([mx, my, mx + lip_w, my + lip_h], fill=skin_color)

    lip_scaled = lip_img.resize((lip_w, lip_h), Image.LANCZOS)
    canvas.paste(lip_scaled, (mx, my), lip_scaled)


def _composite_close_up(
    canvas: Image.Image,
    char: CharacterState,
    mouth_shape: str,
    frame: int,
    lips: dict | None,
    arms: dict[str, Image.Image] | None = None,
    arm_right: str | None = None,   # pose for char's right arm: "wineglass","gesture","rest"
    arm_left: str | None = None,    # pose for char's left arm
) -> None:
    """Head-and-shoulders close-up of a seated portrait character with lip animation.

    Background (canvas) should already be blurred before calling —
    close-up mode blurs the table BG to simulate depth of field.
    """
    if char.seated_img is None:
        return
    img = char.seated_img

    # Crop top 50% of portrait: head + neck + shoulders.
    crop_h = int(img.height * _CLOSE_CROP_FRAC)
    crop = img.crop((0, 0, img.width, crop_h))

    # Scale to 68% of frame width — tight close-up, face nearly fills frame.
    target_w = int(FRAME_WIDTH * 0.68)
    s = target_w / crop.width
    sh = int(crop_h * s)
    scaled = crop.resize((target_w, sh), Image.LANCZOS)

    bob = _bob(frame, True)
    x = (FRAME_WIDTH - target_w) // 2

    # Mouth position within the scaled crop.
    # char.seated_mouth_y_frac = mouth Y as fraction of FULL portrait height (per-character).
    # Crop covers _CLOSE_CROP_FRAC of full height, so within the crop:
    #   mouth_frac_in_crop = seated_mouth_y_frac / _CLOSE_CROP_FRAC
    mouth_in_scaled = int(sh * char.seated_mouth_y_frac / _CLOSE_CROP_FRAC)

    # Pin bottom of portrait (shoulders) at bottom of frame.
    y = FRAME_HEIGHT - sh + bob

    canvas.paste(scaled, (x, y), scaled)

    # Arm overlays.
    # Character faces camera: char's right = screen left; char's left = screen right.
    if arms and (arm_right or arm_left):
        arm_h = int(sh * _CLOSEUP_ARM_SH_FRAC)
        # flip=True: arm placed on screen right needs horizontal flip (PNGs all face left).
        for side, pose, screen_x_frac, flip in (
            ("right", arm_right, _CLOSEUP_ARM_RIGHT_X_FRAC, False),
            ("left",  arm_left,  _CLOSEUP_ARM_LEFT_X_FRAC,  False),
        ):
            if not pose:
                continue
            arm_img = arms.get(f"arm_front_{side}_{pose}") or arms.get(f"arm_front_{side}_rest")
            if not arm_img:
                continue
            bbox = arm_img.getbbox()
            if not bbox:
                continue
            cropped_arm = arm_img.crop(bbox)
            orig_w, orig_h = cropped_arm.size
            arm_w = max(1, int(orig_w * arm_h / orig_h))
            scaled_arm = cropped_arm.resize((arm_w, arm_h), Image.LANCZOS)
            if flip:
                scaled_arm = scaled_arm.transpose(Image.FLIP_LEFT_RIGHT)
            ax = int(FRAME_WIDTH * screen_x_frac) - arm_w // 2
            # Slight hand jiggle: ±2px vertical sine at ~1.5Hz
            jiggle = int(2 * math.sin(frame * 2 * math.pi * 1.5 / FPS))
            ay = FRAME_HEIGHT - int(arm_h * _CLOSEUP_ARM_ENTRY_FRAC) + jiggle
            canvas.paste(scaled_arm, (ax, ay), scaled_arm)

    if not lips:
        return

    # Lip overlay: per-character X+Y from MediaPipe detection.
    # Mouth corners (L[9]/L[10]) sit at the visible mouth line.
    # Lip image split (opening) is ~35% from top, so paste 65% above detected point.
    lip_img = lips.get(mouth_shape) or lips.get("X")
    if not lip_img:
        return
    head_w_sc = target_w * _PORT_HEAD_W_FRAC
    lip_w = max(10, int(head_w_sc * 0.25 * LIP_W_SCALE))
    lip_h = max(4,  int(head_w_sc * 0.09 * LIP_H_SCALE * _LIP_SHAPE_BOOST.get(mouth_shape, 1.0)))
    lip_split = int(lip_h * 0.65)   # fraction of lip image above detected mouth line

    # Per-character X: mouth_x_frac is normalised to portrait width; portrait left = x.
    mouth_x_in_crop = int(target_w * char.seated_mouth_x_frac)
    mouth_x_frame   = x + mouth_x_in_crop
    mouth_y_frame   = y + mouth_in_scaled

    # Per-character calibration offset — scaled proportionally to current portrait width.
    _cdx, _cdy = _MOUTH_CALIB.get(char.name.lower().split()[0], (0, 0))
    _cal_s = target_w / _CALIB_REF_W
    cal_dx = int(_cdx * _cal_s)
    cal_dy = int(_cdy * _cal_s)

    mx = mouth_x_frame - lip_w // 2 + cal_dx
    my = mouth_y_frame - lip_split  + cal_dy + 4  # +4px nudge down

    # Erase frozen mouth with skin-toned ellipse (sample just above paste region)
    skin_color = _sample_skin(scaled, mouth_x_in_crop, mouth_in_scaled - lip_split)
    ImageDraw.Draw(canvas).ellipse([mx, my, mx + lip_w, my + lip_h], fill=skin_color)
    lip_scaled = lip_img.resize((lip_w, lip_h), Image.LANCZOS)
    canvas.paste(lip_scaled, (mx, my), lip_scaled)


def _composite_lobby(
    canvas: Image.Image,
    speaker: "CharacterState",
    listener: "CharacterState | None",
    mouth_shape: str,
    frame: int,
    lips: dict | None,
    arms: dict[str, Image.Image] | None = None,
    arm_right: str | None = None,
    arm_left: str | None = None,
    camera_flip: bool = False,
) -> None:
    """Two-shot lobby frame: speaker (far, small, left) + listener back-of-head (near, large, right).

    Render order: speaker first → listener on top (foreground over background).
    Perspective: speaker appears at (d_listener/d_speaker) × listener_width.
    Arms omitted — look bad at this scale/distance.
    """
    if speaker.seated_img is None:
        return

    # Subtle background tint: warm on flip=False, cool on flip=True (almost imperceptible).
    tint_overlay = Image.new("RGBA", canvas.size, (255, 240, 220, 10) if not camera_flip else (220, 230, 255, 10))
    canvas.alpha_composite(tint_overlay)

    # --- Speaker (farther, background, left) — rendered first so listener overlaps ---
    img = speaker.seated_img
    crop_h = int(img.height * _LOBBY_SPEAK_CROP_FRAC)
    crop = img.crop((0, 0, img.width, crop_h))
    target_w = int(FRAME_WIDTH * _LOBBY_SPEAK_WIDTH_FRAC)
    s = target_w / crop.width
    sh = int(crop_h * s)
    scaled = crop.resize((target_w, sh), Image.LANCZOS)
    bob = _bob(frame, True)
    # X: shift slightly right on camera_flip for visual cue that camera swung
    x_frac = _LOBBY_SPEAK_X_FRAC + (_LOBBY_SPEAK_X_SHIFT if camera_flip else 0.0)
    x = int(FRAME_WIDTH * x_frac)
    # Top-pin: portrait top at _LOBBY_SPEAK_TOP_FRAC of frame height; bottom clips below frame ok
    y = int(FRAME_HEIGHT * _LOBBY_SPEAK_TOP_FRAC) + bob
    canvas.paste(scaled, (x, y), scaled)

    # --- Listener (foreground, near, right, fills frame height, clips ok) — rendered last ---
    if listener is not None and listener.back_img is not None:
        bimg = listener.back_img
        crop_h_b = int(bimg.height * _LOBBY_LISTEN_CROP_FRAC)
        crop_b = bimg.crop((0, 0, bimg.width, crop_h_b)).convert("RGBA")
        target_w_b = int(FRAME_WIDTH * _LOBBY_LISTEN_WIDTH_FRAC)
        s_b = target_w_b / crop_b.width
        sh_b = int(crop_h_b * s_b)
        scaled_b = crop_b.resize((target_w_b, sh_b), Image.LANCZOS)
        # Darken RGB channels, preserve alpha (never blend with black — fills transparent area)
        r, g, b_ch, a = scaled_b.split()
        r = r.point(lambda v: int(v * _LOBBY_LISTEN_DARKEN))
        g = g.point(lambda v: int(v * _LOBBY_LISTEN_DARKEN))
        b_ch = b_ch.point(lambda v: int(v * _LOBBY_LISTEN_DARKEN))
        scaled_b = Image.merge("RGBA", (r, g, b_ch, a))
        x_b = int(FRAME_WIDTH * _LOBBY_LISTEN_X_FRAC)
        y_b = FRAME_HEIGHT - sh_b   # bottom-pinned; head clips above frame if sh_b > FRAME_HEIGHT
        canvas.paste(scaled_b, (x_b, y_b), scaled_b)

    if not lips:
        return

    # Lip sync for speaker — calib offsets scaled proportionally to current target_w
    lip_img = lips.get(mouth_shape) or lips.get("X")
    if not lip_img:
        return
    head_w_sc = target_w * _PORT_HEAD_W_FRAC
    lip_w = max(10, int(head_w_sc * 0.25 * LIP_W_SCALE))
    lip_h = max(4,  int(head_w_sc * 0.09 * LIP_H_SCALE * _LIP_SHAPE_BOOST.get(mouth_shape, 1.0)))
    lip_split = int(lip_h * 0.65)

    mouth_x_in_crop = int(target_w * speaker.seated_mouth_x_frac)
    mouth_y_in_scaled = int(sh * speaker.seated_mouth_y_frac / _LOBBY_SPEAK_CROP_FRAC)
    mouth_x_frame = x + mouth_x_in_crop
    mouth_y_frame = y + mouth_y_in_scaled

    _cdx, _cdy = _MOUTH_CALIB.get(speaker.name.lower().split()[0], (0, 0))
    _cal_s = target_w / _CALIB_REF_W
    cal_dx = int(_cdx * _cal_s)
    cal_dy = int(_cdy * _cal_s)
    mx = mouth_x_frame - lip_w // 2 + cal_dx
    my = mouth_y_frame - lip_split  + cal_dy + 4

    skin_color = _sample_skin(scaled, mouth_x_in_crop, mouth_y_in_scaled - lip_split)
    ImageDraw.Draw(canvas).ellipse([mx, my, mx + lip_w, my + lip_h], fill=skin_color)
    lip_scaled = lip_img.resize((lip_w, lip_h), Image.LANCZOS)
    canvas.paste(lip_scaled, (mx, my), lip_scaled)


def _composite_table_a(
    canvas: Image.Image,
    background: Image.Image,
    characters: list[CharacterState],
    speaking_name: str | None,
    mouth_shape: str,
    frame: int,
    x_offsets: dict,
    y_offsets: dict,
    lips: dict | None,
    arms: dict[str, Image.Image] | None = None,
    arm_states: dict[str, str] | None = None,
) -> None:
    """Table scene: far-side body-rig chars + side-rig end-chair chars."""
    layout = TABLE_LAYOUT
    n = layout.n_far_seats

    # Slot → (cx, is_end, mirror)
    def _slot_geom(slot: int):
        if slot == 0:
            return layout.end_chair_left_x, True, True
        elif 1 <= slot <= n:
            return layout.far_xs[slot - 1], False, False
        elif slot == n + 1:
            return layout.end_chair_right_x, True, False
        return None, None, None

    # Compute target render height for far chars (drives end-char scale matching)
    # Use far_scale_max as the reference — most chars hit or approach this cap.
    target_render_h = layout.far_scale_max * 850  # 850px ≈ typical body rig height

    # Draw order: chair backs → far chars → tablecloth → end chairs
    _draw_chair_backs(canvas, layout)

    # (char, shoulder_rx, shoulder_ry, shoulder_lx, shoulder_ly)
    far_char_shoulders: list[tuple] = []

    for char in characters:
        cx, is_end, mirror = _slot_geom(char.slot)
        if cx is None or is_end:
            continue
        speaking = char.name == speaking_name
        bob = _bob(frame, speaking)
        cx_off = x_offsets.get(char.name, 0)
        cy_off = y_offsets.get(char.name, 0)

        if char.seated_img is not None:
            # --- Path A: pre-rendered seated portrait ---
            img = char.seated_img
            base_scale = layout.chair_width / img.width
            scale = base_scale * (SCALE_SPEAKING if speaking else SCALE_SILENT)
            sw = int(img.width  * scale)
            sh = int(img.height * scale)
            scaled = img.resize((sw, sh), Image.LANCZOS)
            if not speaking:
                scaled = _desaturate(scaled)
            x = (cx + cx_off) - sw // 2
            y = layout.table_far_y - sh + bob + cy_off
            clipped = _clip_char(scaled, y, layout.table_far_y)
            canvas.paste(clipped, (x, y), clipped)
            if lips:
                _paste_lips_seated(canvas, lips, mouth_shape if speaking else "X", scaled,
                                   x, y, layout.table_far_y,
                                   x_frac=char.seated_mouth_x_frac,
                                   y_frac=char.seated_mouth_y_frac)
            # Shoulder positions: ±25% of chair_width from center, at tablecloth level
            arm_spread = layout.chair_width * 0.25
            far_char_shoulders.append((char, cx - arm_spread, layout.table_far_y,
                                               cx + arm_spread, layout.table_far_y))

        else:
            # --- Path B: bone-based T-pose rig (fallback) ---
            sw_lm = _body_shoulder_width(char.rig)
            scale_base = min(layout.chair_width / sw_lm, layout.far_scale_max) \
                if sw_lm > 0 else layout.far_scale_max
            scale = scale_base * (SCALE_SPEAKING if speaking else SCALE_SILENT)
            lm = char.rig.landmarks
            face_cx_sc = int(lm.get("cx", char.rig.size[0] * 0.5) * scale)
            top_y_sc = int(lm.get("top_y", 0.0) * scale)
            x = (cx + cx_off) - face_cx_sc
            y = 10 - top_y_sc + bob + cy_off
            char_poses = {
                **make_seated_poses(),
                **jaw_pose_from_shape(mouth_shape if speaking else "X", char.rig),
            }
            char_canvas = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            render_posed_character(char_canvas, char.rig, float(x), float(y), scale,
                                   poses=char_poses, skip_parts=SEATED_SKIP_PARTS)
            if not speaking:
                char_canvas = _desaturate(char_canvas)
            char_canvas = _clip_char(char_canvas, 0, layout.table_far_y)
            canvas.paste(char_canvas, (0, 0), char_canvas)
            if lips:
                _paste_lips(canvas, char, speaking, mouth_shape, lips, scale, x, y,
                            layout.table_far_y)
            sh_r_rig = lm.get("shoulder_l", [char.rig.size[0] * 0.40, char.rig.size[1] * 0.17])
            sh_l_rig = lm.get("shoulder_r", [char.rig.size[0] * 0.60, char.rig.size[1] * 0.17])
            far_char_shoulders.append((char,
                x + sh_r_rig[0] * scale, y + sh_r_rig[1] * scale,
                x + sh_l_rig[0] * scale, y + sh_l_rig[1] * scale))

    _draw_tablecloth(canvas, layout)

    # Arm overlays: forearm pose PNGs on tablecloth surface.
    # Only for chars using the bone-rig fallback (seated portraits include full arm area).
    # arm_states keys: "{name}_right" / "{name}_left" → pose name.
    if arms:
        overrides = arm_states or {}
        for char, sh_rx, sh_ry, sh_lx, sh_ly in far_char_shoulders:
            if char.seated_img is not None:
                # seated portrait: skip overlay unless an action overrides rest pose
                r_pose = overrides.get(f"{char.name}_right", "rest")
                l_pose = overrides.get(f"{char.name}_left",  "rest")
                if r_pose == "rest" and l_pose == "rest":
                    continue
            else:
                r_pose = overrides.get(f"{char.name}_right", "rest")
                l_pose = overrides.get(f"{char.name}_left",  "rest")
            _paste_arm_segments(canvas, arms, None, "right", r_pose,
                                sh_rx, sh_ry, layout.table_far_y, layout.chair_width)
            _paste_arm_segments(canvas, arms, None, "left",  l_pose,
                                sh_lx, sh_ly, layout.table_far_y, layout.chair_width)

    # End chairs on top of tablecloth
    for char in characters:
        cx, is_end, mirror = _slot_geom(char.slot)
        if cx is None or not is_end:
            continue
        speaking = char.name == speaking_name
        bob = _bob(frame, speaking)
        cx_off = x_offsets.get(char.name, 0)
        cy_off = y_offsets.get(char.name, 0)

        if char.seated_img is not None:
            # Seated portrait path: same scale as far-side, centered on end-chair x
            img = char.seated_img
            base_scale = layout.chair_width / img.width
            scale = base_scale * (SCALE_SPEAKING if speaking else SCALE_SILENT)
            sw = int(img.width  * scale)
            sh = int(img.height * scale)
            scaled = img.resize((sw, sh), Image.LANCZOS)
            if not speaking:
                scaled = _desaturate(scaled)
            x = (cx + cx_off) - sw // 2
            y = layout.table_far_y - sh + bob + cy_off
            clipped = _clip_char(scaled, y, layout.table_far_y)
            canvas.paste(clipped, (x, y), clipped)
            if lips:
                _paste_lips_seated(canvas, lips, mouth_shape if speaking else "X", scaled,
                                   x, y, layout.table_far_y,
                                   x_frac=char.seated_mouth_x_frac,
                                   y_frac=char.seated_mouth_y_frac)
        else:
            # Fallback: side rig
            rig = char.side_rig if char.side_rig else char.rig
            scale = layout.end_scale * (SCALE_SPEAKING if speaking else SCALE_SILENT)
            char_img = render_character(rig, scale, skip_parts=SEATED_SKIP_PARTS)
            lm = rig.landmarks
            rig_facing = lm.get("facing", "left")
            target_facing = "right" if char.slot == 0 else "left"
            need_mirror = rig_facing != target_facing
            if need_mirror:
                char_img = char_img.transpose(Image.FLIP_LEFT_RIGHT)
            if not speaking:
                char_img = _desaturate(char_img)
            face_cx_sc = int(lm.get("cx", rig.size[0] * 0.5) * scale)
            if need_mirror:
                face_cx_sc = char_img.width - face_cx_sc
            sh = lm.get("shoulder_near")
            shoulder_y_rig = float(sh[1]) if isinstance(sh, (list, tuple)) \
                else rig.size[1] * SHOULDER_FRAC_SIDE
            shoulder_y_sc = int(shoulder_y_rig * scale)
            x = (cx + cx_off) - face_cx_sc
            y = (layout.table_far_y - 80) - shoulder_y_sc + bob + cy_off
            char_img = _clip_char(char_img, y, layout.table_far_y)
            canvas.paste(char_img, (x, y), char_img)


def _composite_simple(
    canvas: Image.Image,
    characters: list[CharacterState],
    speaking_name: str | None,
    mouth_shape: str,
    frame: int,
    x_offsets: dict,
    y_offsets: dict,
    lips: dict | None,
    scale_base: float,
    char_y: int,
    clip_y: int | None,
    face_pin_frac: float = 0.18,
) -> None:
    """Simple layout for confessional / default scenes."""
    n = len(characters)
    # Per-char target width for seated portrait path.
    # Confessional (n=1): ~52% of frame width (close-up without feeling cropped).
    # Multi-char default: fit within each slot at 85%.
    slot_w = FRAME_WIDTH / (n + 1)
    portrait_target_w = int(FRAME_WIDTH * 0.52) if n == 1 else int(slot_w * 0.85)

    for char in characters:
        speaking = char.name == speaking_name
        bob = _bob(frame, speaking)
        cx = slot_x(char.slot, n) + x_offsets.get(char.name, 0)
        cy_off = y_offsets.get(char.name, 0)

        if char.seated_img is not None:
            img = char.seated_img
            s = (portrait_target_w / img.width) * (SCALE_SPEAKING if speaking else SCALE_SILENT)
            sw = int(img.width  * s)
            sh = int(img.height * s)
            scaled = img.resize((sw, sh), Image.LANCZOS)
            if not speaking:
                scaled = _desaturate(scaled)
            x = cx - sw // 2
            # Pin portrait so face lands at face_pin_frac of frame height.
            # Eyes ≈ mouth_y_frac * 0.75 from portrait top.
            face_in_portrait = sh * char.seated_mouth_y_frac * 0.75
            target_face_y = int(FRAME_HEIGHT * face_pin_frac)
            y = int(target_face_y - face_in_portrait) + bob + cy_off
            effective_clip = clip_y
            clipped = _clip_char(scaled, y, effective_clip) if effective_clip else scaled
            canvas.paste(clipped, (x, y), clipped)
            if lips:
                _paste_lips_seated(canvas, lips, mouth_shape if speaking else "X", scaled,
                                   x, y,
                                   effective_clip if effective_clip else FRAME_HEIGHT,
                                   x_frac=char.seated_mouth_x_frac,
                                   y_frac=char.seated_mouth_y_frac)
        else:
            scale = scale_base * (SCALE_SPEAKING if speaking else SCALE_SILENT)
            lm = char.rig.landmarks
            face_cx_scaled = int(lm.get("cx", char.rig.size[0] * 0.5) * scale)
            char_img = render_character(char.rig, scale)
            if not speaking:
                char_img = _desaturate(char_img)
            x = cx - face_cx_scaled
            y = char_y - char_img.height + bob + cy_off
            if clip_y is not None:
                char_img = _clip_char(char_img, y, clip_y)
            canvas.paste(char_img, (x, y), char_img)
            if lips:
                _paste_lips(canvas, char, speaking, mouth_shape, lips, scale, x, y, clip_y)


# --- Action system ---

def load_actions(assets_dir: Path) -> dict:
    path = assets_dir / "actions" / "actions.yaml"
    if not path.exists():
        return {}
    with open(path) as fh:
        return yaml.safe_load(fh) or {}


def _find_char(name_hint: str, characters: list[CharacterState]) -> CharacterState | None:
    hint = name_hint.lower()
    for c in characters:
        if c.name.lower() in hint:
            return c
    return None


def _drama_arm_states(
    action_name: str,
    aggressor: CharacterState | None,
    victim: CharacterState | None,
) -> dict[str, str]:
    if action_name == "slap" and aggressor:
        side = "left" if (victim and victim.slot < aggressor.slot) else "right"
        return {f"{aggressor.name}_{side}": "slap"}
    if action_name == "wine_pour" and aggressor:
        return {f"{aggressor.name}_right": "pour"}
    return {}


def _render_drama_frames(
    cue: AnimationCue,
    action_name: str,
    config: dict,
    characters: list[CharacterState],
    background: Image.Image,
    assets_dir: Path,
    output_dir: Path,
    start_frame: int,
    lips: dict[str, Image.Image] | None = None,
    foreground: Image.Image | None = None,
    arms: dict[str, Image.Image] | None = None,
    char_canvas_x: dict[str, int] | None = None,
    scene_mode: str = "table",
) -> list[Path]:
    """Render frames for one drama cue. Returns frame paths written."""
    paths: list[Path] = []
    frame = start_frame
    n_frames = config.get("duration_frames", 6)
    aggressor = _find_char(cue.content, characters)
    victim = _find_char(cue.speaker or "", characters) if aggressor else None
    arm_states = _drama_arm_states(action_name, aggressor, victim)

    def _char_x(char: CharacterState) -> int:
        if char_canvas_x and char.name in char_canvas_x:
            return char_canvas_x[char.name]
        return slot_x(char.slot, len(characters))

    def _frame(x_offsets=None, y_offsets=None, speaking=None, shape="X"):
        return composite_frame(
            background, characters, speaking, shape, frame,
            x_offsets=x_offsets, y_offsets=y_offsets,
            lips=lips, foreground=foreground,
            scene_mode=scene_mode,
            arms=arms, arm_states=arm_states,
        )

    action_type = config.get("type", "procedural")

    if action_type == "asset":
        clip_dir = assets_dir / "actions" / action_name
        clip_frames = sorted(clip_dir.glob("frame_*.png"))
        if not clip_frames:
            for _ in range(n_frames):
                img = _frame()
                p = output_dir / f"frame_{frame:06d}.jpg"
                img.convert("RGB").save(p, quality=90); paths.append(p); frame += 1
            return paths

        anchor_char = victim if config.get("anchor") == "victim" else aggressor
        ox, oy = config.get("offset", [0, -300])
        flip = config.get("flip_for_direction", False)

        for clip_path in clip_frames[:n_frames]:
            base = _frame().convert("RGBA")
            clip = Image.open(clip_path).convert("RGBA")
            if flip and anchor_char and victim and aggressor and victim.slot < aggressor.slot:
                clip = clip.transpose(Image.FLIP_LEFT_RIGHT)
                ox = -ox
            if anchor_char:
                ax = _char_x(anchor_char)
                base.paste(clip, (ax + ox - clip.width // 2, CHAR_Y + oy), clip)
            p = output_dir / f"frame_{frame:06d}.jpg"
            base.convert("RGB").save(p, quality=90); paths.append(p); frame += 1

    elif action_name == "shake":
        shake_px = config.get("shake_px", 8)
        offsets = [shake_px, -shake_px, shake_px // 2, -shake_px // 2, 2, 0]
        target = aggressor
        for i in range(n_frames):
            xoff = {target.name: offsets[min(i, len(offsets) - 1)]} if target else {}
            img = _frame(x_offsets=xoff)
            p = output_dir / f"frame_{frame:06d}.jpg"
            img.convert("RGB").save(p, quality=90); paths.append(p); frame += 1

    elif action_name == "slap":
        impact_frame_i = config.get("impact_frame", 4)
        star_path = assets_dir / config.get("impact_sprite", "actions/impact_star.png")
        for i in range(n_frames):
            xoff = {victim.name: [4, -4, 3, -3, 2, 0, 0, 0][i]} if victim else {}
            img = _frame(x_offsets=xoff).convert("RGBA")
            if i == impact_frame_i and star_path.exists() and victim:
                star = Image.open(star_path).convert("RGBA")
                vx = _char_x(victim)
                ox, oy = config.get("offset", [0, -400])
                img.paste(star, (vx + ox - star.width // 2, CHAR_Y + oy), star)
            p = output_dir / f"frame_{frame:06d}.jpg"
            img.convert("RGB").save(p, quality=90); paths.append(p); frame += 1

    elif action_name == "slide_exit":
        target = aggressor
        for i in range(n_frames):
            xoff = {target.name: int(FRAME_WIDTH * i / n_frames)} if target else {}
            img = _frame(x_offsets=xoff)
            p = output_dir / f"frame_{frame:06d}.jpg"
            img.convert("RGB").save(p, quality=90); paths.append(p); frame += 1

    elif action_name == "rise":
        translate_y = config.get("translate_y", -20)
        target = aggressor
        for i in range(n_frames):
            yoff = {target.name: int(translate_y * i / n_frames)} if target else {}
            img = _frame(y_offsets=yoff)
            p = output_dir / f"frame_{frame:06d}.jpg"
            img.convert("RGB").save(p, quality=90); paths.append(p); frame += 1

    elif action_name == "laugh":
        mouth_seq = config.get("mouth_sequence", ["B", "C"] * 6)
        name = aggressor.name if aggressor else None
        for i in range(n_frames):
            img = _frame(speaking=name, shape=mouth_seq[i % len(mouth_seq)])
            p = output_dir / f"frame_{frame:06d}.jpg"
            img.convert("RGB").save(p, quality=90); paths.append(p); frame += 1

    else:
        for _ in range(n_frames):
            img = _frame()
            p = output_dir / f"frame_{frame:06d}.jpg"
            img.convert("RGB").save(p, quality=90); paths.append(p); frame += 1

    return paths


def _match_action(cue_content: str, actions: dict) -> tuple[str, dict] | None:
    lower = cue_content.lower()
    for name, config in actions.items():
        for kw in config.get("keywords", []):
            if kw in lower:
                return name, config
    return None


# --- Scene compositor ---

_LINE_MODE: dict[str, str] = {
    "table_talk":      "table",
    "room_pick_talk":  "table",
    "confessional":    "confessional",
    "pre_dinner_talk": "pre_dinner",
    "lobby_talk":      "lobby",
}

_LINE_BG: dict[str, str] = {
    "table_talk":      "table.png",
    "room_pick_talk":  "table.png",
    "confessional":    "confessional.png",
    "pre_dinner_talk": "pre_dinner.png",
    "lobby_talk":      "lobby.png",
}

_LINE_FG: dict[str, str | None] = {
    "table_talk":      "table_front.png",
    "room_pick_talk":  "table_front.png",
    "confessional":    None,
    "pre_dinner_talk": None,
    "lobby_talk":      None,
}

# Applied after background but BEFORE characters (e.g. sofa behind seated chars)
_LINE_BG_OVERLAY: dict[str, str | None] = {
    "pre_dinner_talk": "pre_dinner_fg.png",
}


def _line_scene_mode(line: DialogueLine) -> str:
    return _LINE_MODE.get(line.event_type, "default")


def _dominant_mode(scene: Scene) -> str:
    """Scene-level mode for drama/drank cues. Prioritises table over confessional."""
    types = {l.event_type for l in scene.lines}
    if types & {"table_talk", "room_pick_talk"}:
        return "table"
    if "confessional" in types:
        return "confessional"
    return "default"


_TOAST_WORDS = frozenset(("toast", "cheers", "sip", "pours", "pour"))


def _pick_arm(
    composure: float | None,
    text: str,
    event_type: str,
    history: list,
    char_name: str = "",
) -> tuple["str | None", "str | None"]:
    """Rules-based arm picker; returns (arm_right, arm_left).

    Varies both pose and side (right vs left) per character so each speaker
    looks different. The director manifest overrides this entirely per line.
    """
    if event_type == "confessional":
        return None, None
    text_l = text.lower()
    pose: str | None
    if any(w in text_l for w in _TOAST_WORDS):
        pose = "wineglass"
    else:
        comp = composure if composure is not None else 70.0
        if comp > 70:
            pool: list = ["gesture", "wineglass"]
        elif comp >= 40:
            pool = ["wineglass", "rest"]
        else:
            pool = ["rest", None]
        # Avoid 3-in-a-row of same arm state
        last = history[-1] if history else None
        second_last = history[-2] if len(history) >= 2 else None
        if last == second_last and last in pool:
            pool = [c for c in pool if c != last] or pool
        # Stable char-name offset so different speakers start at different pool positions
        char_offset = sum(ord(c) for c in char_name.lower())
        pose = pool[(char_offset + len(history)) % len(pool)]

    # Side selection: alternate right/left by char name hash parity
    char_offset = sum(ord(c) for c in char_name.lower())
    if char_offset % 3 == 1:   # ~1/3 of chars use left arm
        return None, pose
    return pose, None


def composite_scene(
    scene: Scene,
    lipsync_results: list[tuple[DialogueLine, Path, list[MouthCue]]],
    characters: list[CharacterState],
    background: Image.Image,
    output_dir: Path,
    assets_dir: Path,
    start_frame: int = 0,
    foreground: Image.Image | None = None,
    establishing_shot: "Image.Image | None" = None,
    shot_manifest: list | None = None,
    scene_index: int = 0,
) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    actions = load_actions(assets_dir)
    lips = _load_lips(assets_dir)
    arms = _load_arms(assets_dir)
    global TABLE_LAYOUT
    TABLE_LAYOUT = _load_table_layout(assets_dir)
    frame_paths: list[Path] = []
    frame = start_frame
    receipt_anim_remaining = 0   # frames left in receipt pop-up animation
    burn_anim_remaining = 0      # frames left in fire/burn pop-up animation

    # Establishing shot: 36 silent frames at scene open.
    # Only fire when the scene OPENS with table dialogue — not when confessional/pre_dinner
    # events appear first (even if table talk appears later in the same scene).
    _first_dl = scene.lines[0] if scene.lines else None
    _first_is_table = _first_dl is not None and _line_scene_mode(_first_dl) == "table"
    if establishing_shot is not None and _first_is_table:
        est = establishing_shot.convert("RGB")
        if est.size != (FRAME_WIDTH, FRAME_HEIGHT):
            est = est.resize((FRAME_WIDTH, FRAME_HEIGHT), Image.LANCZOS)
        for _ in range(ESTABLISHING_FRAMES):
            p = output_dir / f"frame_{frame:06d}.jpg"
            est.save(p, quality=90)
            frame_paths.append(p)
            frame += 1

    # Cache per-event-type backgrounds and foregrounds (load once each).
    scenes_dir = assets_dir / "scenes"
    _bg_cache: dict[str, Image.Image] = {}
    _fg_cache: dict[str, Image.Image | None] = {}
    _bgo_cache: dict[str, Image.Image | None] = {}

    def _get_bg(etype: str) -> Image.Image:
        if etype not in _bg_cache:
            fname = _LINE_BG.get(etype, "table.png")
            p = scenes_dir / fname
            _bg_cache[etype] = Image.open(p).convert("RGB") if p.exists() else background
        return _bg_cache[etype]

    def _get_fg(etype: str) -> Image.Image | None:
        if etype not in _fg_cache:
            fname = _LINE_FG.get(etype)
            if fname:
                p = scenes_dir / fname
                _fg_cache[etype] = Image.open(p).convert("RGBA") if p.exists() else None
            else:
                _fg_cache[etype] = None
        return _fg_cache[etype]

    def _get_bgo(etype: str) -> Image.Image | None:
        if etype not in _bgo_cache:
            fname = _LINE_BG_OVERLAY.get(etype)
            if fname:
                p = scenes_dir / fname
                _bgo_cache[etype] = Image.open(p).convert("RGBA") if p.exists() else None
            else:
                _bgo_cache[etype] = None
        return _bgo_cache[etype]

    # Dominant mode for scene-level cues (drama, drank)
    dominant_mode = _dominant_mode(scene)

    # Precompute canvas x for each char (drama anchoring)
    char_canvas_x: dict[str, int] = {}
    for c in characters:
        x = _table_char_x(c.slot, TABLE_LAYOUT)
        if x is not None:
            char_canvas_x[c.name] = x

    arms_arg = arms or None
    char_by_name = {c.name.lower(): c for c in characters}

    # Director manifest lookup for this scene.
    # _manifest_lookup: line_index → primary shot (dialogue/confessional/etc.)
    # _reaction_lookup: line_index → reaction shot to render AFTER that line's frames
    _manifest_lookup: dict[int, object] = {}
    _reaction_lookup: dict[int, object] = {}
    if shot_manifest:
        for _shot in shot_manifest:
            if _shot.scene_index == scene_index and _shot.line_index is not None:
                if _shot.shot_type == "reaction":
                    _reaction_lookup[_shot.line_index] = _shot
                else:
                    _manifest_lookup[_shot.line_index] = _shot
    _arm_history: dict[str, list] = {}   # char_name → recent arm states (last 3)
    _line_idx = 0                        # position in scene.lines (skips silence)
    _lobby_listener: str | None = None   # name of previous lobby speaker (shown as back-of-head)
    _lobby_flip: bool = False             # toggles each speaker change → tint + x-shift cue
    _DEFAULT_GAP_MS = 300                # must match encode.py DEFAULT_GAP_MS

    lipsync_list = list(lipsync_results)
    table_bg = _get_bg("table_talk")
    table_fg = _get_fg("table_talk")

    # Build lookup: DialogueLine object identity → (audio_path, mouth_cues)
    lipsync_map = {id(line): (audio_path, mouth_cues)
                   for line, audio_path, mouth_cues in lipsync_list}

    # Pre-dinner participants: filter to only chars who speak in pre_dinner lines.
    # This prevents all 6 dinner guests from appearing in a 2-person couch scene.
    _predinner_speaker_keys: set[str] = set()
    for _l in scene.lines:
        if _line_scene_mode(_l) == "pre_dinner":
            _predinner_speaker_keys.add(_l.speaker.lower())
            _predinner_speaker_keys.add(_l.speaker.split()[0].lower())
    _predinner_chars: list[CharacterState] = []
    if _predinner_speaker_keys:
        from dataclasses import replace as _dcrp
        _pd_matched = [
            _c for _c in characters
            if (_c.name.lower() in _predinner_speaker_keys
                or _c.name.split()[0].lower() in _predinner_speaker_keys)
        ]
        _predinner_chars = [_dcrp(_c, slot=i) for i, _c in enumerate(_pd_matched)]

    # Precompute gap_frames per dialogue line using timestamps.
    # Matches encode.py concat_audio() logic exactly so video gaps stay in sync with audio.
    _ordered_dlines = [(i, e) for i, e in enumerate(scene.events)
                       if isinstance(e, DialogueLine)]
    _gap_frames_lookup: dict[int, int] = {}
    for _di, (ev_i, _dline) in enumerate(_ordered_dlines):
        _ld = lipsync_map.get(id(_dline))
        if _ld is None:
            _gap_frames_lookup[ev_i] = 0
            continue
        if _di < len(_ordered_dlines) - 1:
            _, _next_dline = _ordered_dlines[_di + 1]
            _a_tmp, _sr_tmp = sf.read(_ld[0])
            _line_dur_s = len(_a_tmp) / _sr_tmp
            if (isinstance(_dline.timestamp, (int, float))
                    and isinstance(_next_dline.timestamp, (int, float))):
                _gap_ms = max(0.0,
                    (_next_dline.timestamp - _dline.timestamp - _line_dur_s) * 1000)
            else:
                _gap_ms = float(_DEFAULT_GAP_MS)
            _gap_frames_lookup[ev_i] = int(_gap_ms / 1000 * FPS)
        else:
            _gap_frames_lookup[ev_i] = 0  # last line, no trailing gap

    # --- Per-line render helper (shared by both interleaved and fallback paths) ---
    def _render_one_line(line: DialogueLine, audio_path: Path,
                         mouth_cues: list, gap_frames: int) -> None:
        nonlocal frame, receipt_anim_remaining, burn_anim_remaining
        nonlocal _line_idx, _lobby_listener, _lobby_flip

        if not line.text.strip() and not line.speaker.strip():
            return

        _mshot = _manifest_lookup.get(_line_idx)
        # shot_type drives framing; None → default behaviour per scene mode
        _shot_type: "str | None" = _mshot.shot_type if _mshot else None
        if _mshot and _mshot.arm_right is not None:
            _line_arm_right = _mshot.arm_right
            _line_arm_left  = _mshot.arm_left
        else:
            _history = _arm_history.get(line.speaker, [])
            _line_arm_right, _line_arm_left = _pick_arm(
                line.composure, line.text, line.event_type, _history, line.speaker)
        _h = _arm_history.setdefault(line.speaker, [])
        _h.append(_line_arm_right)
        if len(_h) > 3:
            _h.pop(0)

        line_mode = _line_scene_mode(line)
        line_bg   = _get_bg(line.event_type)
        line_fg   = _get_fg(line.event_type)
        line_bgo  = _get_bgo(line.event_type)

        line_chars = characters
        if line_mode == "pre_dinner" and _predinner_chars:
            line_chars = _predinner_chars
        elif line_mode == "confessional":
            speaker_key = line.speaker.lower()
            speaker_char = char_by_name.get(speaker_key)
            if speaker_char is None:
                first = line.speaker.split()[0].lower()
                speaker_char = next(
                    (c for c in characters if c.name.lower().startswith(first)), None
                )
            if speaker_char:
                from dataclasses import replace as _dc_replace
                line_chars = [_dc_replace(speaker_char, slot=0)]

        audio, sample_rate = sf.read(audio_path)
        n_frames = int(len(audio) / sample_rate * FPS)

        if "receipt" in line.text.lower() and receipt_anim_remaining == 0:
            receipt_anim_remaining = _RECEIPT_TOTAL

        # Resolve speaker char once before the frame loop (used in close-up path)
        _speaker_c: "CharacterState | None" = char_by_name.get(line.speaker.lower())
        if _speaker_c is None and line.speaker:
            _sp_first = line.speaker.split()[0].lower()
            _speaker_c = next(
                (c for c in characters if c.name.lower().startswith(_sp_first)), None
            )

        _lobby_spk_c: "CharacterState | None" = None
        _lobby_lst_c: "CharacterState | None" = None
        if line_mode == "lobby":
            _spk_key = line.speaker.lower()
            _lobby_spk_c = char_by_name.get(_spk_key)
            if _lobby_spk_c is None:
                _spk_first = line.speaker.split()[0].lower()
                _lobby_spk_c = next(
                    (c for c in characters if c.name.lower().startswith(_spk_first)), None
                )
            _spk_first_lower = line.speaker.split()[0].lower()
            if _lobby_listener:
                _lobby_lst_c = char_by_name.get(_lobby_listener)
                if _lobby_lst_c is None:
                    _lobby_lst_c = next(
                        (c for c in characters if c.name.lower().startswith(_lobby_listener)), None
                    )
            else:
                _lobby_lst_c = next(
                    (c for c in characters
                     if not c.name.lower().startswith(_spk_first_lower)),
                    None,
                )

        # Director shot dispatch for table mode:
        #   dialogue_wide  → full table composite (all chars, arms, foreground)
        #   dialogue_close / dialogue_medium / None+establishing_shot → close-up with arms
        #   None+no establishing_shot → wide (fallback, no director)
        _use_wide_table = (line_mode == "table" and
                           (_shot_type == "dialogue_wide"
                            or (establishing_shot is None and _shot_type is None)))

        # Precompute static blurred backgrounds once per line (not per frame).
        # GaussianBlur on a 1280×720 image is expensive; the result is identical every frame.
        _blurred_closeup_bg: "Image.Image | None" = None
        _blurred_lobby_bg: "Image.Image | None" = None
        if line_mode == "table" and not _use_wide_table:
            _blurred_closeup_bg = line_bg.copy().convert("RGB").filter(
                ImageFilter.GaussianBlur(radius=18)
            )
        elif line_mode == "lobby":
            _blurred_lobby_bg = line_bg.copy().convert("RGB").filter(
                ImageFilter.GaussianBlur(radius=12)
            )

        for i in range(n_frames + gap_frames):
            is_gap = i >= n_frames
            shape = "X" if is_gap else shape_at_frame(mouth_cues, i, FPS)
            gap_speaker = "" if is_gap else line.speaker
            if line_mode == "table":
                if _use_wide_table:
                    img = composite_frame(line_bg, line_chars, gap_speaker, shape, frame,
                                          lips=lips or None, foreground=line_fg,
                                          scene_mode=line_mode, arms=arms_arg,
                                          bg_overlay=line_bgo)
                else:
                    # Close-up: dialogue_close / dialogue_medium / default
                    # Arms now passed through so director arm states appear in close-ups.
                    canvas = _blurred_closeup_bg.copy().convert("RGBA")
                    if _speaker_c:
                        _composite_close_up(canvas, _speaker_c, shape, frame, lips or None,
                                            arms=arms_arg,
                                            arm_right=_line_arm_right,
                                            arm_left=_line_arm_left)
                    img = canvas.convert("RGB")
            elif line_mode == "lobby":
                canvas = _blurred_lobby_bg.copy().convert("RGBA")
                if _lobby_spk_c:
                    _composite_lobby(canvas, _lobby_spk_c, _lobby_lst_c, shape, frame,
                                     lips or None, arms=arms_arg,
                                     arm_right=_line_arm_right,
                                     arm_left=_line_arm_left,
                                     camera_flip=_lobby_flip)
                img = canvas.convert("RGB")
            else:
                img = composite_frame(line_bg, line_chars, gap_speaker, shape, frame,
                                      lips=lips or None, foreground=line_fg,
                                      scene_mode=line_mode, arms=arms_arg,
                                      bg_overlay=line_bgo)
            zoom_frac = _SCENE_ZOOM.get(line_mode)
            if zoom_frac:
                img = _zoom_crop(img, zoom_frac)
            if receipt_anim_remaining > 0:
                img = _apply_receipt_overlay(img, receipt_anim_remaining, assets_dir)
                receipt_anim_remaining -= 1
            if burn_anim_remaining > 0:
                img = _apply_burn_overlay(img, burn_anim_remaining, frame, assets_dir)
                burn_anim_remaining -= 1
            path = output_dir / f"frame_{frame:06d}.jpg"
            img.convert("RGB").save(path, quality=90)
            frame_paths.append(path)
            frame += 1

        # Director reaction shot: render named character close-up after this line
        _rshot = _reaction_lookup.get(_line_idx)
        if _rshot and _rshot.reaction_char:
            _rc_key = _rshot.reaction_char.lower()
            _rc = char_by_name.get(_rc_key)
            if _rc is None:
                _rc_first = _rshot.reaction_char.split()[0].lower()
                _rc = next(
                    (c for c in characters if c.name.lower().startswith(_rc_first)), None
                )
            _rdur = _rshot.duration_frames or 24
            _reaction_blurred = line_bg.copy().convert("RGB").filter(
                ImageFilter.GaussianBlur(radius=18)
            )
            for _ri in range(_rdur):
                _rcanvas = _reaction_blurred.copy().convert("RGBA")
                if _rc:
                    _composite_close_up(_rcanvas, _rc, "X", frame, lips or None,
                                        arms=arms_arg, arm_right=None, arm_left=None)
                _rpath = output_dir / f"frame_{frame:06d}.jpg"
                _rcanvas.convert("RGB").save(_rpath, quality=90)
                frame_paths.append(_rpath)
                frame += 1

        if line_mode == "lobby":
            new_spk = line.speaker.split()[0].lower()
            if new_spk != _lobby_listener:
                _lobby_flip = not _lobby_flip
            _lobby_listener = new_spk
        _line_idx += 1

    # --- Cue handler (inline, shared by both paths) ---
    def _fire_cue(cue: AnimationCue) -> None:
        nonlocal frame, receipt_anim_remaining, burn_anim_remaining

        if cue.cue_type == "drama_action":
            match = _match_action(cue.content, actions)
            if match:
                action_name, config = match
                drama_frames = _render_drama_frames(
                    cue, action_name, config, characters,
                    table_bg, assets_dir, output_dir, frame,
                    lips=lips or None, foreground=table_fg,
                    arms=arms_arg, char_canvas_x=char_canvas_x, scene_mode=dominant_mode,
                )
                frame_paths.extend(drama_frames)
                frame += len(drama_frames)

        elif cue.cue_type == "receipt_played":
            # Set overlay counter — fires over the next dialogue line's frames
            receipt_anim_remaining = max(receipt_anim_remaining, _RECEIPT_TOTAL)

        elif cue.cue_type == "composure_delta":
            if cue.delta is not None and cue.delta <= _BURN_DELTA_THRESHOLD:
                burn_anim_remaining = max(burn_anim_remaining, _BURN_TOTAL)

        elif cue.cue_type == "drank" and dominant_mode == "table":
            char = _find_char(cue.speaker or cue.content, characters)
            if char:
                if establishing_shot is not None:
                    _drank_blurred = table_bg.copy().convert("RGB").filter(
                        ImageFilter.GaussianBlur(radius=18)
                    )
                    for _ in range(DRANK_FRAMES):
                        canvas = _drank_blurred.copy().convert("RGBA")
                        _composite_close_up(canvas, char, "X", frame, lips or None,
                                            arms=None, arm_right=None)
                        canvas.convert("RGB").save(output_dir / f"frame_{frame:06d}.jpg", quality=90)
                        frame_paths.append(output_dir / f"frame_{frame:06d}.jpg")
                        frame += 1
                else:
                    arm_states = {f"{char.name}_right": "wineglass"}
                    for _ in range(DRANK_FRAMES):
                        img = composite_frame(table_bg, characters, None, "X", frame,
                                             lips=lips or None, foreground=table_fg,
                                             scene_mode=dominant_mode, arms=arms_arg,
                                             arm_states=arm_states)
                        p = output_dir / f"frame_{frame:06d}.jpg"
                        img.convert("RGB").save(p, quality=90)
                        frame_paths.append(p)
                        frame += 1

    # --- Main render loop ---
    if scene.events:
        # Interleaved walk: JSONL order preserved, overlays sync to triggering events.
        # Use precomputed timestamp-based gap_frames so video gaps match audio exactly.
        for _ev_i, event in enumerate(scene.events):
            if isinstance(event, DialogueLine):
                lipsync_data = lipsync_map.get(id(event))
                if lipsync_data:
                    gap_frames = _gap_frames_lookup.get(
                        _ev_i, int(_DEFAULT_GAP_MS / 1000 * FPS))
                    _render_one_line(event, lipsync_data[0], lipsync_data[1], gap_frames)
            elif isinstance(event, AnimationCue):
                _fire_cue(event)
        # Drain remaining overlay counters over idle frames
        # (edge case: receipt/burn cue was the last event in scene)
        while receipt_anim_remaining > 0 or burn_anim_remaining > 0:
            base = composite_frame(table_bg, characters, None, "X", frame,
                                   lips=None, foreground=table_fg,
                                   scene_mode=dominant_mode, arms=arms_arg)
            if receipt_anim_remaining > 0:
                base = _apply_receipt_overlay(base, receipt_anim_remaining, assets_dir)
                receipt_anim_remaining -= 1
            if burn_anim_remaining > 0:
                base = _apply_burn_overlay(base, burn_anim_remaining, frame, assets_dir)
                burn_anim_remaining -= 1
            p = output_dir / f"frame_{frame:06d}.jpg"
            base.convert("RGB").save(p, quality=90)
            frame_paths.append(p)
            frame += 1
    else:
        # Two-pass fallback: all dialogue then all cues (old episodes without scene.events)
        for _lip_idx, (line, audio_path, mouth_cues) in enumerate(lipsync_list):
            gap_frames = 0
            if _lip_idx < len(lipsync_list) - 1:
                next_line_obj = lipsync_list[_lip_idx + 1][0]
                audio_tmp, sr_tmp = sf.read(audio_path)
                n_fr_tmp = int(len(audio_tmp) / sr_tmp * FPS)
                if isinstance(line.timestamp, (int, float)) and isinstance(next_line_obj.timestamp, (int, float)):
                    gap_ms = max(0.0, (next_line_obj.timestamp - line.timestamp - n_fr_tmp/FPS) * 1000)
                else:
                    gap_ms = float(_DEFAULT_GAP_MS)
                gap_frames = int(gap_ms / 1000 * FPS)
            _render_one_line(line, audio_path, mouth_cues, gap_frames)
        for cue in scene.cues:
            _fire_cue(cue)

    return frame_paths
