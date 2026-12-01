# RHOUV_Show — Claude session context

## What this project is

Animated video renderer for RHOUV episodes. Consumes JSONL event logs produced by the RHOUV engine and renders South Park-style paper cutout animation with per-character TTS voices and Rhubarb lip sync.

Companion repo: `../RHOUV/` (the simulation engine).
Rigging tool: `../rigging/photo2rig.py` — turns a photo into a layered rig with `rig.json` + `parts/*.png`.

## Python environment

- Use Python 3.12. Avoid system default if it's 3.15 (pydantic-core/tiktoken no wheels).
- Venv at `.venv/`.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## External dependencies (non-pip)

- **Rhubarb Lip Sync 1.14.0** — binary at `/usr/local/bin/rhubarb`. Not on brew — manual install from GitHub releases. Outputs TSV of `{timestamp}\t{mouth_shape}`.
- **FFmpeg** — video assembly. `brew install ffmpeg`.

## Pipeline architecture

```
renderer/
  parse.py        — load JSONL, extract dialogue + cues per scene
  tts.py          — TTS per character, returns audio file + transcript
  lipsync.py      — call Rhubarb binary on audio, parse TSV output
  composite.py    — build frame sequence using rig.json parts
  encode.py       — FFmpeg: frames + audio → MP4
  director.py     — LLM shot director; reads full episode, returns shot manifest
  render.py       — orchestrator; --episode flag entry point; --director to enable LLM director
assets/
  characters/
    <Name>/
      head/       — photo2rig.py --mode head output (rig.json + parts/)
      body/       — photo2rig.py --mode body output (rig.json + parts/)
      seated.png  — pre-rendered seated portrait (used for close-up + lobby)
      back.png    — back-of-head portrait (used for lobby listener silhouette)
  scenes/         — background plates per course/location (1280×720)
  actions/
    actions.yaml  — drama action manifest (keywords → animation config)
    impact_star.png
    wine_pour/    — frame_000.png … frame_013.png
    wine_splash/  — frame_000.png … frame_005.png
config/
  voices.yaml     — speaker name → TTS backend + voice ID + speed
output/           — rendered MP4s (gitignored)
```

## Input: RHOUV JSONL event types

| Event | Used for |
|---|---|
| `table_talk` | Dialogue + speaker |
| `confessional` | Dialogue + speaker (solo shot) |
| `pre_dinner_talk` | Dialogue + speaker (private scene) |
| `lobby_talk` | Dialogue + speaker (private scene) |
| `drama_action` | Animation cue extraction |
| `composure_delta` | Character expression state |
| `twist` | Director narration / caption |
| `course_transition` | Scene cut + title card |
| `drank` | Drink animation cue |

Each event has `speaker`, `text` (or `content`), `course`/`display`.

## Character rigging

Characters are rigged using `../rigging/photo2rig.py`. Each character needs two rigs:

| Rig | Command | Used for |
|---|---|---|
| Head | `photo2rig.py crop.png -o assets/characters/<Name>/head/ --mode head` | Lip sync (jaw animation) |
| Body | `photo2rig.py img.png -o assets/characters/<Name>/body/ --mode body` | Static body layer |

**Lip sync via jaw:** Rhubarb mouth shapes map to jaw openness (0–1). The jaw part translates down by `jaw_drop × openness` px. No separate mouth PNGs needed.

| Rhubarb shape | Jaw openness |
|---|---|
| X, A | 0.0 (closed) |
| B, H | 0.3 |
| C, G | 0.5 |
| D, E | 0.7 |
| F | 1.0 (wide open) |

**Lip PNG overlay — universal rule:** ALL talking animations use the composited lip PNG overlay system from `composite.py` (`assets/lips/*.png`, `SHAPE_TO_LIP`, `LIP_W_SCALE`, `LIP_H_SCALE`, `_LIP_SHAPE_BOOST`), regardless of scene type. This applies to table shots, close-up, lobby, AND floor plan heads. Never use a simple dark ellipse or shape approximation for open-mouth visuals. The same `_load_lips()` + skin-erase + paste pattern is used everywhere.

**rig.json key fields:**
- `size` — canvas size [w, h] of full cutout
- `jaw_drop` — max px jaw translates down when open
- `parts` — list of `{name, bone, file, x, y, z}` (z = draw order)
- `bones` — hierarchy with pivot points
- `landmarks` — `neck`, `mouth_y`, `chin_y`, `shoulder_l/r`, etc.

