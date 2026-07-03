from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Cut out Yexi from green-screen image, then finalize edges and optional hair recovery."
    )
    parser.add_argument("--base-rgba", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--green-source", type=Path)
    parser.add_argument("--preview", type=Path)
    parser.add_argument("--metrics", type=Path)
    parser.add_argument("--feather-radius", type=float, default=0.42)
    parser.add_argument("--skip-hair-restore", action="store_true")
    parser.add_argument("--hair-radius", type=int, default=28)
    parser.add_argument("--hair-max-luma", type=float, default=142.0)
    parser.add_argument("--hair-max-green", type=float, default=210.0)
    parser.add_argument("--hair-max-green-excess", type=float, default=80.0)
    parser.add_argument("--hair-unmix-strength", type=float, default=0.22)
    parser.add_argument("--hair-green-cap-threshold", type=float, default=22.0)
    parser.add_argument("--hair-green-cap-margin", type=float, default=22.0)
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


def clean_green_matte(rgb: np.ndarray) -> tuple[np.ndarray, dict[str, Any]]:
    height, width = rgb.shape[:2]
    red, green, blue = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]

    corners = np.concatenate(
        [
            rgb[:80, :80].reshape(-1, 3),
            rgb[:80, -80:].reshape(-1, 3),
            rgb[-80:, :80].reshape(-1, 3),
            rgb[-80:, -80:].reshape(-1, 3),
        ],
        axis=0,
    )
    key = np.median(corners, axis=0).astype(np.float32)
    key_red, key_green, key_blue = key

    max_rb = np.maximum(red, blue)
    luma = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    sat_green = (green - max_rb) / np.maximum(green, 1)
    excess = green - max_rb
    key_excess = key_green - max(key_red, key_blue)

    matte_excess = np.clip((excess - 0.5) / max(key_excess - 0.5, 1.0), 0, 1)
    matte_sat = np.clip((sat_green - 0.02) / 0.78, 0, 1)
    matte = np.maximum(matte_excess * 0.88, matte_sat * 0.72)

    skin_core = (red > 105) & (red > green + 4) & (green > blue + 6) & (blue > 35) & (luma > 85)
    white_core = (
        (red > 178)
        & (green > 168)
        & (blue > 160)
        & (np.abs(red - green) < 48)
        & (np.abs(green - blue) < 55)
        & (excess < 22)
    )
    dark_line = (luma < 42) & ~((green > red + 18) & (green > blue + 12))
    blue_purple_hair = (blue > red + 5) & (blue >= green - 8) & (luma < 125)
    foreground_protect = skin_core | white_core | dark_line | blue_purple_hair
    matte[foreground_protect] = np.minimum(matte[foreground_protect], 0.02)

    pure_green = (green > 95) & (excess > 30) & (green > red * 1.15) & (green > blue * 1.10)
    dark_green_hole = (
        (green > 38)
        & (excess > 15)
        & (red < 92)
        & (blue < 100)
        & (green > red * 1.14)
        & (green > blue * 1.08)
        & ~blue_purple_hair
    )
    matte[pure_green | dark_green_hole] = 1.0

    uncertain = (matte > 0.02) & (matte < 0.98)
    matte_img = Image.fromarray((matte * 255).round().clip(0, 255).astype(np.uint8), "L")
    matte_blur = np.asarray(matte_img.filter(ImageFilter.GaussianBlur(radius=0.45)), dtype=np.float32) / 255.0
    matte[uncertain] = matte[uncertain] * 0.45 + matte_blur[uncertain] * 0.55
    matte[foreground_protect] = np.minimum(matte[foreground_protect], 0.015)
    matte[pure_green | dark_green_hole] = 1.0
    matte = np.clip(matte, 0, 1)

    alpha = (1.0 - matte) * 255.0
    alpha[alpha < 2] = 0
    alpha[alpha > 253] = 255
    alpha_f = alpha / 255.0

    foreground = rgb.copy()
    edge = (alpha_f > 0.025) & (alpha_f < 0.995)
    for channel_index, key_channel in enumerate(key):
        channel = foreground[:, :, channel_index]
        channel[edge] = np.clip(
            (channel[edge] - key_channel * (1 - alpha_f[edge])) / np.maximum(alpha_f[edge], 1e-3),
            0,
            255,
        )
        foreground[:, :, channel_index] = channel

    red2, green2, blue2 = foreground[:, :, 0], foreground[:, :, 1], foreground[:, :, 2]
    skin_edge = (
        (alpha_f > 0.05)
        & (red > 80)
        & (green > 55)
        & (blue > 28)
        & (red > blue + 5)
        & (green > blue + 5)
        & ((green2 > red2 - 12) | (green > red - 18))
        & ~blue_purple_hair
    )
    if skin_edge.any():
        rr = np.maximum(red2[skin_edge], green2[skin_edge] + 8)
        gg = np.minimum(green2[skin_edge], rr - 12)
        bb = np.minimum(blue2[skin_edge], gg - 8)
        bb = np.maximum(bb, 48)
        foreground[skin_edge] = np.stack([rr, gg, bb], axis=1)

    red3, green3, blue3 = foreground[:, :, 0], foreground[:, :, 1], foreground[:, :, 2]
    max_rb3 = np.maximum(red3, blue3)
    dark_green = (
        (alpha_f > 0.02)
        & (alpha_f < 0.995)
        & (green3 > max_rb3 + 4)
        & (red3 < 150)
        & (blue3 < 180)
    )
    foreground[:, :, 1][dark_green] = np.minimum(
        green3[dark_green],
        max_rb3[dark_green] * 1.01 + 2,
    )

    foreground[alpha_f <= 0.01] = 0
    rgba = np.dstack([foreground, alpha]).round().clip(0, 255).astype(np.uint8)
    strong_green = (
        (alpha > 0)
        & (foreground[:, :, 1] > foreground[:, :, 0] + 12)
        & (foreground[:, :, 1] > foreground[:, :, 2] + 8)
        & (foreground[:, :, 1] > 30)
    )
    return rgba, {
        "clean_key_rgb": [float(value) for value in key.round(1)],
        "clean_transparent_pixels": int((alpha <= 2).sum()),
        "clean_semi_pixels": int(((alpha > 2) & (alpha < 253)).sum()),
        "clean_strong_green_after": int(strong_green.sum()),
        "clean_uncertain_pixels": int(uncertain.sum()),
        "clean_skin_edge_pixels": int(skin_edge.sum()),
        "clean_dark_green_pixels": int(dark_green.sum()),
        "width": int(width),
        "height": int(height),
    }


