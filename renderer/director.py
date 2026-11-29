"""
director.py — LLM-based shot director for RHOUV episodes.

Reads the full parsed episode (dialogue, composure arc, alliances, drama cues)
and returns a shot manifest — an ordered list of shots telling the renderer
what to render and how to frame it.

This keeps creative shot selection out of deterministic renderer code and in
the LLM, which can read ahead across the full episode and make contextually-
aware cuts (e.g. plan a reaction shot before a slap lands).

Supported LLM backends (set via DIRECTOR_BACKEND env var or --director-backend):
  anthropic   Claude (default) — ANTHROPIC_API_KEY
  openai      GPT-4o / o3     — OPENAI_API_KEY
  gemini      Gemini Pro      — GEMINI_API_KEY

Shot types the director can emit:
  establishing    Wide shot, all characters, scene opener (2-4s)
  dialogue_wide   All chars visible, speaking char emphasized (current default)
  dialogue_medium Speaker + 1-2 nearest neighbours, others cropped
  dialogue_close  Speaker only, tight frame
  side_table      End-of-table view: speaker facing camera, near chars silhouetted
  reaction        Non-speaking character close-up, no lips (name just mentioned)
  confessional    Solo talking-head, confessional background
  drama           Drama cue frame sequence

Usage:
    from renderer.director import direct_episode, DirectorShot
    shots = direct_episode(episode, jsonl_path, backend="anthropic")
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from renderer.parse import Episode

# --- Shot manifest types ---

SHOT_TYPES = {
    "establishing":     "Wide all-6 shot. Use at scene open and after course transitions. 2-4 seconds.",
    "dialogue_wide":    "All characters visible, speaking char highlighted. Use for group arguments.",
    "dialogue_medium":  "Speaker + 1-2 nearest neighbours framed. Use for most table talk.",
    "dialogue_close":   "Speaker only, tight frame. Use for emotional moments, threats, reveals.",
    "side_table":       "End-of-table camera. Speaker faces camera, 2 nearest chars silhouetted in foreground. Use for intimate 2-person conversations.",
    "reaction":         "Cut to named/accused non-speaking character. No lips. 1-2 seconds max.",
    "confessional":     "Solo talking-head with confessional background. Always use for confessional events.",
    "drama":            "Drama cue animation (slap/shake/exit/etc). Use when drama_action cue fires.",
}


ARM_STATES = ("gesture", "wineglass", "rest", "pour", "none")
# "gesture" = raised pointing finger
# "wineglass" = holding wine glass
# "rest" = arm resting, low-key
# "pour" = pouring motion
# "none" = no arm overlay (stillness / withdrawn)

@dataclass
class DirectorShot:
    shot_type: str                        # one of SHOT_TYPES keys
    scene_index: int
    line_index: int | None = None         # which DialogueLine to render
    cue_index: int | None = None          # which AnimationCue (drama shots)
    reaction_char: str | None = None      # character to show for reaction shots
    duration_frames: int | None = None    # for establishing / reaction (default: 48, 24)
    arm_right: str | None = None          # close-up arm state (see ARM_STATES); None = rules-based
    arm_left: str | None = None           # left arm state (usually "rest" or None)
    notes: str = ""                       # director's reasoning (kept for debug)


# --- Episode context builder ---

def _build_context(episode: Episode, jsonl_path: Path | None = None) -> str:
    """Summarise the episode for the director LLM."""
    lines = []

    # Alliance/feud state from raw JSONL if available
    if jsonl_path and jsonl_path.exists():
        with open(jsonl_path) as f:
            for raw in f:
                ev = json.loads(raw)
                if ev.get("type") == "alliance_state":
                    feuds = [f"{a['a']} vs {a['b']}" for a in ev["alliances"] if a["kind"] == "feud"]
                    allies = [f"{a['a']} + {a['b']}" for a in ev["alliances"] if a["kind"] == "ally"]
                    if feuds:
                        lines.append(f"FEUDS: {', '.join(feuds)}")
                    if allies:
                        lines.append(f"ALLIES: {', '.join(allies)}")
                    break

    lines.append("")

    for si, scene in enumerate(episode.scenes):
        lines.append(f"=== SCENE {si}: {scene.display or scene.course or '(unnamed)'} ===")

        # Composure arc: collect deltas from cues
        composure_notes = []
        for cue in scene.cues:
            if cue.cue_type == "composure_delta" and cue.speaker:
                composure_notes.append(f"{cue.speaker.split()[0]}: {cue.content[:40]}")

        if composure_notes:
            lines.append(f"  [composure] {' | '.join(composure_notes[:4])}")

        # Drama cues
        for ci, cue in enumerate(scene.cues):
            if cue.cue_type == "drama_action":
                lines.append(f"  [DRAMA cue={ci}] {cue.content[:60]}")

        # Dialogue lines
        for li, line in enumerate(scene.lines):
            tag = line.event_type
            comp_str = f" [composure={line.composure:.0f}]" if line.composure is not None else ""
            lines.append(f"  [{tag} line={li}]{comp_str} {line.speaker}: {line.text[:90]}")

        lines.append("")

    return "\n".join(lines)


# --- Director prompt ---

SYSTEM_PROMPT = """You are the director of "The Real Housewives of Uncanny Valley," a South Park-style animated reality show. Your job is to read the episode script and decide the shot sequence and character arm/prop states for the final video.

