# Girls Trip — Floor Plan View

## Concept

Girls Trip episodes have a room-pick sequence where characters race to claim the best rooms (and cause drama doing it). Instead of the normal table/lobby compositor, these scenes render as a **top-down architectural floor plan** of the vacation house.

Characters are represented as **small circular head sprites** (cropped from `seated.png`) placed at their current room on the plan. Lip sync still works. When a character moves, their head animates across the plan in real time.

---

## Assets Required

| Asset | Location | Source | Cost |
|---|---|---|---|
| Floor plan background | `assets/floor_plan/background.png` | OpenArt (Ideogram — best for architectural drafts with text labels) | ~44cr |
| Room layout config | `assets/floor_plan/layout.yaml` | Hand-tuned after first render | free |
| Head sprites | Computed from `assets/characters/<Name>/seated.png` | Programmatic (circular crop) | free |

One background image serves all girls trip episodes (same house every season).

---

## New JSONL Event Types (RHOUV engine side)

| Event | Fields | Meaning |
|---|---|---|
| `room_pick` | `speaker`, `room` | Character claims a room |
| `room_move` | `speaker`, `from_room`, `to_room` | Character moves to a different location |
| `room_pick_talk` | `speaker`, `text` | Dialogue during room-picking sequence (already in `DIALOGUE_EVENTS` in parse.py) |

> **Note:** `room_pick_talk` is already handled as a dialogue event. Only `room_pick` and `room_move` are new cue events.

---

## Floor Plan Layout

Room positions are defined in `assets/floor_plan/layout.yaml` as pixel coordinates on the 1280×720 background image. These get tuned after the first render.

```yaml
# assets/floor_plan/layout.yaml
rooms:
  master_suite:  {x: 200, y: 160, label: "Master Suite"}
  room_b:        {x: 430, y: 160, label: "Room B"}
  room_c:        {x: 660, y: 160, label: "Room C"}
  room_d:        {x: 870, y: 160, label: "Room D"}
  common_area:   {x: 520, y: 420, label: "Common Area"}
  pool:          {x: 1050, y: 380, label: "Pool"}
  entrance:      {x: 160, y: 560, label: "Entrance"}
```

Room names in the JSONL must match keys here. Add/rename rooms as needed per house layout.

---

## Head Sprite System

MediaPipe PoseLandmarker detects face bounds from `seated.png`:
- Eye positions → estimate forehead top (1.9× eye-to-mouth above eye level)
- Mouth position → estimate chin (0.55× eye-to-mouth below mouth)
- Circle: hair_top → chin only. **No neck visible** — circle bottom = chin.
- Circular mask anti-aliased at 4× then downsampled.

```
seated.png
  → MediaPipe PoseLandmarker → face bounds (hair top → chin, no neck)
  → crop tight square around face
  → resize to diameter px
  → apply 4× anti-aliased circular mask
  → cache per character
```

| State | Diameter | Effect |
|---|---|---|
| Silent | 120px | Normal, closed mouth, no glow |
| Speaking | 138px (1.15×) | **Speaker glow ring** + lip overlay + name label |
| Moving | 108px (0.9×) | No lip sync, ±8° travel tilt, name label follows |
| In pool | 120px | Blue tinted ellipse below head (water), sin-wave ripple rings |

**Name labels:** First name only, warm gold italic text, slight navy shadow, positioned below circle bottom. Label coordinates track with character position (including during movement animation).

**Clustering:** if 2+ characters in the same room, offset them ±20px horizontally (or in a small arc around the room center) so heads don't overlap.

### Speaker Highlight / Glow Ring

At floor plan scale (~90px heads), lip movement is too subtle to tell who's speaking at a glance. The speaking character gets a **warm glow ring** drawn behind their head:

```
Glow ring:
  color: (255, 220, 80, 200)   — warm amber/gold
  ring width: 6px
  diameter: head_diameter + 16px (8px margin each side)
  blur: GaussianBlur(radius=5) for soft halo effect
  drawn BEFORE head sprite → appears as backlit ring

Animation: pulse — alpha oscillates 160–220 via sin(frame * 0.15)
so it gently throbs while speaking
```

Also applied (subtler version) in **table/wide shots** in the existing compositor — same warm ring behind the speaking character's head region. At table scale the ring is thinner (3px, blur=3) since characters are larger and lip movement is already readable, but still helps the eye jump to the speaker instantly.

