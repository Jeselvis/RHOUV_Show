from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

# --- Event type sets ---

DIALOGUE_EVENTS = {"table_talk", "confessional", "pre_dinner_talk", "lobby_talk", "room_pick_talk"}
CUE_EVENTS = {"drama_action", "composure_delta", "drank", "receipt_played", "room_pick"}

_STAGE_DIR_RE = re.compile(r"\*[^*]+\*")  # strip *stage directions* before TTS


def _clean_text(text: str) -> str:
    """Remove *stage direction* blocks and collapse whitespace."""
    text = _STAGE_DIR_RE.sub("", text)
    return re.sub(r"\s{2,}", " ", text).strip()

# --- Data classes ---

@dataclass
class DialogueLine:
    speaker: str
    text: str
    event_type: str          # table_talk | confessional | pre_dinner_talk | lobby_talk
    course: str | None = None
    timestamp: float | None = None
    composure: float | None = None   # character composure at time of line (0–100)


@dataclass
class AnimationCue:
    cue_type: str            # drama_action | composure_delta | drank
    content: str
    speaker: str | None = None
    course: str | None = None
    timestamp: float | None = None
    delta: float | None = None   # composure_delta events: numeric change (negative = drop)
    room: str | None = None      # room_pick events: room slug (e.g. "ocean_view_suite")


@dataclass
class NarratorCaption:
    text: str
    course: str | None = None
    timestamp: float | None = None


@dataclass
class Scene:
    course: str | None
    display: str | None      # title card text from course_transition
    lines: list[DialogueLine] = field(default_factory=list)
    cues: list[AnimationCue] = field(default_factory=list)
    captions: list[NarratorCaption] = field(default_factory=list)
    events: list = field(default_factory=list)  # interleaved JSONL order (DialogueLine | AnimationCue | NarratorCaption)


@dataclass
class Episode:
    scenes: list[Scene] = field(default_factory=list)

# --- Parsing ---

def _parse_event(raw: dict) -> DialogueLine | AnimationCue | NarratorCaption | None:
    etype = raw.get("event_type") or raw.get("type", "")
    speaker = raw.get("speaker")
    text = raw.get("text") or raw.get("content", "")
    course = raw.get("course")
    timestamp = raw.get("timestamp")

    if etype in DIALOGUE_EVENTS:
        cleaned = _clean_text(text)
        if not cleaned:
            return None
        return DialogueLine(
            speaker=speaker or "",
            text=cleaned,
            event_type=etype,
            course=course,
            timestamp=timestamp,
            composure=raw.get("composure"),
        )
    if etype in CUE_EVENTS:
        return AnimationCue(
            cue_type=etype,
            content=text,
            speaker=speaker,
            course=course,
            timestamp=timestamp,
            delta=raw.get("delta") if etype == "composure_delta" else None,
            room=raw.get("room") if etype == "room_pick" else None,
        )
    if etype == "twist":
        return NarratorCaption(text=text, course=course, timestamp=timestamp)
    return None



#goes through the episode jsonl file and parses it into an Episode object, 
# which contains a list of Scene objects, each containing lists of 
# DialogueLine, AnimationCue, and NarratorCaption objects, to use in the renderer
def parse_episode(path: Path | str) -> Episode:
    path = Path(path)
    episode = Episode()
    current_scene: Scene | None = None

    with path.open() as fh:
        for raw_line in fh:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            raw = json.loads(raw_line)
            etype = raw.get("event_type") or raw.get("type", "")

            if etype == "course_transition":
                current_scene = Scene(
                    course=raw.get("course"),
                    display=raw.get("display") or raw.get("text"),
                )
                episode.scenes.append(current_scene)
                continue

            # Events before first course_transition get a default scene
            if current_scene is None:
                current_scene = Scene(course=None, display=None)
                episode.scenes.append(current_scene)

            event = _parse_event(raw)
            if event is None:
                continue

            current_scene.events.append(event)   # preserve JSONL order
            if isinstance(event, DialogueLine):
                current_scene.lines.append(event)
            elif isinstance(event, AnimationCue):
                current_scene.cues.append(event)
            elif isinstance(event, NarratorCaption):
                current_scene.captions.append(event)

    return episode


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("usage: python -m renderer.parse <episode.jsonl>")
        sys.exit(1)

    ep = parse_episode(sys.argv[1])
    for i, scene in enumerate(ep.scenes):
        print(f"\n=== Scene {i+1}: course={scene.course!r} display={scene.display!r} ===")
        print(f"  {len(scene.lines)} lines, {len(scene.cues)} cues, {len(scene.captions)} captions")
        for line in scene.lines[:3]:
            print(f"  [{line.event_type}] {line.speaker}: {line.text[:60]}")