SHOT TYPES AVAILABLE:
{shot_types}

ARM STATES (for close-up shots — arm_right field):
  gesture   = raised pointing/emphasising finger (assertive, lecturing, accusing)
  wineglass = holding wine glass (relaxed, social, enjoying drama from a distance)
  rest      = arm low, resting (measured, subdued, listening, nervous)
  pour      = pouring motion (serving moment, deliberate provocation)
  none      = no arm visible (withdrawn, crushed, stunned, or intimate confession)

ARM DIRECTING RULES:
- Vary arm states — never use the same arm 3+ lines in a row for the same character.
- Composure > 70: confident — favour "gesture" or "wineglass".
- Composure 40–70: guarded — favour "wineglass" or "rest".
- Composure < 40: rattled/withdrawn — favour "rest" or "none". Avoid "gesture" (they've lost command).
- If line contains toast/cheers/sip → "wineglass" regardless of composure.
- If line is a direct threat or accusation → "gesture".
- Confessional shots: "none" or "rest" (intimate, no prop performance).
- arm_left is optional — set to "rest" if you want both arms visible, null otherwise.

DIRECTING RULES:
- Every scene opens with an "establishing" shot (48 frames = 2 seconds).
- Use "dialogue_medium" for most table talk. Reserve "dialogue_close" for reveals, threats, emotional peaks.
- Use "side_table" for intimate 2-person back-and-forth conversations (3+ exchanges between same pair).
- Insert a "reaction" shot (24 frames) when a character is accused, complimented, or directly named in a dramatic line. Place it AFTER the dialogue line it reacts to.
- Confessional events always use "confessional" shot type.
- Drama cues always use "drama" shot type.
- South Park rule: don't cut just to cut. Every shot change needs a reason.
- Never put two "establishing" shots back-to-back.
- Reaction shots max 1 per 3 dialogue lines — don't overdo it.

OUTPUT FORMAT:
Return a JSON array only — no markdown, no explanation. Each element:
{{
  "shot_type": "<type>",
  "scene_index": <int>,
  "line_index": <int or null>,
  "cue_index": <int or null>,
  "reaction_char": "<name or null>",
  "duration_frames": <int or null>,
  "arm_right": "<gesture|wineglass|rest|pour|none|null>",
  "arm_left": "<rest|null>",
  "notes": "<brief reason>"
}}
""".format(shot_types="\n".join(f"  {k}: {v}" for k, v in SHOT_TYPES.items()))


# --- LLM backends ---

def _call_anthropic(context: str, model: str) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    model = model or "claude-opus-4-8"
    msg = client.messages.create(
        model=model,
        max_tokens=8192,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": f"Direct this episode:\n\n{context}"}],
    )
    return msg.content[0].text


def _call_openai(context: str, model: str) -> str:
    from openai import OpenAI
    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
    model = model or "gpt-4o"
    resp = client.chat.completions.create(
        model=model,
        max_tokens=8192,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Direct this episode:\n\n{context}"},
        ],
    )
    return resp.choices[0].message.content


def _call_gemini(context: str, model: str) -> str:
    import google.generativeai as genai
    genai.configure(api_key=os.environ["GEMINI_API_KEY"])
    model_name = model or "gemini-1.5-pro"
    gm = genai.GenerativeModel(
        model_name=model_name,
        system_instruction=SYSTEM_PROMPT,
    )
    resp = gm.generate_content(f"Direct this episode:\n\n{context}")
    return resp.text


BACKENDS = {
    "anthropic": _call_anthropic,
    "openai":    _call_openai,
    "gemini":    _call_gemini,
}


# --- Main entry point ---

def direct_episode(
    episode: Episode,
    jsonl_path: Path | None = None,
    backend: str | None = None,
    model: str | None = None,
) -> list[DirectorShot]:
    """Call the director LLM and return an ordered shot manifest.

    Args:
        episode:    Parsed episode from parse.py.
        jsonl_path: Original JSONL path (for alliance/feud context).
        backend:    'anthropic' | 'openai' | 'gemini'. Falls back to
                    DIRECTOR_BACKEND env var, then 'anthropic'.
        model:      Model override. Each backend has a sensible default.

    Returns:
        List of DirectorShot objects in render order.
    """
    backend = backend or os.environ.get("DIRECTOR_BACKEND", "anthropic")
    if backend not in BACKENDS:
        raise ValueError(f"Unknown director backend {backend!r}. Choose: {list(BACKENDS)}")

    context = _build_context(episode, jsonl_path)
    print(f"  [director] calling {backend} ({model or 'default model'})…")
    raw = BACKENDS[backend](context, model or "")

    # Strip markdown fences if LLM wraps in ```json
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1]
        text = text.rsplit("```", 1)[0]

    shots_raw = json.loads(text)

    shots = []
    for s in shots_raw:
        arm_r = s.get("arm_right")
        arm_l = s.get("arm_left")
        # Normalise "none" string → Python None (director may emit "none" or null)
        if arm_r == "none":
            arm_r = None
        if arm_l == "none":
            arm_l = None
        shots.append(DirectorShot(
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

    print(f"  [director] {len(shots)} shots planned")
    return shots
