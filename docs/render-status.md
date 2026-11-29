# Render Pipeline — Status & Gap Plan

*Last updated: Nov 25 2026*

## Current state

Pipeline is complete. Compositor rebuilt Nov 26 2026 to use **Path A: seated portrait sprites**.
Each character has a `seated.png` (1344×2016 RGBA, rembg'd) used as the primary sprite.
No more T-pose bone system for table scene far-side chars. Arm overlays disabled for rest pose
(portraits include full upper body); drama-action arm states still wired.

Smoke-test render confirmed: all 6 chars display correctly in table scene.

```
parse.py     ✓ built + tested
tts.py       ✓ built + tested
lipsync.py   ✓ built + tested
composite.py ✓ rebuilt Nov 26 2026 (seated portrait path)
encode.py    ✓ built + tested
render.py    ✓ updated to load seated.png per character
director.py  ✓ manifest generation works; shot dispatch NOT wired
```

## Asset inventory

| Asset | Status | Notes |
|---|---|---|
| Character seated portraits (6 chars) | ✓ | assets/characters/*/seated.png, 1344×2016 RGBA |
| Character body rigs (6 chars) | ✓ | T-pose; fallback only if no seated.png |
| Character head rigs (6 chars) | ✓ | Loaded but unused (seated portrait approach) |
| Character side rigs (6 chars) | ✓ | End-chair fallback if no seated.png |
| Scene backgrounds | ✓ | table, confessional, pre_dinner, lobby |
| Arm overlays — lower (forearm+hand) | ✓ | 10 poses: rest/wineglass/slap/gesture/pour, left+right |
| Arm overlays — upper (shoulder→table) | ✓ | arm_upper_front_left/right.png (unused in seated path) |
| Lip shape overlays | ✓ | 5 shapes (x-a, b-h, c-g, d-e, f) as WebP |
| Voices config | ✓ | Real Kokoro voice IDs, all 6 chars |
| Drama: impact_star.png | ✗ | Slap renders without star overlay |
| Drama: wine_pour frames | ✗ | Empty dir — cue silently skipped |
| Drama: wine_splash frames | ✗ | Empty dir — cue silently skipped |

## Gap priority list

### P0 — Blocking

**1. End-to-end test render**

New arm system (shoulder-anchored overlays, single-pass body render) has never been run.
Need a JSONL to smoke-test and fix any runtime crashes.

```bash
.venv/bin/python -m renderer.render \
  --episode <episode.jsonl> \
  --assets assets/ \
  --output output/test.mp4
```

### P1 — Non-blocking but visually missing

**2. Drama action art assets**

- `assets/actions/impact_star.png` — yellow/white starburst ~150×150px, transparent BG
- `assets/actions/wine_pour/frame_000.png … frame_013.png` — 14 frames, 200×400px canvas, transparent BG
- `assets/actions/wine_splash/frame_000.png … frame_005.png` — 6 frames, 300×200px canvas, transparent BG

Generate via OpenArt (gpt-image-2-5-sunburst), rembg to strip BG, save as numbered PNGs.
See `docs/arm_prompts.txt` for prompt style reference.

### P2 — Feature completeness

**4. Director shot dispatch**

`director.py` generates shot manifest but `composite.py` ignores it — all shots render as
`dialogue_wide`. Implement per-shot-type framing in `_composite_table_a` / `_composite_simple`.

Shot types to implement:
- `dialogue_medium` — zoom to 2-char subset, scale up
- `dialogue_close` — single speaker, tighter crop
- `reaction` — cut to non-speaker, desaturate speaker
- `side_table` — end-chair camera angle

**5. Confessional head rig**

Head rigs exist but `render.py` only loads body rig. For confessional scenes, switching to
head rig gives tighter jaw animation (smaller canvas, face fills frame). Requires:
- `render.py`: detect `confessional` scene mode → load `head/rig.json`
- `composite.py`: `_composite_simple` already handles confessional scale/layout — just needs rig swap

**6. Near-side back silhouettes**

`back/` rigs exist for all 6 chars but never used. Near-side chars (backs to camera) currently
use side rig darkened. Back rig would give correct silhouette shape.

---

## Run command

```bash
.venv/bin/python -m renderer.render \
  --episode path/to/episode.jsonl \
  --assets assets/ \
  --output output/episode.mp4 \
  [--workdir output/frames/]  # keep frames for debugging
```

With LLM director:
```bash
.venv/bin/python -m renderer.render \
  --episode path/to/episode.jsonl \
  --assets assets/ \
  --output output/episode.mp4 \
  --director anthropic \
  --director-model claude-opus-4-6
```
