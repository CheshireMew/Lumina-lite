from __future__ import annotations

import argparse
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Split a combined Yexi alpha video into motion clips using blank separator frames."
    )
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--names",
        default="",
        help="Optional comma-separated output clip names in timeline order. Defaults to segment_000, segment_001, ...",
    )
    parser.add_argument(
        "--separator-mode",
        choices=("auto", "black", "transparent"),
        default="auto",
        help="How to detect blank separators. Default: auto.",
    )
    parser.add_argument(
        "--black-rgb-threshold",
        type=int,
        default=3,
        help="A black separator frame must have max RGB <= this value. Default: 3.",
    )
    parser.add_argument(
        "--opaque-alpha-threshold",
        type=int,
        default=252,
        help="A black separator frame must have min alpha >= this value. Default: 252.",
    )
    parser.add_argument(
        "--transparent-alpha-threshold",
        type=int,
        default=3,
        help="A transparent separator frame must have max alpha <= this value. Default: 3.",
    )
    parser.add_argument(
        "--min-separator-duration",
        type=float,
        default=0.25,
        help="Shorter separator gaps are ignored and merged into the surrounding clip. Default: 0.25s.",
    )
    parser.add_argument(
        "--min-segment-duration",
        type=float,
        default=1.0,
        help="Detected clips shorter than this are ignored. Default: 1.0s.",
    )
    parser.add_argument("--metrics", type=Path, help="Optional JSON metrics path.")
    parser.add_argument("--dry-run", action="store_true", help="Detect segments but do not write MOV files.")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing output MOV files.")
    return parser.parse_args()


def run_process(args: list[str]) -> str:
    completed = subprocess.run(args, check=False, capture_output=True, text=True)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"command failed: {' '.join(args)}\n{detail}")
    return completed.stdout


def probe_video(video: Path) -> dict[str, Any]:
    raw = run_process(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,avg_frame_rate,r_frame_rate,pix_fmt,codec_name,profile,nb_frames,duration",
            "-of",
            "json",
            str(video),
        ]
    )
    try:
        decoded = strict_json_loads(raw)
    except JsonDocumentError as exc:
        raise RuntimeError("ffprobe returned invalid JSON") from exc
    if not isinstance(decoded, dict):
        raise RuntimeError("ffprobe returned a non-object JSON document")
    streams = decoded.get("streams")
    if not isinstance(streams, list) or not streams:
        raise RuntimeError(f"video stream not found: {video}")
    stream = streams[0]
    if not isinstance(stream, dict):
        raise RuntimeError("ffprobe returned an invalid video stream record")
    fps_text = stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "0/1"
    fps = float(Fraction(fps_text))
    if fps <= 0:
        raise RuntimeError(f"could not determine fps from ffprobe: {fps_text}")
    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "fps": fps,
        "fps_text": fps_text,
        "pix_fmt": stream.get("pix_fmt", ""),
        "codec_name": stream.get("codec_name", ""),
        "profile": stream.get("profile", ""),
        "duration": float(stream.get("duration") or 0.0),
        "nb_frames": int(stream["nb_frames"]) if str(stream.get("nb_frames", "")).isdigit() else 0,
    }


def is_separator_frame(
    rgba: np.ndarray,
    *,
    separator_mode: str,
    black_rgb_threshold: int,
    opaque_alpha_threshold: int,
    transparent_alpha_threshold: int,
) -> bool:
    rgb = rgba[:, :, :3]
    alpha = rgba[:, :, 3]
    black_separator = int(rgb.max()) <= black_rgb_threshold and int(alpha.min()) >= opaque_alpha_threshold
    transparent_separator = int(alpha.max()) <= transparent_alpha_threshold
    if separator_mode == "black":
        return black_separator
    if separator_mode == "transparent":
        return transparent_separator
    return black_separator or transparent_separator


