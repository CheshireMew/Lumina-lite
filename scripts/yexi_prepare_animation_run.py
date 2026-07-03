from __future__ import annotations

import argparse
import json
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw


DEFAULT_FRONT_REFERENCE = Path("C:/Users/Lenovo/Downloads/夜希图片集/设定集/正身图.png")
DEFAULT_VIEW_REFERENCE = Path("C:/Users/Lenovo/Downloads/夜希图片集/设定集/三视图.png")
DEFAULT_OUTPUT_ROOT = Path("work/yexi-animation")
DEFAULT_KEY = "#00FF00"
PROPORTION_CONTRACT = (
    "Strict body proportion lock from the front reference: excluding the ahoge curl, "
    "the full visible character height is about 3.35 head-heights. The main head height "
    "from hair/ear silhouette top to chin is about 30% of total height. The body below "
    "the chin is only about 2.35 head-heights. Keep the head very large, the torso and "
    "legs short and chibi, and the chunky shoes large. Do not draw a taller 4-head, "
    "5-head, or normal-proportioned body."
)


@dataclass(frozen=True)
class MotionSpec:
    name: str
    frames: int
    fps: int
    loop: bool
    intent: str
    notes: tuple[str, ...]


MOTIONS = (
    MotionSpec(
        "idle",
        16,
        12,
        True,
        "Calm breathing loop with tiny hair, ear, brooch, and skirt follow-through.",
        (
            "Keep the first and last frames visually close so the loop does not pop.",
            "Do not change outfit, face proportions, sock pattern, earrings, or brooch.",
            "Motion must be subtle but visible at desktop-window size.",
            "Keep the red-eyed mischievous gaze and tiny fang smile; do not insert a closed-eye happy expression or a big grin.",
        ),
    ),
    MotionSpec(
        "blink",
        8,
        16,
        False,
        "Short blink while preserving the mischievous smile and red-eye expression.",
        (
            "Only eyelids and tiny head/hair response should move.",
            "Do not redraw the whole face differently between frames.",
        ),
    ),
    MotionSpec(
        "listening",
        16,
        12,
        True,
        "Attentive listening loop with slight head lift, stable gaze, and responsive cat ears.",
        (
            "Ears may twitch more than idle, but body motion stays restrained.",
            "Keep eye direction and expression consistent with the character.",
        ),
    ),
    MotionSpec(
        "thinking",
        20,
        12,
        True,
        "Small head tilt and focused expression, with delayed hair and accessory motion.",
        (
            "No question marks, icons, UI, or floating effects.",
            "Do not add props; use posture and expression only.",
        ),
    ),
    MotionSpec(
        "speaking",
        16,
        12,
        True,
        "Natural talking loop with readable mouth shapes and light body motion.",
        (
            "Mouth shapes should vary clearly without destroying the original grin.",
            "Avoid large head redraws; the face identity must stay locked.",
        ),
    ),
    MotionSpec(
        "happy",
        12,
        12,
        False,
        "Brief delighted reaction that keeps Nyxie's slightly mischievous personality.",
        (
            "Expression can brighten, but do not turn the character into a different personality.",
            "No detached sparkles, hearts, text, or effects.",
        ),
    ),
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepare a high-quality Yexi animation-strip run folder."
    )
    parser.add_argument("--front-reference", type=Path, default=DEFAULT_FRONT_REFERENCE)
    parser.add_argument("--view-reference", type=Path, default=DEFAULT_VIEW_REFERENCE)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--run-id", default="")
    parser.add_argument("--frame-width", type=int, default=1024)
    parser.add_argument("--frame-height", type=int, default=1536)
    parser.add_argument("--chroma-key", default=DEFAULT_KEY)
    parser.add_argument("--force", action="store_true")
    return parser.parse_args()


def ensure_reference(path: Path, label: str) -> Path:
    path = path.expanduser().resolve()
    if not path.exists():
        raise SystemExit(f"{label} reference not found: {path}")
    return path


def copy_reference(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def create_layout_guide(path: Path, motion: MotionSpec, frame_width: int, frame_height: int) -> None:
    width = frame_width * motion.frames
    image = Image.new("RGBA", (width, frame_height), (0, 255, 0, 255))
    draw = ImageDraw.Draw(image)
    margin_x = round(frame_width * 0.08)
    margin_top = round(frame_height * 0.04)
    margin_bottom = round(frame_height * 0.035)
    baseline = frame_height - margin_bottom
    for index in range(motion.frames):
        left = index * frame_width
        right = left + frame_width
        safe_box = (
            left + margin_x,
            margin_top,
            right - margin_x,
            baseline,
        )
        draw.rectangle((left, 0, right - 1, frame_height - 1), outline=(0, 120, 0, 255), width=2)
        draw.rectangle(safe_box, outline=(255, 255, 255, 220), width=3)
        center_x = left + frame_width // 2
        draw.line((center_x, margin_top, center_x, baseline), fill=(255, 255, 255, 160), width=2)
        draw.line((left + margin_x, baseline, right - margin_x, baseline), fill=(255, 255, 255, 200), width=3)
        draw.text((left + 20, 18), f"{motion.name} {index:02d}", fill=(255, 255, 255, 230))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)


