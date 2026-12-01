# RHOUV_Show Build Log

## Environment setup
- Python 3.12 venv at `.venv/`
- Rhubarb Lip Sync 1.14.0 installed to `/usr/local/bin/rhubarb` (manual binary install — not on brew)
- FFmpeg installed via brew

## Files built

### `requirements.txt`
Pip dependencies: kokoro (pinned 0.9.4 — voice IDs break on version bump), edge-tts, Pillow, numpy, pydub, soundfile, PyYAML, moviepy.

### `.gitignore`
Excludes `.venv/`, `output/`, generated audio (`*.wav`, `*.mp3`), temp frame sequences, macOS metadata.

### `renderer/parse.py`
Parses RHOUV episode JSONL into typed Python objects. Groups events into `Scene` objects bounded by `course_transition` events. Outputs `Episode → [Scene → [DialogueLine | AnimationCue | NarratorCaption]]`. CLI: `python -m renderer.parse <episode.jsonl>`.

### `renderer/tts.py`
Synthesizes audio per `DialogueLine`. Reads voice assignments from `config/voices.yaml` (speaker → backend + voice ID + speed). Backends: kokoro (local, default) and edge-tts (Microsoft Azure, internet). Both output WAV. Returns `[(DialogueLine, Path)]` — format consumed directly by `lipsync.py`. Backends lazy-imported to avoid model load cost at startup.

### `config/voices.yaml`
Template voice config. Assign one kokoro or edge-tts voice ID per character name. Supports per-character speed override.

### `renderer/lipsync.py`
Calls Rhubarb binary on each WAV file to get mouth shape timings. Passes `--dialogFile` with line text for phoneme accuracy. Parses TSV stdout (`timestamp\tshape`) into `MouthCue` dataclass list. Consumes `[(DialogueLine, Path)]` from `tts.py`; outputs `[(DialogueLine, Path, [MouthCue])]` for the compositor. Includes `shape_at_frame(cues, frame, fps)` utility — given a frame number, returns the correct mouth shape letter (A–H or X) for that timestamp.

### `renderer/composite.py`
Builds numbered frame PNGs from lipsync results + sprite assets.

**Rig-based rendering:** Loads character parts from `rig.json` output of `../rigging/photo2rig.py`. Parts composited in z-order. Lip sync = jaw part translates downward by `jaw_drop × openness` (0–1 mapped from Rhubarb shape) rather than swapping mouth PNGs.

**Per-frame:** Speaking character scaled up 1.05×, bobs on cosine wave. Non-speakers scaled down 0.95×, desaturated. `composite_scene()` queries each audio WAV duration via soundfile to calculate exact frame count per line.

**Drama action system:** Loads `assets/actions/actions.yaml` manifest. After dialogue frames, checks `scene.cues` for `drama_action` events, matches content against keyword lists, dispatches to procedural or asset-based renderers. Procedural actions (shake, slide_exit, rise, laugh) coded directly. Asset-based actions (wine_pour, wine_splash) load PNG frame sequences from `assets/actions/<name>/frame_*.png`.

**Known limitation:** Drama cues currently fire after all dialogue in scene. JSONL interleaving order not yet preserved — requires parse.py change to store mixed event list.

### `renderer/encode.py`
Concatenates per-line WAV files into one audio track with silence gaps (uses JSONL timestamps when available, 300ms default otherwise). Shells out to FFmpeg: numbered frame PNGs + audio WAV → H.264/AAC MP4 at 1280×720 24fps. `encode_episode()` wires both steps via temp dir.

### `assets/actions/actions.yaml`
Drama action manifest: maps keyword lists to animation configs (type, duration, anchor, offset, flip behavior). Covers: slap, shake, wine_pour, wine_splash, slide_exit, rise, laugh.

### `renderer/render.py`
End-to-end orchestrator. Loads episode JSONL, assigns stable character slot positions across all scenes, then for each scene: loads character head rigs, picks background plate by scene type, runs TTS → lipsync → composite in sequence, accumulates frames. After all scenes: encodes frames + concatenated audio → MP4. Cleans up temp work dir unless `--workdir` passed (useful for debugging intermediate frames). Grey placeholder background if scene PNG not yet created. Warns and skips characters with no rig rather than crashing.

