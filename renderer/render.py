"""
render.py — end-to-end episode renderer

Usage:
    python -m renderer.render --episode episode.jsonl --assets assets/ --output output/

Requires:
    - config/voices.yaml populated with character voices
    - assets/characters/<Name>/head/ and body/ rigs for each speaker
    - assets/scenes/<scene_type>.png background plates
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

# Lower CPU priority so the render doesn't starve the UI/OS.
# nice(10) = below-normal priority; heavy work but won't hard-lock the machine.
try:
    os.nice(10)
except OSError:
    pass  # Windows or permission error — ignore

from PIL import Image

from renderer.composite import ESTABLISHING_FRAMES, FPS, FRAME_WIDTH, FRAME_HEIGHT, CharacterState, composite_scene, load_rig, _detect_seated_mouth_fracs
from renderer.director import DirectorShot, direct_episode
from renderer.encode import encode_episode
from renderer.lipsync import lipsync_scene
from renderer.parse import DialogueLine, Episode, Scene, parse_episode
from renderer.tts import load_voices, synthesize_scene

# ---------------------------------------------------------------------------
# Progress / resume helpers
# ---------------------------------------------------------------------------

def _write_progress(work_dir: Path, data: dict) -> None:
    data["last_updated"] = datetime.now().isoformat()
    (work_dir / "progress.json").write_text(json.dumps(data, indent=2))


def _load_progress(work_dir: Path) -> dict | None:
    p = work_dir / "progress.json"
    return json.loads(p.read_text()) if p.exists() else None


def _reconstruct_tts(scene_data: dict) -> list:
    """Rebuild tts_results list from a completed-scene progress record."""
    return [
        (DialogueLine(speaker="", text="", event_type="table_talk", timestamp=ts), Path(p))
        for p, ts in zip(scene_data["audio_files"], scene_data["timestamps"])
    ]


# ---------------------------------------------------------------------------

_OPENING_TITLE_SECONDS     = 2.0
_OPENING_RESTAURANT_SECONDS = 3.0
_OPENING_FADE_FRAMES       = 12   # 0.5s fade in/out at each transition

# Title card lives in the companion RHOUV repo.
_TITLE_CARD_PATH = Path("../RHOUV/web/public/title-card.webp")
# Restaurant exterior generated once and stored here.
_RESTAURANT_EXT_FNAME = "restaurant_exterior.png"


def _render_opening_frames(frames_dir: Path, assets_dir: Path, start_frame: int = 0) -> int:
    """Render title card (2 s) + ken-burns restaurant exterior (3 s).

    Only runs when assets/scenes/restaurant_exterior.png exists.
    Returns number of frames written (0 if skipped).
    """
    ext_path = assets_dir / "scenes" / _RESTAURANT_EXT_FNAME
    if not ext_path.exists():
        return 0

    title_frames = int(_OPENING_TITLE_SECONDS * FPS)
    rest_frames  = int(_OPENING_RESTAURANT_SECONDS * FPS)
    W, H = FRAME_WIDTH, FRAME_HEIGHT
    black = Image.new("RGB", (W, H), (0, 0, 0))
    frame_idx = start_frame

    # --- Title card ---
    if _TITLE_CARD_PATH.exists():
        title_img = Image.open(_TITLE_CARD_PATH).convert("RGB").resize((W, H), Image.LANCZOS)
    else:
        title_img = black.copy()

    for f in range(title_frames):
        alpha_in  = min(1.0, f / _OPENING_FADE_FRAMES)
        alpha_out = min(1.0, (title_frames - f) / _OPENING_FADE_FRAMES)
        alpha = min(alpha_in, alpha_out)
        frame = Image.blend(black, title_img, alpha)
        frame.save(frames_dir / f"frame_{frame_idx:06d}.png")
        frame_idx += 1

    # --- Ken-burns restaurant exterior ---
    ext_img = Image.open(ext_path).convert("RGB")
    ew, eh = ext_img.size
    # Ensure image is at least as wide as the frame
    if ew < W:
        ext_img = ext_img.resize((W, int(eh * W / ew)), Image.LANCZOS)
        ew, eh = ext_img.size

    for f in range(rest_frames):
        t = f / max(rest_frames - 1, 1)
        t_ease = t * t * (3 - 2 * t)   # smoothstep

        zoom = 1.15 + 0.10 * t_ease    # 1.15× → 1.25×
        cx   = ew * (0.52 - 0.08 * t_ease)   # pan slightly right→left
        cy   = eh * 0.50

        crop_w = int(ew / zoom)
        crop_h = int(eh / zoom)
        x0 = max(0, int(cx - crop_w / 2))
        y0 = max(0, int(cy - crop_h / 2))
        x1 = min(ew, x0 + crop_w)
        y1 = min(eh, y0 + crop_h)
        if x1 - x0 < crop_w:
            x0 = max(0, x1 - crop_w)
        if y1 - y0 < crop_h:
            y0 = max(0, y1 - crop_h)

        crop  = ext_img.crop((x0, y0, x1, y1))
        frame = crop.resize((W, H), Image.LANCZOS)

        fade_in = min(1.0, f / _OPENING_FADE_FRAMES)
        if fade_in < 1.0:
            frame = Image.blend(black, frame, fade_in)

        frame.save(frames_dir / f"frame_{frame_idx:06d}.png")
        frame_idx += 1

    return frame_idx - start_frame


SCENE_TYPE_TO_BG = {
    "table_talk":      "table.png",
    "confessional":    "confessional.png",
    "pre_dinner_talk": "pre_dinner.png",
    "lobby_talk":      "lobby.png",
}
DEFAULT_BG = "table.png"


SCENE_TYPE_TO_FG: dict[str, str] = {
    "table_talk":   "table_front.png",
    "room_pick_talk": "table_front.png",
}


def _load_background(scene: Scene, scenes_dir: Path) -> Image.Image:
    scene_types = {line.event_type for line in scene.lines}
    for etype, fname in SCENE_TYPE_TO_BG.items():
        if etype in scene_types:
            bg_path = scenes_dir / fname
            if bg_path.exists():
                return Image.open(bg_path).convert("RGB")
    fallback = scenes_dir / DEFAULT_BG
    if fallback.exists():
        return Image.open(fallback).convert("RGB")
    return Image.new("RGB", (1280, 720), (60, 60, 60))


def _load_foreground(scene: Scene, scenes_dir: Path) -> Image.Image | None:
    """Return transparent foreground overlay if one exists for this scene type."""
    scene_types = {line.event_type for line in scene.lines}
    for etype, fname in SCENE_TYPE_TO_FG.items():
        if etype in scene_types:
            fg_path = scenes_dir / fname
            if fg_path.exists():
                return Image.open(fg_path).convert("RGBA")
    return None


def _build_char_lookup(assets_dir: Path) -> dict[str, Path]:
    """Map lowercase dir names → character root dir.
    Built once per episode; used by _resolve_char_dir."""
    chars_root = assets_dir / "characters"
    if not chars_root.exists():
        return {}
    return {d.name.lower(): d for d in chars_root.iterdir() if d.is_dir()}


def _resolve_char_dir(speaker: str, lookup: dict[str, Path], prefer: str = "body") -> Path | None:
    """Resolve speaker name → rig directory.
    prefer: 'body' | 'head' — falls back to other if preferred not found."""
    candidates = [speaker.lower(), speaker.split()[0].lower()]
    for key in candidates:
        if key in lookup:
            char_root = lookup[key]
            for mode in (prefer, "body", "head"):
                d = char_root / mode
                if d.exists() and (d / "rig.json").exists():
                    return d
            return None
    # Substring fallback
    first = speaker.split()[0].lower()
    for dir_name, path in lookup.items():
        if first in dir_name or dir_name in first:
            for mode in (prefer, "body", "head"):
                d = path / mode
                if d.exists() and (d / "rig.json").exists():
                    return d
    return None


def _load_characters(
    scene: Scene,
    assets_dir: Path,
    slot_map: dict[str, int],
    char_lookup: dict[str, Path],
) -> list[CharacterState]:
    speakers = list(dict.fromkeys(line.speaker for line in scene.lines))
    characters = []
    for speaker in speakers:
        body_dir = _resolve_char_dir(speaker, char_lookup, prefer="body")
        if body_dir is None:
            print(f"  [warn] no rig for {speaker!r}, skipping")
            continue
        rig = load_rig(body_dir)
        slot = slot_map.get(speaker, len(characters))
        # Load side rig if available
        side_dir = _resolve_char_dir(speaker, char_lookup, prefer="side")
        side_rig = load_rig(side_dir) if side_dir and side_dir != body_dir else None
        # Load pre-rendered seated portrait (Path A)
        char_root = char_lookup.get(speaker.lower()) or char_lookup.get(speaker.split()[0].lower())
        seated_img = None
        seated_mouth_x_frac = 0.50
        seated_mouth_y_frac = 0.25
        back_img = None
        if char_root:
            sp = char_root / "seated.png"
            if sp.exists():
                seated_img = Image.open(sp).convert("RGBA")
                head_dir = _resolve_char_dir(speaker, char_lookup, prefer="head")
                head_rig_for_mouth = load_rig(head_dir) if head_dir else None
                seated_mouth_x_frac, seated_mouth_y_frac = _detect_seated_mouth_fracs(seated_img, head_rig_for_mouth)
                print(f"    mouth_frac {speaker}: x={seated_mouth_x_frac:.3f} y={seated_mouth_y_frac:.3f}")
            bp = char_root / "back.png"
            if bp.exists():
                back_img = Image.open(bp).convert("RGBA")
        characters.append(CharacterState(name=speaker, rig=rig, slot=slot,
                                         side_rig=side_rig, seated_img=seated_img,
                                         seated_mouth_x_frac=seated_mouth_x_frac,
                                         seated_mouth_y_frac=seated_mouth_y_frac,
                                         back_img=back_img))
    return characters


def _build_slot_map(episode: Episode) -> dict[str, int]:
    """Assign stable slot positions to all speakers across the episode."""
    seen: list[str] = []
    for scene in episode.scenes:
        for line in scene.lines:
            if line.speaker and line.speaker not in seen:
                seen.append(line.speaker)
    return {name: i for i, name in enumerate(seen)}


def render_episode(
    episode_path: Path,
    assets_dir: Path,
    output_path: Path,
    voices_path: Path = Path("config/voices.yaml"),
    work_dir: Path | None = None,
    director_backend: str | None = None,
    director_model: str | None = None,
    shots_file: Path | None = None,
    resume: bool = False,
) -> Path:
    print(f"Parsing {episode_path.name}…")
    episode = parse_episode(episode_path)
    print(f"  {len(episode.scenes)} scenes")

    voices = load_voices(voices_path)
    slot_map = _build_slot_map(episode)
    char_lookup = _build_char_lookup(assets_dir)
    scenes_dir = assets_dir / "scenes"

    # Load establishing shot once (used for all table scenes).
    _est_path = scenes_dir / "establishing_shot.png"
    establishing_shot: Image.Image | None = None
    if _est_path.exists():
        establishing_shot = Image.open(_est_path).convert("RGB")
        if establishing_shot.size != (1280, 720):
            establishing_shot = establishing_shot.resize((1280, 720), Image.LANCZOS)

    shot_manifest: list[DirectorShot] | None = None
    if shots_file and shots_file.exists():
        # Load pre-computed manifest (e.g. generated by Claude Code directly)
        import json as _json
        raw_shots = _json.loads(shots_file.read_text())
        shot_manifest = []
        for s in raw_shots:
            arm_r = s.get("arm_right")
            arm_l = s.get("arm_left")
            if arm_r == "none": arm_r = None
            if arm_l == "none": arm_l = None
            shot_manifest.append(DirectorShot(
                shot_type=s.get("shot_type", "dialogue_wide"),
                scene_index=s.get("scene_index", 0),
                line_index=s.get("line_index"),
                cue_index=s.get("cue_index"),
                reaction_char=s.get("reaction_char"),
                duration_frames=s.get("duration_frames"),
                arm_right=arm_r,
                arm_left=arm_l,
                notes=s.get("notes", ""),
            ))
        print(f"  Loaded {len(shot_manifest)} shots from {shots_file}")
    elif director_backend:
        print("Directing…")
        shot_manifest = direct_episode(
            episode, jsonl_path=episode_path,
            backend=director_backend, model=director_model,
        )
        # Save manifest alongside output for inspection
        manifest_path = output_path.with_suffix(".shots.json")
        import json as _json
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with open(manifest_path, "w") as fh:
            _json.dump([s.__dict__ for s in shot_manifest], fh, indent=2)
        print(f"  Manifest → {manifest_path}")

    cleanup = work_dir is None
    if work_dir is None:
        work_dir = Path(tempfile.mkdtemp(prefix="rhouv_"))

    frames_dir = work_dir / "frames"
    audio_dir = work_dir / "audio"
    frames_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)

    all_tts: list = []
    start_frame = 0

    # Load existing progress if resuming
    saved = _load_progress(work_dir) if resume else None
    if saved:
        completed_map = {s["index"]: s for s in saved.get("completed_scenes", [])}
        start_frame = saved.get("opening_frames", 0)
        opening_sil_path = audio_dir / "opening_silence.wav"
        if start_frame > 0 and opening_sil_path.exists():
            all_tts.append((DialogueLine(speaker="", text="", event_type="table_talk"),
                            opening_sil_path))
        progress = saved
        print(f"Resuming: {len(completed_map)}/{progress['total_scenes']} scenes already done")
    else:
        completed_map = {}
        progress = {
            "episode": str(episode_path),
            "output_path": str(output_path),
            "total_scenes": len(episode.scenes),
            "started_at": datetime.now().isoformat(),
            "opening_frames": 0,
            "completed_scenes": [],
        }

    # Always write PID so the UI can find and control this process
    progress["pid"] = os.getpid()
    _write_progress(work_dir, progress)

    try:
        # --- Opening sequence (title card + ken-burns exterior) ---
        if not completed_map:  # only render opening on fresh start
            opening_frames = _render_opening_frames(frames_dir, assets_dir, start_frame=0)
            if opening_frames > 0:
                from pydub import AudioSegment as _AS
                sil_ms = int(opening_frames / FPS * 1000)
                opening_sil_path = audio_dir / "opening_silence.wav"
                opening_sil_path.parent.mkdir(parents=True, exist_ok=True)
                _AS.silent(duration=sil_ms).export(str(opening_sil_path), format="wav")
                all_tts.append((DialogueLine(speaker="", text="", event_type="table_talk"),
                                opening_sil_path))
                start_frame = opening_frames
                progress["opening_frames"] = opening_frames
                _write_progress(work_dir, progress)
                print(f"Opening: {opening_frames} frames ({sil_ms/1000:.1f}s)")

        for i, scene in enumerate(episode.scenes):
            if not scene.lines:
                continue

            # --- Resume: skip completed scenes ---
            if i in completed_map:
                scene_data = completed_map[i]
                tts_results = _reconstruct_tts(scene_data)
                all_tts.extend(tts_results)
                start_frame = scene_data["frame_start"] + scene_data["frame_count"]
                print(f"Scene {i+1}/{len(episode.scenes)}: skipped (done, {scene_data['frame_count']} frames)")
                continue

            print(f"\nScene {i+1}/{len(episode.scenes)}: {scene.display or scene.course or '(unnamed)'}")

            characters = _load_characters(scene, assets_dir, slot_map, char_lookup)
            if not characters:
                print("  [skip] no characters with rigs")
                continue

            background  = _load_background(scene, scenes_dir)
            foreground  = _load_foreground(scene, scenes_dir)
            scene_audio_dir = audio_dir / f"scene_{i:03d}"

            print(f"  TTS: {len(scene.lines)} lines…")
            tts_results = synthesize_scene(scene, voices, scene_audio_dir)

            # Prepend silence audio for establishing-shot lead frames.
            # (Skip for floor plan scenes — blueprint IS the establishing shot.)
            is_floor_plan_scene = any(
                e.cue_type in ("room_pick", "room_move") for e in scene.cues
            )
            # Only prepend establishing-shot silence when scene OPENS with table talk.
            # Prevents dinner-table establishing shot from firing before confessionals/pre-dinner.
            _first_sl = scene.lines[0] if scene.lines else None
            _first_sl_is_table = (_first_sl is not None
                                  and _first_sl.event_type in ("table_talk", "room_pick_talk"))
            if not is_floor_plan_scene and establishing_shot is not None and _first_sl_is_table:
                from pydub import AudioSegment as _AS
                sil_ms = int(ESTABLISHING_FRAMES / FPS * 1000)
                sil_path = scene_audio_dir / "line_000_establishing.wav"
                sil_path.parent.mkdir(parents=True, exist_ok=True)
                _AS.silent(duration=sil_ms).export(str(sil_path), format="wav")
                sil_line = DialogueLine(speaker="", text="", event_type="table_talk")
                tts_results = [(sil_line, sil_path)] + list(tts_results)

            all_tts.extend(tts_results)

            print(f"  Lipsync…")
            lipsync_results = lipsync_scene(tts_results)

            print(f"  Compositing…")
            frame_start_this_scene = start_frame
            # Floor plan scenes: any scene with room_pick or room_move cues
            is_floor_plan = any(
                e.cue_type in ("room_pick", "room_move") for e in scene.cues
            )
            if is_floor_plan:
                from renderer.floorplan import composite_floor_plan_scene
                frame_paths = composite_floor_plan_scene(
                    scene=scene,
                    lipsync_results=lipsync_results,
                    assets_dir=assets_dir,
                    output_dir=frames_dir,
                    start_frame=start_frame,
                )
            else:
                frame_paths = composite_scene(
                    scene=scene,
                    lipsync_results=lipsync_results,
                    characters=characters,
                    background=background,
                    output_dir=frames_dir,
                    assets_dir=assets_dir,
                    start_frame=start_frame,
                    foreground=foreground,
                    establishing_shot=establishing_shot,
                    shot_manifest=shot_manifest,
                    scene_index=i,
                )
            start_frame += len(frame_paths)
            print(f"  → {len(frame_paths)} frames")

            # Save progress checkpoint after each completed scene
            progress["completed_scenes"].append({
                "index": i,
                "frame_start": frame_start_this_scene,
                "frame_count": len(frame_paths),
                "audio_files": [str(p) for _, p in tts_results],
                "timestamps": [line.timestamp for line, _ in tts_results],
            })
            _write_progress(work_dir, progress)

        print(f"\nEncoding → {output_path}")
        encode_episode(
            frames_dir=frames_dir,
            tts_results=all_tts,
            output_path=output_path,
        )
        print(f"Done: {output_path}")

    finally:
        if cleanup and work_dir.exists():
            shutil.rmtree(work_dir)

    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Render a RHOUV episode to MP4")
    parser.add_argument("--episode", required=True, type=Path, help="JSONL episode file")
    parser.add_argument("--assets", default="assets", type=Path, help="Assets root directory")
    parser.add_argument("--output", type=Path, help="Output MP4 path (default: output/episode_<timestamp>.mp4)")
    parser.add_argument("--voices", default="config/voices.yaml", type=Path)
    parser.add_argument("--workdir", type=Path, default=None, help="Keep intermediate files in this dir (skips cleanup)")
    parser.add_argument("--director", default=None, metavar="BACKEND",
                        help="Enable LLM director. Backend: anthropic | openai | gemini")
    parser.add_argument("--director-model", default=None, metavar="MODEL",
                        help="Model override for director (e.g. claude-opus-4-8, gpt-4o, gemini-1.5-pro)")
    parser.add_argument("--shots-file", default=None, type=Path, metavar="FILE",
                        help="Load pre-computed shot manifest JSON (skips --director API call)")
    parser.add_argument("--resume", action="store_true",
                        help="Resume from progress.json in --workdir (requires --workdir)")
    args = parser.parse_args()

    if args.output is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        args.output = Path("output") / f"episode_{ts}.mp4"
    args.output.parent.mkdir(parents=True, exist_ok=True)

    if args.resume and args.workdir is None:
        parser.error("--resume requires --workdir")

    render_episode(
        episode_path=args.episode,
        assets_dir=args.assets,
        output_path=args.output,
        voices_path=args.voices,
        work_dir=args.workdir,
        director_backend=args.director,
        director_model=args.director_model,
        shots_file=args.shots_file,
        resume=args.resume,
    )


if __name__ == "__main__":
    main()