def scan_separator_frames(video: Path, probe: dict[str, Any], args: argparse.Namespace) -> list[bool]:
    width = int(probe["width"])
    height = int(probe["height"])
    frame_size = width * height * 4
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(video),
        "-map",
        "0:v:0",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgba",
        "-",
    ]
    process = subprocess.Popen(command, stdout=subprocess.PIPE)
    if process.stdout is None:
        raise RuntimeError("ffmpeg stdout pipe was not created")

    separators: list[bool] = []
    frame_index = 0
    while True:
        data = process.stdout.read(frame_size)
        if not data:
            break
        if len(data) != frame_size:
            raise RuntimeError(f"partial frame at index {frame_index}: {len(data)} bytes")
        rgba = np.frombuffer(data, dtype=np.uint8).reshape((height, width, 4))
        separators.append(
            is_separator_frame(
                rgba,
                separator_mode=args.separator_mode,
                black_rgb_threshold=args.black_rgb_threshold,
                opaque_alpha_threshold=args.opaque_alpha_threshold,
                transparent_alpha_threshold=args.transparent_alpha_threshold,
            )
        )
        frame_index += 1

    returncode = process.wait()
    if returncode != 0:
        raise RuntimeError(f"ffmpeg raw scan failed: {returncode}")
    return separators


def detect_segments(separators: list[bool], fps: float, args: argparse.Namespace) -> list[dict[str, Any]]:
    active = [not value for value in separators]
    raw_segments: list[tuple[int, int]] = []
    in_segment = False
    start = 0
    for index, value in enumerate(active):
        if value and not in_segment:
            start = index
            in_segment = True
        if in_segment and ((not value) or index == len(active) - 1):
            end = index - 1 if not value else index
            raw_segments.append((start, end))
            in_segment = False

    min_separator_frames = max(1, round(args.min_separator_duration * fps))
    merged: list[tuple[int, int]] = []
    for segment in raw_segments:
        if merged and segment[0] - merged[-1][1] - 1 < min_separator_frames:
            merged[-1] = (merged[-1][0], segment[1])
        else:
            merged.append(segment)

    min_segment_frames = max(1, round(args.min_segment_duration * fps))
    segments = []
    for start_frame, end_frame in merged:
        duration_frames = end_frame - start_frame + 1
        if duration_frames < min_segment_frames:
            continue
        segments.append(
            {
                "start_frame": start_frame,
                "end_frame": end_frame,
                "start": start_frame / fps,
                "end_exclusive": (end_frame + 1) / fps,
                "duration_frames": duration_frames,
                "duration": duration_frames / fps,
            }
        )
    return segments


def split_clip(video: Path, output: Path, start: float, duration: float, overwrite: bool) -> None:
    if output.exists() and not overwrite:
        raise FileExistsError(f"output already exists, pass --overwrite to replace: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg",
        "-y" if overwrite else "-n",
        "-v",
        "error",
        "-ss",
        f"{start:.6f}",
        "-t",
        f"{duration:.6f}",
        "-i",
        str(video),
        "-map",
        "0:v:0",
        "-an",
        "-dn",
        "-c:v",
        "copy",
        str(output),
    ]
    run_process(command)


def main() -> None:
    args = parse_args()
    video = args.video.resolve()
    if not video.exists():
        raise SystemExit(f"video not found: {video}")

    probe = probe_video(video)
    separators = scan_separator_frames(video, probe, args)
    segments = detect_segments(separators, float(probe["fps"]), args)
    names = [item.strip() for item in args.names.split(",") if item.strip()]
    if names:
        if len(segments) != len(names):
            details = ", ".join(
                f"{segment['start']:.3f}s+{segment['duration']:.3f}s" for segment in segments
            )
            raise SystemExit(
                f"detected {len(segments)} segments but got {len(names)} names. "
                f"segments: {details}"
            )
    else:
        names = [f"segment_{index:03d}" for index in range(len(segments))]

    output_dir = args.output_dir.resolve()
    outputs = []
    for name, segment in zip(names, segments, strict=True):
        output = output_dir / f"{name}.mov"
        if not args.dry_run:
            split_clip(video, output, float(segment["start"]), float(segment["duration"]), args.overwrite)
        item = {**segment, "name": name, "output": str(output)}
        outputs.append(item)

    summary: dict[str, Any] = {
        "ok": True,
        "video": str(video),
        "output_dir": str(output_dir),
        "dry_run": bool(args.dry_run),
        "separator_mode": args.separator_mode,
        "black_rgb_threshold": args.black_rgb_threshold,
        "opaque_alpha_threshold": args.opaque_alpha_threshold,
        "transparent_alpha_threshold": args.transparent_alpha_threshold,
        "probe": probe,
        "frame_count": len(separators),
        "separator_frames": int(sum(separators)),
        "names_from_args": bool(args.names.strip()),
        "segments": outputs,
    }

    metrics = args.metrics or (output_dir / "split_metrics.json")
    if not args.dry_run:
        metrics.parent.mkdir(parents=True, exist_ok=True)
        metrics.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
