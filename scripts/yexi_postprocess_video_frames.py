from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Postprocess Yexi PNG frames extracted from alpha video."
    )
    parser.add_argument("--input-dir", type=Path, required=True, help="Directory containing PNG frames.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Directory for cleaned PNG frames. Omit with --in-place to overwrite input frames.",
    )
    parser.add_argument(
        "--in-place",
        action="store_true",
        help="Overwrite PNG frames in --input-dir. Use this only after checking the source directory.",
    )
    parser.add_argument(
        "--alpha-threshold",
        type=int,
        default=8,
        help="Set pixels with 0 < alpha <= this value to fully transparent. Default: 8.",
    )
    parser.add_argument(
        "--target-height",
        type=int,
        default=0,
        help="Resize frames down to this height after alpha cleanup. Use 0 to keep source size. Default: 0.",
    )
    parser.add_argument(
        "--skip-dark-edge-repair",
        action="store_true",
        help=(
            "Skip repair for dark semi-transparent edge pixels caused by black-matted "
            "or premultiplied alpha video exports."
        ),
    )
    parser.add_argument(
        "--dark-edge-alpha-max",
        type=int,
        default=220,
        help="Only repair dark edge pixels with alpha <= this value. Default: 220.",
    )
    parser.add_argument(
        "--dark-edge-rgb-max",
        type=int,
        default=48,
        help="Only repair dark edge pixels whose R/G/B channels are all <= this value. Default: 48.",
    )
    parser.add_argument(
        "--dark-edge-neighbor-alpha",
        type=int,
        default=180,
        help="Use nearby pixels with alpha >= this value as reliable color sources. Default: 180.",
    )
    parser.add_argument(
        "--dark-edge-neighbor-luma",
        type=int,
        default=52,
        help="Ignore very dark nearby pixels as repair color sources. Default: 52.",
    )
    parser.add_argument(
        "--dark-edge-radius",
        type=int,
        default=4,
        help="Maximum pixel radius for borrowing nearby foreground color. Default: 4.",
    )
    parser.add_argument(
        "--dark-edge-strength",
        type=float,
        default=0.85,
        help="Blend strength for repaired dark edge RGB. Default: 0.85.",
    )
    parser.add_argument("--glob", default="*.png", help="Frame filename pattern. Default: *.png.")
    parser.add_argument("--metrics", type=Path, help="Optional JSON metrics output path.")
    return parser.parse_args()