CLI: `python -m renderer.render --episode ep.jsonl --assets assets/ --output output/ep.mp4`

## Pipeline status

```
parse.py     ✓ built
tts.py       ✓ built
lipsync.py   ✓ built
composite.py ✓ built (with drama action hooks)
encode.py    ✓ built
render.py    ✓ built
```

**Pipeline complete. Blocked on art assets before first real render.**

---

## Art assets needed

### Character rigs (per character — 6 total)

Source: crop individual characters from group shot or generate new images.

| Asset | How to create | Stored at |
|---|---|---|
| Head rig | Crop head+shoulders from group shot → `python photo2rig.py crop.png -o out/ --mode head` | `assets/characters/<name>/head/` |
| Body rig | Generate full-body individual shot (arms ~30° out, feet visible) → `python photo2rig.py img.png -o out/ --mode body` | `assets/characters/<name>/body/` |

Ideal body image prompt:
```
Single full-body portrait of [character], "Real Housewives of Uncanny Valley" glamour style,
standing alone facing camera, arms slightly away from body at 30 degrees,
plain pale blue studio background, reflective floor, full body visible including feet,
same lighting and aesthetic as the group shot
```

Note: long gowns hide legs — for dinner scene (characters behind table, waist up visible) this is fine. Use `--mode body` on waist-up crop if full-body shot unavailable.

### Scene backgrounds

1280×720px, JPG or PNG.

| File | Description |
|---|---|
| `assets/scenes/table.png` | Dinner table set, 6 place settings, overhead warm lighting |
| `assets/scenes/confessional.png` | Solo interview background, branded backdrop |
| `assets/scenes/lobby.png` | Hotel/venue lobby |
| `assets/scenes/pre_dinner.png` | Pre-dinner cocktail area |

### Action clip PNGs

#### `assets/actions/impact_star.png`
Single PNG, transparent background. Yellow/white starburst ~150×150px. Used as overlay on impact frame of slap action.

#### `assets/actions/wine_pour/frame_000.png` → `frame_013.png`
14 frames, transparent background, ~200×400px canvas.
- Frames 0–3: wine glass tilting, stream beginning
- Frames 4–9: full red wine stream arc falling downward
- Frames 10–13: stream ending, drips
Positioned above victim's head via manifest offset `[0, -380]`. Flipped horizontally if victim is left of aggressor.

#### `assets/actions/wine_splash/frame_000.png` → `frame_005.png`
6 frames, transparent background, ~300×200px canvas.
- Frames 0–1: initial splash impact
- Frames 2–4: splash radiating outward
- Frame 5: drips settling
Positioned at victim face level.

### Action positioning reference

Manifest `offset: [x, y]` is pixels from anchor character center. Anchor is `aggressor` or `victim` per action.

At `BASE_SCALE = 0.45` and rig height ~1057px, scaled character height ≈ 476px.

| Position | Approx y offset from CHAR_Y (680) |
|---|---|
| Top of head | −476 |
| Face / mouth | −410 |
| Shoulders | −360 |
| Waist | −240 |
| Feet | 0 |

Adjust after first test render — exact values depend on character rig proportions.

---

### `renderer/director.py`
LLM-based shot director. Reads the full parsed episode (dialogue, composure arc, alliance/feud state, drama cues) and returns an ordered shot manifest — a list of `DirectorShot` objects telling the renderer what shot type to use for each line.

**Why this approach (Option B — inline agent) over rule-based:**
Rule-based directing (Option A) can only react to the current line. The LLM director sees the full script at once and can plan ahead — e.g. set up a reaction shot knowing a slap is coming three lines later, or switch to side-table framing when it spots a 5-exchange back-and-forth between two characters. This is how actual TV directors work: they read the full script before calling shots.

**Multi-backend design:** Anthropic (default), OpenAI, Gemini — set via `--director` flag or `DIRECTOR_BACKEND` env var. Same prompt, same output format, any LLM. Gemini requires `google-generativeai` pip install (not in default requirements to avoid bloat).

