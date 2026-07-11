from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

DEFAULT_RUN_ROOT = Path("work/yexi-animation/video-runs")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract raw PNG frames from a Yexi motion video.")
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--motion", required=True, help="Run/motion name, for example wave.")
    parser.add_argument("--run-root", type=Path, default=DEFAULT_RUN_ROOT)
    parser.add_argument("--start", type=float, default=0.0)
    parser.add_argument("--end", type=float, default=0.0, help="End time in seconds. 0 means use full video.")
    parser.add_argument("--duration", type=float, default=0.0, help="Duration in seconds. Overrides --end when > 0.")
    parser.add_argument("--target-frames", type=int, default=0)
    parser.add_argument("--fps", type=int, default=8)
    return parser.parse_args()


def run_process(args: list[str]) -> str:
    completed = subprocess.run(args, check=False, capture_output=True, text=True)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"command failed: {' '.join(args)}\n{detail}")
    return completed.stdout


def ffprobe_duration(video: Path) -> float:
    output = run_process(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(video),
        ]
    ).strip()
    try:
        return max(0.0, float(output))
    except ValueError:
        return 0.0


def extract_video_frames(
    video: Path,
    raw_dir: Path,
    *,
    start: float,
    end: float,
    duration: float,
    target_frames: int,
    fps: int,
) -> tuple[list[Path], dict[str, Any]]:
    raw_dir.mkdir(parents=True, exist_ok=True)

    source_duration = ffprobe_duration(video)
    start = max(0.0, start)
    if duration > 0:
        end = start + duration
    elif end <= 0:
        end = source_duration
    if source_duration > 0:
        end = min(end, source_duration)
    if end <= start:
        raise ValueError("video extraction end time must be greater than start time")

    sample_duration = end - start
    target_frames_mode = "manual" if target_frames > 0 else "auto"
    if target_frames <= 0:
        target_frames = max(1, round(sample_duration * max(1, fps)))
    sample_fps = max(0.01, target_frames / sample_duration)

    run_process(
        [
            "ffmpeg",
            "-y",
            "-ss",
            f"{start:.3f}",
            "-to",
            f"{end:.3f}",
            "-i",
            str(video),
            "-vf",
            f"fps={sample_fps:.8f}",
            "-vsync",
            "0",
            "-start_number",
            "0",
            str(raw_dir / "frame_%04d.png"),
        ]
    )
    frames = sorted(raw_dir.glob("frame_*.png"))
    if not frames:
        raise RuntimeError("ffmpeg did not extract any frames")
    if len(frames) > target_frames:
        overflow_dir = raw_dir / "overflow"
        overflow_dir.mkdir(exist_ok=True)
        for extra in frames[target_frames:]:
            extra.replace(overflow_dir / extra.name)
        frames = frames[:target_frames]
    return frames, {
        "source_duration": source_duration,
        "start": start,
        "end": end,
        "sample_duration": sample_duration,
        "target_frames": target_frames,
        "target_frames_mode": target_frames_mode,
        "actual_raw_frames": len(frames),
        "sample_fps": sample_fps,
    }


def save_contact_sheet(frames: list[Path], output: Path) -> None:
    if not frames:
        return
    count = min(12, len(frames))
    indices = [round(index * (len(frames) - 1) / max(1, count - 1)) for index in range(count)]
    thumbs: list[Image.Image] = []
    for index in indices:
        image = Image.open(frames[index]).convert("RGB")
        image.thumbnail((160, 220), Image.Resampling.LANCZOS)
        tile = Image.new("RGB", (180, 250), (20, 22, 26))
        tile.paste(image, ((180 - image.width) // 2, 8))
        ImageDraw.Draw(tile).text((8, 228), f"{index:03d}", fill=(230, 230, 230))
        thumbs.append(tile)
    columns = 6
    rows = (len(thumbs) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * 180, rows * 250), (16, 18, 22))
    for index, thumb in enumerate(thumbs):
        sheet.paste(thumb, ((index % columns) * 180, (index // columns) * 250))
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output)


def save_preview_gif(frames: list[Path], output: Path, fps: int) -> None:
    if not frames:
        return
    duration_ms = max(20, round(1000 / max(1, fps)))
    rendered: list[Image.Image] = []
    for path in frames:
        image = Image.open(path).convert("RGB")
        image.thumbnail((320, 440), Image.Resampling.LANCZOS)
        rendered.append(image.convert("P", palette=Image.Palette.ADAPTIVE))
    output.parent.mkdir(parents=True, exist_ok=True)
    rendered[0].save(
        output,
        save_all=True,
        append_images=rendered[1:],
        duration=duration_ms,
        loop=0,
        disposal=2,
    )


def main() -> None:
    args = parse_args()
    if not args.video.exists():
        raise SystemExit(f"video not found: {args.video}")

    run_dir = (args.run_root / args.motion).resolve()
    if run_dir.exists():
        raise SystemExit(
            f"run directory already exists: {run_dir}. Choose a new --motion run name; existing output is never removed."
        )
    originals_dir = run_dir / "00_originals"
    raw_dir = run_dir / "01_raw"
    qa_dir = run_dir / "02_qa"
    originals_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(args.video, originals_dir / args.video.name)

    frames, extract_info = extract_video_frames(
        args.video,
        raw_dir,
        start=args.start,
        end=args.end,
        duration=args.duration,
        target_frames=args.target_frames,
        fps=args.fps,
    )
    save_contact_sheet(frames, qa_dir / "contact_raw.png")
    save_preview_gif(frames, qa_dir / "preview_raw.gif", args.fps)

    first_size = list(Image.open(frames[0]).size) if frames else [0, 0]
    metrics = {
        "ok": True,
        "video": str(args.video),
        "motion": args.motion,
        "run_dir": str(run_dir),
        "raw_dir": str(raw_dir),
        "qa_dir": str(qa_dir),
        "fps": args.fps,
        "frame_count": len(frames),
        "frame_size": first_size,
        "extract": extract_info,
        "frames": [str(path) for path in frames],
    }
    (run_dir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in metrics.items() if k != "frames"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