def feather04(rgba: np.ndarray, feather_radius: float) -> tuple[np.ndarray, dict[str, int]]:
    fg = rgba[:, :, :3].copy()
    alpha = rgba[:, :, 3].copy()
    height, width = alpha.shape

    alpha_img = Image.fromarray(alpha.round().clip(0, 255).astype(np.uint8), "L")
    max3 = np.asarray(alpha_img.filter(ImageFilter.MaxFilter(3)), dtype=np.float32)
    min3 = np.asarray(alpha_img.filter(ImageFilter.MinFilter(3)), dtype=np.float32)
    edge = (max3 - min3) > 8

    blurred = np.asarray(
        alpha_img.filter(ImageFilter.GaussianBlur(radius=feather_radius)), dtype=np.float32
    )
    new_alpha = alpha.copy()
    new_alpha[edge] = alpha[edge] * 0.35 + blurred[edge] * 0.65
    new_alpha[new_alpha < 3] = 0
    new_alpha[new_alpha > 252] = 255

    alpha_f = new_alpha / 255.0
    solid = new_alpha > 245
    edge_target = edge & (new_alpha > 0) & (new_alpha < 245)
    filled = fg.copy()
    known = solid.copy()
    for _ in range(5):
        target = edge_target & ~known
        if not target.any():
            break
        acc = np.zeros_like(filled)
        count = np.zeros((height, width), dtype=np.float32)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)):
            shifted_known = np.zeros_like(known)
            shifted_rgb = np.zeros_like(filled)
            ys = slice(max(0, dy), height + min(0, dy))
            xs = slice(max(0, dx), width + min(0, dx))
            ys2 = slice(max(0, -dy), height + min(0, -dy))
            xs2 = slice(max(0, -dx), width + min(0, -dx))
            shifted_known[ys, xs] = known[ys2, xs2]
            shifted_rgb[ys, xs] = filled[ys2, xs2]
            mask = target & shifted_known
            acc[mask] += shifted_rgb[mask]
            count[mask] += 1
        fill = target & (count > 0)
        filled[fill] = acc[fill] / count[fill, None]
        known[fill] = True

    blend = np.clip((245 - new_alpha) / 230, 0, 0.38)
    fg[edge_target] = fg[edge_target] * (1 - blend[edge_target, None]) + filled[edge_target] * blend[
        edge_target, None
    ]
    fg[alpha_f <= 0.01] = 0
    out = np.dstack([fg, new_alpha]).round().clip(0, 255).astype(np.uint8)
    return out, {
        "edge_pixels": int(edge.sum()),
        "semi_before": int(((alpha > 2) & (alpha < 253)).sum()),
        "semi_after": int(((new_alpha > 2) & (new_alpha < 253)).sum()),
        "alpha_delta_sum": int(new_alpha.sum() - alpha.sum()),
    }


