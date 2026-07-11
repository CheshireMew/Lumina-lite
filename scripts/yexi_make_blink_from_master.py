from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create a short Yexi blink motion from a transparent master.")
    parser.add_argument("--master-rgba", type=Path, required=True)
    parser.add_argument("--out-root", type=Path, default=Path("work/yexi-animation/v5/blink-from-green-master"))
    parser.add_argument("--fps", type=int, default=12)
    parser.add_argument("--clear-output", action="store_true")
    return parser.parse_args()


def dilate(mask: np.ndarray, iterations: int) -> np.ndarray:
    result = mask.copy()
    for _ in range(iterations):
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


def bilinear_sample(premul: np.ndarray, alpha: np.ndarray, x_src: np.ndarray, y_src: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    height, width = alpha.shape
    x_src = np.clip(x_src, 0, width - 1)
    y_src = np.clip(y_src, 0, height - 1)
    x0 = np.floor(x_src).astype(np.int32)
    y0 = np.floor(y_src).astype(np.int32)
    x1 = np.clip(x0 + 1, 0, width - 1)
    y1 = np.clip(y0 + 1, 0, height - 1)
    wx = x_src - x0
    wy = y_src - y0
    wa = (1 - wx) * (1 - wy)
    wb = wx * (1 - wy)
    wc = (1 - wx) * wy
    wd = wx * wy
    sampled_alpha = alpha[y0, x0] * wa + alpha[y0, x1] * wb + alpha[y1, x0] * wc + alpha[y1, x1] * wd
    sampled_premul = (
        premul[y0, x0] * wa[:, :, None]
        + premul[y0, x1] * wb[:, :, None]
        + premul[y1, x0] * wc[:, :, None]
        + premul[y1, x1] * wd[:, :, None]
    )
    return sampled_premul, sampled_alpha


def subtle_breathe(master: Image.Image, amount: float) -> Image.Image:
    rgba = np.array(master.convert("RGBA")).astype(np.float32)
    alpha = rgba[:, :, 3] / 255.0
    premul = rgba[:, :, :3] * alpha[:, :, None]
    height, width = alpha.shape
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    y_norm = yy / max(1, height - 1)
    x_norm = (xx - width * 0.5) / max(1, width * 0.5)
    visible = alpha > 0.05
    edge = dilate(visible, 2) & ~visible
    hair_weight = np.clip((0.58 - y_norm) / 0.58, 0, 1) * np.clip(np.abs(x_norm), 0, 1)
    y_src = yy + amount * np.clip((1 - y_norm) ** 1.25, 0, 1)
    x_src = xx - math.sin(amount * 0.7) * 0.7 * hair_weight * (1.0 + edge.astype(np.float32) * 0.3)
    sampled_premul, sampled_alpha = bilinear_sample(premul, alpha, x_src, y_src)
    out = np.zeros((height, width, 4), dtype=np.uint8)
    mask = sampled_alpha > 0.004
    rgb = np.zeros_like(sampled_premul)
    rgb[mask] = sampled_premul[mask] / sampled_alpha[mask, None]
    out[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)
    out[:, :, 3] = np.clip(sampled_alpha * 255, 0, 255).astype(np.uint8)
    out[out[:, :, 3] == 0, :3] = 0
    return Image.fromarray(out, "RGBA")


def sample_skin(frame: Image.Image) -> tuple[int, int, int]:
    arr = np.array(frame.convert("RGBA"))
    patches = [
        arr[520:585, 300:405, :],
        arr[520:585, 615:720, :],
        arr[455:520, 455:565, :],
    ]
    pixels = np.concatenate([patch.reshape(-1, 4) for patch in patches], axis=0)
    valid = pixels[:, 3] > 200
    rgb = pixels[valid, :3]
    if len(rgb) == 0:
        return 250, 218, 205
    bright_skin = rgb[(rgb[:, 0] > 190) & (rgb[:, 1] > 135) & (rgb[:, 2] > 120)]
    if len(bright_skin) == 0:
        bright_skin = rgb
    color = np.median(bright_skin, axis=0)
    return tuple(int(x) for x in color)


def curved_points(left: float, top: float, right: float, bottom: float, curve: float = 0.0) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    width = right - left
    height = bottom - top
    for i in range(30):
        t = i / 29
        x = left + width * t
        y = top + height * (0.58 + curve * (t - 0.5) ** 2 - 0.10 * math.sin(math.pi * t))
        points.append((x, y))
    return points


def draw_blink_eye(
    frame: Image.Image,
    bbox: tuple[int, int, int, int],
    close: float,
    skin: tuple[int, int, int],
) -> None:
    if close <= 0.01:
        return
    left, top, right, bottom = bbox
    width = right - left
    height = bottom - top
    patch_h = height * min(1.0, 0.18 + 0.92 * close)
    patch_bottom = top + patch_h

    mask = Image.new("L", frame.size, 0)
    draw_mask = ImageDraw.Draw(mask)
    pad_x = width * 0.09
    eye_poly = [
        (left + pad_x, top + height * 0.05),
        (right - pad_x, top + height * 0.03),
        (right + width * 0.02, min(bottom + height * 0.08, patch_bottom + height * 0.18)),
        (left - width * 0.02, min(bottom + height * 0.10, patch_bottom + height * 0.20)),
    ]
    draw_mask.polygon(eye_poly, fill=255)
    draw_mask.rectangle((left - 2, top - 2, right + 2, patch_bottom), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(radius=1.3))

    overlay = Image.new("RGBA", frame.size, skin + (0,))
    overlay_arr = np.array(overlay)
    mask_arr = np.array(mask)
    overlay_arr[:, :, 3] = np.clip(mask_arr * min(1.0, 0.45 + close * 0.55), 0, 255).astype(np.uint8)
    frame.alpha_composite(Image.fromarray(overlay_arr, "RGBA"))

    draw = ImageDraw.Draw(frame)
    lid_y_top = top + height * (0.32 + 0.35 * close)
    lid_y_bottom = top + height * (0.64 + 0.14 * close)
    line = curved_points(left + width * 0.08, lid_y_top, right - width * 0.08, lid_y_bottom, curve=0.32)
    dark = (48, 24, 25, int(180 + 60 * close))
    draw.line(line, fill=dark, width=max(3, round(3 + close * 3)), joint="curve")
    if close > 0.7:
        lash_left = line[2]
        lash_right = line[-3]
        draw.line([lash_left, (lash_left[0] - width * 0.07, lash_left[1] + height * 0.07)], fill=dark, width=3)
        draw.line([lash_right, (lash_right[0] + width * 0.07, lash_right[1] + height * 0.06)], fill=dark, width=3)


def make_blink_frames(master: Image.Image) -> list[Image.Image]:
    close_values = [0.0, 0.45, 1.0, 0.82, 0.32, 0.0]
    breathe_values = [0.0, -0.35, -0.7, -0.55, -0.25, 0.0]
    skin = sample_skin(master)
    # Coordinates are tied to the generated green-screen master canvas.
    left_eye = (345, 360, 485, 485)
    right_eye = (535, 360, 675, 485)
    frames: list[Image.Image] = []
    for close, breathe in zip(close_values, breathe_values, strict=False):
        frame = subtle_breathe(master, breathe)
        draw_blink_eye(frame, left_eye, close, skin)
        draw_blink_eye(frame, right_eye, close, skin)
        frames.append(frame)
    return frames


def checker(size: tuple[int, int]) -> Image.Image:
    image = Image.new("RGBA", size, (238, 238, 238, 255))
    draw = ImageDraw.Draw(image)
    step = 32
    for y in range(0, size[1], step):
        for x in range(0, size[0], step):
            if ((x // step) + (y // step)) % 2 == 0:
                draw.rectangle((x, y, x + step - 1, y + step - 1), fill=(205, 205, 205, 255))
    return image


def composite(frame: Image.Image, background: tuple[int, int, int] | None) -> Image.Image:
    base = checker(frame.size) if background is None else Image.new("RGBA", frame.size, background + (255,))
    base.alpha_composite(frame)
    return base.convert("RGB")


def save_contact_sheet(frames: list[Image.Image], output: Path) -> None:
    backgrounds = [("checker", None), ("black", (0, 0, 0)), ("white", (255, 255, 255)), ("magenta", (255, 0, 255))]
    scale = min(1.0, 380 / max(frames[0].height, 1))
    cell_w = max(1, round(frames[0].width * scale))
    cell_h = max(1, round(frames[0].height * scale))
    label_h = 28
    sheet = Image.new("RGB", (cell_w * len(frames), (cell_h + label_h) * len(backgrounds)), (20, 20, 20))
    draw = ImageDraw.Draw(sheet)
    for row, (name, background) in enumerate(backgrounds):
        y0 = row * (cell_h + label_h)
        draw.text((8, y0 + 7), name, fill=(255, 255, 255))
        for column, frame in enumerate(frames):
            preview = composite(frame, background).resize((cell_w, cell_h), Image.Resampling.LANCZOS)
            x = column * cell_w
            y = y0 + label_h
            sheet.paste(preview, (x, y))
            draw.rectangle((x, y, x + cell_w - 1, y + cell_h - 1), outline=(60, 60, 60))
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output)


def save_preview(frames: list[Image.Image], output_dir: Path, fps: int) -> None:
    preview_frames = [composite(frame, None) for frame in frames]
    duration = max(20, math.floor(1000 / max(1, fps)))
    output_dir.mkdir(parents=True, exist_ok=True)
    preview_frames[0].save(
        output_dir / "preview.webp",
        save_all=True,
        append_images=preview_frames[1:],
        duration=duration,
        loop=0,
        lossless=True,
        quality=100,
        method=6,
    )
    preview_frames[0].save(
        output_dir / "preview.gif",
        save_all=True,
        append_images=preview_frames[1:],
        duration=duration,
        loop=0,
        optimize=False,
    )


def frame_metrics(frames: list[Image.Image]) -> list[dict[str, object]]:
    metrics: list[dict[str, object]] = []
    for index, frame in enumerate(frames):
        arr = np.array(frame.convert("RGBA"))
        alpha = arr[:, :, 3]
        ys, xs = np.where(alpha > 8)
        bbox = [int(xs.min()), int(ys.min()), int(xs.max() + 1), int(ys.max() + 1)] if len(xs) else None
        metrics.append(
            {
                "index": index,
                "bbox": bbox,
                "visible_pixels": int((alpha > 8).sum()),
                "soft_alpha_pixels": int(((alpha > 0) & (alpha < 255)).sum()),
                "transparent_rgb_residue_pixels": int(
                    ((alpha == 0) & np.any(arr[:, :, :3] != 0, axis=2)).sum()
                ),
            }
        )
    return metrics


def main() -> None:
    args = parse_args()
    if args.clear_output and args.out_root.exists():
        for child in args.out_root.rglob("*"):
            if child.is_file():
                child.unlink()
    frames_dir = args.out_root / "frames" / "blink"
    qa_dir = args.out_root / "qa" / "blink"
    frames_dir.mkdir(parents=True, exist_ok=True)
    master = Image.open(args.master_rgba).convert("RGBA")
    frames = make_blink_frames(master)
    for index, frame in enumerate(frames):
        frame.save(frames_dir / f"frame_{index:04d}.png", optimize=True)
    save_contact_sheet(frames, qa_dir / "contact_sheet.png")
    save_preview(frames, qa_dir, args.fps)
    (qa_dir / "metrics.json").write_text(
        json.dumps({"master": str(args.master_rgba), "frames": frame_metrics(frames)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"frames": str(frames_dir.resolve()), "qa": str(qa_dir.resolve())}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
