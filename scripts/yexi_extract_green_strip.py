from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


DEFAULT_CHARACTER_ROOT = Path("lumina_lite/assets/characters/yexi")
DEFAULT_QA_ROOT = Path("work/yexi-animation/qa")
DEFAULT_KEY = "#00FF00"
FRAME_EXTENSIONS = (".png", ".webp")


def parse_hex_color(value: str) -> tuple[int, int, int]:
    value = value.strip()
    if value.startswith("#"):
        value = value[1:]
    if len(value) != 6:
        raise argparse.ArgumentTypeError("expected #RRGGBB")
    try:
        return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected #RRGGBB") from exc


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract high-quality transparent Yexi frames from a green-screen animation strip."
    )
    parser.add_argument("--strip", type=Path, required=True)
    parser.add_argument("--motion", required=True)
    parser.add_argument("--frames", type=int, required=True)
    parser.add_argument("--character-root", type=Path, default=DEFAULT_CHARACTER_ROOT)
    parser.add_argument("--qa-root", type=Path, default=DEFAULT_QA_ROOT)
    parser.add_argument("--chroma-key", type=parse_hex_color, default=parse_hex_color(DEFAULT_KEY))
    parser.add_argument("--threshold", type=float, default=72.0)
    parser.add_argument("--softness", type=float, default=96.0)
    parser.add_argument("--edge-iterations", type=int, default=2)
    parser.add_argument("--despill-margin", type=int, default=16)
    parser.add_argument("--fps", type=int, default=12)
    parser.add_argument(
        "--method",
        choices=("slots", "components"),
        default="slots",
        help="Use equal slot slicing or connected character component extraction.",
    )
    parser.add_argument("--clear-output", action="store_true")
    return parser.parse_args()


def dilate(mask: np.ndarray, iterations: int) -> np.ndarray:
    result = mask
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
    result = mask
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


def green_screen_candidate(rgb: np.ndarray) -> np.ndarray:
    red = rgb[:, :, 0].astype(np.int16)
    green = rgb[:, :, 1].astype(np.int16)
    blue = rgb[:, :, 2].astype(np.int16)
    max_rb = np.maximum(red, blue)
    return (green >= 100) & ((green - max_rb) >= 35) & (red <= 120) & (blue <= 140)


def border_connected(mask: np.ndarray) -> np.ndarray:
    height, width = mask.shape
    connected = np.zeros_like(mask, dtype=bool)
    stack: list[tuple[int, int]] = []
    for x in range(width):
        if mask[0, x]:
            stack.append((x, 0))
        if mask[height - 1, x]:
            stack.append((x, height - 1))
    for y in range(height):
        if mask[y, 0]:
            stack.append((0, y))
        if mask[y, width - 1]:
            stack.append((width - 1, y))

    while stack:
        x, y = stack.pop()
        if connected[y, x] or not mask[y, x]:
            continue
        connected[y, x] = True
        if x > 0:
            stack.append((x - 1, y))
        if x + 1 < width:
            stack.append((x + 1, y))
        if y > 0:
            stack.append((x, y - 1))
        if y + 1 < height:
            stack.append((x, y + 1))
    return connected


def normalize_border_green_background(
    image: Image.Image,
    chroma_key: tuple[int, int, int],
) -> tuple[Image.Image, dict[str, int]]:
    rgba = image.convert("RGBA")
    arr = np.array(rgba)
    rgb = arr[:, :, :3]
    candidate = green_screen_candidate(rgb)
    background = border_connected(candidate)
    normalized = arr.copy()
    normalized[background, 0] = chroma_key[0]
    normalized[background, 1] = chroma_key[1]
    normalized[background, 2] = chroma_key[2]
    normalized[background, 3] = 255
    return Image.fromarray(normalized, mode="RGBA"), {
        "border_green_background_pixels": int(background.sum()),
        "green_candidate_pixels": int(candidate.sum()),
    }


