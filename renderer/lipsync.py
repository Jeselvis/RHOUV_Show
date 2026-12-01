from __future__ import annotations

import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from renderer.parse import DialogueLine

RHUBARB_BIN = "rhubarb"

# Rhubarb mouth shapes: A-H = phoneme groups, X = silence/rest
MOUTH_SHAPES = frozenset("ABCDEFGHX")


@dataclass
class MouthCue:
    timestamp: float
    shape: str  # one of A-H or X


# --- Core rhubarb call ---

def run_rhubarb(audio_path: Path, text: str) -> list[MouthCue]:
    if not shutil.which(RHUBARB_BIN):
        raise FileNotFoundError(f"rhubarb binary not found on PATH")

    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as fh:
        dialog_path = Path(fh.name)
        fh.write(text)

    try:
        result = subprocess.run(
            [
                RHUBARB_BIN,
                "-f", "tsv",
                "--dialogFile", str(dialog_path),
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=120,  # 2 min hard limit; rhubarb should finish in <10s normally
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            f"rhubarb timed out after 120s on {audio_path.name!r}. "
            "Audio may be corrupted or too long."
        )
    finally:
        dialog_path.unlink(missing_ok=True)

    return _parse_tsv(result.stdout)


def _parse_tsv(tsv: str) -> list[MouthCue]:
    cues: list[MouthCue] = []
    for line in tsv.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        timestamp, shape = float(parts[0]), parts[1].upper()
        if shape not in MOUTH_SHAPES:
            continue
        cues.append(MouthCue(timestamp=timestamp, shape=shape))
    return cues


# --- Per-line and per-scene helpers ---

def lipsync_line(line: DialogueLine, audio_path: Path) -> list[MouthCue]:
    if not line.text.strip():
        return [MouthCue(timestamp=0.0, shape="X")]
    cues = run_rhubarb(audio_path, line.text)
    return apply_min_dwell(cues)


def lipsync_scene(
    tts_results: list[tuple[DialogueLine, Path]],
) -> list[tuple[DialogueLine, Path, list[MouthCue]]]:
    results = []
    for line, audio_path in tts_results:
        cues = lipsync_line(line, audio_path)
        # Debug: shape distribution
        from collections import Counter
        dist = Counter(c.shape for c in cues)
        total = len(cues)
        dist_str = " ".join(f"{s}:{n}({100*n//total}%)" for s, n in sorted(dist.items()))
        print(f"    [lipsync] {line.speaker or '(sil)'!r} {total} cues: {dist_str}")
        results.append((line, audio_path, cues))
    return results


# Minimum frames to hold a mouth shape before allowing a change.
# Robot Chicken style: shapes read best when held 2–3 frames (83–125ms at 24fps).
# Prevents rapid per-frame flickering that reads as noise, not speech.
MIN_SHAPE_DWELL_FRAMES = 1


def apply_min_dwell(cues: list[MouthCue], fps: int = 24) -> list[MouthCue]:
    """Post-process cue list so each shape holds for at least MIN_SHAPE_DWELL_FRAMES.

    Only suppresses changes that arrive faster than the dwell window; the final
    cue in any cluster is kept, preserving overall shape timing.
    """
    if not cues or MIN_SHAPE_DWELL_FRAMES <= 1:
        return cues
    min_dt = MIN_SHAPE_DWELL_FRAMES / fps
    out: list[MouthCue] = [cues[0]]
    for cue in cues[1:]:
        if cue.timestamp - out[-1].timestamp >= min_dt:
            out.append(cue)
        else:
            # Replace last cue rather than dropping — keeps last shape in cluster.
            out[-1] = cue
    return out


# --- Frame lookup ---

def shape_at_frame(cues: list[MouthCue], frame: int, fps: int = 24,
                   lookahead_frames: int = 2) -> str:
    """Return mouth shape for a given frame number.

    lookahead_frames: query this many frames ahead of the current frame so the
    mouth shape visually anticipates the phoneme (standard animation practice;
    2 frames ≈ 83ms lead matches natural lip-reading perception).
    """
    t = (frame + lookahead_frames) / fps
    shape = "X"
    for cue in cues:
        if cue.timestamp <= t:
            shape = cue.shape
        else:
            break
    return shape
