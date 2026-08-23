from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

DEFAULT_MAX_BLOB_BYTES = 10 * 1024 * 1024
ZERO_SHA = "0" * 40
GENERATED_PREFIXES = (
    ".mypy_cache/",
    ".pip-cache/",
    ".pyinstaller-cache/",
    ".pytest_cache/",
    ".ruff_cache/",
    ".venv-lite/",
    "archive/builds/",
    "build_lite/",
    "dist_lite/",
    "node_modules/",
    "outputs/",
    "python_backend/packaging/build/",
)
GENERATED_SUFFIXES = (".exe", ".out", ".pkg", ".pyz")
RETIRED_PREFIXES = (
    "automation/",
    "example/",
    "public/",
    "python_backend/",
    "voiceprint_profiles/",
)


class RepositoryGuardError(RuntimeError):
    pass


def review_repository(
    repository: str | Path,
    *,
    base: str = "",
    head: str = "HEAD",
    maximum_blob_bytes: int = DEFAULT_MAX_BLOB_BYTES,
    all_history: bool = False,
) -> dict[str, Any]:
    root = Path(repository).resolve(strict=True)
    if maximum_blob_bytes <= 0:
        raise RepositoryGuardError("maximum_blob_bytes_must_be_positive")
    resolved_head = _git_text(root, "rev-parse", "--verify", head)
    normalized_base = str(base or "").strip()
    if all_history:
        resolved_base = ""
        object_lines = _git_text(root, "rev-list", "--objects", "--all").splitlines()
        mode = "all-history"
    elif normalized_base and normalized_base != ZERO_SHA:
        resolved_base = _git_text(root, "rev-parse", "--verify", normalized_base)
        revision = f"{resolved_base}..{resolved_head}"
        object_lines = _git_text(root, "rev-list", "--objects", revision).splitlines()
        mode = "revision-range"
    else:
        resolved_base = ""
        object_lines = _git_text(
            root,
            "ls-tree",
            "-r",
            "--format=%(objectname) %(path)",
            resolved_head,
        ).splitlines()
        mode = "head-tree"

    blob_objects = _blob_objects(root, object_lines)
    violations: list[dict[str, Any]] = []
    for object_id, path, size in blob_objects:
        normalized_path = path.replace("\\", "/").lstrip("./")
        generated = normalized_path.startswith(GENERATED_PREFIXES) or normalized_path.endswith(
            GENERATED_SUFFIXES
        )
        if mode != "all-history" and normalized_path.startswith(RETIRED_PREFIXES):
            violations.append(
                {
                    "code": "retired_path_in_history",
                    "path": normalized_path,
                    "object": object_id,
                    "bytes": size,
                }
            )
        elif generated:
            violations.append(
                {
                    "code": "generated_artifact_in_history",
                    "path": normalized_path,
                    "object": object_id,
                    "bytes": size,
                }
            )
        elif size > maximum_blob_bytes:
            violations.append(
                {
                    "code": "oversized_blob_in_history",
                    "path": normalized_path,
                    "object": object_id,
                    "bytes": size,
                    "limit": maximum_blob_bytes,
                }
            )
    violations.sort(key=lambda item: (str(item["path"]), str(item["object"])))
    return {
        "schema": "lumina-lite-repository-guard/v1",
        "status": "passed" if not violations else "failed",
        "repository": str(root),
        "mode": mode,
        "base": resolved_base,
        "head": resolved_head,
        "maximum_blob_bytes": maximum_blob_bytes,
        "checked_blob_count": len(blob_objects),
        "violations": violations,
    }


def _blob_objects(
    root: Path,
    lines: list[str],
) -> list[tuple[str, str, int]]:
    object_paths: list[tuple[str, str]] = []
    for line in lines:
        object_id, separator, path = line.partition(" ")
        if not separator or not path:
            continue
        object_paths.append((object_id, path))
    details = _git_object_details(root, [object_id for object_id, _path in object_paths])
    return [
        (object_id, path, details[object_id][1])
        for object_id, path in object_paths
        if details[object_id][0] == "blob"
    ]


def _git_object_details(
    root: Path,
    object_ids: list[str],
) -> dict[str, tuple[str, int]]:
    unique_ids = tuple(dict.fromkeys(object_ids))
    if not unique_ids:
        return {}
    try:
        completed = subprocess.run(
            [
                "git",
                "cat-file",
                "--batch-check=%(objectname) %(objecttype) %(objectsize)",
            ],
            cwd=root,
            input=("\n".join(unique_ids) + "\n").encode("ascii"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RepositoryGuardError(f"git_probe_failed:{type(exc).__name__}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RepositoryGuardError(detail or "git_probe_failed")
    details: dict[str, tuple[str, int]] = {}
    for line in completed.stdout.decode("utf-8", errors="strict").splitlines():
        object_id, object_type, raw_size = line.split(" ", 2)
        details[object_id] = (object_type, int(raw_size))
    missing_ids = [object_id for object_id in unique_ids if object_id not in details]
    if missing_ids:
        raise RepositoryGuardError("git_probe_incomplete")
    return details


def _git_text(root: Path, *arguments: str) -> str:
    try:
        completed = subprocess.run(
            ["git", *arguments],
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RepositoryGuardError(f"git_probe_failed:{type(exc).__name__}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RepositoryGuardError(detail or "git_probe_failed")
    return completed.stdout.decode("utf-8", errors="strict").strip()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reject newly introduced generated artifacts and oversized Git blobs.",
    )
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--max-blob-bytes", type=int, default=DEFAULT_MAX_BLOB_BYTES)
    parser.add_argument(
        "--all-history",
        action="store_true",
        help="Review every blob reachable from local refs instead of only a revision range.",
    )
    args = parser.parse_args(argv)
    try:
        payload = review_repository(
            args.repository,
            base=args.base,
            head=args.head,
            maximum_blob_bytes=args.max_blob_bytes,
            all_history=args.all_history,
        )
    except (OSError, RepositoryGuardError) as exc:
        print(
            json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 2
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