**Shot types available to director:**
`establishing` · `dialogue_wide` · `dialogue_medium` · `dialogue_close` · `side_table` · `reaction` · `confessional` · `drama`

Not all shot types are fully rendered yet — `side_table` and close-up framing need composite.py work. Director can emit them now; renderer falls back to `dialogue_wide` for unimplemented types.

**Shot manifest saved:** `output/episode_<ts>.shots.json` alongside MP4. Inspect to see director reasoning, tweak prompts, compare across backends.

CLI:
```bash
.venv/bin/python -m renderer.render --episode ep.jsonl \
  --director anthropic \
  --director-model claude-opus-4-8 \
  --output output/ep.mp4

# Or OpenAI:
OPENAI_API_KEY=sk-... .venv/bin/python -m renderer.render \
  --director openai --director-model gpt-4o ...

# Or Gemini:
GEMINI_API_KEY=... .venv/bin/python -m renderer.render \
  --director gemini --director-model gemini-1.5-pro ...
```

**Next step:** Wire shot manifest into composite.py so shot types actually change framing (close-up scale, character subset, side-table layout). Currently the manifest is generated and saved but render loop still uses sequential dialogue_wide for all shots.

### `tools/gen_assets.py` + `config/assets.yaml`
AI image generation tool for scene backgrounds and overlay art. Reads structured prompts from `config/assets.yaml` and calls the chosen image API, saving directly to the asset paths the renderer expects.

**Why config/assets.yaml not parsed from docs/episode_assets.md:** Markdown parsing is brittle; structured YAML is reliable and easy to extend with new assets without touching docs.

**Backends:** Replicate (FLUX.1 Pro), fal.ai (FLUX.1 Dev), DALL-E 3 (OpenAI), Stability AI Ultra. All produce 1280×720 PNG. DALL-E 3 nearest native size is 1792×1024, auto-resized.

**Assets defined:**
- `table` → `assets/scenes/table.png`
- `confessional` → `assets/scenes/confessional.png`
- `pre_dinner` → `assets/scenes/pre_dinner.png`
- `lobby` → `assets/scenes/lobby.png`
- `table_side` → `assets/scenes/table_side.png` (end-of-table camera angle)
- `fire_overlay` → `assets/scenes/overlays/fire.png` (transparent, composited on table)
- `title_card_base` → `assets/scenes/title_card.png`

CLI:
```bash
# List assets + status
python tools/gen_assets.py --list

# Dry run — see prompts without calling API
python tools/gen_assets.py --backend replicate --all --dry-run

# Generate all with FLUX on Replicate
REPLICATE_API_TOKEN=r8_... python tools/gen_assets.py --backend replicate --all

# Generate specific assets with fal.ai
FAL_KEY=... python tools/gen_assets.py --backend fal --asset table,confessional

# DALL-E 3
OPENAI_API_KEY=sk-... python tools/gen_assets.py --backend dalle --asset table
```

## Table scene compositing — learnings

### Two-sided table camera system
6 characters split into near-side (backs to camera) and far-side (facing camera). Speaker's half is always far. Near-side rendered as dark silhouettes on top (foreground), far-side rendered first then table self-foreground pastes over them.

**Render order matters:**
1. Far-side chars (clipped at table line) — behind table
2. Table self-foreground: re-paste background from `far_clip_y` downward — puts table in front of far chars without needing a separate PNG
3. Near-side silhouettes on top — in foreground

**Near-side silhouette rendering:**
- Use `side_rig` if available, otherwise body rig
- Mirror side rig for right-half chars (`FLIP_LEFT_RIGHT`)
- Darken by **multiplying** RGB channels by 0.08 (8% brightness), **preserve alpha** — `Image.blend()` with black fills transparent areas with black rectangles; don't use it
- Clip near-side chars at `near_clip_y` (~310) to show only head/shoulders above near table edge

**Self-foreground trick:** Crop `background.crop((0, far_clip_y, W, H))` and paste it back over the canvas after far-side chars. This reuses the generated table image to cover characters' lower bodies without needing a separate foreground PNG asset. Requires `scene_mode="table"` check so it doesn't fire in confessional/lobby scenes.