def load_rgba(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGBA"))


def clear_low_alpha(rgba: np.ndarray, alpha_threshold: int) -> tuple[np.ndarray, int]:
    alpha = rgba[:, :, 3]
    dust_mask = (alpha > 0) & (alpha <= alpha_threshold)
    dust_pixels = int(dust_mask.sum())
    if dust_pixels:
        rgba = rgba.copy()
        rgba[dust_mask] = 0
    return rgba, dust_pixels


def shifted_bool(mask: np.ndarray, dy: int, dx: int) -> np.ndarray:
    shifted = np.zeros_like(mask, dtype=bool)
    height, width = mask.shape
    source_y0 = max(0, -dy)
    source_y1 = min(height, height - dy)
    source_x0 = max(0, -dx)
    source_x1 = min(width, width - dx)
    target_y0 = max(0, dy)
    target_y1 = min(height, height + dy)
    target_x0 = max(0, dx)
    target_x1 = min(width, width + dx)
    shifted[target_y0:target_y1, target_x0:target_x1] = mask[source_y0:source_y1, source_x0:source_x1]
    return shifted


def shifted_rgb(rgb: np.ndarray, dy: int, dx: int) -> np.ndarray:
    shifted = np.zeros_like(rgb, dtype=np.float32)
    height, width = rgb.shape[:2]
    source_y0 = max(0, -dy)
    source_y1 = min(height, height - dy)
    source_x0 = max(0, -dx)
    source_x1 = min(width, width - dx)
    target_y0 = max(0, dy)
    target_y1 = min(height, height + dy)
    target_x0 = max(0, dx)
    target_x1 = min(width, width + dx)
    shifted[target_y0:target_y1, target_x0:target_x1] = rgb[source_y0:source_y1, source_x0:source_x1]
    return shifted


def luma_from_rgb(rgb: np.ndarray) -> np.ndarray:
    rgb_f = rgb.astype(np.float32)
    return rgb_f[:, :, 0] * 0.2126 + rgb_f[:, :, 1] * 0.7152 + rgb_f[:, :, 2] * 0.0722


def repair_dark_alpha_edges(
    rgba: np.ndarray,
    *,
    alpha_threshold: int,
    alpha_max: int,
    rgb_max: int,
    neighbor_alpha: int,
    neighbor_luma: int,
    radius: int,
    strength: float,
) -> tuple[np.ndarray, dict[str, int]]:
    alpha = rgba[:, :, 3]
    rgb = rgba[:, :, :3].astype(np.float32)
    luma = luma_from_rgb(rgba[:, :, :3])

    dark_edge = (
        (alpha > alpha_threshold)
        & (alpha <= alpha_max)
        & (rgba[:, :, :3].max(axis=2) <= rgb_max)
    )
    candidates = int(dark_edge.sum())
    if candidates == 0 or radius <= 0 or strength <= 0:
        return rgba, {"dark_edge_candidates": candidates, "dark_edge_repaired": 0, "dark_edge_rgb_delta": 0}

    source_mask = (alpha >= neighbor_alpha) & (luma >= neighbor_luma) & ~dark_edge
    known_mask = source_mask.copy()
    known_rgb = rgb.copy()
    fill_rgb = np.zeros_like(rgb, dtype=np.float32)
    repaired = np.zeros_like(dark_edge, dtype=bool)

    offsets = [
        (-1, -1),
        (-1, 0),
        (-1, 1),
        (0, -1),
        (0, 1),
        (1, -1),
        (1, 0),
        (1, 1),
    ]
    for _ in range(radius):
        neighbor_count = np.zeros(alpha.shape, dtype=np.float32)
        neighbor_sum = np.zeros_like(rgb, dtype=np.float32)
        for dy, dx in offsets:
            neighbor = shifted_bool(known_mask, dy, dx)
            if not neighbor.any():
                continue
            neighbor_count += neighbor.astype(np.float32)
            neighbor_sum += shifted_rgb(known_rgb, dy, dx) * neighbor[:, :, None]

        fillable = dark_edge & ~repaired & (neighbor_count > 0)
        if not fillable.any():
            continue

        averaged = neighbor_sum[fillable] / neighbor_count[fillable, None]
        fill_rgb[fillable] = averaged
        known_rgb[fillable] = averaged
        known_mask[fillable] = True
        repaired[fillable] = True

        if bool((dark_edge & ~repaired).sum() == 0):
            break

    repaired_count = int(repaired.sum())
    if repaired_count == 0:
        return rgba, {
            "dark_edge_candidates": candidates,
            "dark_edge_repaired": 0,
            "dark_edge_rgb_delta": 0,
        }

    output = rgba.copy()
    repair_strength = float(np.clip(strength, 0.0, 1.0))
    original = output[:, :, :3].astype(np.float32)
    blended = original * (1.0 - repair_strength) + fill_rgb * repair_strength
    blended = np.clip(np.rint(blended), 0, 255).astype(np.uint8)
    output[:, :, :3][repaired] = blended[repaired]
    delta = np.abs(output[:, :, :3].astype(np.int16) - rgba[:, :, :3].astype(np.int16))

    return output, {
        "dark_edge_candidates": candidates,
        "dark_edge_repaired": repaired_count,
        "dark_edge_rgb_delta": int(delta[repaired].sum()),
    }


def resize_to_height(rgba: np.ndarray, target_height: int) -> np.ndarray:
    if target_height <= 0 or rgba.shape[0] <= target_height:
        return rgba
    source_height, source_width = rgba.shape[:2]
    target_width = max(1, round(source_width * target_height / source_height))
    rgba_f = rgba.astype(np.float32) / 255.0
    alpha = rgba_f[:, :, 3:4]
    premultiplied = np.dstack((rgba_f[:, :, :3] * alpha, alpha))

    resized_channels = []
    for channel_index in range(4):
        channel = Image.fromarray(premultiplied[:, :, channel_index].astype(np.float32), "F")
        resized_channel = channel.resize((target_width, target_height), Image.Resampling.LANCZOS)
        resized_channels.append(np.asarray(resized_channel, dtype=np.float32))

    resized = np.stack(resized_channels, axis=2)
    resized_alpha = np.clip(resized[:, :, 3:4], 0.0, 1.0)
    resized_rgb = np.zeros_like(resized[:, :, :3], dtype=np.float32)
    np.divide(
        resized[:, :, :3],
        resized_alpha,
        out=resized_rgb,
        where=resized_alpha > 1e-6,
    )
    output = np.dstack((np.clip(resized_rgb, 0.0, 1.0), resized_alpha))
    return np.clip(np.rint(output * 255.0), 0, 255).astype(np.uint8)


def clean_frame(source: Path, target: Path, args: argparse.Namespace) -> dict[str, Any]:
    rgba = load_rgba(source)
    alpha = rgba[:, :, 3]
    source_size = [int(rgba.shape[1]), int(rgba.shape[0])]
    low_before = int(((alpha > 0) & (alpha <= args.alpha_threshold)).sum())
    semi_before = int(((alpha > 0) & (alpha < 255)).sum())

    rgba, dust_pixels_before_resize = clear_low_alpha(rgba, args.alpha_threshold)
    dark_edge_before_resize = {"dark_edge_candidates": 0, "dark_edge_repaired": 0, "dark_edge_rgb_delta": 0}
    dark_edge_after_resize = {"dark_edge_candidates": 0, "dark_edge_repaired": 0, "dark_edge_rgb_delta": 0}
    if not args.skip_dark_edge_repair:
        rgba, dark_edge_before_resize = repair_dark_alpha_edges(
            rgba,
            alpha_threshold=args.alpha_threshold,
            alpha_max=args.dark_edge_alpha_max,
            rgb_max=args.dark_edge_rgb_max,
            neighbor_alpha=args.dark_edge_neighbor_alpha,
            neighbor_luma=args.dark_edge_neighbor_luma,
            radius=args.dark_edge_radius,
            strength=args.dark_edge_strength,
        )
    size_before_resize = rgba.shape[:2]
    rgba = resize_to_height(rgba, args.target_height)
    resized = rgba.shape[:2] != size_before_resize
    rgba, dust_pixels_after_resize = clear_low_alpha(rgba, args.alpha_threshold)
    if resized and not args.skip_dark_edge_repair:
        rgba, dark_edge_after_resize = repair_dark_alpha_edges(
            rgba,
            alpha_threshold=args.alpha_threshold,
            alpha_max=args.dark_edge_alpha_max,
            rgb_max=args.dark_edge_rgb_max,
            neighbor_alpha=args.dark_edge_neighbor_alpha,
            neighbor_luma=args.dark_edge_neighbor_luma,
            radius=args.dark_edge_radius,
            strength=args.dark_edge_strength,
        )

    alpha = rgba[:, :, 3]
    semi_after = int(((alpha > 0) & (alpha < 255)).sum())
    low_after = int(((alpha > 0) & (alpha <= args.alpha_threshold)).sum())
    output_size = [int(rgba.shape[1]), int(rgba.shape[0])]

    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target.with_name(f"{target.name}.tmp.png")
    Image.fromarray(rgba, "RGBA").save(temp_path)
    os.replace(temp_path, target)

    return {
        "file": source.name,
        "low_alpha_before": low_before,
        "dust_pixels": dust_pixels_before_resize + dust_pixels_after_resize,
        "dust_pixels_before_resize": dust_pixels_before_resize,
        "dust_pixels_after_resize": dust_pixels_after_resize,
        "dark_edge_candidates": dark_edge_before_resize["dark_edge_candidates"]
        + dark_edge_after_resize["dark_edge_candidates"],
        "dark_edge_repaired": dark_edge_before_resize["dark_edge_repaired"]
        + dark_edge_after_resize["dark_edge_repaired"],
        "dark_edge_rgb_delta": dark_edge_before_resize["dark_edge_rgb_delta"]
        + dark_edge_after_resize["dark_edge_rgb_delta"],
        "dark_edge_repaired_before_resize": dark_edge_before_resize["dark_edge_repaired"],
        "dark_edge_repaired_after_resize": dark_edge_after_resize["dark_edge_repaired"],
        "semi_before": semi_before,
        "semi_after": semi_after,
        "low_alpha_after": low_after,
        "source_size": source_size,
        "output_size": output_size,
    }


def copy_non_png_files(input_dir: Path, output_dir: Path, frame_files: set[Path]) -> None:
    for source in input_dir.iterdir():
        if source in frame_files:
            continue
        target = output_dir / source.name
        if source.is_dir():
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(source, target)
        elif source.is_file():
            shutil.copy2(source, target)


def main() -> None:
    args = parse_args()
    input_dir = args.input_dir.resolve()
    if not input_dir.exists() or not input_dir.is_dir():
        raise SystemExit(f"input directory not found: {input_dir}")

    if not 0 <= args.alpha_threshold <= 254:
        raise SystemExit("--alpha-threshold must be between 0 and 254")
    if args.target_height < 0:
        raise SystemExit("--target-height must be 0 or greater")
    if not 0 <= args.dark_edge_alpha_max <= 254:
        raise SystemExit("--dark-edge-alpha-max must be between 0 and 254")
    if not 0 <= args.dark_edge_rgb_max <= 255:
        raise SystemExit("--dark-edge-rgb-max must be between 0 and 255")
    if not 0 <= args.dark_edge_neighbor_alpha <= 255:
        raise SystemExit("--dark-edge-neighbor-alpha must be between 0 and 255")
    if not 0 <= args.dark_edge_neighbor_luma <= 255:
        raise SystemExit("--dark-edge-neighbor-luma must be between 0 and 255")
    if args.dark_edge_radius < 0:
        raise SystemExit("--dark-edge-radius must be 0 or greater")
    if not 0 <= args.dark_edge_strength <= 1:
        raise SystemExit("--dark-edge-strength must be between 0 and 1")

    if args.in_place:
        if args.output_dir:
            raise SystemExit("--output-dir cannot be used with --in-place")
        output_dir = input_dir
    else:
        if not args.output_dir:
            raise SystemExit("either --output-dir or --in-place is required")
        output_dir = args.output_dir.resolve()
        if output_dir == input_dir:
            raise SystemExit("--output-dir must differ from --input-dir, or use --in-place")

    frames = sorted(path for path in input_dir.glob(args.glob) if path.is_file())
    if not frames:
        raise SystemExit(f"no frames matched {args.glob!r} in {input_dir}")

    if not args.in_place:
        output_dir.mkdir(parents=True, exist_ok=True)
        copy_non_png_files(input_dir, output_dir, set(frames))

    frame_metrics = []
    for source in frames:
        target = source if args.in_place else output_dir / source.name
        frame_metrics.append(clean_frame(source, target, args))

    summary: dict[str, Any] = {
        "ok": True,
        "input_dir": str(input_dir),
        "output_dir": str(output_dir),
        "in_place": bool(args.in_place),
        "glob": args.glob,
        "alpha_threshold": int(args.alpha_threshold),
        "target_height": int(args.target_height),
        "dark_edge_repair": not bool(args.skip_dark_edge_repair),
        "dark_edge_alpha_max": int(args.dark_edge_alpha_max),
        "dark_edge_rgb_max": int(args.dark_edge_rgb_max),
        "dark_edge_neighbor_alpha": int(args.dark_edge_neighbor_alpha),
        "dark_edge_neighbor_luma": int(args.dark_edge_neighbor_luma),
        "dark_edge_radius": int(args.dark_edge_radius),
        "dark_edge_strength": float(args.dark_edge_strength),
        "frame_count": len(frame_metrics),
        "dust_pixels": int(sum(item["dust_pixels"] for item in frame_metrics)),
        "dust_pixels_before_resize": int(
            sum(item["dust_pixels_before_resize"] for item in frame_metrics)
        ),
        "dust_pixels_after_resize": int(
            sum(item["dust_pixels_after_resize"] for item in frame_metrics)
        ),
        "semi_before": int(sum(item["semi_before"] for item in frame_metrics)),
        "semi_after": int(sum(item["semi_after"] for item in frame_metrics)),
        "low_alpha_after": int(sum(item["low_alpha_after"] for item in frame_metrics)),
        "dark_edge_candidates": int(sum(item["dark_edge_candidates"] for item in frame_metrics)),
        "dark_edge_repaired": int(sum(item["dark_edge_repaired"] for item in frame_metrics)),
        "dark_edge_rgb_delta": int(sum(item["dark_edge_rgb_delta"] for item in frame_metrics)),
        "frames": frame_metrics,
    }

    if args.metrics:
        args.metrics.parent.mkdir(parents=True, exist_ok=True)
        args.metrics.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    printed = {key: value for key, value in summary.items() if key != "frames"}
    print(json.dumps(printed, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
