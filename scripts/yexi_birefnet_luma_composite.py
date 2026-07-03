from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Cut Yexi with BiRefNet on green image, then recover missed details from white-background luma key."
    )
    parser.add_argument("--green", type=Path, required=True)
    parser.add_argument("--white", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--model", default="ZhengPeng7/BiRefNet-matting")
    parser.add_argument("--size", type=int, default=1024)
    parser.add_argument("--device", default="auto", choices=("auto", "cuda", "cpu"))
    parser.add_argument("--supplement-radius", type=int, default=18)
    parser.add_argument("--final-name", default="正身图（透明背景）_birefnet_luma.png")
    return parser.parse_args()


def image_to_np(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGB")).astype(np.float32)


def save_alpha(alpha: np.ndarray, path: Path) -> None:
    Image.fromarray(np.uint8(np.clip(alpha, 0, 255)), "L").save(path, optimize=True)


def save_rgba(rgb: np.ndarray, alpha: np.ndarray, path: Path) -> None:
    rgba = np.dstack([rgb, alpha]).clip(0, 255).astype(np.uint8)
    rgba[rgba[..., 3] <= 1, :3] = 0
    Image.fromarray(rgba, "RGBA").save(path, optimize=True)


def make_checker(size: tuple[int, int], cell: int = 32) -> Image.Image:
    width, height = size
    yy, xx = np.indices((height, width))
    mask = ((xx // cell + yy // cell) % 2) == 0
    checker = np.zeros((height, width, 4), dtype=np.uint8)
    checker[mask] = (48, 50, 58, 255)
    checker[~mask] = (28, 30, 36, 255)
    return Image.fromarray(checker, "RGBA")


def save_check(rgba_path: Path, path: Path) -> None:
    fg = Image.open(rgba_path).convert("RGBA")
    bg = make_checker(fg.size)
    bg.alpha_composite(fg)
    bg.convert("RGB").save(path, quality=95)


def rounded_to_multiple(value: int, multiple: int) -> int:
    return max(multiple, int(round(value / multiple) * multiple))


def run_birefnet(green_path: Path, model_name: str, size: int, device_arg: str) -> Image.Image:
    import torch
    from torchvision import transforms
    from transformers import AutoModelForImageSegmentation

    device = "cuda" if device_arg == "auto" and torch.cuda.is_available() else device_arg
    if device == "auto":
        device = "cpu"

    model = AutoModelForImageSegmentation.from_pretrained(model_name, trust_remote_code=True)
    model.to(device)
    model.eval()

    image = Image.open(green_path).convert("RGB")
    width, height = image.size
    if size <= 0:
        long_side = max(width, height)
        scale = 1024 / long_side
        model_w = rounded_to_multiple(width * scale, 32)
        model_h = rounded_to_multiple(height * scale, 32)
    else:
        model_w = size
        model_h = size

    transform = transforms.Compose(
        [
            transforms.Resize((model_h, model_w)),
            transforms.ToTensor(),
            transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
        ]
    )
    tensor = transform(image).unsqueeze(0).to(device)
    with torch.no_grad():
        output: Any = model(tensor)

    if isinstance(output, (tuple, list)):
        pred = output[-1]
    elif isinstance(output, dict):
        pred = next(iter(output.values()))
        if isinstance(pred, (tuple, list)):
            pred = pred[-1]
    else:
        pred = output

    while isinstance(pred, (tuple, list)):
        pred = pred[-1]
    if pred.ndim == 4:
        pred = pred[:, 0, :, :]
    pred = pred.sigmoid().detach().float().cpu()[0]
    pred = (pred - pred.min()) / (pred.max() - pred.min() + 1e-6)
    alpha = transforms.ToPILImage()(pred).resize(image.size, Image.Resampling.LANCZOS)
    return alpha


def chroma_despill(rgb: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx_rb = np.maximum(r, b)
    edge = (alpha > 0) & (alpha < 252)
    limit = mx_rb + 4
    out = rgb.copy()
    out[..., 1] = np.where(edge & (g > limit), limit, out[..., 1])
    return out


def dilate(mask: np.ndarray, iterations: int = 1) -> np.ndarray:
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


def green_screen_alpha(green_rgb: np.ndarray) -> np.ndarray:
    r, g, b = green_rgb[..., 0], green_rgb[..., 1], green_rgb[..., 2]
    mx_rb = np.maximum(r, b)
    green_excess = g - mx_rb
    hard_bg = (g > 145) & (green_excess > 55) & (g > r * 1.32) & (g > b * 1.32)
    soft_bg = (g > 105) & (green_excess > 28) & (g > r * 1.12) & (g > b * 1.12)
    bg = hard_bg | (soft_bg & dilate(hard_bg, 2))
    return np.where(bg, 0.0, 255.0).astype(np.float32)


def luma_key_from_white(white_rgb: np.ndarray) -> np.ndarray:
    r, g, b = white_rgb[..., 0], white_rgb[..., 1], white_rgb[..., 2]
    luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
    # Near-white background goes transparent; darker ink/hair strands become opaque.
    alpha = 255.0 * np.clip((245.0 - luminance) / 72.0, 0.0, 1.0)
    saturation_hint = np.max(white_rgb, axis=2) - np.min(white_rgb, axis=2)
    alpha = np.maximum(alpha, 255.0 * np.clip((saturation_hint - 10.0) / 80.0, 0.0, 1.0))
    return alpha


def main() -> None:
    args = parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    originals = args.out_dir / "00_originals"
    steps = args.out_dir / "01_process"
    finals = args.out_dir / "02_final"
    for directory in (originals, steps, finals):
        directory.mkdir(parents=True, exist_ok=True)

    green_copy = originals / args.green.name
    white_copy = originals / args.white.name
    shutil.copy2(args.green, green_copy)
    shutil.copy2(args.white, white_copy)

    green_img = Image.open(args.green).convert("RGB")
    white_img = Image.open(args.white).convert("RGB")
    if green_img.size != white_img.size:
        white_img = white_img.resize(green_img.size, Image.Resampling.LANCZOS)
        white_img.save(steps / "white_resized_to_green.png", optimize=True)

    green_rgb = np.asarray(green_img).astype(np.float32)
    white_rgb = np.asarray(white_img).astype(np.float32)

    biref_alpha_img = run_birefnet(args.green, args.model, args.size, args.device)
    biref_alpha = np.asarray(biref_alpha_img).astype(np.float32)
    biref_alpha = np.asarray(
        Image.fromarray(np.uint8(biref_alpha), "L").filter(ImageFilter.MedianFilter(size=3))
    ).astype(np.float32)
    save_alpha(biref_alpha, steps / "10_birefnet_alpha.png")

    biref_rgb = chroma_despill(green_rgb, biref_alpha)
    save_rgba(biref_rgb, biref_alpha, steps / "11_birefnet_rgba.png")
    save_check(steps / "11_birefnet_rgba.png", steps / "12_birefnet_check.png")

    luma_alpha = luma_key_from_white(white_rgb)
    save_alpha(luma_alpha, steps / "20_luma_alpha_from_white.png")
    save_rgba(white_rgb, luma_alpha, steps / "21_luma_rgba_from_white.png")
    save_check(steps / "21_luma_rgba_from_white.png", steps / "22_luma_check.png")

    green_alpha = green_screen_alpha(green_rgb)
    save_alpha(green_alpha, steps / "23_green_chroma_alpha_reference.png")

    # Supplement only near the BiRefNet subject edge. The white-background image can differ
    # slightly from the green image, so luma must not add a second offset body silhouette.
    near_subject = dilate(biref_alpha > 8, args.supplement_radius) & (biref_alpha < 245)
    green_has_ink = green_alpha > 1
    luma_has_detail = luma_alpha > 36
    candidate = near_subject & green_has_ink & luma_has_detail
    missing_detail = np.where(candidate, np.maximum(luma_alpha, green_alpha) - biref_alpha, 0)
    missing_detail = np.clip(missing_detail, 0, 255)
    missing_detail = np.asarray(
        Image.fromarray(np.uint8(missing_detail), "L").filter(ImageFilter.MedianFilter(size=3))
    ).astype(np.float32)
    save_alpha(missing_detail, steps / "30_luma_detail_supplement_alpha.png")

    final_alpha = np.maximum(biref_alpha, missing_detail)
    final_alpha = np.asarray(
        Image.fromarray(np.uint8(final_alpha), "L").filter(ImageFilter.MedianFilter(size=3))
    ).astype(np.float32)
    save_alpha(final_alpha, steps / "40_final_alpha_merged.png")

    # Final RGB always comes from the green source after despill. The white image contributes alpha
    # only; using its RGB would introduce visible ghosts when the two generated sources differ.
    final_rgb = chroma_despill(green_rgb, final_alpha)
    final_path = finals / args.final_name
    save_rgba(final_rgb, final_alpha, final_path)
    check_path = finals / "正身图（透明背景）_birefnet_luma_检查图.png"
    save_check(final_path, check_path)

    metrics = {
        "green_source": str(args.green),
        "white_source": str(args.white),
        "model": args.model,
        "output": str(final_path),
        "check": str(check_path),
        "size": list(green_img.size),
        "biref_alpha_pixels": int((biref_alpha > 1).sum()),
        "luma_alpha_pixels": int((luma_alpha > 1).sum()),
        "supplement_pixels": int((missing_detail > 1).sum()),
        "final_alpha_pixels": int((final_alpha > 1).sum()),
        "visible_green_like_pixels": int(
            (
                (final_alpha > 32)
                & (final_rgb[..., 1] > 120)
                & ((final_rgb[..., 1] - np.maximum(final_rgb[..., 0], final_rgb[..., 2])) > 45)
            ).sum()
        ),
    }
    (args.out_dir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