### SCENE_LAYOUTS structure
`(far_scale, near_scale, far_char_y, near_char_y, far_clip_y, near_clip_y)`:
- `far_char_y=575`: bottom of far-side char at y=575, body clipped at y=440 → shows top ~380px (head+torso)
- `near_char_y=700`: body starts lower, only shoulders peek above near_clip_y=310
- `near_scale=0.62`: near chars ~35% bigger than far (simulate closer to camera)

### Body rig mouth detection
MediaPipe face detection fails on some body rig cutouts (full-body images → face too small or background issues). Fix: crop top 25% of body canvas (where face always lives) before running MediaPipe. Mouth is reliably in top 15% of body canvas height for all 6 characters.

### mouth_cy fallback
Old fallback `rig.size[1] * 0.6` put mouth at 60% of canvas height — wrong for body rigs where face is at top 15%. Fixed fallback to `0.15`. This was causing lips to appear at knee level.

### Body rig "head" part
photo2rig captures the entire upper body as a single "head" part. The separate torso/shin parts are placeholder artifacts (1px tall). The body rig renders correctly — the "head" part IS the full upper-body cutout.

### Table prompt lessons
Prompts must be explicit about: (1) exactly 6 place settings on the FAR edge only, (2) 6 chairs BEHIND the table, (3) camera height at "seated eye level" showing tabletop. Without these constraints FLUX generates variable-count settings or wrong perspective.

## Two-segment arm overlay system (Nov 2026)

### Why
Diagnosis revealed upper arms weren't visible even though bones.py correctly rotated them. Root causes:
1. **76% overlap**: After -88°/+88° rotation, 76% of upper_arm_l/r pixels land inside the body silhouette. Only 24% (≈3400px) extend beyond it, making arms nearly invisible.
2. **97px gap**: Lower arm overlay was anchored to `table_far_y` with only 20% above tablecloth. Shoulder at frame y≈170, arm overlay starting at y≈265 → dead zone with no coverage.
3. **Missing upper arm overlays**: `assets/arms/` had forearm+hand only. No shoulder-to-elbow assets existed.

### Solution: replace rig upper arms with 2-segment overlays
South Park / paper-cutout rule: segments just touch at joints, no blending needed.

