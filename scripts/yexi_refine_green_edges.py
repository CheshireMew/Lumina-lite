from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw


DEFAULT_CHARACTER_ROOT = Path("lumina_lite/assets/characters/yexi")
DEFAULT_RUN_ROOT = Path("work/yexi-animation/edge-refine")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Refine green-screen spill on transparent Yexi animation frames."
    )
    parser.add_argument("--character-root", type=Path, default=DEFAULT_CHARACTER_ROOT)
    parser.add_argument("--run-root", type=Path, default=DEFAULT_RUN_ROOT)
    parser.add_argument("--run-name", default="green_edge_refine")
    parser.add_argument("--motion", action="append", required=True)
    parser.add_argument("--edge-radius", type=int, default=5)
    parser.add_argument("--green-margin", type=float, default=8.0)
    parser.add_argument("--neighbor-blend", type=float, default=0.35)
    parser.add_argument("--fps", type=int, default=12)
    parser.add_argument("--apply", action="store_true")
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


def neighbor_average(rgb: np.ndarray, clean: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    total = np.zeros_like(rgb)
    count = np.zeros(clean.shape, dtype=np.float32)
    clean_f = clean.astype(np.float32)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy == 0 and dx == 0:
                continue
            shifted_clean = shifted(clean_f, dy, dx)
            total += shifted(rgb * clean[:, :, None], dy, dx)
            count += shifted_clean
    return total / np.maximum(count[:, :, None], 1.0), count


def green_edge_metrics(rgba: np.ndarray, edge_radius: int) -> dict[str, int]:
    alpha = rgba[:, :, 3].astype(np.uint8)
    rgb = rgba[:, :, :3].astype(np.int16)
    visible = alpha > 4
    edge = visible & (dilate(visible, edge_radius) & ~erode(visible, edge_radius))
    red, green, blue = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    green_excess = green - np.maximum(red, blue)
    green_like = visible & edge & (green > 55) & (green_excess > 10)
    return {
        "visible_pixels": int(visible.sum()),
        "edge_green_pixels": int(green_like.sum()),
        "high_alpha_edge_green_pixels": int((green_like & (alpha > 180)).sum()),
        "low_alpha_edge_green_pixels": int((green_like & (alpha <= 80)).sum()),
    }


def refine_green_edges(
    image: Image.Image,
    *,
    edge_radius: int,
    green_margin: float,
    neighbor_blend: float,
) -> tuple[Image.Image, dict[str, Any]]:
    arr = np.asarray(image.convert("RGBA"), dtype=np.uint8)
    before = green_edge_metrics(arr, edge_radius)

    rgb = arr[:, :, :3].astype(np.float32)
    alpha = arr[:, :, 3].astype(np.float32)
    visible = alpha > 4
    edge = visible & (dilate(visible, edge_radius) & ~erode(visible, edge_radius))

    red, green, blue = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    max_rb = np.maximum(red, blue)
    green_excess = green - max_rb
    edge_spill = edge & visible & (green > 55) & (green_excess > green_margin)
    strong_spill = visible & (green > 62) & (green_excess > green_margin + 5)
    spill = edge_spill | strong_spill

    alpha_f = np.clip(alpha / 255.0, 0.05, 1.0)
    semi = spill & (alpha > 8) & (alpha < 245)
    if semi.any():
        key = np.array([0.0, 255.0, 0.0], dtype=np.float32)
        rgb[semi] = (rgb[semi] - (1.0 - alpha_f[semi, None]) * key) / alpha_f[semi, None]

    red, green, blue = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    limit = np.maximum(red, blue) + green_margin
    rgb[:, :, 1] = np.where(spill, np.minimum(green, limit), green)

    clean = visible & ~spill & (alpha > 24)
    avg, count = neighbor_average(rgb, clean)
    blend_mask = spill & (count > 0)
    blend = min(1.0, max(0.0, neighbor_blend))
    rgb[blend_mask] = rgb[blend_mask] * (1.0 - blend) + avg[blend_mask] * blend

    out = arr.copy()
    out[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)
    out[out[:, :, 3] <= 1, :3] = 0
    after = green_edge_metrics(out, edge_radius)
    return Image.fromarray(out, "RGBA"), {
        "before": before,
        "after": after,
        "changed_pixels": int(spill.sum()),
    }


def make_contact_sheet(frames: list[Path], output: Path, sample_count: int = 24) -> None:
    if not frames:
        return
    count = min(sample_count, len(frames))
    indices = [round(i * (len(frames) - 1) / max(1, count - 1)) for i in range(count)]
    thumbs = []
    for index in indices:
        image = Image.open(frames[index]).convert("RGBA")
        image.thumbnail((180, 240), Image.Resampling.LANCZOS)
        tile = Image.new("RGBA", (200, 270), (34, 34, 38, 255))
        tile.alpha_composite(image, ((200 - image.width) // 2, 8))
        draw = ImageDraw.Draw(tile)
        draw.text((8, 246), f"{index:03d}", fill=(230, 230, 230, 255))
        thumbs.append(tile)
    columns = 6
    rows = (len(thumbs) + columns - 1) // columns
    sheet = Image.new("RGBA", (columns * 200, rows * 270), (24, 24, 28, 255))
    for index, tile in enumerate(thumbs):
        sheet.alpha_composite(tile, ((index % columns) * 200, (index // columns) * 270))
    sheet.save(output)


def save_preview_gif(frames: list[Path], output: Path, fps: int) -> None:
    if not frames:
        return
    images = [Image.open(path).convert("RGBA") for path in frames]
    images[0].save(
        output,
        save_all=True,
        append_images=images[1:],
        duration=max(1, round(1000 / max(1, fps))),
        loop=0,
        disposal=2,
    )


def update_character_previews(character_root: Path, motion: str, fps: int) -> dict[str, str]:
    preview_dir = character_root / "previews"
    preview_dir.mkdir(parents=True, exist_ok=True)
    frames = sorted((character_root / motion).glob("*.png"))
    preview_gif = preview_dir / f"{motion}_source_preview.gif"
    contact_sheet = preview_dir / f"{motion}_contact_sheet_24.png"
    save_preview_gif(frames, preview_gif, fps)
    make_contact_sheet(frames, contact_sheet)
    return {
        "preview_gif": str(preview_gif),
        "contact_sheet": str(contact_sheet),
    }


def process_motion(args: argparse.Namespace, motion: str, run_dir: Path) -> dict[str, Any]:
    source_dir = args.character_root / motion
    if not source_dir.exists():
        raise FileNotFoundError(source_dir)

    motion_run = run_dir / motion
    input_dir = motion_run / "00_input"
    refined_dir = motion_run / "01_refined"
    qa_dir = motion_run / "02_qa"
    for directory in (input_dir, refined_dir, qa_dir):
        directory.mkdir(parents=True, exist_ok=True)

    frame_paths = sorted(
        path for path in source_dir.iterdir() if path.is_file() and path.suffix.lower() == ".png"
    )
    metrics: list[dict[str, Any]] = []
    for frame_path in frame_paths:
        input_path = input_dir / frame_path.name
        if not input_path.exists():
            shutil.copy2(frame_path, input_path)
        refined, frame_metrics = refine_green_edges(
            Image.open(frame_path),
            edge_radius=args.edge_radius,
            green_margin=args.green_margin,
            neighbor_blend=args.neighbor_blend,
        )
        output_path = refined_dir / frame_path.name
        refined.save(output_path, optimize=True)
        metrics.append({"frame": frame_path.name, **frame_metrics})

    make_contact_sheet(sorted(refined_dir.glob("*.png")), qa_dir / "contact_sheet_24.png")
    preview_outputs: dict[str, str] = {}
    if args.apply:
        for output_path in sorted(refined_dir.glob("*.png")):
            shutil.copy2(output_path, source_dir / output_path.name)
        preview_outputs = update_character_previews(args.character_root, motion, args.fps)

    before_edge = sum(item["before"]["edge_green_pixels"] for item in metrics)
    after_edge = sum(item["after"]["edge_green_pixels"] for item in metrics)
    before_high = sum(item["before"]["high_alpha_edge_green_pixels"] for item in metrics)
    after_high = sum(item["after"]["high_alpha_edge_green_pixels"] for item in metrics)
    changed = sum(item["changed_pixels"] for item in metrics)
    return {
        "motion": motion,
        "source_dir": str(source_dir),
        "input_dir": str(input_dir),
        "refined_dir": str(refined_dir),
        "qa_contact_sheet": str(qa_dir / "contact_sheet_24.png"),
        "preview_outputs": preview_outputs,
        "frame_count": len(metrics),
        "applied": bool(args.apply),
        "edge_green_pixels_before": before_edge,
        "edge_green_pixels_after": after_edge,
        "high_alpha_edge_green_pixels_before": before_high,
        "high_alpha_edge_green_pixels_after": after_high,
        "changed_pixels": changed,
        "frames": metrics,
    }


def main() -> None:
    args = parse_args()
    run_dir = args.run_root / args.run_name
    run_dir.mkdir(parents=True, exist_ok=True)
    results = [process_motion(args, motion, run_dir) for motion in args.motion]
    summary = {
        "ok": True,
        "run_dir": str(run_dir),
        "edge_radius": args.edge_radius,
        "green_margin": args.green_margin,
        "neighbor_blend": args.neighbor_blend,
        "motions": results,
    }
    (run_dir / "metrics.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "ok": True,
                "run_dir": str(run_dir),
                "motions": [
                    {
                        "motion": item["motion"],
                        "frame_count": item["frame_count"],
                        "applied": item["applied"],
                        "edge_green_pixels_before": item["edge_green_pixels_before"],
                        "edge_green_pixels_after": item["edge_green_pixels_after"],
                        "high_alpha_edge_green_pixels_before": item[
                            "high_alpha_edge_green_pixels_before"
                        ],
                        "high_alpha_edge_green_pixels_after": item[
                            "high_alpha_edge_green_pixels_after"
                        ],
                        "changed_pixels": item["changed_pixels"],
                        "qa_contact_sheet": item["qa_contact_sheet"],
                        "preview_outputs": item["preview_outputs"],
                    }
                    for item in results
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
