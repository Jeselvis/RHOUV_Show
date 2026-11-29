# Episode Art Assets

All backgrounds: **1280×720 PNG**, flat 2D animation style (South Park / paper cutout aesthetic).
Soft cel shading, slightly thick outlines, warm/dramatic lighting, no photorealism.

---

## Scene Backgrounds

### `assets/scenes/table.png` *(per-episode — changes with venue)*

Upscale restaurant interior, seen straight-on from audience perspective.
Long dining table in foreground, six place settings visible, white linen tablecloth, candles, wine glasses.
Richly decorated walls behind — art, sconces, wainscoting. Warm amber candlelight.
Characters will stand in front of table so keep the mid-ground clear of furniture.

**Generation prompt:**
```
upscale restaurant dining room interior, straight-on camera angle, long table with white linen and six place settings, wine glasses, candles, ornate wall sconces, rich warm amber lighting, flat 2D animation background art style, South Park aesthetic, slightly thick outlines, no people, 16:9 aspect ratio
```

---

### `assets/scenes/confessional.png` *(fixed — reused every episode)*

Reality TV confessional booth. Single chair slightly off-center, decorative fabric backdrop
(production-crew backdrop, not the venue). Single soft spotlight from above.
Neutral but slightly glamorous — like a photo booth at a gala.

**Generation prompt:**
```
reality TV confessional booth, decorative fabric backdrop, single chair slightly off-center, soft overhead spotlight, production interview setup, flat 2D animation background art style, South Park aesthetic, slightly thick outlines, no people, 16:9 aspect ratio
```

---

### `assets/scenes/pre_dinner.png` *(per-episode — venue cocktail area)*

Hotel bar or cocktail lounge, pre-dinner gathering space.
Bar counter visible in background, shelves of bottles backlit, ambient warm glow.
Open floor space in foreground for characters.

**Generation prompt:**
```
upscale hotel cocktail lounge, backlit bar shelves with bottles, warm amber glow, open floor in foreground, art deco details, flat 2D animation background art style, South Park aesthetic, slightly thick outlines, no people, 16:9 aspect ratio
```

---

### `assets/scenes/lobby.png` *(per-episode — venue/hotel lobby)*

Hotel corridor or lobby. Marble or patterned floor, tall ceilings, ornate columns or moulding.
Soft overhead lighting, hallway depth perspective.

**Generation prompt:**
```
grand hotel lobby corridor, marble floor, ornate columns, tall ceilings with chandeliers, soft overhead lighting, hallway perspective, flat 2D animation background art style, South Park aesthetic, slightly thick outlines, no people, 16:9 aspect ratio
```

---

## Overlay Assets

### `assets/scenes/overlays/fire.png` *(composited on top of table background at high drama)*

When composure deltas tank far enough, the restaurant is on fire in the background.
Flames rise from multiple points — tablecloth edges, drapes, far wall.
Thick black smoke curling at top of frame. Characters continue dinner as if nothing is wrong.
Transparent PNG — composited over `table.png` before characters are drawn.

**Generation prompt:**
```
restaurant dining room on fire, flames rising from tablecloth edges and wall drapes, thick black smoke curling at top, dramatic orange and red glow, flat 2D animation style, South Park aesthetic, transparent background (PNG), no people, 1280x720, slightly cartoonish fire exaggerated for comedy
```

> **Implementation note:** `composite.py` background compositing will accept an optional
> `overlay_path` per frame. Overlay alpha blended onto base plate before characters are drawn.
> Trigger: average composure delta across all characters drops below threshold (e.g. -3.0 cumulative).
> Could also do a progressive opacity ramp — fire fades in as composure worsens.

---

## Asset checklist

| File | Status | Notes |
|---|---|---|
| `scenes/table.png` | Placeholder | Per-episode |
| `scenes/confessional.png` | Placeholder | Fixed |
| `scenes/pre_dinner.png` | Placeholder | Per-episode |
| `scenes/lobby.png` | Placeholder | Per-episode |
| `scenes/overlays/fire.png` | Not started | Optional drama escalation overlay |
