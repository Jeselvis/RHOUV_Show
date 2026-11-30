from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import soundfile as sf
from pydub import AudioSegment

from renderer.parse import DialogueLine

FPS = 24
DEFAULT_GAP_MS = 300    # silence between lines when no timestamps available
CRF = 23                # H.264 quality (lower = better, 18-28 is sane range)


# --- Audio assembly ---

def _audio_duration_ms(path: Path) -> float:
    data, rate = sf.read(path)
    return len(data) / rate * 1000


def concat_audio(
    tts_results: list[tuple[DialogueLine, Path]],
    output_path: Path,
) -> Path:
    """Concatenate per-line WAVs with silence gaps. Uses JSONL timestamps when available."""
    combined = AudioSegment.empty()

    for i, (line, audio_path) in enumerate(tts_results):
        segment = AudioSegment.from_wav(audio_path)
        combined += segment

        # Gap after this line: use timestamps if present, else default
        if i < len(tts_results) - 1:
            next_line = tts_results[i + 1][0]
            if isinstance(line.timestamp, (int, float)) and isinstance(next_line.timestamp, (int, float)):
                line_duration_s = len(segment) / 1000
                gap_ms = max(0, (next_line.timestamp - line.timestamp - line_duration_s) * 1000)
            else:
                gap_ms = DEFAULT_GAP_MS
            combined += AudioSegment.silent(duration=int(gap_ms))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    combined.export(output_path, format="wav")
    return output_path


# --- FFmpeg encode ---

def encode_video(
    frames_dir: Path,
    audio_path: Path,
    output_path: Path,
    fps: int = FPS,
) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y",
        "-framerate", str(fps),
        "-i", str(frames_dir / "frame_%06d.jpg"),
        "-i", str(audio_path),
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", str(CRF),
        "-pix_fmt", "yuv420p",   # required for QuickTime / broad compatibility
        "-c:a", "aac",
        "-b:a", "192k",
        "-shortest",             # stop when shorter stream ends
        str(output_path),
    ]
    subprocess.run(cmd, check=True)
    return output_path


# --- Combined entry point ---

def encode_episode(
    frames_dir: Path,
    tts_results: list[tuple[DialogueLine, Path]],
    output_path: Path,
    fps: int = FPS,
) -> Path:
    with tempfile.TemporaryDirectory() as tmp:
        audio_path = Path(tmp) / "combined.wav"
        concat_audio(tts_results, audio_path)
        encode_video(frames_dir, audio_path, output_path, fps)
    return output_path