For dinner scene: characters seated behind table, waist-up visible — long gowns don't cause leg segmentation issues.

**Body image generation tip:** "arms straight out" (T-pose) works better than "arms 30° from body" for this art style — long sleeves + gown fabric blurs the arm/torso edge at 30°. T-pose maximizes limb separation for rembg segmentation.

## TTS

- **kokoro** (default) — local, free, CPU. Voice IDs pinned at kokoro==0.9.4.
- **edge-tts** — Microsoft Azure voices, internet required.

Config: `config/voices.yaml` — speaker name → `{backend, voice_id, speed}`.

## Animation design decisions

South Park rule: **don't move anything you don't have to.**

- Body: static rig, slight 2px vertical bob (cosine, 0.5Hz) while speaking
- Head: jaw translates down per Rhubarb shape (see table above)
- Speaking character: scale 1.05×, bob
- Non-speaking: scale 0.95×, desaturate 50%
- Frame rate: 24fps

## Drama action system

`drama_action` cues matched against `assets/actions/actions.yaml` by keyword.

| Action | Type | Keywords |
|---|---|---|
| `slap` | procedural | slaps, smacks, hits, strikes |
| `shake` | procedural | slams, throws, pounds |
| `wine_pour` | asset clip | pours wine, dumps wine, throws wine |
| `wine_splash` | asset clip | splashes, douses |
| `slide_exit` | procedural | storms off, exits, leaves |
| `rise` | procedural | stands, rises, gets up |
| `laugh` | procedural | laughs, cackles, giggles |

Asset clips: PNG frame sequences in `assets/actions/<name>/`, transparent background, composited on top of normal frame at anchor position + offset. See `build-log.md` for art specs.

**Known limitation:** Drama cues currently fire after scene dialogue. JSONL order not yet preserved.

## Scene layout

6 characters, evenly spaced horizontal, fixed Y (`CHAR_Y = 680`).
`BASE_SCALE = 0.45` — scales ~1057px rig to fit 720p.

| State | Scale | Effect |
|---|---|---|
| Speaking | 1.05× | Bob, full color |
| Silent | 0.95× | No bob, 50% desaturated |

Confessional: single character centered, different background plate.

## Output

`output/episode_{timestamp}.mp4` — H.264, 1280×720, 24fps, AAC 192k.

## Key gotchas

- Rhubarb needs both audio file AND transcript. Pass `--dialogFile` with the line text.
- Kokoro voice IDs are model-specific — pin version in requirements.txt.
- FFmpeg direct pipe used for frames (not MoviePy) — faster for >1000 frames.
- Audio per line concatenated with silence gaps; timestamps from JSONL used when available.
- `pix_fmt yuv420p` required in FFmpeg command or QuickTime won't play the MP4.
- `photo2rig.py` runs from `../rigging/` — not installed as a package.
- **Audio/video sync:** `encode.py` adds 300ms silence gap between lines. `composite_scene()` must render matching gap frames (`int(300/1000 * FPS)` = 7 frames) with shape="X" and speaking=None, or audio drifts ahead by 300ms per line. Gap frames implemented in `composite.py` — mirrors encode.py logic exactly.

## Table scene compositing

Two-sided camera system: speaker's half = far (facing camera, body rigs), other half = near (backs to camera, side rigs, dark silhouettes).

Render order: far chars → self-foreground (table surface re-pasted from background) → near silhouettes.

**Key gotchas:**
- Never use `Image.blend(img, black_img, alpha)` for darkening — fills transparent regions with black boxes. Multiply RGB channels directly, preserve alpha.
- MediaPipe body rig face detection: crop top 25% of canvas before running (face is always in top 15% of body canvas height).
- mouth_cy fallback = `rig.size[1] * 0.15`, NOT 0.6. Body rigs have face in top ~15%, not 60%.
- Self-foreground trick: `background.crop((0, far_clip_y, W, H))` pasted back covers far-side chars' legs without a separate foreground PNG.
- Side rigs should be mirrored (`FLIP_LEFT_RIGHT`) for right-half-of-table chars.

**CharacterState** now has `side_rig: Rig | None` — loaded from `assets/characters/<Name>/side/`.

**SCENE_LAYOUTS** = `(far_scale, near_scale, far_char_y, near_char_y, far_clip_y, near_clip_y)`.

## LLM Director