def matte_slot(
    slot: Image.Image,
    *,
    chroma_key: tuple[int, int, int],
    threshold: float,
    softness: float,
    edge_iterations: int,
    despill_margin: int,
) -> tuple[Image.Image, dict[str, int]]:
    rgba = slot.convert("RGBA")
    arr = np.array(rgba).astype(np.float32)
    rgb = arr[:, :, :3]
    source_alpha = arr[:, :, 3] / 255.0
    key = np.array(chroma_key, dtype=np.float32)
    distance = np.sqrt(np.sum((rgb - key) ** 2, axis=2))

    key_high_channels = key > 160
    key_low_channels = key < 96
    if not key_high_channels.any():
        key_high_channels = key == key.max()
    if not key_low_channels.any():
        key_low_channels = ~key_high_channels
    if not key_low_channels.any():
        key_low_channels = key == key.min()

    key_channel_mean = rgb[:, :, key_high_channels].mean(axis=2)
    non_key_channel_mean = rgb[:, :, key_low_channels].mean(axis=2)
    key_dominance = key_channel_mean - non_key_channel_mean
    channel_margin = max(72.0, threshold + softness * 0.45)
    high_match = np.ones(distance.shape, dtype=bool)
    for channel_index, is_key_channel in enumerate(key_high_channels):
        if is_key_channel:
            high_match &= rgb[:, :, channel_index] >= key[channel_index] - channel_margin
    low_match = np.ones(distance.shape, dtype=bool)
    for channel_index, is_low_channel in enumerate(key_low_channels):
        if is_low_channel:
            low_match &= rgb[:, :, channel_index] <= key[channel_index] + channel_margin

    chroma_candidate = (
        (distance < threshold + softness * 2.25)
        & high_match
        & low_match
        & (key_dominance > -18)
    )
    border_background = border_connected(chroma_candidate)
    background = chroma_candidate
    background_band = dilate(background, edge_iterations + 2)

    alpha = source_alpha.copy()
    background_alpha = np.clip((distance - threshold) / max(1.0, softness), 0.0, 1.0)
    alpha[background_band] = np.minimum(alpha[background_band], background_alpha[background_band])
    alpha[background] = np.minimum(alpha[background], background_alpha[background])

    chroma_family = background_band & (key_dominance > 18)
    alpha[chroma_family & (distance < threshold + softness * 1.4)] = 0.0

    foreground = alpha > (8 / 255)
    edge_band = dilate(foreground, edge_iterations) & ~erode(foreground, edge_iterations)

    low_alpha_chroma = background_band & edge_band & (alpha < 0.5) & (key_dominance > 10)
    alpha[low_alpha_chroma] = 0.0
    foreground = alpha > (8 / 255)
    edge_band = dilate(foreground, edge_iterations) & ~erode(foreground, edge_iterations)

    edge_alpha = alpha[:, :, None]
    unmix_mask = background_band & edge_band & (alpha > 0.08) & (alpha < 0.98) & (
        distance < threshold + softness * 3.0
    )
    if unmix_mask.any():
        rgb[unmix_mask] = (
            rgb[unmix_mask] - (1.0 - edge_alpha[unmix_mask]) * key
        ) / np.maximum(edge_alpha[unmix_mask], 0.08)

    spill = background_band & edge_band & (key_dominance > despill_margin)
    if spill.any():
        channel_limit = non_key_channel_mean + despill_margin
        for channel_index, is_key_channel in enumerate(key_high_channels):
            if is_key_channel:
                rgb[:, :, channel_index] = np.where(
                    spill,
                    np.minimum(rgb[:, :, channel_index], channel_limit),
                    rgb[:, :, channel_index],
                )

    out = np.zeros_like(arr, dtype=np.uint8)
    out[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)
    out[:, :, 3] = np.clip(alpha * 255, 0, 255).astype(np.uint8)
    out[out[:, :, 3] == 0, :3] = 0

    out_red = out[:, :, 0].astype(np.int16)
    out_green = out[:, :, 1].astype(np.int16)
    out_blue = out[:, :, 2].astype(np.int16)
    out_alpha = out[:, :, 3]
    out_rgb_i16 = out[:, :, :3].astype(np.int16)
    out_key_mean = out_rgb_i16[:, :, key_high_channels].mean(axis=2)
    out_non_key_mean = out_rgb_i16[:, :, key_low_channels].mean(axis=2)
    out_dom = out_key_mean - out_non_key_mean
    visible = out_alpha > 8
    high_alpha = out_alpha > 190
    metrics = {
        "width": int(out.shape[1]),
        "height": int(out.shape[0]),
        "visible_pixels": int(visible.sum()),
        "edge_band_pixels": int(edge_band.sum()),
        "border_chroma_background_pixels": int(border_background.sum()),
        "chroma_candidate_pixels": int(chroma_candidate.sum()),
        "low_alpha_green_cleared": int(low_alpha_chroma.sum()),
        "despill_pixels": int(spill.sum()),
        "remaining_green_edge_pixels": int((edge_band & visible & (out_dom > 18)).sum()),
        "remaining_green_high_alpha_pixels": int((edge_band & high_alpha & (out_dom > 18)).sum()),
        "transparent_rgb_residue_pixels": int(((out_alpha == 0) & np.any(out[:, :, :3] != 0, axis=2)).sum()),
    }
    return Image.fromarray(out, mode="RGBA"), metrics


