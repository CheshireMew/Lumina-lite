from __future__ import annotations

import argparse
import json
import math
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create locked-proportion Yexi idle frames from the front reference."
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help="Front reference image. Required when --master-rgba is not provided.",
    )
    parser.add_argument(
        "--master-rgba",
        type=Path,
        default=None,
        help="Use an already extracted transparent master instead of matting --source.",
    )
    parser.add_argument("--out-root", type=Path, default=Path("work/yexi-animation/v3"))
    parser.add_argument("--frames", type=int, default=12)
    parser.add_argument("--fps", type=int, default=12)
    parser.add_argument("--clear-output", action="store_true")
    return parser.parse_args()


def smoothstep(x: np.ndarray, edge0: float, edge1: float) -> np.ndarray:
    t = np.clip((x - edge0) / max(1e-6, edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def dilate(mask: np.ndarray, iterations: int = 1) -> np.ndarray:
    result = mask.copy()
    for _ in range(iterations):
        padded = np.pad(result, 1, mode="constant", constant_values=False)
        result = (
            padded[:-2, 1:-1]
            | padded[2:, 1:-1]
            | padded[1:-1, :-2]
            | padded[1:-1, 2:]
            | padded[:-2, :-2]
            | padded[:-2, 2:]
            | padded[2:, :-2]
            | padded[2:, 2:]
            | padded[1:-1, 1:-1]
        )
    return result


def erode(mask: np.ndarray, iterations: int = 1) -> np.ndarray:
    result = mask.copy()
    for _ in range(iterations):
        padded = np.pad(result, 1, mode="constant", constant_values=False)
        result = (
            padded[:-2, 1:-1]
            & padded[2:, 1:-1]
            & padded[1:-1, :-2]
            & padded[1:-1, 2:]
            & padded[:-2, :-2]
            & padded[:-2, 2:]
            & padded[2:, :-2]
            & padded[2:, 2:]
            & padded[1:-1, 1:-1]
        )
    return result


def connected_background(candidate: np.ndarray) -> np.ndarray:
    height, width = candidate.shape
    visited = np.zeros_like(candidate, dtype=bool)
    queue: deque[tuple[int, int]] = deque()

    for x in range(width):
        for y in (0, height - 1):
            if candidate[y, x] and not visited[y, x]:
                visited[y, x] = True
                queue.append((x, y))
    for y in range(height):
        for x in (0, width - 1):
            if candidate[y, x] and not visited[y, x]:
                visited[y, x] = True
                queue.append((x, y))

    while queue:
        x, y = queue.popleft()
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < width and 0 <= ny < height and candidate[ny, nx] and not visited[ny, nx]:
                visited[ny, nx] = True
                queue.append((nx, ny))
    return visited


def estimate_background(rgb: np.ndarray) -> np.ndarray:
    border = np.concatenate(
        [
            rgb[:12, :, :].reshape(-1, 3),
            rgb[-12:, :, :].reshape(-1, 3),
            rgb[:, :12, :].reshape(-1, 3),
            rgb[:, -12:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    return np.median(border, axis=0).astype(np.float32)


def matte_white_background(image: Image.Image) -> tuple[Image.Image, dict[str, object]]:
    rgba = image.convert("RGBA")
    arr = np.array(rgba).astype(np.float32)
    rgb = arr[:, :, :3]
    bg = estimate_background(rgb)
    distance = np.sqrt(np.sum((rgb - bg) ** 2, axis=2))
    brightness = rgb.mean(axis=2)
    saturation = rgb.max(axis=2) - rgb.min(axis=2)

    bg_candidate = (distance < 62) & (brightness > 176) & (saturation < 46)
    bg_connected = connected_background(bg_candidate)

    alpha = np.ones(distance.shape, dtype=np.float32)
    alpha[bg_connected] = smoothstep(distance[bg_connected], 9, 56)

    # Interior whites such as ear fur and lace are not border-connected, so they stay opaque.
    # Border-connected white pixels remain soft alpha to avoid the hard white halo.
    alpha = np.where(~bg_connected, 1.0, alpha)
    alpha[alpha < 0.025] = 0.0

    unmix = (alpha > 0.04) & (alpha < 0.98)
    if unmix.any():
        a = alpha[:, :, None]
        rgb[unmix] = (rgb[unmix] - (1.0 - a[unmix]) * bg) / np.maximum(a[unmix], 0.04)

    out = np.zeros_like(arr, dtype=np.uint8)
    out[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)
    out[:, :, 3] = np.clip(alpha * 255, 0, 255).astype(np.uint8)
    out[out[:, :, 3] == 0, :3] = 0

    ys, xs = np.where(out[:, :, 3] > 8)
    if len(xs) == 0:
        raise SystemExit("failed to find foreground")
    pad = 28
    left = max(0, int(xs.min()) - pad)
    top = max(0, int(ys.min()) - pad)
    right = min(out.shape[1], int(xs.max()) + 1 + pad)
    bottom = min(out.shape[0], int(ys.max()) + 1 + pad)
    cropped = Image.fromarray(out[top:bottom, left:right], mode="RGBA")
    metrics = {
        "background_rgb": [float(x) for x in bg],
        "crop_box": [left, top, right, bottom],
        "visible_pixels": int((out[:, :, 3] > 8).sum()),
        "soft_alpha_pixels": int(((out[:, :, 3] > 0) & (out[:, :, 3] < 255)).sum()),
        "transparent_rgb_residue_pixels": int(
            ((out[:, :, 3] == 0) & np.any(out[:, :, :3] != 0, axis=2)).sum()
        ),
    }
    return cropped, metrics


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

    sampled_alpha = (
        alpha[y0, x0] * wa
        + alpha[y0, x1] * wb
        + alpha[y1, x0] * wc
        + alpha[y1, x1] * wd
    )
    sampled_premul = (
        premul[y0, x0] * wa[:, :, None]
        + premul[y0, x1] * wb[:, :, None]
        + premul[y1, x0] * wc[:, :, None]
        + premul[y1, x1] * wd[:, :, None]
    )
    return sampled_premul, sampled_alpha


def make_idle_frames(master: Image.Image, frame_count: int) -> list[Image.Image]:
    rgba = np.array(master.convert("RGBA")).astype(np.float32)
    alpha = rgba[:, :, 3] / 255.0
    premul = rgba[:, :, :3] * alpha[:, :, None]
    height, width = alpha.shape
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    y_norm = yy / max(1, height - 1)
    x_norm = (xx - width * 0.5) / max(1, width * 0.5)

    visible = alpha > 0.05
    edge = dilate(visible, 2) & ~erode(visible, 2)
    edge_weight = np.where(edge, 1.0, 0.15).astype(np.float32)
    hair_zone = np.clip((0.55 - y_norm) / 0.55, 0.0, 1.0)
    skirt_zone = np.exp(-((y_norm - 0.58) / 0.12) ** 2)
    side_weight = np.clip(np.abs(x_norm) ** 1.7, 0.0, 1.0)

    frames: list[Image.Image] = []
    for index in range(frame_count):
        phase = 2 * math.pi * index / frame_count
        breathe = math.sin(phase)
        sway = math.sin(phase + math.pi / 3)
        counter = math.sin(phase - math.pi / 4)

        vertical_motion = -1.6 * breathe * np.clip((1.0 - y_norm) ** 1.35, 0.0, 1.0)
        vertical_motion *= np.where(y_norm > 0.86, 0.0, 1.0)

        side_motion = 1.35 * sway * side_weight * edge_weight * hair_zone
        side_motion += 0.85 * counter * side_weight * edge_weight * skirt_zone
        side_motion += 0.25 * sway * np.clip(1.0 - y_norm, 0.0, 1.0)

        x_src = xx - side_motion
        y_src = yy - vertical_motion
        sampled_premul, sampled_alpha = bilinear_sample(premul, alpha, x_src, y_src)

        out = np.zeros((height, width, 4), dtype=np.uint8)
        mask = sampled_alpha > 0.004
        rgb = np.zeros_like(sampled_premul)
        rgb[mask] = sampled_premul[mask] / sampled_alpha[mask, None]
        out[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)
        out[:, :, 3] = np.clip(sampled_alpha * 255, 0, 255).astype(np.uint8)
        out[out[:, :, 3] == 0, :3] = 0
        frames.append(Image.fromarray(out, mode="RGBA"))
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
    scale = min(1.0, 420 / max(frames[0].height, 1))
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
    if args.master_rgba is None and args.source is None:
        raise SystemExit("Pass --source or --master-rgba; no local machine path is assumed.")
    if args.clear_output and args.out_root.exists():
        for child in args.out_root.rglob("*"):
            if child.is_file():
                child.unlink()
    master_dir = args.out_root / "master"
    frames_dir = args.out_root / "frames" / "idle"
    qa_dir = args.out_root / "qa" / "idle"
    master_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    if args.master_rgba is not None:
        master = Image.open(args.master_rgba).convert("RGBA")
        arr = np.array(master)
        alpha = arr[:, :, 3]
        master_metrics = {
            "source_master": str(args.master_rgba),
            "visible_pixels": int((alpha > 8).sum()),
            "soft_alpha_pixels": int(((alpha > 0) & (alpha < 255)).sum()),
            "transparent_rgb_residue_pixels": int(
                ((alpha == 0) & np.any(arr[:, :, :3] != 0, axis=2)).sum()
            ),
        }
    else:
        source = Image.open(args.source)
        master, master_metrics = matte_white_background(source)
    master.save(master_dir / "yexi-master.png", optimize=True)

    frames = make_idle_frames(master, args.frames)
    for index, frame in enumerate(frames):
        frame.save(frames_dir / f"frame_{index:04d}.png", optimize=True)

    save_contact_sheet(frames, qa_dir / "contact_sheet.png")
    save_preview(frames, qa_dir, args.fps)
    metrics = {
        "source": str(args.source) if args.source is not None else "",
        "master": master_metrics,
        "frames": frame_metrics(frames),
    }
    (qa_dir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"master": str((master_dir / "yexi-master.png").resolve()), "frames": str(frames_dir.resolve()), "qa": str(qa_dir.resolve())}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