**Upper arm PNG** (`arm_upper_front_right.png`, `arm_upper_front_left.png`):
- Created once from bianca's body rig parts via `tools/prep_arm_segments.py`
- `upper_arm_l.png` (image left = char's right) → `Image.rotate(-88°, expand=True)` → `arm_upper_front_right.png`
- `upper_arm_r.png` (image right = char's left) → `Image.rotate(+88°, expand=True)` → `arm_upper_front_left.png`
- Shared across all 6 characters (body proportions similar enough for the style)
- Anchored at shoulder landmark from each char's rig.json; height = `table_far_y - shoulder_y_frame`

**Lower arm PNGs** (`arm_front_{side}_{pose}.png`): existing assets, anchored at `table_far_y` (tablecloth edge), no overlap fudge factor.

**Naming convention** (consistent with `arm_states` override keys):
- `"right"` = character's anatomical right = image left in T-pose = `shoulder_l` landmark = `upper_arm_l` rig part
- `"left"` = character's anatomical left = image right in T-pose = `shoulder_r` landmark = `upper_arm_r` rig part

**`arm_states` dict format** (changed): `{f"{char.name}_right": "pose", f"{char.name}_left": "pose"}` where pose ∈ `{rest, wineglass, slap, gesture, pour}`.

### Changes made
- `tools/prep_arm_segments.py` — NEW: generates arm_upper_front_right/left.png from bianca rig
- `renderer/composite.py`:
  - `SEATED_SKIP_PARTS` now includes `upper_arm_l`, `upper_arm_r` (overlays replace rig rendering)
  - Removed two-pass rendering (body pass + arm pass) → single pass with `SEATED_SKIP_PARTS`
  - `_paste_table_arm()` removed; `_paste_arm_segments()` added (two-segment, shoulder-anchored)
  - `far_char_geom` tuple extended: `(char, x, y, scale, poses, speaking, sh_rx, sh_ry, sh_lx, sh_ly)`
  - Arm overlay loop now iterates `far_char_geom` instead of `characters` (shoulder positions already computed)
  - `_drama_arm_states()`: returns `{f"{name}_{side}": "slap"|"pour"}` instead of full filename strings
  - Drank handler: `{f"{name}_right": "wineglass"}` instead of `{name: "arm_front_right_wineglass"}`
  - `ARM_TABLE_H_FRAC` / `ARM_TABLE_Y_FRAC` → `LOWER_ARM_H_FRAC = 1.5`

### Run prep_arm_segments.py after re-rigging any character
```bash
.venv/bin/python tools/prep_arm_segments.py --char bianca
# → assets/arms/arm_upper_front_right.png
# → assets/arms/arm_upper_front_left.png
```

---

## Girls Trip floor plan compositor (Nov 2026)

### What was built

`renderer/floorplan.py` — full implementation:
- `load_floor_plan(assets_dir)` — loads layout.yaml, measures rooms from background pixels via BFS, auto-computes slots
- `make_head_sprites(names, assets_dir, diameter)` — circular crops from seated.png using MediaPipe face detection
- `composite_floor_plan_scene(scene, lipsync_results, assets_dir, output_dir, start_frame)` — renders floor plan scene frames
- `_composite_floor_plan_frame()` — single frame: pool water effects, speaker glow, head sprites, lip overlay, name labels
- `animate_move()` — waypoint-based movement routing (slot → from_door → to_door → slot), proportional frame distribution
- `_measure_room()` — BFS flood-fill from seed to find true room centroid and interior dimensions
- `_compute_slots()` — auto-arrange n_max head positions in a grid fitting room dimensions

`assets/floor_plan/layout.yaml` — 8 rooms: ocean_view_suite, garden_room, bunk_room, reading_nook, common_area, pool, pool_cabana, entrance.

`tools/preview_floorplan_heads.py` — static preview: 6 chars post-room-pick, Diane speaking. Output: `output/floorplan_heads_preview.png`.

### Background crop

`_BG_CROP = (90, 60, 979, 560)` — final value.
- y2=560 clips decorative entrance brick steps (had been at 628, then 560)
- x1=90 preserves building left wall at source x≈111 (earlier attempt x1=151 clipped the wall)
- 889×500 crop → 1280×720 output = uniform scale sx=sy≈1.44

### BFS room measurement — why and how

Problem: original design required hand-measured x/y/w/h and manual slot (dx,dy) arrays in layout.yaml. Every coordinate change cascaded.

Solution: `_measure_room(gray, seed_x, seed_y, max_radius)` BFS-floods the dark navy interior from a seed point. Walls are bright white (>160 grayscale), interior is dark navy (<160). 5th–95th percentile of flooded pixels gives centroid and dimensions robust to doorways.

**max_radius design:** Set to `0.40 × min(w_yaml, h_yaml) × scale`. This is the key insight: 40% of the shorter room dimension is always less than the distance to the nearest doorway. Doorways connect at room edges, not centers. Prevents BFS escaping through open doorways into corridors.

**Room size for slots:** `max(w_bfs, w_yaml × scale)`. BFS clips at max_radius so underestimates large rooms. YAML provides the true bound. Take the larger.

### Critical bug: seeds outside rooms

When BFS seed is in the exterior navy or a corridor, the BFS fills the wrong area and centroid ≠ room center. Characters appear outside the building.

Symptoms in diagnostic print: `seed=(X,Y) → centroid=(X,Y)` (centroid equals seed = fill didn't move = seed is in a homogeneous exterior region).

Root cause for this villa: building has L-shaped footprint + separate pool cabana. YAML x/y coordinates that looked right on paper were landing in corridors or exterior. Had to verify visually with `tools/preview_floorplan_heads.py` and correct until centroid visibly inside the room on floor plan.

Final corrected seeds that caused problems:
- `bunk_room`: x was 438, should be 547 (corridor vs room interior)
- `garden_room`: x was 610/y 175, should be 680/145 (caused "empty room" gap in layout)
- `reading_nook`: x was 288/y 250, should be 380/277 (exterior left of building wall)
- `pool_cabana`: x was 275, should be 335 (exterior left of cabana)
- `entrance`: x was 480/y 522, should be 580/540

### Algo vs manual tradeoff

The BFS algorithm removes the need for manual slot arrays (dx/dy offsets) — that's fully algorithmic. The seed coordinates (x/y in YAML) still need a human to place them inside each room. That's unavoidable: the algorithm can't know which dark region is the "correct" room for a named key without a starting point. But the seed only needs to be "somewhere inside the room", not at the geometric center. BFS finds the true centroid from wherever the seed lands.

## Active render job (as of 2026-11-29)

**PID 53188** — started 8:27AM, still running.

```bash
python -m renderer.render \
  --episode ../RHOUV/runs/episode_20261127T034331.jsonl \
  --assets assets \
  --workdir /Volumes/Crucial\ X8/code\ projects/RHOUV_Show/.render_work
```

Log: `/tmp/full_render2.log` — `tail -f /tmp/full_render2.log` to watch.

Progress when last checked: scene 1/4 composited (10,259 frames), scene 2/4 "Day 1 — Engine Failure" mid-TTS.

Check if still running: `ps -p 53188`
Output MP4 will land in `output/` when encode step completes.

## Renderer resource + safety fixes (Dec 2026)

**Problem:** Render was bogging down macOS requiring hard restarts. Root causes identified and fixed.

### Fix 1 — Process priority (`render.py`)
`os.nice(10)` at import time. Render runs at below-normal CPU priority. OS scheduler keeps UI/desktop responsive during long renders. Without this, render consumed 100% of available cores and starved the window manager.

### Fix 2 — KPipeline cache (`tts.py`)
`KPipeline(lang_code="a")` was instantiated fresh for every TTS line — loading the Kokoro ML model from disk on each call. For a 50-line episode that's 50 model loads. Fixed: module-level `_kokoro_pipeline` singleton, created once on first call, reused for all subsequent lines.

### Fix 3 — Blurred background precompute (`composite.py`)
`ImageFilter.GaussianBlur(radius=18)` on a 1280×720 image was running inside the per-frame loop for close-up, lobby, drank, and reaction shot paths. The result is identical for every frame of a line — static blurred background. Fixed: compute once before the frame loop, `.copy()` from the precomputed result per frame. Applied at 4 sites:
- `_render_one_line()` — close-up path (`_blurred_closeup_bg`)
- `_render_one_line()` — lobby path (`_blurred_lobby_bg`)
- `_fire_cue()` drank handler (`_drank_blurred`)
- `_render_one_line()` reaction shot (`_reaction_blurred`)

### Fix 4 — Skin color cache (`composite.py`)
`_paste_lips()` called `render_character(char.rig, scale)` on every frame to get a skin tone sample. Full rig render (all parts composited in z-order) was happening once per frame per character purely to read a ~6×4px patch of color. Fixed: `_skin_color_cache: dict[str, tuple[int,int,int]]` keyed by character name. Sample computed once at scale=1.0 (color is scale-invariant), cached permanently for the session.

### Fix 5 — Rhubarb subprocess timeout (`lipsync.py`)
Rhubarb `subprocess.run()` had no timeout. A hung Rhubarb process (bad audio, zombie binary) would stall the render indefinitely with no way to recover short of killing the process. Fixed: `timeout=120` — 2 minute hard limit. Rhubarb normally completes in <10s. Timeout raises `RuntimeError` with the filename so the caller knows what failed.

### Dead code removed
- `VoiceConfig` import in `render.py` — class defined in `tts.py`, imported but never referenced in `render.py`.

---

## Future improvements

### Mood-based TTS (composure_delta)
Kokoro has no SSML or emotion API. Workaround: map `composure_delta` events to speed + voice_id swaps per character. Extend `VoiceConfig` and `voices.yaml` with `voice_id_upset` / `speed_upset` fields. Apply based on composure level tracked across scene.

### Drama cue ordering
Currently drama actions fire after all dialogue in scene. Fix: change `parse.py` to store a mixed `events: list` on `Scene` preserving JSONL order, alongside typed lists. `composite_scene()` then interleaves action frames at correct dialogue positions.

### Slap arm rotation
Current slap is victim shake + impact star. Proper version: rotate aggressor's `upper_arm_r` bone toward victim's face over frames 0–4, snap to impact on frame 4, recoil frames 5–7. Requires `render_character()` to accept per-bone transform overrides.

---

## Character re-rigging (Nov 2026) — 5-view source image pipeline

### Why
Original body rigs failed: photo2rig body segmentation couldn't separate arms from torso because source images had arms at sides (not T-pose). The "head" part in each body rig.json is actually the entire upper-body composite. Arm PNG parts exist in `parts/` but are garbage segments.

### Process per character (to add or replace any character)
1. **Upload reference image** to OpenArt via `openart_upload_sign` + curl PUT → `openart_upload_metadata_get`
2. **Generate 5 views** via OpenArt `gpt-image-2-5-sunburst` image2image, 2:3 aspect, white background:
   - `front_tpose` — facing camera, arms extended horizontally (T-pose) → feeds `photo2rig --mode body`
   - `side_arms` — 90° side profile, arms hanging at sides → optional variant rig
   - `side_no_arms` — 90° side profile, arms hidden/pressed against body → feeds `photo2rig --mode side`
   - `seated_side` — 90° side profile, seated in chair, knees bent → feeds `photo2rig --mode side` for end-chair rig
   - `back` — facing away from camera → feeds `photo2rig --mode body` for near-side silhouette rig
3. **Download + rembg** each generated PNG → `raw/<name>_<view>.png`
4. **Run photo2rig** on each:
   - `front_tpose` → `assets/characters/<Name>/body/` (T-pose gives clean arm separation)
   - `side_no_arms` → `assets/characters/<Name>/side/`
   - `seated_side` → `assets/characters/<Name>/seated/`
   - `back` → `assets/characters/<Name>/back/`
5. **Verify** arm parts are properly separated in body rig (check `upper_arm_l/r.png` pixel count > 10K)

### Source image upload handles (Nov 2026 session)
| Character | Upload ID | OpenArt handle |
|---|---|---|
| bianca | Ez3NvIGEVEdC8xxjwLac | upload:Ez3NvIGEVEdC8xxjwLac |
| cassandra | GzlRebFPobKmPVvG7Mbi | upload:GzlRebFPobKmPVvG7Mbi |
| diane | Ndfc0TaB7nsM4U4Hozgf | upload:Ndfc0TaB7nsM4U4Hozgf |
| madison | 9C80ceAQXiZOrVbLXsyG | upload:9C80ceAQXiZOrVbLXsyG |
| petra | 5WFgOw5I84ciqc0nlNoy | upload:5WFgOw5I84ciqc0nlNoy |
| vivienne | pQwjTyjmkq0ugdzFCSyS | upload:pQwjTyjmkq0ugdzFCSyS |

### Generated view rig mapping
| View | Rig dir | Used for |
|---|---|---|
| front_tpose | `body/` | Far-side table chars (facing camera) |
| side_no_arms | `side/` | End-chair chars (side profile at table head) |
| seated_side | `seated/` | End-chair seated pose (future) |
| back | `back/` | Near-side silhouettes (backs to camera, future) |
| side_arms | n/a | Reference only (not used in compositor) |

### Adding a new character
Same process: upload their source photo, generate 5 views, run photo2rig on each, add CharacterState to render.py with appropriate slot assignment.

---

## Lobby shot (Nov 2026)

### back.png generation
Back-of-head portraits for all 6 characters generated via OpenArt image2image from `seated.png` files.
- Model: `gpt-image-2-5-sunburst`, mode: image2image
- Field: `visualReferences: [{type, id, label}]` — NOT `image` (using `image` falls back to text2image)
- `aspectRatio: "2:3"` explicit — otherwise defaults to 4:3 landscape
- After download: `rembg` via Python API (not CLI — missing `filetype` dep)
- Saved to `assets/characters/<Name>/back.png`

### `_composite_lobby()` in composite.py
Two-shot lobby frame. Key geometry constants:
```python
_LOBBY_CAM_TO_LISTENER_M = 1.5   # perspective distance — listener
_LOBBY_CAM_TO_SPEAKER_M  = 2.0   # perspective distance — speaker
_LOBBY_LISTEN_WIDTH_FRAC = 0.68  # listener fills frame height
_LOBBY_SPEAK_WIDTH_FRAC  = 0.51  # = 0.68 × (1.5/2.0) perspective ratio
_LOBBY_SPEAK_CROP_FRAC   = 0.80  # top 80% of portrait (more body visible)
_LOBBY_LISTEN_CROP_FRAC  = 0.55  # top 55% of back portrait
_LOBBY_SPEAK_TOP_FRAC    = 0.15  # top-pin speaker at 15% frame height
_LOBBY_LISTEN_X_FRAC     = 0.58  # listener right-edge position
_LOBBY_LISTEN_DARKEN     = 0.72  # listener RGB multiplier
_LOBBY_SPEAK_X_FRAC      = 0.05  # speaker left position
_LOBBY_SPEAK_X_SHIFT     = 0.03  # additional X shift when camera_flip=True
```

**Why top-pin for speaker:** Portrait height after scaling can exceed FRAME_HEIGHT (782 > 720). Bottom-pin pushes top above frame. Top-pin at 15% keeps head in frame; bottom clips off, which is fine.

**Camera flip:** Toggles `_lobby_flip` each speaker change → warm/cool background tint + small X shift as visual cue.

**First-line listener:** When `_lobby_listener is None` (scene start), pick first character who isn't the speaker.

### lipsync.py debug print
Added shape distribution logging per line (shown during render):
```
[lipsync] 'Speaker Name' N cues: A:n(%) B:n(%) ...
```
Useful for diagnosing lip sync issues. Can remove once calibration is stable.

---

## Lip animation fixes (Nov 2026)

### `_LIP_SHAPE_BOOST` — non-linear shape height multiplier
```python
_LIP_SHAPE_BOOST = {
    "X": 1.0, "A": 1.0,   # closed — no boost
    "B": 1.2, "H": 1.2,   # slight open
    "C": 1.5, "G": 1.5,   # medium
    "D": 1.8, "E": 1.8,   # open
    "F": 2.2,              # wide open
}
```
Applied at all 4 `lip_h = max(4, int(...))` sites: `_paste_lips`, `_paste_portrait_lips`, `_composite_close_up`, `_composite_lobby`. Provides progressive open-shape exaggeration without making closed mouth too large.

**Rhubarb shape distribution (typical 3-line lobby scene):**
- ~30% X (silence), ~35% B, ~20% C, ~10% A, ~5% D/E/F
- Distribution is healthy — sync issues were audio/video offset, not Rhubarb

### Proportional lip calibration
`_CALIB_REF_W = int(FRAME_WIDTH * 0.68)` = 870px reference.
All `_MOUTH_CALIB` offsets scale by `target_w / _CALIB_REF_W` so the same calibration numbers work at both close-up (870px) and lobby (651px) portrait widths.

---

## Audio/video sync fix (Nov 2026)

**Root cause:** `encode.py` adds `DEFAULT_GAP_MS = 300` silence between lines. `composite_scene()` was only rendering frames for audio duration, not for the gap. After N lines, audio was N×300ms ahead of video.

**Fix in composite.py:**
- `lipsync_results` converted to list for index access
- After each line's frames, compute `gap_frames = int(gap_ms / 1000 * FPS)` using same logic as encode.py (timestamps if available, else 300ms)
- Extend loop: `for i in range(n_frames + gap_frames):`
- Gap frames: `shape="X"`, `speaking=""` (all chars desaturated, mouths closed)

Result: video duration matches audio exactly. 3-line scene: 264 frames (audio only) → 278 frames (with 2 × 7 gap frames).