def split_strip(strip: Image.Image, frames: int) -> list[Image.Image]:
    if frames <= 0:
        raise SystemExit("--frames must be positive")
    slot_width = strip.width / frames
    slots: list[Image.Image] = []
    for index in range(frames):
        left = round(index * slot_width)
        right = round((index + 1) * slot_width)
        slots.append(strip.crop((left, 0, right, strip.height)))
    return slots


def connected_components(alpha: np.ndarray) -> list[dict[str, object]]:
    height, width = alpha.shape
    visible = alpha > 8
    visited = np.zeros_like(visible, dtype=bool)
    components: list[dict[str, object]] = []
    for start_y in range(height):
        for start_x in range(width):
            if visited[start_y, start_x] or not visible[start_y, start_x]:
                continue
            stack = [(start_x, start_y)]
            pixels: list[tuple[int, int]] = []
            visited[start_y, start_x] = True
            min_x = max_x = start_x
            min_y = max_y = start_y
            while stack:
                x, y = stack.pop()
                pixels.append((x, y))
                min_x = min(min_x, x)
                max_x = max(max_x, x)
                min_y = min(min_y, y)
                max_y = max(max_y, y)
                for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                    if nx < 0 or ny < 0 or nx >= width or ny >= height:
                        continue
                    if visited[ny, nx] or not visible[ny, nx]:
                        continue
                    visited[ny, nx] = True
                    stack.append((nx, ny))
            components.append(
                {
                    "area": len(pixels),
                    "bbox": (min_x, min_y, max_x + 1, max_y + 1),
                    "center_x": (min_x + max_x + 1) / 2,
                    "pixels": pixels,
                }
            )
    return components