def restore_hair(
    rgba_u8: np.ndarray,
    green_rgb: np.ndarray,
    *,
    radius: int,
    max_luma: float,
    max_green: float,
    max_green_excess: float,
    unmix_strength: float,
    green_cap_threshold: float,
    green_cap_margin: float,
) -> tuple[np.ndarray, dict[str, int]]:
    rgba = rgba_u8.astype(np.float32)
    source = green_rgb.astype(np.float32)
    alpha = rgba[:, :, 3]
    red, green, blue = source[:, :, 0], source[:, :, 1], source[:, :, 2]
    max_rb = np.maximum(red, blue)
    green_excess = green - max_rb
    key_distance = np.sqrt(red * red + (green - 255.0) ** 2 + blue * blue)
    luma = red * 0.299 + green * 0.587 + blue * 0.114

    visible = alpha > 6
    near_existing = dilate(visible, radius)
    hair_like = (
        near_existing
        & (alpha < 170)
        & (luma < max_luma)
        & (green < max_green)
        & (green_excess < max_green_excess)
        & ((blue + 12 >= green) | (red + 10 >= green) | (max_rb < 58))
    )
    green_spill_hair = (
        near_existing
        & (alpha < 190)
        & (luma < max_luma)
        & (green < max_green)
        & (key_distance > 72)
        & ((red < 115) | (blue < 145) | (max_rb < 95))
    )
    hair_like |= green_spill_hair

    height = alpha.shape[0]
    recover = hair_like & (np.arange(height)[:, None] < int(height * 0.47))
    darkness = np.clip((105.0 - luma) / 90.0, 0.0, 1.0)
    blue_hint = np.clip((blue - green + 28.0) / 60.0, 0.0, 1.0)
    target_alpha = 48.0 + 132.0 * np.maximum(darkness, blue_hint * 0.75)

    out = rgba.copy()
    new_alpha = alpha.copy()
    new_alpha[recover] = np.maximum(new_alpha[recover], target_alpha[recover])
    new_alpha[new_alpha < 3] = 0
    new_alpha[new_alpha > 252] = 255

    recovered_rgb = source.copy()
    if unmix_strength > 0:
        alpha_safe = np.clip(new_alpha[:, :, None] / 255.0, 0.22, 1.0)
        key = np.array([0.0, 255.0, 0.0], dtype=np.float32)
        unmixed = (source - (1.0 - alpha_safe) * key) / alpha_safe
        recovered_rgb = source * (1.0 - unmix_strength) + unmixed * unmix_strength
    out[recover, :3] = recovered_rgb[recover]

    recovered_green_excess = out[:, :, 1] - np.maximum(out[:, :, 0], out[:, :, 2])
    cap_mask = recover & (recovered_green_excess > green_cap_threshold)
    out[cap_mask, 1] = np.minimum(
        out[cap_mask, 1],
        np.maximum(out[cap_mask, 0], out[cap_mask, 2]) + green_cap_margin,
    )
    out[:, :, 3] = new_alpha
    out[out[:, :, 3] <= 1, :3] = 0
    return out.round().clip(0, 255).astype(np.uint8), {
        "hair_recovered_pixels": int(recover.sum()),
        "hair_green_capped_pixels": int(cap_mask.sum()),
        "hair_alpha_delta_sum": int(new_alpha.sum() - alpha.sum()),
    }


def save_preview(rgba_u8: np.ndarray, path: Path) -> None:
    fg = rgba_u8[:, :, :3].astype(np.float32)
    alpha = rgba_u8[:, :, 3].astype(np.float32) / 255.0
    bg = np.array([24.0, 32.0, 43.0], dtype=np.float32)
    comp = (fg * alpha[:, :, None] + bg * (1.0 - alpha[:, :, None])).round().clip(0, 255).astype(
        np.uint8
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(comp, "RGB").save(path)


def main() -> None:
    args = parse_args()
    if args.base_rgba:
        rgba = np.asarray(Image.open(args.base_rgba).convert("RGBA"), dtype=np.float32)
        metrics: dict[str, Any] = {"mode": "base_rgba"}
    else:
        if not args.green_source:
            raise SystemExit("either --green-source or --base-rgba is required")
        green_for_matte = np.asarray(Image.open(args.green_source).convert("RGB"), dtype=np.float32)
        clean_rgba, metrics = clean_green_matte(green_for_matte)
        metrics["mode"] = "green_source"
        rgba = clean_rgba.astype(np.float32)

    result, feather_metrics = feather04(rgba, args.feather_radius)
    metrics.update(feather_metrics)

    if not args.skip_hair_restore and args.green_source:
        green = np.asarray(Image.open(args.green_source).convert("RGB"), dtype=np.float32)
        if green.shape[:2] != result.shape[:2]:
            raise ValueError(f"size mismatch: green={green.shape[:2]} rgba={result.shape[:2]}")
        result, hair_metrics = restore_hair(
            result,
            green,
            radius=args.hair_radius,
            max_luma=args.hair_max_luma,
            max_green=args.hair_max_green,
            max_green_excess=args.hair_max_green_excess,
            unmix_strength=args.hair_unmix_strength,
            green_cap_threshold=args.hair_green_cap_threshold,
            green_cap_margin=args.hair_green_cap_margin,
        )
        metrics.update(hair_metrics)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(result, "RGBA").save(args.output)
    if args.preview:
        save_preview(result, args.preview)

    summary: dict[str, Any] = {
        "ok": True,
        "base_rgba": str(args.base_rgba) if args.base_rgba else "",
        "green_source": str(args.green_source) if args.green_source else "",
        "output": str(args.output),
        "feather_radius": args.feather_radius,
        "hair_restore": bool(args.green_source and not args.skip_hair_restore),
        **metrics,
    }
    if args.metrics:
        args.metrics.parent.mkdir(parents=True, exist_ok=True)
        args.metrics.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