def prompt_for_motion(motion: MotionSpec, frame_width: int, frame_height: int, chroma_key: str) -> str:
    notes = "\n".join(f"- {note}" for note in motion.notes)
    return f"""Create one high-quality horizontal animation strip for Lumina character Yexi / 夜希.

Use the attached front reference as the identity source of truth. Use the attached three-view image only as secondary reference for side/back costume construction. Use the attached layout guide only for slot count, centering, safe padding, and baseline. Do not draw guide lines, labels, boxes, borders, or text.

Output exactly {motion.frames} complete full-body frames in one left-to-right row. Each frame slot is {frame_width}x{frame_height}. Keep one centered complete character per slot. Background must be a perfectly flat pure chroma key color {chroma_key}; do not use gradients, shadows, scenery, checkerboard, white background, black background, or transparent background.
Leave generous empty green padding inside every slot: at least 12% of the slot width on both the left and right sides of the full hair/skirt silhouette, and at least 4% of the slot height above the ahoge and below the shoes. No hair, ears, hands, skirt, shoes, or accessories may touch or cross a slot boundary.

Identity lock:
- Same black cat ears with white inner tufts.
- Same short black bob hair with blue-purple tips and visible loose hair strands.
- Same red eyes, small fang smile, and mischievous expression language.
- Same black gothic dress, capelet, white trims, lavender ruffles, red gem brooch, crescent moon hair charm, asymmetric socks, and chunky black shoes.
- Preserve face proportions, hair volume, sock stripes, ear shape, brooch design, shoe shape, and accessory side.
- The character must not become a different chibi, different age, different outfit, or different palette between frames.

Proportion lock:
- {PROPORTION_CONTRACT}
- Head width should remain the dominant silhouette feature, wider than the torso and skirt.
- The chin-to-shoe body height should stay around 2.35 times the main head height.
- The total character should read as about 3.35 heads tall, not a long-legged chibi.

Motion: {motion.intent}

Motion requirements:
{notes}
- Keep apparent scale stable across frames.
- Keep foot baseline stable unless the action intentionally lifts the body.
- Move the pose within each slot; do not resize the character frame to frame.
- Keep the full character silhouette inside each invisible slot with clear green gutters between neighboring frames.
- First and last frames should connect cleanly when looped if the motion is a loop.

Extraction requirements:
- Crisp high-quality anime illustration edges.
- No green or green-adjacent colors inside the character, highlights, shadows, props, or effects.
- No detached effects, speed lines, dust, glow, halo, floor shadow, text, symbols, or UI.
- Hair tips, ear fur, lace, ruffles, jewelry, eye whites, and sock stripes must be clean enough for transparent-background extraction.
"""


def write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    args = parse_args()
    front_reference = ensure_reference(args.front_reference, "front")
    view_reference = ensure_reference(args.view_reference, "view")
    run_id = args.run_id or datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = (args.output_root / run_id).resolve()
    if run_dir.exists() and not args.force:
        raise SystemExit(f"run directory already exists: {run_dir}; pass --force to reuse it")

    for relative in (
        "references",
        "references/layout-guides",
        "prompts",
        "generated-strips",
        "frames",
        "qa",
    ):
        (run_dir / relative).mkdir(parents=True, exist_ok=True)

    copy_reference(front_reference, run_dir / "references" / "front-reference.png")
    copy_reference(view_reference, run_dir / "references" / "view-reference.png")

    for motion in MOTIONS:
        create_layout_guide(
            run_dir / "references" / "layout-guides" / f"{motion.name}.png",
            motion,
            args.frame_width,
            args.frame_height,
        )
        (run_dir / "prompts" / f"{motion.name}.md").write_text(
            prompt_for_motion(motion, args.frame_width, args.frame_height, args.chroma_key),
            encoding="utf-8",
        )

    request = {
        "character_id": "yexi",
        "display_name": "夜希",
        "source_of_truth": "references/front-reference.png",
        "secondary_reference": "references/view-reference.png",
        "chroma_key": args.chroma_key,
        "frame_width": args.frame_width,
        "frame_height": args.frame_height,
        "motions": [
            {
                "name": motion.name,
                "frames": motion.frames,
                "fps": motion.fps,
                "loop": motion.loop,
                "prompt": f"prompts/{motion.name}.md",
                "layout_guide": f"references/layout-guides/{motion.name}.png",
                "strip_output": f"generated-strips/{motion.name}.png",
            }
            for motion in MOTIONS
        ],
        "acceptance": {
            "transparent_rgb_residue_pixels": 0,
            "remaining_green_edge_pixels": 0,
            "visual_backgrounds": ["checker", "black", "white", "magenta"],
        },
    }
    write_json(run_dir / "request.json", request)
    print(run_dir)


if __name__ == "__main__":
    main()