def extract_component_frames(matted_strip: Image.Image, frames: int, padding: int = 28) -> list[Image.Image]:
    arr = np.array(matted_strip.convert("RGBA"))
    components = connected_components(arr[:, :, 3])
    if not components:
        raise SystemExit("no visible character components found after matting")
    largest_area = max(int(component["area"]) for component in components)
    seeds = [
        component
        for component in components
        if int(component["area"]) >= max(120, largest_area * 0.18)
    ]
    if len(seeds) < frames:
        seeds = sorted(components, key=lambda component: int(component["area"]), reverse=True)[:frames]
    if len(seeds) < frames:
        raise SystemExit(f"could not find {frames} character components; found {len(seeds)}")
    seeds = sorted(
        sorted(seeds, key=lambda component: int(component["area"]), reverse=True)[:frames],
        key=lambda component: float(component["center_x"]),
    )

    slot_width = round(matted_strip.width / frames)
    slot_height = matted_strip.height
    output: list[Image.Image] = []
    for component in seeds:
        x0, y0, x1, y1 = component["bbox"]  # type: ignore[misc]
        x0 = max(0, int(x0) - padding)
        y0 = max(0, int(y0) - padding)
        x1 = min(matted_strip.width, int(x1) + padding)
        y1 = min(matted_strip.height, int(y1) + padding)
        crop = matted_strip.crop((x0, y0, x1, y1))
        frame = Image.new("RGBA", (slot_width, slot_height), (0, 0, 0, 0))
        left = max(0, (slot_width - crop.width) // 2)
        top = max(0, (slot_height - crop.height) // 2)
        if crop.width > slot_width or crop.height > slot_height:
            raise SystemExit(
                f"component crop {crop.width}x{crop.height} does not fit output frame {slot_width}x{slot_height}"
            )
        frame.alpha_composite(crop, (left, top))
        output.append(frame)
    return output


def checker(size: tuple[int, int], tile: int = 32) -> Image.Image:
    image = Image.new("RGB", size, (245, 245, 245))
    draw = ImageDraw.Draw(image)
    for y in range(0, size[1], tile):
        for x in range(0, size[0], tile):
            if (x // tile + y // tile) % 2:
                draw.rectangle((x, y, x + tile - 1, y + tile - 1), fill=(210, 210, 210))
    return image


def composite(frame: Image.Image, background: Image.Image | tuple[int, int, int]) -> Image.Image:
    if isinstance(background, Image.Image):
        base = background.convert("RGBA")
    else:
        base = Image.new("RGBA", frame.size, background + (255,))
    base.alpha_composite(frame)
    return base.convert("RGB")


def save_contact_sheet(frames: list[Image.Image], output: Path) -> None:
    if not frames:
        return
    scale = min(1.0, 360 / max(frames[0].height, 1))
    cell_w = max(1, round(frames[0].width * scale))
    cell_h = max(1, round(frames[0].height * scale))
    backgrounds: list[tuple[str, Image.Image | tuple[int, int, int]]] = [
        ("checker", checker(frames[0].size)),
        ("black", (0, 0, 0)),
        ("white", (255, 255, 255)),
        ("magenta", (255, 0, 255)),
    ]
    label_h = 28
    sheet = Image.new("RGB", (cell_w * len(frames), (cell_h + label_h) * len(backgrounds)), (20, 20, 20))
    draw = ImageDraw.Draw(sheet)
    for row, (name, background) in enumerate(backgrounds):
        draw.text((8, row * (cell_h + label_h) + 7), name, fill=(255, 255, 255))
        for column, frame in enumerate(frames):
            preview = composite(frame, background).resize((cell_w, cell_h), Image.Resampling.LANCZOS)
            x = column * cell_w
            y = row * (cell_h + label_h) + label_h
            sheet.paste(preview, (x, y))
            draw.rectangle((x, y, x + cell_w - 1, y + cell_h - 1), outline=(60, 60, 60))
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output)


def save_preview_gif(frames: list[Image.Image], output: Path, fps: int) -> None:
    if not frames:
        return
    scale = min(1.0, 720 / max(frames[0].height, 1))
    preview_frames = [
        composite(frame, checker(frame.size)).resize(
            (max(1, round(frame.width * scale)), max(1, round(frame.height * scale))),
            Image.Resampling.LANCZOS,
        )
        for frame in frames
    ]
    duration = max(20, math.floor(1000 / max(1, fps)))
    output.parent.mkdir(parents=True, exist_ok=True)
    preview_frames[0].save(
        output,
        save_all=True,
        append_images=preview_frames[1:],
        duration=duration,
        loop=0,
        optimize=True,
    )


def clear_previous_frames(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    for path in output_dir.iterdir():
        if path.is_file() and path.name.startswith("frame_") and path.suffix.lower() in FRAME_EXTENSIONS:
            path.unlink()


def bbox_for(image: Image.Image) -> list[int] | None:
    bbox = image.getbbox()
    return list(bbox) if bbox else None


def main() -> None:
    args = parse_args()
    strip_path = args.strip.expanduser().resolve()
    if not strip_path.exists():
        raise SystemExit(f"strip not found: {strip_path}")

    with Image.open(strip_path) as opened:
        strip = opened.convert("RGBA")
    strip, strip_metrics = normalize_border_green_background(strip, args.chroma_key)
    if args.method == "components":
        matted_strip, _strip_matte_metrics = matte_slot(
            strip,
            chroma_key=args.chroma_key,
            threshold=args.threshold,
            softness=args.softness,
            edge_iterations=args.edge_iterations,
            despill_margin=args.despill_margin,
        )
        slots = extract_component_frames(matted_strip, args.frames)
    else:
        slots = split_strip(strip, args.frames)

    output_dir = (args.character_root / args.motion).resolve()
    if args.clear_output:
        clear_previous_frames(output_dir)
    else:
        output_dir.mkdir(parents=True, exist_ok=True)

    frames: list[Image.Image] = []
    frame_metrics: list[dict[str, object]] = []
    for index, slot in enumerate(slots):
        frame, metrics = matte_slot(
            slot,
            chroma_key=args.chroma_key,
            threshold=args.threshold,
            softness=args.softness,
            edge_iterations=args.edge_iterations,
            despill_margin=args.despill_margin,
        )
        frame_path = output_dir / f"frame_{index:04d}.png"
        frame.save(frame_path, optimize=True)
        frames.append(frame)
        frame_metrics.append(
            {
                "index": index,
                "file": str(frame_path),
                "bbox": bbox_for(frame),
                **metrics,
            }
        )

    qa_dir = (args.qa_root / args.motion).resolve()
    qa_dir.mkdir(parents=True, exist_ok=True)
    save_contact_sheet(frames, qa_dir / "contact_sheet.png")
    save_preview_gif(frames, qa_dir / "preview.gif", args.fps)

    summary = {
        "ok": all(
            item["remaining_green_edge_pixels"] == 0
            and item["remaining_green_high_alpha_pixels"] == 0
            and item["transparent_rgb_residue_pixels"] == 0
            for item in frame_metrics
        ),
        "strip": str(strip_path),
        "motion": args.motion,
        "frames": args.frames,
        "output_dir": str(output_dir),
        "qa_dir": str(qa_dir),
        "chroma_key": list(args.chroma_key),
        "threshold": args.threshold,
        "softness": args.softness,
        "edge_iterations": args.edge_iterations,
        "despill_margin": args.despill_margin,
        "method": args.method,
        **strip_metrics,
        "frame_metrics": frame_metrics,
    }
    (qa_dir / "metrics.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "frame_metrics"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
