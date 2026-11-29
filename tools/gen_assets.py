"""
gen_assets.py — generate RHOUV_Show art assets via AI image APIs.

Reads prompts from config/assets.yaml and calls the chosen image generation
backend. Saves results directly to the asset paths the renderer expects.

Supported backends:
  edenai      Eden AI aggregator (default provider: minimax)  EDEN_AI_API_KEY
              Override provider: --edenai-provider stabilityai|openai|replicate|minimax
  replicate   FLUX.1 Pro via Replicate                        REPLICATE_API_TOKEN
  fal         FLUX.1 Dev via fal.ai                           FAL_KEY
  dalle       DALL-E 3 via OpenAI                             OPENAI_API_KEY
  stability   Stable Image Ultra                              STABILITY_API_KEY

Usage:
  # Generate all assets with FLUX on Replicate
  python tools/gen_assets.py --backend replicate --all

  # Generate specific assets
  python tools/gen_assets.py --backend fal --asset table,confessional

  # List available assets
  python tools/gen_assets.py --list

  # Dry run — show prompts without calling API
  python tools/gen_assets.py --backend replicate --all --dry-run
"""
from __future__ import annotations

import argparse
import base64
import io
import os
from pathlib import Path

import httpx
import requests
import yaml
from PIL import Image

EDENAI_URL = "https://api.edenai.run/v2/image/generation"


CONFIG_PATH = Path("config/assets.yaml")


# ── Config loading ─────────────────────────────────────────────────────────

def load_config(path: Path = CONFIG_PATH) -> dict:
    with open(path) as fh:
        return yaml.safe_load(fh)


def build_prompt(asset: dict, style_suffix: str) -> str:
    prompt = asset["prompt"].strip()
    if asset.get("style_override"):
        return f"{prompt}, {asset['style_override']}"
    if asset.get("transparent"):
        return f"{prompt}"  # transparent assets have their own style in prompt
    return f"{prompt}, {style_suffix}"


# ── Backend: Eden AI ──────────────────────────────────────────────────────

_EDENAI_PROVIDER = "minimax"  # override via --edenai-provider

def _gen_edenai(prompt: str, width: int, height: int, transparent: bool) -> Image.Image:
    api_key = os.environ["EDEN_AI_API_KEY"]
    provider = _EDENAI_PROVIDER

    # Pick closest supported resolution (Eden AI accepts WxH strings)
    resolution = f"{width}x{height}"

    resp = httpx.post(
        EDENAI_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "providers": [provider],
            "text": prompt[:1000],
            "resolution": resolution,
            "num_images": 1,
        },
        timeout=120,
    )
    resp.raise_for_status()
    data = resp.json()

    # Response keyed by provider name (may include version suffix e.g. "minimax/image-01")
    provider_key = next((k for k in data if k.startswith(provider)), None)
    if not provider_key:
        raise RuntimeError(f"No {provider} key in Eden AI response. Keys: {list(data.keys())}")

    provider_data = data[provider_key]
    if provider_data.get("status") != "success":
        raise RuntimeError(f"Eden AI provider error: {provider_data}")

    b64 = provider_data["items"][0]["image"]
    img_bytes = base64.b64decode(b64)
    img = Image.open(io.BytesIO(img_bytes))
    # Resize to exact target dimensions
    if img.size != (width, height):
        img = img.resize((width, height), Image.LANCZOS)
    return img.convert("RGBA" if transparent else "RGB")


# ── Backend: Replicate (FLUX.1 Pro) ───────────────────────────────────────

def _gen_replicate(prompt: str, width: int, height: int, transparent: bool) -> Image.Image:
    import time
    import replicate
    client = replicate.Client(api_token=os.environ["REPLICATE_AI_TOKEN"])
    model = "black-forest-labs/flux-2-pro"

    for attempt in range(4):
        try:
            output = client.run(model, input={
                "prompt": prompt,
                "aspect_ratio": "16:9",
                "output_format": "png",
                "output_quality": 95,
            })
            break
        except Exception as e:
            if "429" in str(e) and attempt < 3:
                wait = 10 * (attempt + 1)
                print(f"    rate limited — retrying in {wait}s…")
                time.sleep(wait)
            else:
                raise

    if hasattr(output, "read"):
        img = Image.open(output)
    else:
        resp = requests.get(str(output))
        img = Image.open(io.BytesIO(resp.content))
    if img.size != (width, height):
        img = img.resize((width, height), Image.LANCZOS)
    return img.convert("RGBA" if transparent else "RGB")


# ── Backend: fal.ai (FLUX.1 Dev) ──────────────────────────────────────────

def _gen_fal(prompt: str, width: int, height: int, transparent: bool) -> Image.Image:
    import fal_client
    result = fal_client.run(
        "fal-ai/flux/dev",
        arguments={
            "prompt": prompt,
            "image_size": {"width": width, "height": height},
            "output_format": "png",
            "num_images": 1,
        },
    )
    url = result["images"][0]["url"]
    resp = requests.get(url)
    return Image.open(io.BytesIO(resp.content)).convert("RGBA" if transparent else "RGB")


