from __future__ import annotations

import asyncio
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf
import yaml

from renderer.parse import DialogueLine, Scene

# --- Voice config ---

@dataclass
class VoiceConfig:
    backend: str        # kokoro | edge-tts
    voice_id: str
    speed: float = 1.0


def load_voices(config_path: Path | str = "config/voices.yaml") -> dict[str, VoiceConfig]:
    with open(config_path) as fh:
        raw = yaml.safe_load(fh)
    default_backend = raw.get("backend", "kokoro")
    voices: dict[str, VoiceConfig] = {}
    for speaker, entry in raw.get("voices", {}).items():
        if isinstance(entry, str):
            voices[speaker] = VoiceConfig(backend=default_backend, voice_id=entry)
        else:
            voices[speaker] = VoiceConfig(
                backend=entry.get("backend", default_backend),
                voice_id=entry["voice_id"],
                speed=float(entry.get("speed", 1.0)),
            )
    return voices


# --- Kokoro backend ---

# Single KPipeline instance reused across all lines (model load is expensive).
_kokoro_pipeline: "object | None" = None


def _get_kokoro_pipeline() -> "object":
    global _kokoro_pipeline
    if _kokoro_pipeline is None:
        from kokoro import KPipeline
        _kokoro_pipeline = KPipeline(lang_code="a")
    return _kokoro_pipeline


def _synth_kokoro(text: str, voice_id: str, speed: float, output_path: Path) -> None:
    import numpy as np

    pipeline = _get_kokoro_pipeline()
    chunks = [audio for _, _, audio in pipeline(text, voice=voice_id, speed=speed)]
    sf.write(output_path, np.concatenate(chunks), 24000)


# --- edge-tts backend ---

async def _synth_edge_async(text: str, voice_id: str, mp3_path: Path) -> None:
    import edge_tts
    await edge_tts.Communicate(text, voice_id).save(str(mp3_path))


def _synth_edge(text: str, voice_id: str, output_path: Path) -> None:
    from pydub import AudioSegment

    mp3_tmp = Path(tempfile.mktemp(suffix=".mp3"))
    try:
        asyncio.run(_synth_edge_async(text, voice_id, mp3_tmp))
        AudioSegment.from_mp3(mp3_tmp).export(output_path, format="wav")
    finally:
        mp3_tmp.unlink(missing_ok=True)


# --- Dispatch ---

_SILENCE_THRESHOLD = 0.001   # amplitude below which a sample is considered silence
_LEAD_IN_S         = 0.020   # seconds of silence to keep before speech (avoid hard cut)
_TAIL_S            = 0.050   # seconds of silence to keep after speech


def _trim_silence(path: Path) -> None:
    """Trim leading/trailing silence from a WAV file in-place."""
    audio, sr = sf.read(path)
    nonzero = np.where(np.abs(audio) > _SILENCE_THRESHOLD)[0]
    if len(nonzero) == 0:
        return   # all silence — leave as-is
    start = max(0, nonzero[0] - int(_LEAD_IN_S * sr))
    end   = min(len(audio), nonzero[-1] + int(_TAIL_S * sr))
    sf.write(path, audio[start:end], sr)


def synthesize_line(line: DialogueLine, voice: VoiceConfig, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if voice.backend == "kokoro":
        _synth_kokoro(line.text, voice.voice_id, voice.speed, output_path)
        _trim_silence(output_path)   # Kokoro adds ~230ms of silence; trim it
    elif voice.backend == "edge-tts":
        _synth_edge(line.text, voice.voice_id, output_path)
    else:
        raise ValueError(f"Unknown TTS backend: {voice.backend!r}")
    return output_path


def synthesize_scene(
    scene: Scene,
    voices: dict[str, VoiceConfig],
    output_dir: Path,
    fallback_voice: VoiceConfig | None = None,
) -> list[tuple[DialogueLine, Path]]:
    results: list[tuple[DialogueLine, Path]] = []
    for i, line in enumerate(scene.lines):
        if not line.text.strip():
            continue
        voice = voices.get(line.speaker) or fallback_voice
        if voice is None:
            raise KeyError(f"No voice configured for speaker {line.speaker!r}")
        audio_path = output_dir / f"line_{i:04d}_{line.speaker}.wav"
        synthesize_line(line, voice, audio_path)
        results.append((line, audio_path))
    return results