`director.py` takes a parsed episode and calls an LLM to plan the shot sequence before rendering.
Supports Anthropic / OpenAI / Gemini via `--director <backend>` flag.
Shot manifest saved to `output/episode_<ts>.shots.json` for inspection.

Shot types: `establishing` · `dialogue_wide` · `dialogue_medium` · `dialogue_close` · `side_table` · `reaction` · `confessional` · `drama`

**Current state:** Director wired into composite.py. Shot dispatch active:
- `dialogue_wide` → full table composite (all chars, arms, foreground)
- `dialogue_medium` / `dialogue_close` / no manifest → close-up with arms (blurred bg)
- `reaction` → named character close-up after triggering line (duration_frames, default 24)
- Fallback when no manifest and no establishing_shot.png → wide table
- `side_table` not yet implemented (falls back to close-up)

Arms now pass through to close-up shots (`arm_right/arm_left` from director or rules-based `_pick_arm`).

## Character rig pipeline (5-view system)

Each character needs 5 source images generated via OpenArt (model: `gpt-image-2-5-sunburst`, image2image from raw reference photo, white background, 2:3 aspect):

| View | Prompt key | Rig dir | Used for |
|---|---|---|---|
| `front_tpose` | arms horizontal T-pose, facing camera | `body/` | Far-side table chars |
| `side_no_arms` | 90° side profile, arms hidden | `side/` | End-chair side profile |
| `seated_side` | 90° side profile, seated in chair | `seated/` | End-chair seated (future) |
| `back` | facing away from camera | `back/` | Near-side silhouettes (future) |
| `side_arms` | 90° side profile, arms hanging | n/a | Reference only |

**Why T-pose for body rig:** Arms-at-sides source images cause photo2rig to merge arms into torso — can't segment separately. T-pose maximizes arm/torso separation for rembg segmentation, giving clean `upper_arm_l/r.png` and `lower_arm_l/r.png` parts.

**Upload process:** `openart_upload_sign` + curl PUT + `openart_upload_metadata_get` → handle `upload:<id>` usable in generation. See `build-log.md` for saved handles.

**After generation:** download PNGs, run rembg (via Python API — CLI has missing `filetype` dep), run `photo2rig.py <img> -o assets/characters/<Name>/<rig_dir>/ --mode body|side`.

