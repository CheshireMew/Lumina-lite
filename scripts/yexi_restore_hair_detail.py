from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Restore dark/blue hair strand alpha from the original green-screen source."
    )
    parser.add_argument("--green-source", type=Path, required=True)
    parser.add_argument("--rgba", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--preview", type=Path)
    parser.add_argument("--metrics", type=Path)
    parser.add_argument("--radius", type=int, default=7)
    parser.add_argument("--max-luma", type=float, default=92.0)
    parser.add_argument("--max-green", type=float, default=128.0)
    parser.add_argument("--max-green-excess", type=float, default=18.0)
    parser.add_argument("--allow-green-hair", action="store_true")
    parser.add_argument("--unmix-strength", type=float, default=0.0)
    parser.add_argument("--green-cap-margin", type=float, default=34.0)
    parser.add_argument("--green-cap-threshold", type=float, default=0.0)
    return parser.parse_args()


def dilate(mask: np.ndarray, iterations: int) -> np.ndarray:
    result = mask.copy()
    for _ in range(max(0, iterations)):
        padded = np.pad(result, 1, mode="constant", constant_values=False)
        result = (
            padded[1:-1, 1:-1]
            | padded[:-2, 1:-1]
            | padded[2:, 1:-1]
            | padded[1:-1, :-2]
            | padded[1:-1, 2:]
            | padded[:-2, :-2]
            | padded[:-2, 2:]
            | padded[2:, :-2]
            | padded[2:, 2:]
        )
    return result


def make_preview(rgba: np.ndarray, path: Path) -> None:
    fg = rgba[:, :, :3].astype(np.float32)
    alpha = rgba[:, :, 3].astype(np.float32) / 255.0
    bg = np.array([24.0, 32.0, 43.0], dtype=np.float32)
    comp = (fg * alpha[:, :, None] + bg * (1.0 - alpha[:, :, None])).clip(0, 255).astype(np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(comp, "RGB").save(path)


def main() -> None:
    args = parse_args()
    green = np.asarray(Image.open(args.green_source).convert("RGB"), dtype=np.float32)
    rgba = np.asarray(Image.open(args.rgba).convert("RGBA"), dtype=np.float32)
    if green.shape[:2] != rgba.shape[:2]:
        raise ValueError(f"size mismatch: green={green.shape[:2]} rgba={rgba.shape[:2]}")

    alpha = rgba[:, :, 3]
    red, green_ch, blue = green[:, :, 0], green[:, :, 1], green[:, :, 2]
    max_rb = np.maximum(red, blue)
    green_excess = green_ch - max_rb
    key_distance = np.sqrt(red * red + (green_ch - 255.0) ** 2 + blue * blue)
    luma = red * 0.299 + green_ch * 0.587 + blue * 0.114

    visible = alpha > 6
    near_existing = dilate(visible, args.radius)

    # Only recover hair-like pixels: dark or blue/purple, not green-dominant.
    # The green background is bright and G-dominant, so this avoids pulling it back.
    hair_like = (
        near_existing
        & (alpha < 170)
        & (luma < args.max_luma)
        & (green_ch < args.max_green)
        & (green_excess < args.max_green_excess)
        & ((blue + 12 >= green_ch) | (red + 10 >= green_ch) | (max_rb < 58))
    )

    green_spill_hair = (
        near_existing
        & (alpha < 190)
        & (luma < args.max_luma)
        & (green_ch < args.max_green)
        & (key_distance > 72)
        & ((red < 115) | (blue < 145) | (max_rb < 95))
    )
    if args.allow_green_hair:
        hair_like |= green_spill_hair

    # Keep the supplement local to the upper hair area. This prevents black dress folds
    # and shoes from being affected in a full-body image.
    height = alpha.shape[0]
    y = np.arange(height)[:, None]
    hair_zone = y < int(height * 0.47)
    recover = hair_like & hair_zone

    darkness = np.clip((105.0 - luma) / 90.0, 0.0, 1.0)
    blue_hint = np.clip((blue - green_ch + 28.0) / 60.0, 0.0, 1.0)
    target_alpha = 48.0 + 132.0 * np.maximum(darkness, blue_hint * 0.75)
    new_alpha = alpha.copy()
    new_alpha[recover] = np.maximum(new_alpha[recover], target_alpha[recover])
    new_alpha[new_alpha < 3] = 0
    new_alpha[new_alpha > 252] = 255

    out = rgba.copy()
    # Use source RGB for recovered strands, but clamp green slightly so no green fringe returns.
    recovered_rgb = green.copy()
    if args.unmix_strength > 0:
        a = np.clip(new_alpha[:, :, None] / 255.0, 0.22, 1.0)
        key = np.array([0.0, 255.0, 0.0], dtype=np.float32)
        unmixed = (green - (1.0 - a) * key) / a
        strength = np.clip(args.unmix_strength, 0.0, 1.0)
        recovered_rgb = green * (1.0 - strength) + unmixed * strength
    out[recover, :3] = recovered_rgb[recover]
    recovered_green_excess = out[:, :, 1] - np.maximum(out[:, :, 0], out[:, :, 2])
    cap_mask = recover & (recovered_green_excess > args.green_cap_threshold)
    out[cap_mask, 1] = np.minimum(
        out[cap_mask, 1],
        np.maximum(out[cap_mask, 0], out[cap_mask, 2]) + args.green_cap_margin,
    )
    out[:, :, 3] = new_alpha
    out[out[:, :, 3] <= 1, :3] = 0
    out_u8 = out.round().clip(0, 255).astype(np.uint8)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(out_u8, "RGBA").save(args.output)
    if args.preview:
        make_preview(out_u8, args.preview)

    metrics = {
        "ok": True,
        "green_source": str(args.green_source),
        "rgba": str(args.rgba),
        "output": str(args.output),
        "radius": args.radius,
        "max_luma": args.max_luma,
        "max_green": args.max_green,
        "max_green_excess": args.max_green_excess,
        "allow_green_hair": bool(args.allow_green_hair),
        "unmix_strength": args.unmix_strength,
        "green_cap_margin": args.green_cap_margin,
        "green_cap_threshold": args.green_cap_threshold,
        "recovered_pixels": int(recover.sum()),
        "green_capped_pixels": int(cap_mask.sum()),
        "alpha_delta_sum": int(new_alpha.sum() - alpha.sum()),
    }
    if args.metrics:
        args.metrics.parent.mkdir(parents=True, exist_ok=True)
        args.metrics.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
