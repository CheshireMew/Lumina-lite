from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from typing import Any

from PIL import Image


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compress Yexi avatar PNG frames to WebP.")
    parser.add_argument("--input-dir", type=Path, required=True, help="Motion directory containing PNG frames.")
    parser.add_argument("--glob", default="*.png", help="Input frame pattern. Default: *.png.")
    parser.add_argument("--quality", type=int, default=90, help="WebP quality. Default: 90.")
    parser.add_argument("--method", type=int, default=6, help="WebP encoder method 0-6. Default: 6.")
    parser.add_argument("--lossless", action="store_true", help="Write lossless WebP instead of lossy WebP.")
    parser.add_argument("--delete-source", action="store_true", help="Delete PNG after WebP is written.")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing WebP files.")
    parser.add_argument("--dry-run", action="store_true", help="Report what would be written without changing files.")
    parser.add_argument("--metrics", type=Path, help="Optional JSON metrics output path.")
    return parser.parse_args()


def compress_frame(
    source: Path,
    *,
    quality: int,
    method: int,
    lossless: bool,
    overwrite: bool,
    delete_source: bool,
    dry_run: bool,
) -> dict[str, Any]:
    target = source.with_suffix(".webp")
    source_size = source.stat().st_size
    if target.exists() and not overwrite:
        return {
            "source": str(source),
            "target": str(target),
            "status": "skipped_exists",
            "source_bytes": source_size,
            "target_bytes": target.stat().st_size,
        }

    if dry_run:
        return {
            "source": str(source),
            "target": str(target),
            "status": "dry_run",
            "source_bytes": source_size,
            "target_bytes": 0,
        }

    with Image.open(source) as opened:
        image = opened.convert("RGBA")
    buffer = io.BytesIO()
    image.save(buffer, "WEBP", quality=quality, method=method, lossless=lossless)
    image.close()
    target.write_bytes(buffer.getvalue())
    target_size = target.stat().st_size
    if delete_source:
        source.unlink()
    return {
        "source": str(source),
        "target": str(target),
        "status": "written",
        "source_bytes": source_size,
        "target_bytes": target_size,
        "source_deleted": bool(delete_source),
    }


def main() -> None:
    args = parse_args()
    input_dir = args.input_dir.resolve()
    if not input_dir.exists() or not input_dir.is_dir():
        raise SystemExit(f"input directory not found: {input_dir}")
    if not 1 <= args.quality <= 100:
        raise SystemExit("--quality must be between 1 and 100")
    if not 0 <= args.method <= 6:
        raise SystemExit("--method must be between 0 and 6")

    frames = sorted(path for path in input_dir.glob(args.glob) if path.is_file())
    if not frames:
        raise SystemExit(f"no frames matched {args.glob!r} in {input_dir}")

    items = [
        compress_frame(
            frame,
            quality=args.quality,
            method=args.method,
            lossless=args.lossless,
            overwrite=args.overwrite,
            delete_source=args.delete_source,
            dry_run=args.dry_run,
        )
        for frame in frames
    ]
    written = [item for item in items if item["status"] == "written"]
    source_bytes = sum(int(item["source_bytes"]) for item in items)
    target_bytes = sum(int(item["target_bytes"]) for item in items if int(item["target_bytes"]) > 0)
    summary: dict[str, Any] = {
        "ok": True,
        "input_dir": str(input_dir),
        "glob": args.glob,
        "quality": args.quality,
        "method": args.method,
        "lossless": bool(args.lossless),
        "delete_source": bool(args.delete_source),
        "dry_run": bool(args.dry_run),
        "frame_count": len(items),
        "written_count": len(written),
        "source_bytes": source_bytes,
        "target_bytes": target_bytes,
        "saved_bytes": max(0, source_bytes - target_bytes),
        "items": items,
    }
    if args.metrics and not args.dry_run:
        args.metrics.parent.mkdir(parents=True, exist_ok=True)
        args.metrics.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in summary.items() if key != "items"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
