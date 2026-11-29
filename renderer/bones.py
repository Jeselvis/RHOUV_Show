"""
2D cutout character bone transform system.

Each bone has a world transform (3×3 affine matrix) computed by walking
the parent→child hierarchy. World transforms map scaled-rig coordinates
to frame coordinates, allowing arbitrary rotation/scale per bone at runtime.

Primary LLM-callable tools
---------------------------
render_posed_character(canvas, rig, x, y, scale, poses, skip_parts)
    Composite a character with optional per-bone pose overrides.

make_seated_poses(arm_down_l, arm_down_r)
    Return pose dict for seated upper arms hanging down.

make_jaw_pose(openness, rig)
    Return pose dict for jaw at given openness (0–1).

Convention
----------
- Rig coordinates: unscaled canvas pixels from rig.json
- Scaled rig coords = rig_coords * char_scale
- World transform maps scaled-rig → frame
- Bone pivot is in unscaled rig coords; scaled before rotation is applied
- Rotation: degrees, clockwise positive (PIL/screen convention: y increases downward)
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from PIL import Image


# ---------------------------------------------------------------------------
# Transform primitives
# ---------------------------------------------------------------------------

def _tf(tx: float = 0.0, ty: float = 0.0,
        rotation: float = 0.0,
        sx: float = 1.0, sy: float = 1.0) -> np.ndarray:
    """3×3 homogeneous affine matrix: translate(tx,ty) ∘ rotate(deg CW) ∘ scale(sx,sy)."""
    rad = math.radians(rotation)
    c, s = math.cos(rad), math.sin(rad)
    return np.array([
        [c * sx, -s * sy, tx],
        [s * sx,  c * sy, ty],
        [0.0,     0.0,    1.0],
    ], dtype=float)


def _pivot_tf(px: float, py: float,
              rotation: float = 0.0,
              sx: float = 1.0, sy: float = 1.0) -> np.ndarray:
    """
    Affine transform that rotates/scales around pivot point (px, py).

    Equivalent to: translate(px,py) ∘ rotate ∘ translate(-px,-py)
    """
    to_origin = _tf(-px, -py)
    rot = _tf(0, 0, rotation, sx, sy)
    from_origin = _tf(px, py)
    return from_origin @ rot @ to_origin


# ---------------------------------------------------------------------------
# Bone pose
# ---------------------------------------------------------------------------

@dataclass
class BonePose:
    """
    Local pose override for one bone.

    Fields
    ------
    rotation : float
        Degrees clockwise. 0 = rest pose.
        Upper arm hang-down: upper_arm_l=-90, upper_arm_r=90
        Jaw open: jaw positive (drops chin down)
    translate_x, translate_y : float
        Additional translation IN RIG COORDINATES applied after rotation.
        Jaw uses translate_y = openness * jaw_drop_px.
    scale_x, scale_y : float
        Additional scale factors on top of char-level scale. Normally 1.0.
    """
    rotation: float = 0.0
    translate_x: float = 0.0
    translate_y: float = 0.0
    scale_x: float = 1.0
    scale_y: float = 1.0


# Convenience factories -------------------------------------------------

def make_seated_poses(arm_rotation_l: float = -88.0,
                      arm_rotation_r: float = 88.0) -> dict[str, BonePose]:
    """
    Poses for seated upper arms hanging naturally downward.

    Default rotations chosen so T-pose arms rotate to vertical hanging position.
    Tune arm_rotation_l / arm_rotation_r if the rig source image isn't a strict
    90° T-pose (most AI-generated T-poses lean arms slightly inward).

    Returns dict ready for render_posed_character(poses=...).
    """
    return {
        "upper_arm_l": BonePose(rotation=arm_rotation_l),
        "upper_arm_r": BonePose(rotation=arm_rotation_r),
    }


def make_jaw_pose(openness: float, rig) -> dict[str, BonePose]:
    """
    Pose for jaw at given mouth openness.

    Args:
        openness : 0.0 (closed) → 1.0 (fully open)
        rig      : Rig object — used to read jaw_drop px from rig.json

    Returns dict ready for render_posed_character(poses=...).
    """
    jaw_drop = getattr(rig, "jaw_drop", 0.0)
    return {"jaw": BonePose(translate_y=openness * jaw_drop)}


RHUBARB_OPENNESS: dict[str, float] = {
    "X": 0.0, "A": 0.0,
    "B": 0.3, "H": 0.3,
    "C": 0.5, "G": 0.5,
    "D": 0.7, "E": 0.7,
    "F": 1.0,
}


def jaw_pose_from_shape(shape: str, rig) -> dict[str, BonePose]:
    """Return jaw pose for a Rhubarb mouth shape letter (A–H, X, F)."""
    return make_jaw_pose(RHUBARB_OPENNESS.get(shape, 0.0), rig)


# ---------------------------------------------------------------------------
# World transform computation
# ---------------------------------------------------------------------------

def compute_world_transforms(
    rig_bones: list[dict],
    frame_x: float,
    frame_y: float,
    char_scale: float,
    poses: dict[str, BonePose] | None = None,
) -> dict[str, np.ndarray]:
    """
    Compute world transform for every bone in the rig.

    World transform maps (rig_x * char_scale, rig_y * char_scale) → (frame_x, frame_y).

    Args:
        rig_bones  : list of bone dicts from rig.json
        frame_x    : left edge of rig canvas in frame coords
        frame_y    : top edge of rig canvas in frame coords
        char_scale : uniform scale applied to rig canvas → frame
        poses      : {bone_name: BonePose} overrides

    Returns:
        {bone_name: 3×3 float64 world transform matrix}
    """
    poses = poses or {}
    bone_map: dict[str, dict] = {b["name"]: b for b in rig_bones}
    world_tfs: dict[str, np.ndarray] = {}

    # Root world: frame offset only (scale already built into rig coord handling)
    root_world = _tf(frame_x, frame_y)

    def _process(name: str, parent_world: np.ndarray) -> None:
        bone = bone_map.get(name)
        if bone is None:
            return
        pivot = bone.get("pivot", [0.0, 0.0])

        # Pivot in scaled coords
        piv_x = pivot[0] * char_scale
        piv_y = pivot[1] * char_scale

        pose = poses.get(name, BonePose())
        local_tf = _pivot_tf(piv_x, piv_y,
                             pose.rotation, pose.scale_x, pose.scale_y)

        if pose.translate_x or pose.translate_y:
            # Additional translation in scaled rig coords
            local_tf = local_tf @ _tf(
                pose.translate_x * char_scale,
                pose.translate_y * char_scale,
            )

        world_tfs[name] = parent_world @ local_tf

        # Recurse into children
        for child in rig_bones:
            if child.get("parent") == name:
                _process(child["name"], world_tfs[name])

    _process("root", root_world)
    return world_tfs


# ---------------------------------------------------------------------------
# Part rendering
# ---------------------------------------------------------------------------

def _apply_part_transform(
    part_img: Image.Image,
    part_x: int,
    part_y: int,
    char_scale: float,
    bone_world_tf: np.ndarray,
    canvas_size: tuple[int, int],
) -> Image.Image:
    """
    Render one rig part into a canvas-sized image using its bone world transform.

    Uses PIL AFFINE inverse mapping: for each output pixel (frame_x, frame_y),
    compute the corresponding source pixel in part_img.

    Math:
        frame_coords = bone_world_tf @ scaled_rig_coords
        scaled_rig = inv(bone_world_tf) @ frame_coords
        rig = scaled_rig / char_scale
        part_pixel = rig - (part_x, part_y)
    """
    inv_tf = np.linalg.inv(bone_world_tf)
    s_inv = 1.0 / char_scale

    # PIL AFFINE coeffs (a,b,c, d,e,f) where:
    # src_x = a*dst_x + b*dst_y + c
    # src_y = d*dst_x + e*dst_y + f
    a = inv_tf[0, 0] * s_inv
    b = inv_tf[0, 1] * s_inv
    c = inv_tf[0, 2] * s_inv - part_x
    d = inv_tf[1, 0] * s_inv
    e = inv_tf[1, 1] * s_inv
    f = inv_tf[1, 2] * s_inv - part_y

    return part_img.convert("RGBA").transform(
        canvas_size, Image.AFFINE, (a, b, c, d, e, f), Image.BICUBIC
    )


# ---------------------------------------------------------------------------
# Primary rendering tool
# ---------------------------------------------------------------------------

def render_posed_character(
    canvas: Image.Image,
    rig,
    frame_x: float,
    frame_y: float,
    char_scale: float,
    poses: dict[str, BonePose] | None = None,
    skip_parts: frozenset[str] | None = None,
) -> None:
    """
    Composite a character onto canvas with optional bone pose overrides.

    This is the primary tool for placing characters in a scene.

    Args:
        canvas     : RGBA PIL Image to draw onto (modified in-place)
        rig        : Rig object from load_rig()
        frame_x    : Left edge of rig canvas in frame coordinates
        frame_y    : Top edge of rig canvas in frame coordinates
        char_scale : Uniform scale (rig pixels → frame pixels)
        poses      : {bone_name: BonePose(rotation, translate_x/y, scale_x/y)}
                     Omit bones for rest pose. Compose with make_seated_poses(),
                     make_jaw_pose(), etc.
        skip_parts : frozenset of part names to skip (e.g. legs below tablecloth)

    Example — seated character, mouth half-open:
        render_posed_character(
            canvas, rig, x=100, y=0, char_scale=0.72,
            poses={
                **make_seated_poses(),
                **make_jaw_pose(0.5, rig),
            },
            skip_parts=frozenset({"thigh_l", "thigh_r", "shin_l", "shin_r"}),
        )
    """
    skip_parts = skip_parts or frozenset()
    canvas_rgba = canvas if canvas.mode == "RGBA" else canvas.convert("RGBA")

    world_tfs = compute_world_transforms(
        rig.bones, frame_x, frame_y, char_scale, poses
    )

    for part in rig.parts:
        if part.name in skip_parts:
            continue
        bone_tf = world_tfs.get(part.bone)
        if bone_tf is None:
            continue
        img = rig.images.get(part.name)
        if img is None:
            continue

        # Fast path: identity rotation (no rotation in this bone's pose)
        # → resize+paste is much faster than AFFINE for the common case
        pose = (poses or {}).get(part.bone, BonePose())
        if pose.rotation == 0.0 and pose.scale_x == 1.0 and pose.scale_y == 1.0:
            px = int(round(frame_x + part.x * char_scale))
            py = int(round(frame_y + part.y * char_scale))
            pw = int(round(img.width * char_scale))
            ph = int(round(img.height * char_scale))
            if pw > 0 and ph > 0:
                scaled = img.resize((pw, ph), Image.LANCZOS)
                # Apply bone translation (e.g. jaw drop)
                tx = int(round(pose.translate_x * char_scale))
                ty = int(round(pose.translate_y * char_scale))
                canvas_rgba.paste(scaled, (px + tx, py + ty), scaled)
        else:
            transformed = _apply_part_transform(
                img, part.x, part.y, char_scale, bone_tf, canvas_rgba.size
            )
            canvas_rgba.alpha_composite(transformed)

    if canvas.mode != "RGBA":
        canvas.paste(canvas_rgba.convert(canvas.mode))
