# RHOUV_Show

Animated video renderer for [RHOUV](https://github.com/timanderson/RHOUV) episodes. Takes structured episode logs and produces South Park-style paper cutout animation with synced voices.

## What it does

```
episode JSONL (from RHOUV)
  → TTS per character (distinct voices via kokoro)
  → Rhubarb Lip Sync (phoneme → jaw openness timings)
  → Rig compositing (photo2rig parts + jaw animation)
  → FFmpeg (frames + audio → MP4)
```

## Stack

| Component | Tool |
|---|---|
| TTS | `kokoro-tts` (local) or `edge-tts` |
| Lip sync | Rhubarb Lip Sync 1.14.0 |
| Character rigging | `../rigging/photo2rig.py` |
| Compositing | Python + Pillow |
| Video assembly | FFmpeg |

## Cast

| Character | Archetype |
|---|---|
| Vivienne Davenport | The Queen Bee |
| Cassandra Cole | The Frenemy |
| Bianca Noel | The Former It-Girl |
| Diane Wentworth | The Lying Peacemaker |
| Petra Voss | The Chaos Agent |
| Madison Fleur | The Newcomer |

---

## Setup

```bash
# 1. Python environment
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. Rhubarb (not on brew — manual install)
# Download macOS zip from https://github.com/DanielSWolf/rhubarb-lip-sync/releases
unzip Rhubarb-Lip-Sync-*.zip -d rhubarb_tmp
sudo mv rhubarb_tmp/*/rhubarb /usr/local/bin/rhubarb
rm -rf rhubarb_tmp
rhubarb --version   # should print 1.14.0

# 3. FFmpeg
brew install ffmpeg
```

---

## From photo to test video — step by step

### Step 1 — Rig a character

You need a head rig (for lip sync) and optionally a body rig.
Run these from the `../rigging/` directory.

**Head rig** (required — drives jaw/lip sync):
```bash
# Crop a head+shoulders photo of the character first, then:
cd ../rigging
python photo2rig.py headshot.png \
  -o ../RHOUV_Show/assets/characters/Vivienne/head/ \
  --mode head
```

**Body rig** (optional — static body layer for dinner scene):
```bash
# Use a full-body photo, arms ~30° out from body, feet visible
python photo2rig.py fullbody.png \
  -o ../RHOUV_Show/assets/characters/Vivienne/body/ \
  --mode body
```

Output in each folder: `rig.json` + `parts/*.png`.

If the segmentation looks wrong, check `debug.png` and fix with `--landmarks fix.json`
(see `../rigging/photo2rig.py --help` for landmark override format).

### Step 2 — Set up voices

Edit `config/voices.yaml`. Add an entry per character:

```yaml
backend: kokoro

voices:
  Vivienne Davenport:
    backend: kokoro
    voice_id: af_heart
    speed: 1.0
  Cassandra Cole:
    backend: kokoro
    voice_id: af_sky
    speed: 1.05
```

Kokoro voice IDs: `af_heart af_sky af_bella af_nova am_adam am_michael am_echo`.
Edge-tts IDs: `en-US-JennyNeural en-US-GuyNeural en-GB-SoniaNeural` (requires internet).

### Step 3 — Add a scene background

Place a 1280×720 PNG at `assets/scenes/table.png`.
If none exists, the renderer falls back to a grey placeholder so you can still test.

```
assets/scenes/
  table.png         ← dinner table scene
  confessional.png  ← solo interview backdrop
  pre_dinner.png    ← cocktail area
  lobby.png         ← hotel lobby
```

### Step 4 — Run a test render

```bash
# Minimal test: one character, one scene
.venv/bin/python -m renderer.render \
  --episode ../RHOUV/runs/episode_<timestamp>.jsonl \
  --assets assets/ \
  --workdir /tmp/rhouv_debug \
  --output output/test.mp4
```

`--workdir` keeps frames and audio on disk for inspection. Remove it for production (auto-cleanup).

**Production render** (saves progress for resume/status):
```bash
.venv/bin/python -m renderer.render \
  --episode ../RHOUV/runs/episode_<timestamp>.jsonl \
  --assets assets/ \
  --workdir .render_work \
  --output output/episode.mp4
```

**Monitor with web UI** (recommended):
```bash
.venv/bin/python tools/render_ui.py
# Open http://localhost:5111
```
Live progress bar, pause/resume/stop buttons, start new renders.

**Or check status in terminal:**
```bash
.venv/bin/python tools/render_status.py
```

**Resume** after crash/sleep (skips completed scenes, picks up where it left off):
```bash
.venv/bin/python -m renderer.render \
  --episode ../RHOUV/runs/episode_<timestamp>.jsonl \
  --assets assets/ \
  --workdir .render_work \
  --output output/episode.mp4 \
  --resume
```

Resume reads `.render_work/progress.json` written after each completed scene.
If the crash happened mid-scene, that scene re-renders from scratch (safe — frames are overwritten).

Check intermediate output:
```bash
# See what scenes were parsed
.venv/bin/python -m renderer.parse ../RHOUV/runs/episode_<timestamp>.jsonl

# Browse frames
open /tmp/rhouv_debug/frames/
```

### Step 5 — Watch the output

```bash
open output/test.mp4
```

---

## Drama actions

Dramatic events (`drama_action` in JSONL) trigger animations automatically.
Configured in `assets/actions/actions.yaml`.

| Keyword | Animation |
|---|---|
| "slaps" / "smacks" | Victim shakes + impact star overlay |
| "slams" / "throws" | Character shakes horizontally |
| "pours wine" / "dumps wine" | Wine pour clip (needs art assets) |
| "storms off" / "exits" | Character slides off screen right |
| "stands" / "rises" | Character translates up |
| "laughs" / "cackles" | Fast mouth flap cycle |

Art assets for clip-based actions (wine pour, splash) go in `assets/actions/<name>/frame_*.png`.
See `build-log.md` for pixel specs.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `rhubarb: command not found` | Check `/usr/local/bin/rhubarb` exists and is executable (`chmod +x`) |
| Character missing from render | Check `assets/characters/<Name>/head/rig.json` exists. Name must match JSONL `speaker` field exactly. |
| MP4 won't play in QuickTime | FFmpeg must use `-pix_fmt yuv420p` — already set in `encode.py` |
| Jaw not moving | Check `rig.json` has `jaw_drop` field > 0. Re-run `photo2rig.py` if missing. |
| Bad segmentation | Open `assets/characters/<Name>/head/debug.png`, use `--landmarks fix.json` to correct |

---

## Project layout

```
renderer/       Python pipeline modules
assets/
  characters/   Per-character rigs (head/ and body/ subdirs)
  scenes/       Background plates
  actions/      Drama action clips + manifest
config/         Voice assignments
output/         Rendered MP4s (gitignored)
build-log.md    Development notes + art asset specs
CLAUDE.md       Architecture reference for AI sessions
```