---

## Movement Animation

When a `room_move` (or `room_pick`) cue fires:

```
target_pos = layout[new_room]
over 18 frames (0.75s):
    t = frame / 18
    t_ease = smoothstep(t)              # 3t² - 2t³
    pos = lerp(from_pos, target_pos, t_ease)
    tilt = sin(t * π) * 8°             # slight lean during travel
on arrival:
    tilt = 0, resume normal rendering
```

Path is a straight line. No lip sync during movement (shape = "X").

---

## Pool / Swimming State

Pool is a named room on the layout like any other. Special rendering when a character's room is `pool`:

- **Water ellipse:** semi-transparent blue oval (`rgba(100, 180, 255, 120)`) drawn below head
- **Ripple rings:** 2–3 expanding concentric circles, animated via `sin(frame * 0.3 + ring_offset)` radius
- **Lip sync:** works normally if the character is speaking from the pool

---

## New File: `renderer/floorplan.py`

```python
# Key API
FloorPlanLayout          # dataclass: room_name → (cx, cy), loaded from layout.yaml
CharacterMarker          # dataclass: name, pos, target_pos, move_frame, move_total, sprite
load_floor_plan(assets_dir) → FloorPlanLayout
make_head_sprites(characters, diameter=90) → dict[str, Image]
composite_floor_plan_scene(scene, lipsync_results, characters, assets_dir,
                            output_dir, start_frame) → list[Path]
```

Internal helpers:
- `_make_head_sprite(seated_img, diameter)` — circular crop
- `_composite_floor_plan_frame(bg, markers, layout, frame)` — render one frame
- `_draw_pool_effect(draw, pos, frame)` — water + ripple rings
- `_apply_lip_overlay_on_head(frame_img, marker, mouth_shape, layout)` — lip sync at head position

---

## Changes to Existing Files

### `parse.py`
- Add `room_pick` and `room_move` to `CUE_EVENTS`
- Add `room: str | None = None` field to `AnimationCue`
- Extract `room` from `raw.get("room")` in `_parse_event()`

### `render.py`
- Detect girls trip scenes: `any(e.cue_type in ("room_pick","room_move") for e in scene.cues)`
- If girls trip: load floor plan layout, call `composite_floor_plan_scene()`
- Otherwise: existing `composite_scene()` path
- Background for floor plan scenes: `assets/floor_plan/background.png`

### `assets/floor_plan/layout.yaml`
- New file (created as part of this feature)

---

## Work Order

1. **Answer open questions** (see below)
2. **Generate floor plan background** via OpenArt (Ideogram)
3. **`parse.py`** — add new cue event types and `room` field
4. **`renderer/floorplan.py`** — full implementation
5. **`render.py`** — routing logic + floor plan scene detection
6. **`assets/floor_plan/layout.yaml`** — initial room coords, tune after first test render
7. **RHOUV engine** — add `room_pick` / `room_move` event emission during room assignment

---

## Decisions (open questions resolved)

1. **Blueprint look** — white lines on navy blue. Prestige TV. ✓

2. **Room names are character-assigned** — engine emits `room_pick` per character with their room slug. Names are descriptive (`ocean_view_suite`, `reading_nook`, etc.) so character placement on the map is meaningful. Future idea: location-flavoured room names per property (e.g. a manor might have "Fish Room", "Blue Stone Suite") — add season/property config for this.

3. **Head size: 120px** — start here, tune after first render.

4. **5 rooms, 6 characters** — feud pair forced to share rooms[0] (ocean_view_suite); other 4 characters each get a solo room. The single-occupancy drama is intentional: "why do YOU get your own room?"
   - `allow_singles: true` added to `girls_trip.yaml` room_assignment config
   - `assign_rooms()` in RHOUV engine updated to support this mode
   - **TODO (RHOUV engine):** Add mechanic for characters to lobby/scheme to claim a solo room. Currently the assignment is deterministic. Future: a "room scramble" scene where chars race upstairs, and the LLM can play a character grabbing a solo room, creating a "someone is sharing now" reaction chain.

5. **Walk-then-speak** — if the speaker is in a different room than the previous speaker, the renderer animates the speaker walking to the previous speaker's room first, then renders speech. No lip sync during travel. Characters do not speak while walking — they arrive first. Implemented in `composite_floor_plan_scene()` event loop.