# ── Backend: DALL-E 3 ─────────────────────────────────────────────────────

def _gen_dalle(prompt: str, width: int, height: int, transparent: bool) -> Image.Image:
    from openai import OpenAI
    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
    # DALL-E 3 nearest 16:9 size
    resp = client.images.generate(
        model="dall-e-3",
        prompt=prompt,
        size="1792x1024",
        quality="hd",
        response_format="b64_json",
    )
    img_bytes = base64.b64decode(resp.data[0].b64_json)
    img = Image.open(io.BytesIO(img_bytes))
    # Resize to target
    return img.resize((width, height), Image.LANCZOS).convert("RGBA" if transparent else "RGB")


# ── Backend: Stability AI ─────────────────────────────────────────────────

def _gen_stability(prompt: str, width: int, height: int, transparent: bool) -> Image.Image:
    api_key = os.environ["STABILITY_API_KEY"]
    resp = requests.post(
        "https://api.stability.ai/v2beta/stable-image/generate/ultra",
        headers={"authorization": f"Bearer {api_key}", "accept": "image/*"},
        files={"none": ""},
        data={
            "prompt": prompt,
            "aspect_ratio": "16:9",
            "output_format": "png",
        },
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Stability API error {resp.status_code}: {resp.text[:200]}")
    img = Image.open(io.BytesIO(resp.content))
    return img.resize((width, height), Image.LANCZOS).convert("RGBA" if transparent else "RGB")


BACKENDS = {
    "edenai":    (_gen_edenai,    "EDEN_AI_API_KEY"),
    "replicate": (_gen_replicate, "REPLICATE_AI_TOKEN"),
    "fal":       (_gen_fal,       "FAL_KEY"),
    "dalle":     (_gen_dalle,     "OPENAI_API_KEY"),
    "stability": (_gen_stability, "STABILITY_API_KEY"),
}


# ── Main ───────────────────────────────────────────────────────────────────

def generate_asset(asset: dict, style_suffix: str, backend: str, dry_run: bool = False) -> bool:
    name     = asset["name"]
    out_path = Path(asset["path"])
    width    = asset.get("width", 1280)
    height   = asset.get("height", 720)
    transparent = asset.get("transparent", False)
    prompt   = build_prompt(asset, style_suffix)

    print(f"\n[{name}] → {out_path}")
    print(f"  prompt: {prompt[:100]}…" if len(prompt) > 100 else f"  prompt: {prompt}")

    if dry_run:
        print("  [dry-run] skipping API call")
        return True

    gen_fn, env_key = BACKENDS[backend]
    if env_key not in os.environ:
        print(f"  [skip] {env_key} not set")
        return False

    print(f"  calling {backend}…")
    img = gen_fn(prompt, width, height, transparent)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    print(f"  saved {img.size[0]}×{img.size[1]} → {out_path}")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate RHOUV_Show art assets via AI image APIs")
    parser.add_argument("--backend", choices=list(BACKENDS), required=False,
                        help="Image generation backend")
    parser.add_argument("--all", action="store_true", help="Generate all assets")
    parser.add_argument("--asset", metavar="NAME[,NAME...]",
                        help="Comma-separated asset names to generate")
    parser.add_argument("--list", action="store_true", help="List available assets and exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show prompts without calling API")
    parser.add_argument("--config", default=str(CONFIG_PATH), type=Path)
    parser.add_argument("--edenai-provider", default="minimax",
                        metavar="PROVIDER",
                        help="Eden AI provider: minimax | stabilityai | openai | replicate (default: minimax)")
    args = parser.parse_args()

    # Set Eden AI provider before any backend calls
    global _EDENAI_PROVIDER
    _EDENAI_PROVIDER = args.edenai_provider

    cfg = load_config(args.config)
    all_assets = cfg["assets"]
    style_suffix = cfg.get("style_suffix", "")

    if args.list:
        print("Available assets:")
        for a in all_assets:
            status = "exists" if Path(a["path"]).exists() else "missing"
            print(f"  {a['name']:20s} → {a['path']}  [{status}]")
        return

    if not args.backend and not args.dry_run:
        parser.error("--backend required (unless --dry-run)")

    if args.all:
        targets = all_assets
    elif args.asset:
        names = {n.strip() for n in args.asset.split(",")}
        targets = [a for a in all_assets if a["name"] in names]
        missing = names - {a["name"] for a in targets}
        if missing:
            print(f"[warn] unknown asset names: {missing}")
    else:
        parser.error("specify --all or --asset NAME")

    ok = skipped = 0
    for asset in targets:
        success = generate_asset(asset, style_suffix, args.backend or "replicate",
                                 dry_run=args.dry_run)
        if success:
            ok += 1
        else:
            skipped += 1

    print(f"\nDone: {ok} generated, {skipped} skipped.")


if __name__ == "__main__":
    main()