**Arm overlay system:** `assets/arms/arm_*.png` — two-segment arm overlays per far-side char:
- **Upper arm** (`arm_upper_front_right.png`, `arm_upper_front_left.png`): shoulder→tablecloth edge, shared across all characters. Generate via `tools/prep_arm_segments.py` (rotates bianca's body rig upper_arm parts ±88° from T-pose). "right"/"left" = character's anatomical side.
- **Lower arm** (`arm_front_{side}_{pose}.png`): tablecloth surface→hand, pose-specific. Existing OpenArt+rembg assets.

Both segments anchor to shoulder landmarks from each char's `rig.json`. Upper arm rig parts (`upper_arm_l/r`) skipped in body render — overlays are sole source of upper arm visuals.

`arm_states` keys: `"{name}_right"` and `"{name}_left"` with pose string values (`"rest"`, `"wineglass"`, `"slap"`, `"pour"`, `"gesture"`).

Naming: `"right"` = char's right = image-left in T-pose = `shoulder_l` landmark = `upper_arm_l` rig part.

## Close-up compositor

`_composite_close_up()` in `composite.py` renders head-and-shoulders close-up from `seated.png`.

**Mouth Y detection — per-character, MediaPipe Tasks API:**
`_detect_seated_mouth_y_frac(img, head_rig)` runs MediaPipe pose landmarker on the seated portrait (white-composite background). L[9]/L[10] = MOUTH_LEFT/MOUTH_RIGHT → average Y → fraction of portrait height.
- Model: `~/.cache/photo2rig/pose_landmarker_full.task` (same as photo2rig.py)
- Tasks API (`mediapipe.tasks.python.vision.PoseLandmarker`) — NOT Solutions API (FaceMesh/FaceDetection broken in mediapipe 0.10.21 — protobuf error)
- Called once at load time in `render.py`; stored as `CharacterState.seated_mouth_y_frac`
- Do NOT use `_HEAD_H_FRAC` blanket estimate or bbox+rig formula — was wrong per-character
- Do NOT use `mp.solutions.face_mesh` or `mp.solutions.face_detection` — broken in mediapipe 0.10.21
- Expected fracs (Nov 2026): bianca x=0.486/y=0.263, cassandra x=0.484/y=0.281, diane x=0.487/y=0.237, madison x=0.530/y=0.290, petra x=0.516/y=0.285, vivienne x=0.515/y=0.295
- `lip_split = lip_h * 0.65` — 65% of lip image above detected point (upper lip taller than lower in assets)

**Close-up geometry:**
- Crop top `_CLOSE_CROP_FRAC = 0.50` of portrait (head+shoulders)
- Scale to 68% of frame width
- Pin shoulders (bottom of crop) at frame bottom: `y = FRAME_HEIGHT - sh + bob`
- Mouth Y in scaled crop: `int(sh * char.seated_mouth_y_frac / _CLOSE_CROP_FRAC)`
- No foreground overlay (`table_front.png`) in close-up frames
- Arms: char's right=screen left (no flip), char's left=screen right (FLIP_LEFT_RIGHT)

**Lip overlay sizing — proportional calibration:**
- `_CALIB_REF_W = int(FRAME_WIDTH * 0.68)` = 870px — reference width at which `_MOUTH_CALIB` offsets were measured
- All `cal_dx/cal_dy` from `_MOUTH_CALIB` scaled by `target_w / _CALIB_REF_W` so offsets stay correct at any portrait scale (close-up vs lobby)
- `_LIP_SHAPE_BOOST` dict: non-linear height multiplier per Rhubarb shape, applied on top of `LIP_H_SCALE`. X/A=1.0, B/H=1.2, C/G=1.5, D/E=1.8, F=2.2. Prevents open shapes covering nose while still showing clear movement. Applied at all 4 `lip_h` calculation sites.
- Per-char X calibration offsets `_MOUTH_CALIB` (first-name key, (dx, dy) in px at reference width): bianca=(12,0), cassandra=(8,15), diane=(8,20), madison=(-4,0), petra=(0,15), vivienne=(0,0)

## Lobby shot compositor

`_composite_lobby()` in `composite.py` renders two-shot lobby scene: speaker (farther, smaller, left) + listener back-of-head (nearer, larger, right).

**Geometry (perspective math):**
- `_LOBBY_CAM_TO_LISTENER_M = 1.5` — listener distance from camera
- `_LOBBY_CAM_TO_SPEAKER_M = 2.0` — speaker distance
- `_LOBBY_LISTEN_WIDTH_FRAC = 0.68` — listener fills most of frame height
- `_LOBBY_SPEAK_WIDTH_FRAC = 0.68 × (1.5/2.0) = 0.51` — speaker at 75% listener size
- Speaker: top-pinned at `_LOBBY_SPEAK_TOP_FRAC = 0.15` (not bottom-pinned — portrait taller than frame)
- Listener: bottom-pinned, right edge at `_LOBBY_LISTEN_X_FRAC = 0.58`, darkened to `_LOBBY_LISTEN_DARKEN = 0.72`

**Render order:** Speaker first (background), listener on top (foreground).

**Camera flip state:** `_lobby_flip` toggles each time speaker changes.
- Warm tint (255,240,220,10) on flip=False; cool tint (220,230,255,10) on flip=True
- `_LOBBY_SPEAK_X_SHIFT = 0.03` added to speaker X when flip=True (subtle position cue)
- First line: listener = first character who isn't the speaker (no prior speaker to show)

**Listener asset:** `assets/characters/<Name>/back.png` — back-of-head portrait, generated via OpenArt image2image from `seated.png`, rembg processed. All 6 chars done Nov 2026.

**Lip sync in lobby:** Same `_MOUTH_CALIB` proportional scaling as close-up, `target_w` = speaker portrait width at lobby scale. No arm overlays in lobby (look bad at this scale).

## Girls Trip Floor Plan compositor

`renderer/floorplan.py` — top-down blueprint view for room-pick scenes. Characters = 60px circular head sprites (from `seated.png`) placed at their current room. Lip sync and speaker glow work at floor plan scale.

### Coordinate system

```
background.png (2560×1440)
  → resize to 1280×720 source frame   (_load_background step 1)
  → crop _BG_CROP region              (_load_background step 2)
  → resize back to 1280×720 output    (_load_background step 3)

layout.yaml coords → _bg_transform(x, y) → output frame coords
  _BG_CROP = (90, 60, 979, 560)   # (x1, y1, x2, y2) in source-frame pixels
  sx = sy ≈ 1.44  (uniform scale — 889×500 crop → 1280×720)
  output_x = int((source_x - 90) * 1.44)
  output_y = int((source_y - 60) * 1.44)
```

`y2=560` clips decorative entrance brick steps from bottom. `x1=90` preserves building left wall (wall is at source x≈111).

### Room measurement algorithm (BFS)

`load_floor_plan()` measures rooms from background pixels, not from hand-measured coords:

1. Load background (cropped/scaled) → convert to grayscale float32
2. Per room: transform seed (x,y) → output coords → `_measure_room(gray, seed_x, seed_y, max_radius)`
3. `_measure_room`: BFS flood-fill from seed through dark pixels (navy interior), stops at bright pixels (white walls). Returns `(centroid_x, centroid_y, w, h)` from 5th–95th percentile of flooded pixels.
4. `max_radius = max(25, int(min(w_yaml, h_yaml) * 0.40 * scale))` — 40% of shorter YAML dimension prevents escaping through doorways (doors are always further from room center than 40% of room extent).
5. Slot size for `_compute_slots()`: `max(w_bfs, int(w_yaml * scale))` — take larger of BFS or YAML size (BFS clips at max_radius so underestimates; YAML provides true bounds).

**Critical gotcha — seeds must be INSIDE room walls, not in corridors or exterior:**
- The exterior is the same dark navy as room interiors; BFS fills both indiscriminately.
- Seeds in corridors → centroid lands in corridor, characters appear in hallways.
- Seeds outside the building → character appears outside the building.
- Fix: update x/y in layout.yaml until `seed → centroid ≈ seed` in the diagnostic print.
- Building walls are NOT rectangular — L-shaped structure, separate cabana, irregular pool.
- Always verify positions with `tools/preview_floorplan_heads.py` diagnostic output.

### layout.yaml fields

- `x, y`: seed point inside the room (source-frame pixels). Doesn't need to be pixel-precise, just clearly inside the walls.
- `w, h`: approximate room interior dimensions (source-frame pixels). Used as BFS radius cap + slot spacing. Rough estimates OK.
- `max_slots`: maximum simultaneous occupants.
- `entry`: door/hallway waypoint for movement routing (source-frame coords).

### _compute_slots()

Auto-arranges `max_slots` positions in a grid that fits within room dimensions with HEAD_DIAMETER margins. Returns `[(dx, dy)]` offsets from room centroid. `n_max=1 → [(0,0)]`. No manual slot offsets needed.

### Preview / debug tools

```bash
# Renders all 6 chars in post-room-pick positions, Diane speaking
.venv/bin/python tools/preview_floorplan_heads.py
# → output/floorplan_heads_preview.png

# Diagnostic print shows: seed → centroid → size → slots per room
# If centroid ≈ seed: seed is in exterior (BFS couldn't move). Fix: adjust x/y in layout.yaml.
```

### Movement routing

`animate_move(name, target_room)` paths: current_slot → from_room.entry → to_room.entry → target_slot. Frames distributed proportionally by segment distance. Characters don't speak while moving (shape="X"). Smooth eased via `_smoothstep()`. Total frames capped at 3×MOVE_FRAMES.

### render.py routing

`composite_floor_plan_scene()` called when scene has `room_pick` or `room_move` cues. Walk-then-speak: if speaker is in a different room than previous speaker, they walk there before dialogue renders.

## Render monitor UI

`tools/render_ui.py` — Flask web UI for render jobs. Run once, leave open in browser.

```bash
.venv/bin/python tools/render_ui.py
# → http://localhost:5111
```

Features:
- Live progress bar (scenes done/total, %, frames written, frames/sec)
- Pause (SIGSTOP) / Resume (SIGCONT) / Stop (SIGTERM) buttons
- Start New Render form — picks episode from `../RHOUV/runs/`, sets output path, optional clear-workdir
- Auto-polls every 3s

Pause/resume requires render started with `--workdir .render_work` (so progress.json exists). PID written to progress.json at render startup. SIGSTOP/SIGCONT work on the Python process; any active subprocess (rhubarb/ffmpeg) finishes its current call then pauses on next Python step.

## Render job tracking

Renders write `{workdir}/progress.json` after each completed scene. Fields:
- `episode`, `output_path`, `total_scenes`, `started_at`, `last_updated`, `opening_frames`
- `completed_scenes[]` — per-scene: `index`, `frame_start`, `frame_count`, `audio_files[]`, `timestamps[]`

**Check status** (works while render is running):
```bash
.venv/bin/python tools/render_status.py           # defaults to .render_work
.venv/bin/python tools/render_status.py /path/to/workdir
```

**Resume** after crash or sleep (requires `--workdir` on original run):
```bash
.venv/bin/python -m renderer.render \
  --episode <same jsonl> --workdir .render_work --output <same mp4> --resume
```
Resume skips completed scenes (audio+frames already on disk) and reconstructs `all_tts` from saved audio paths. Mid-scene crash = that scene re-renders from scratch (safe, frames overwritten).

**Progress tracking only works when `--workdir` is passed.** Without it, work_dir is a tempdir that gets cleaned up — no progress.json written.

## Background asset specs (OpenArt)

**Model:** GPT Image 2.5 Sunburst (`gpt-image-2-5-sunburst`, `text2image`) — 10 credits/image
**Aspect ratio:** `16:9` (outputs 2304×1296 PNG) → resize with `sips -z 720 1280` → 1280×720
**Style:** photorealistic interior photograph, `--style photo`

### Yacht charter set (episode_20261127T034331)

| File | Prompt summary |
|---|---|
| `assets/scenes/pre_dinner.png` | Luxury superyacht salon lounge, cream sofa backrest at ~37% frame height, portholes, sunset ocean, characters seat at sofa level, empty room |
| `assets/scenes/lobby.png` | Superyacht teak deck exterior at night, handrail, stars, moonlit ocean, champagne cooler, ambient deck lighting, empty |
| `assets/scenes/table.png` | Superyacht formal dining salon, 6 navy high-back chairs evenly behind long white-tablecloth table, 6 place settings, brass portholes, crystal chandelier, mahogany walls, empty. **NO tall centerpieces, floral arrangements, or candles blocking the table surface** — items in that zone will conflict with character compositing. Low items (wine glasses close to chairs) OK. |
| `assets/scenes/establishing_shot.png` | Copy of `table.png` (same geometry — no people composited at this layer) |
| `assets/scenes/confessional.png` | Superyacht stateroom, cream armchair, oval porthole, sailboat painting, nautical charts, warm lamp light, empty |

**Key constraint — table/establishing shot:** Table surface must fill lower 40% of frame, chair backs in upper half. Characters positioned at `CHAR_Y=680`; chair backs must be at or above that Y. Six chairs must span full width of 1280px frame.

**Key constraint — no obstructions in character zone:** No tall centerpieces, candle arrangements, or floral displays in the center or near side of the table. These will visually conflict with far-side characters during compositing. The existing `table_front.png` foreground layer handles near-edge illusion. Future: generate centerpiece as separate transparent PNG, paste after far-side chars (like `table_front.png` pattern) for mid-table depth.

**Key constraint — pre_dinner:** Sofa backrest at `~37% frame height` (y≈270/720). Matches `face_pin_frac=0.42` for pre-dinner compositor.

---

## Status

Pipeline complete and smoke-tested end-to-end (TTS + lipsync + composite + encode all working).
LLM director built and wired — manifest generation + composite.py shot dispatch both working.
Character re-rigging complete (Nov 2026): all 6 chars have body/side/seated/back rigs. See `build-log.md` for process and upload handles.
Girls Trip floor plan compositor built (Nov 2026): `renderer/floorplan.py` complete, BFS room measurement working, all 6 chars placing inside correct rooms.

**Pending:**
- Title screen (3s / 72 frames) at episode start — not yet implemented
- `side_table` shot type in composite.py — not yet implemented (falls back to close-up)
- Girls Trip: wire `composite_floor_plan_scene()` into `render.py` routing (detect room_pick/room_move cues in scene, dispatch to floor plan path)

**Bug fixes applied (Nov 2026):**
- Bug: establishing shot fired before confessional/pre_dinner → fixed: only fires when first line is table_talk
- Bug: lip sync drift from fixed 7-frame gaps vs timestamp-based audio gaps → fixed: gap_frames precomputed from timestamps
- Bug: pre_dinner showed all 6 chars; zoom crop removed couch → fixed: filter to speakers only, removed zoom, face_pin_frac=0.42
- Bug: arms never rendered (close-up passed arms=None) → fixed: arm states now passed through to close-up compositor
