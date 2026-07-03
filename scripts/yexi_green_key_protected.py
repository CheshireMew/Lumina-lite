from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Green-screen key with protected dark/blue hair detail and RGB-only despill."
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--preview", type=Path)
    parser.add_argument("--metrics", type=Path)
    parser.add_argument("--feather", type=float, default=0.38)
    parser.add_argument("--green-margin", type=float, default=7.0)
    parser.add_argument("--neighbor-blend", type=float, default=0.55)
    return parser.parse_args()


def smoothstep(x: np.ndarray, edge0: float, edge1: float) -> np.ndarray:
    t = np.clip((x - edge0) / max(edge1 - edge0, 1e-6), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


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


def erode(mask: np.ndarray, iterations: int) -> np.ndarray:
    result = mask.copy()
    for _ in range(max(0, iterations)):
        padded = np.pad(result, 1, mode="constant", constant_values=False)
        result = (
            padded[1:-1, 1:-1]
            & padded[:-2, 1:-1]
            & padded[2:, 1:-1]
            & padded[1:-1, :-2]
            & padded[1:-1, 2:]
            & padded[:-2, :-2]
            & padded[:-2, 2:]
            & padded[2:, :-2]
            & padded[2:, 2:]
        )
    return result


def shifted(arr: np.ndarray, dy: int, dx: int) -> np.ndarray:
    pad_width = [(0, 0)] * arr.ndim
    pad_width[0] = (max(0, dy), max(0, -dy))
    pad_width[1] = (max(0, dx), max(0, -dx))
    padded = np.pad(arr, pad_width, mode="constant", constant_values=0)
    y0 = max(0, -dy)
    x0 = max(0, -dx)
    return padded[y0 : y0 + arr.shape[0], x0 : x0 + arr.shape[1], ...]


def neighbor_average(rgb: np.ndarray, clean: np.ndarray, radius: int = 2) -> tuple[np.ndarray, np.ndarray]:
    total = np.zeros_like(rgb)
    count = np.zeros(clean.shape, dtype=np.float32)
    clean_f = clean.astype(np.float32)
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if dy == 0 and dx == 0:
                continue
            shifted_clean = shifted(clean_f, dy, dx)
            total += shifted(rgb * clean[:, :, None], dy, dx)
            count += shifted_clean
    return total / np.maximum(count[:, :, None], 1.0), count


def make_alpha(rgb: np.ndarray, feather: float) -> np.ndarray:
    red, green, blue = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    max_rb = np.maximum(red, blue)
    green_excess = green - max_rb
    key_distance = np.sqrt(red * red + (green - 255.0) ** 2 + blue * blue)

    pure_green_confidence = smoothstep(green_excess, 55.0, 165.0) * (
        1.0 - smoothstep(key_distance, 42.0, 125.0)
    )
    alpha = 1.0 - pure_green_confidence

    strong_background = (green > 145.0) & (green_excess > 70.0) & (key_distance < 105.0)
    alpha[strong_background] = np.minimum(alpha[strong_background], smoothstep(key_distance[strong_background], 28.0, 95.0))

    # Hair gaps often become dark green after antialiasing. They are still green-screen pixels:
    # red/blue are both very low and green is the only raised channel.
    dark_green_gap = (green > 42.0) & (red < 64.0) & (blue < 72.0) & (green_excess > 16.0)
    alpha[dark_green_gap] = np.minimum(
        alpha[dark_green_gap],
        smoothstep(green_excess[dark_green_gap], 18.0, 42.0) * 0.14,
    )

    # Protect Yexi hair: black/blue/purple details are foreground unless they are near pure green.
    dark_or_blue = ((max_rb < 120.0) & (blue + 12.0 >= green)) | (
        (blue > green - 8.0) & (red < 95.0) & (green < 135.0)
    )
    not_pure_key = (key_distance > 92.0) & ~dark_green_gap
    alpha[dark_or_blue & not_pure_key] = np.maximum(alpha[dark_or_blue & not_pure_key], 0.96)

    alpha[alpha < 0.018] = 0.0
    alpha[alpha > 0.985] = 1.0
    if feather > 0:
        blurred = np.asarray(
            Image.fromarray(np.uint8(np.clip(alpha * 255.0, 0, 255)), "L").filter(
                ImageFilter.GaussianBlur(radius=feather)
            ),
            dtype=np.float32,
        ) / 255.0
        protected = dark_or_blue & not_pure_key
        alpha = np.where(protected, np.maximum(alpha, blurred), blurred)
        alpha[alpha < 0.012] = 0.0
        alpha[alpha > 0.992] = 1.0
    return alpha


def refine_rgb(rgb: np.ndarray, alpha: np.ndarray, green_margin: float, neighbor_blend: float) -> tuple[np.ndarray, dict[str, int]]:
    out = rgb.copy()
    visible = alpha > (4.0 / 255.0)
    solid = alpha > (245.0 / 255.0)
    transition = visible & ~solid
    edge = visible & (dilate(visible, 4) & ~erode(visible, 2))

    original_red, original_green, original_blue = out[:, :, 0], out[:, :, 1], out[:, :, 2]
    original_max_rb = np.maximum(original_red, original_blue)
    original_green_excess = original_green - original_max_rb
    original_key_like = (
        (original_green > 58.0)
        & (original_green_excess > green_margin)
        & (original_red < 150.0)
        & (original_blue < 155.0)
    )

    # Only unmix pixels that actually look like green-screen contamination.
    # Running this on every semi-transparent edge turns natural blue/purple hair edges magenta.
    key = np.array([0.0, 255.0, 0.0], dtype=np.float32)
    semi = transition & (alpha > 0.045) & original_key_like
    if semi.any():
        a = np.clip(alpha[semi, None], 0.08, 1.0)
        unmixed = (out[semi] - (1.0 - a) * key) / a
        out[semi] = out[semi] * 0.35 + unmixed * 0.65

    red, green, blue = out[:, :, 0], out[:, :, 1], out[:, :, 2]
    max_rb = np.maximum(red, blue)
    green_excess = green - max_rb

    strong_green_spill = visible & ((edge & (green > 48.0) & (green_excess > green_margin)) | ((green > 62.0) & (green_excess > green_margin + 5.0)))

    # Hand/skin residue is often yellow-green, not pure green. Keep this red-biased so hair is excluded.
    skin_yellow_spill = (
        edge
        & visible
        & (red > 82.0)
        & (green > blue + 10.0)
        & (green > red - 30.0)
        & (green < red + 58.0)
        & (blue < 150.0)
    )
    spill = strong_green_spill | skin_yellow_spill

    red, green, blue = out[:, :, 0], out[:, :, 1], out[:, :, 2]
    neutral_limit = np.maximum(red, blue) + green_margin
    skin_limit = np.maximum(red - 4.0, blue + 10.0)
    limit = np.where(skin_yellow_spill, np.minimum(neutral_limit, skin_limit), neutral_limit)
    out[:, :, 1] = np.where(spill, np.minimum(green, limit), green)

    clean = visible & ~spill & (alpha > 24.0 / 255.0)
    avg, count = neighbor_average(out, clean, radius=2)
    blend_mask = spill & (count > 0)
    blend = min(1.0, max(0.0, neighbor_blend))
    out[blend_mask] = out[blend_mask] * (1.0 - blend) + avg[blend_mask] * blend

    out[~visible] = 0
    return np.clip(out, 0, 255), {
        "strong_green_spill_pixels": int(strong_green_spill.sum()),
        "skin_yellow_spill_pixels": int(skin_yellow_spill.sum()),
        "total_spill_pixels": int(spill.sum()),
    }


def save_preview(rgba: Image.Image, path: Path) -> None:
    preview = Image.new("RGBA", rgba.size, (22, 26, 34, 255))
    preview.alpha_composite(rgba)
    path.parent.mkdir(parents=True, exist_ok=True)
    preview.save(path, optimize=True)


def main() -> None:
    args = parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)

    source = Image.open(args.input).convert("RGBA")
    source_arr = np.asarray(source, dtype=np.float32)
    rgb = source_arr[:, :, :3]

    alpha = make_alpha(rgb, args.feather)
    refined_rgb, spill_metrics = refine_rgb(rgb, alpha, args.green_margin, args.neighbor_blend)

    rgba = np.dstack([refined_rgb, np.clip(alpha * 255.0, 0, 255)]).astype(np.uint8)
    result = Image.fromarray(rgba, "RGBA")
    result.save(args.output, optimize=True)
    if args.preview:
        save_preview(result, args.preview)

    metrics: dict[str, Any] = {
        "ok": True,
        "input": str(args.input),
        "output": str(args.output),
        "feather": args.feather,
        "green_margin": args.green_margin,
        "neighbor_blend": args.neighbor_blend,
        "visible_pixels": int((rgba[:, :, 3] > 4).sum()),
        "soft_alpha_pixels": int(((rgba[:, :, 3] > 0) & (rgba[:, :, 3] < 255)).sum()),
        **spill_metrics,
    }
    if args.metrics:
        args.metrics.parent.mkdir(parents=True, exist_ok=True)
        args.metrics.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
