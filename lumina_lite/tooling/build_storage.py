from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import stat as stat_module
import sys
from ctypes import wintypes
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from lumina_lite.atomic_io import atomic_write_json

GIB = 1024**3
DEFAULT_MAXIMUM_MANAGED_BYTES = 4 * GIB
DEFAULT_MINIMUM_FREE_BYTES = 5 * GIB
DEFAULT_EXPECTED_NEW_BYTES = 1 * GIB
DEFAULT_ARCHIVE_KEEP_COUNT = 3

MAXIMUM_MANAGED_BYTES_ENV = "LUMINA_LITE_BUILD_MAX_MANAGED_BYTES"
MINIMUM_FREE_BYTES_ENV = "LUMINA_LITE_BUILD_MIN_FREE_BYTES"
EXPECTED_NEW_BYTES_ENV = "LUMINA_LITE_BUILD_EXPECTED_NEW_BYTES"
ARCHIVE_KEEP_COUNT_ENV = "LUMINA_LITE_BUILD_ARCHIVE_KEEP"

ARCHIVE_ROOT = Path("archive/builds")
ACTIVE_OUTPUTS = (
    Path("dist_lite"),
    Path("build_lite"),
    Path(".pyinstaller-cache"),
)
MANIFEST_ROOT = Path("outputs/storage/build-runs")
REGISTERED_ROOTS = (ARCHIVE_ROOT, *ACTIVE_OUTPUTS, MANIFEST_ROOT)
ROOT_ARTIFACT_CLASSES = {
    ARCHIVE_ROOT: "deliverable",
    Path("dist_lite"): "deliverable",
    Path("build_lite"): "temporary",
    Path(".pyinstaller-cache"): "cache",
    MANIFEST_ROOT: "evidence",
}
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


class BuildStorageError(RuntimeError):
    pass


@dataclass(frozen=True)
class BuildStoragePolicy:
    maximum_managed_bytes: int = DEFAULT_MAXIMUM_MANAGED_BYTES
    minimum_free_bytes: int = DEFAULT_MINIMUM_FREE_BYTES
    expected_new_bytes: int = DEFAULT_EXPECTED_NEW_BYTES
    archive_keep_count: int = DEFAULT_ARCHIVE_KEEP_COUNT

    @classmethod
    def from_environment(
        cls,
        environment: Mapping[str, str] | None = None,
    ) -> BuildStoragePolicy:
        source = os.environ if environment is None else environment
        return cls(
            maximum_managed_bytes=_positive_integer(
                source.get(MAXIMUM_MANAGED_BYTES_ENV),
                default=DEFAULT_MAXIMUM_MANAGED_BYTES,
                label=MAXIMUM_MANAGED_BYTES_ENV,
            ),
            minimum_free_bytes=_nonnegative_integer(
                source.get(MINIMUM_FREE_BYTES_ENV),
                default=DEFAULT_MINIMUM_FREE_BYTES,
                label=MINIMUM_FREE_BYTES_ENV,
            ),
            expected_new_bytes=_positive_integer(
                source.get(EXPECTED_NEW_BYTES_ENV),
                default=DEFAULT_EXPECTED_NEW_BYTES,
                label=EXPECTED_NEW_BYTES_ENV,
            ),
            archive_keep_count=_positive_integer(
                source.get(ARCHIVE_KEEP_COUNT_ENV),
                default=DEFAULT_ARCHIVE_KEEP_COUNT,
                label=ARCHIVE_KEEP_COUNT_ENV,
            ),
        )


def preflight_build_storage(
    workspace_root: str | Path,
    *,
    run_id: str,
    policy: BuildStoragePolicy | None = None,
) -> dict[str, Any]:
    root = _workspace_root(workspace_root)
    normalized_run_id = _run_id(run_id)
    selected_policy = policy or BuildStoragePolicy.from_environment()
    manifest_root = _owned_path(root, MANIFEST_ROOT)
    _mark_abandoned_runs(root, manifest_root, current_run_id=normalized_run_id)

    try:
        snapshot = registered_roots_inventory(root)
        global_objects = {
            str(item["identity"]): item for item in snapshot["objects"]
        }
        archive_root = _owned_path(root, ARCHIVE_ROOT)
        archive_entries = _archive_entries(
            archive_root,
            root,
            global_objects=global_objects,
        )
    except (BuildStorageError, OSError) as exc:
        return _blocked_measurement_manifest(
            root,
            normalized_run_id,
            selected_policy,
            error=str(exc),
        )

    roots_by_path = {
        str(entry["path"]): entry for entry in snapshot["roots"]
    }
    active_entries = [
        roots_by_path[relative.as_posix()]
        for relative in ACTIVE_OUTPUTS
        if roots_by_path[relative.as_posix()]["exists"]
    ]
    archive_bytes = sum(int(entry["logical_bytes"]) for entry in archive_entries)
    active_bytes = sum(int(entry["logical_bytes"]) for entry in active_entries)
    active_allocated_bytes = sum(
        int(entry["filesystem_allocated_bytes"])
        for entry in active_entries
    )
    current_allocated_bytes = int(
        snapshot["totals"]["filesystem_allocated_bytes"]
    )
    expected_new_bytes = max(
        selected_policy.expected_new_bytes,
        active_allocated_bytes,
    )
    projected_managed_bytes = current_allocated_bytes + expected_new_bytes
    projected_archive_count = len(archive_entries) + (1 if active_entries else 0)
    disk_usage = shutil.disk_usage(root)
    free_bytes = disk_usage.free

    reasons: list[dict[str, Any]] = []
    if projected_managed_bytes > selected_policy.maximum_managed_bytes:
        reasons.append(
            {
                "code": "managed_capacity_exceeded",
                "actual": projected_managed_bytes,
                "limit": selected_policy.maximum_managed_bytes,
            }
        )
    if free_bytes - expected_new_bytes < selected_policy.minimum_free_bytes:
        reasons.append(
            {
                "code": "minimum_free_space_not_preserved",
                "actual": free_bytes,
                "required_after_write": selected_policy.minimum_free_bytes,
                "expected_new_bytes": expected_new_bytes,
            }
        )
    if projected_archive_count > selected_policy.archive_keep_count:
        reasons.append(
            {
                "code": "archive_retention_exceeded",
                "actual": projected_archive_count,
                "limit": selected_policy.archive_keep_count,
            }
        )

    cleanup_candidates = _cleanup_candidates(
        archive_entries,
        current_allocated_bytes=current_allocated_bytes,
        expected_new_bytes=expected_new_bytes,
        projected_archive_count=projected_archive_count,
        policy=selected_policy,
    )
    cleanup_identity = _cleanup_identity_summary(
        cleanup_candidates,
        archive_entries,
        global_objects,
    )
    status = "passed" if not reasons else "blocked"
    payload: dict[str, Any] = {
        "schema": "lumina-lite-build-storage-run/v2",
        "run_id": normalized_run_id,
        "producer": "windows-package-build",
        "status": status,
        "started_at": _now(),
        "pid": os.getpid(),
        "workspace_root": str(root),
        "managed_root": str(archive_root),
        "registered_roots": snapshot["roots"],
        "measurement": snapshot["measurement"],
        "policy": asdict(selected_policy),
        "preflight": {
            "measurement_status": "measured",
            "archive_count": len(archive_entries),
            "archive_bytes": archive_bytes,
            "active_output_bytes": active_bytes,
            "logical_path_bytes": snapshot["totals"]["logical_path_bytes"],
            "filesystem_allocated_bytes": current_allocated_bytes,
            "managed_unique_bytes": snapshot["totals"]["managed_unique_bytes"],
            "managed_object_count": snapshot["totals"]["managed_object_count"],
            "expected_new_bytes": expected_new_bytes,
            "projected_managed_bytes": projected_managed_bytes,
            "projected_filesystem_allocated_bytes": projected_managed_bytes,
            "projected_archive_count": projected_archive_count,
            "free_bytes": free_bytes,
            "filesystem_capacity_bytes": disk_usage.total,
            "reasons": reasons,
            "object_baseline": _object_baseline(snapshot["objects"]),
        },
        "active_outputs": active_entries,
        "cleanup": {
            "mode": "report-only",
            "authorized": False,
            "candidates": cleanup_candidates,
            "candidate_bytes": sum(
                int(entry["logical_bytes"]) for entry in cleanup_candidates
            ),
            "candidate_allocated_bytes": sum(
                int(entry["filesystem_allocated_bytes"])
                for entry in cleanup_candidates
            ),
            **cleanup_identity,
        },
    }
    atomic_write_json(_manifest_path(root, normalized_run_id), payload)
    return payload


def finalize_build_storage(
    workspace_root: str | Path,
    *,
    run_id: str,
    status: str,
    failure: str = "",
) -> dict[str, Any]:
    root = _workspace_root(workspace_root)
    normalized_run_id = _run_id(run_id)
    if status not in {"completed", "failed"}:
        raise BuildStorageError(f"invalid_final_status:{status}")
    manifest_path = _manifest_path(root, normalized_run_id)
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise BuildStorageError(f"storage_manifest_not_found:{manifest_path}") from exc
    if payload.get("run_id") != normalized_run_id:
        raise BuildStorageError("storage_manifest_run_id_mismatch")
    if payload.get("workspace_root") != str(root):
        raise BuildStorageError("storage_manifest_workspace_mismatch")
    snapshot = registered_roots_inventory(root)
    before = {
        str(item["identity"]): item
        for item in payload.get("preflight", {}).get("object_baseline", [])
        if isinstance(item, dict) and item.get("identity")
    }
    after = {
        str(item["identity"]): item for item in snapshot["objects"]
    }
    before_ids = set(before)
    after_ids = set(after)
    added = [after[identity] for identity in sorted(after_ids - before_ids)]
    reused = [after[identity] for identity in sorted(after_ids & before_ids)]
    removed = [before[identity] for identity in sorted(before_ids - after_ids)]
    payload.update(
        {
            "status": status,
            "finished_at": _now(),
            "failure": failure.strip()[:2000] if status == "failed" else "",
            "owned_inventory": snapshot["roots"],
            "measurement": snapshot["measurement"],
            "storage_totals": snapshot["totals"],
            "artifact_class_totals": snapshot["artifact_class_totals"],
            "object_changes": {
                "added": _object_summary(added),
                "reused": _object_summary(reused),
                "removed": _object_summary(removed),
            },
            "managed_bytes": snapshot["totals"]["logical_path_bytes"],
            "managed_allocated_bytes": snapshot["totals"][
                "filesystem_allocated_bytes"
            ],
            "terminal_measurement_boundary": (
                "Immediately before the atomic terminal-manifest commit; "
                "the bounded manifest write is the final producer write."
            ),
        }
    )
    atomic_write_json(manifest_path, payload)
    return payload


def _cleanup_candidates(
    archive_entries: list[dict[str, Any]],
    *,
    current_allocated_bytes: int,
    expected_new_bytes: int,
    projected_archive_count: int,
    policy: BuildStoragePolicy,
) -> list[dict[str, Any]]:
    ordered = sorted(
        archive_entries,
        key=lambda entry: (float(entry["modified_at_epoch"]), str(entry["path"])),
    )
    candidates: list[dict[str, Any]] = []
    projected_count = projected_archive_count
    projected_bytes = current_allocated_bytes + expected_new_bytes
    for entry in ordered:
        if (
            projected_count <= policy.archive_keep_count
            and projected_bytes <= policy.maximum_managed_bytes
        ):
            break
        candidate = {
            "path": entry["path"],
            "bytes": entry["bytes"],
            "logical_bytes": entry["logical_bytes"],
            "filesystem_allocated_bytes": entry[
                "filesystem_allocated_bytes"
            ],
            "managed_unique_bytes": entry["managed_unique_bytes"],
            "exclusive_reclaimable_bytes": entry[
                "exclusive_reclaimable_bytes"
            ],
            "reason": "retention_or_capacity",
        }
        candidates.append(candidate)
        projected_count -= 1
        projected_bytes -= int(entry["exclusive_reclaimable_bytes"])
    return candidates


def _mark_abandoned_runs(
    workspace_root: Path,
    manifest_root: Path,
    *,
    current_run_id: str,
) -> None:
    if not manifest_root.is_dir():
        return
    snapshot: dict[str, Any] | None = None
    snapshot_error = ""
    for path in manifest_root.glob("*.json"):
        if path.stem == current_run_id:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if payload.get("status") != "passed":
            continue
        if snapshot is None and not snapshot_error:
            try:
                snapshot = registered_roots_inventory(workspace_root)
            except (BuildStorageError, OSError) as exc:
                snapshot_error = str(exc)
        payload["status"] = "interrupted"
        payload["finished_at"] = _now()
        payload["failure"] = "A later build preflight found this run without a terminal status."
        if snapshot is not None:
            payload["owned_inventory"] = snapshot["roots"]
            payload["storage_totals"] = snapshot["totals"]
            payload["artifact_class_totals"] = snapshot[
                "artifact_class_totals"
            ]
            payload["measurement"] = snapshot["measurement"]
        else:
            payload["terminal_inventory_error"] = snapshot_error
        atomic_write_json(path, payload)


def list_storage_roots(
    workspace_root: str | Path,
) -> list[dict[str, Any]]:
    root = _workspace_root(workspace_root)
    return [
        {
            "path": relative.as_posix(),
            "artifact_class": ROOT_ARTIFACT_CLASSES[relative],
            "resolved": str(_owned_path(root, relative)),
            "exists": _owned_path(root, relative).exists(),
        }
        for relative in REGISTERED_ROOTS
    ]


def registered_roots_inventory(
    workspace_root: str | Path,
) -> dict[str, Any]:
    root = _workspace_root(workspace_root)
    root_entries: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    for relative in REGISTERED_ROOTS:
        entry, root_records = _scan_storage_path(
            _owned_path(root, relative),
            root,
            artifact_class=ROOT_ARTIFACT_CLASSES[relative],
        )
        root_entries.append(entry)
        records.extend(root_records)
    objects = _aggregate_managed_objects(records)
    filesystems = sorted({str(record["filesystem_id"]) for record in records})
    return {
        "roots": root_entries,
        "objects": objects,
        "totals": _storage_totals(records, objects),
        "artifact_class_totals": _artifact_class_totals(records),
        "measurement": {
            "status": "measured",
            "captured_at": _now(),
            "platform": sys.platform,
            "registered_root_count": len(root_entries),
            "filesystem_count": len(filesystems),
            "filesystem_ids": filesystems,
            "allocation_source": (
                "GetFileInformationByHandleEx(FileStandardInfo.AllocationSize)"
                if os.name == "nt"
                else "stat.st_blocks*512"
            ),
            "identity_source": "stat.st_dev+stat.st_ino+stat.st_nlink",
            "allocation_scope": (
                "File content allocation; directory metadata and unknown "
                "shared extents are not attributed."
            ),
        },
    }


def filesystem_allocated_bytes(path: str | Path) -> int:
    selected = Path(path)
    if os.name == "nt":
        return _windows_filesystem_allocated_bytes(selected)
    stat_result = selected.stat(follow_symlinks=False)
    blocks = getattr(stat_result, "st_blocks", None)
    if isinstance(blocks, int) and blocks >= 0:
        return blocks * 512
    raise BuildStorageError(f"filesystem_allocated_bytes_unavailable:{selected}")


def managed_object_identity(path: str | Path) -> str:
    selected = Path(path)
    stat_result = selected.stat(follow_symlinks=False)
    if stat_result.st_ino <= 0:
        raise BuildStorageError(f"managed_object_identity_unavailable:{selected}")
    return f"{stat_result.st_dev}:{stat_result.st_ino}"


def _windows_filesystem_allocated_bytes(path: Path) -> int:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class FileStandardInfo(ctypes.Structure):
        _fields_ = [
            ("allocation_size", ctypes.c_longlong),
            ("end_of_file", ctypes.c_longlong),
            ("number_of_links", wintypes.DWORD),
            ("delete_pending", wintypes.BOOLEAN),
            ("directory", wintypes.BOOLEAN),
        ]

    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    get_information = kernel32.GetFileInformationByHandleEx
    get_information.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    get_information.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    file_share_read_write_delete = 0x00000001 | 0x00000002 | 0x00000004
    open_existing = 3
    file_attribute_normal = 0x00000080
    invalid_handle_value = ctypes.c_void_p(-1).value
    handle = create_file(
        str(path),
        0,
        file_share_read_write_delete,
        None,
        open_existing,
        file_attribute_normal,
        None,
    )
    if handle == invalid_handle_value:
        error = ctypes.get_last_error()
        raise OSError(error, os.strerror(error), str(path))
    try:
        information = FileStandardInfo()
        if not get_information(
            handle,
            1,
            ctypes.byref(information),
            ctypes.sizeof(information),
        ):
            error = ctypes.get_last_error()
            raise OSError(error, os.strerror(error), str(path))
        if information.directory:
            raise BuildStorageError(
                f"filesystem_allocation_requested_for_directory:{path}"
            )
        allocation_size = int(information.allocation_size)
        if allocation_size < 0:
            raise BuildStorageError(
                f"filesystem_allocated_bytes_invalid:{path}"
            )
        return allocation_size
    finally:
        close_handle(handle)


def _scan_storage_path(
    path: Path,
    workspace_root: Path,
    *,
    artifact_class: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    resolved = path.resolve(strict=False)
    try:
        relative = resolved.relative_to(workspace_root)
    except ValueError as exc:
        raise BuildStorageError(f"owned_path_outside_workspace:{resolved}") from exc
    if not path.exists():
        return (
            {
                "path": relative.as_posix(),
                "artifact_class": artifact_class,
                "exists": False,
                "kind": "directory",
                "bytes": 0,
                "logical_bytes": 0,
                "filesystem_allocated_bytes": 0,
                "managed_unique_bytes": 0,
                "managed_object_count": 0,
                "modified_at_epoch": 0.0,
            },
            [],
        )
    files = _walk_managed_files(path)
    records = [
        _file_storage_record(
            file_path,
            workspace_root,
            root_relative=relative,
            artifact_class=artifact_class,
        )
        for file_path in files
    ]
    objects = _aggregate_managed_objects(records)
    totals = _storage_totals(records, objects)
    return (
        {
            "path": relative.as_posix(),
            "artifact_class": artifact_class,
            "exists": True,
            "kind": "directory" if path.is_dir() else "file",
            "bytes": totals["logical_path_bytes"],
            "logical_bytes": totals["logical_path_bytes"],
            "filesystem_allocated_bytes": totals[
                "filesystem_allocated_bytes"
            ],
            "managed_unique_bytes": totals["managed_unique_bytes"],
            "managed_object_count": totals["managed_object_count"],
            "modified_at_epoch": path.stat().st_mtime,
        },
        records,
    )


def _walk_managed_files(path: Path) -> list[Path]:
    files: list[Path] = []
    stack = [path]
    while stack:
        current = stack.pop()
        stat_result = current.lstat()
        if _is_reparse_point(current, stat_result):
            raise BuildStorageError(f"owned_path_contains_reparse_point:{current}")
        if stat_module.S_ISDIR(stat_result.st_mode):
            stack.extend(sorted(current.iterdir(), reverse=True))
        elif stat_module.S_ISREG(stat_result.st_mode):
            files.append(current)
        else:
            raise BuildStorageError(f"owned_path_is_not_regular:{current}")
    return sorted(files)


def _is_reparse_point(path: Path, stat_result: os.stat_result) -> bool:
    attributes = int(getattr(stat_result, "st_file_attributes", 0))
    reparse_flag = int(
        getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )
    return path.is_symlink() or bool(attributes & reparse_flag)


def _file_storage_record(
    path: Path,
    workspace_root: Path,
    *,
    root_relative: Path,
    artifact_class: str,
) -> dict[str, Any]:
    stat_result = path.stat(follow_symlinks=False)
    link_count = int(stat_result.st_nlink)
    if link_count <= 0:
        raise BuildStorageError(f"managed_object_link_count_unavailable:{path}")
    try:
        relative = path.resolve(strict=True).relative_to(workspace_root)
    except ValueError as exc:
        raise BuildStorageError(f"owned_path_outside_workspace:{path}") from exc
    return {
        "identity": managed_object_identity(path),
        "path": relative.as_posix(),
        "registered_root": root_relative.as_posix(),
        "artifact_class": artifact_class,
        "logical_bytes": int(stat_result.st_size),
        "filesystem_allocated_bytes": filesystem_allocated_bytes(path),
        "link_count": link_count,
        "filesystem_id": str(stat_result.st_dev),
    }


def _aggregate_managed_objects(
    records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    objects: dict[str, dict[str, Any]] = {}
    for record in records:
        identity = str(record["identity"])
        current = objects.get(identity)
        if current is None:
            current = {
                "identity": identity,
                "logical_bytes": int(record["logical_bytes"]),
                "filesystem_allocated_bytes": int(
                    record["filesystem_allocated_bytes"]
                ),
                "link_count": int(record["link_count"]),
                "filesystem_id": str(record["filesystem_id"]),
                "paths": [],
                "registered_roots": [],
                "artifact_classes": [],
            }
            objects[identity] = current
        elif (
            int(current["logical_bytes"]) != int(record["logical_bytes"])
            or int(current["filesystem_allocated_bytes"])
            != int(record["filesystem_allocated_bytes"])
        ):
            raise BuildStorageError(
                f"managed_object_measurement_changed:{identity}"
            )
        current["paths"].append(str(record["path"]))
        current["registered_roots"].append(str(record["registered_root"]))
        current["artifact_classes"].append(str(record["artifact_class"]))
    for item in objects.values():
        item["paths"] = sorted(set(item["paths"]))
        item["registered_roots"] = sorted(set(item["registered_roots"]))
        item["artifact_classes"] = sorted(set(item["artifact_classes"]))
    return [objects[key] for key in sorted(objects)]


def _storage_totals(
    records: list[dict[str, Any]],
    objects: list[dict[str, Any]],
) -> dict[str, int]:
    return {
        "logical_path_bytes": sum(
            int(record["logical_bytes"]) for record in records
        ),
        "filesystem_allocated_bytes": sum(
            int(item["filesystem_allocated_bytes"]) for item in objects
        ),
        "managed_unique_bytes": sum(
            int(item["logical_bytes"]) for item in objects
        ),
        "managed_object_count": len(objects),
        "managed_path_count": len(records),
    }


def _artifact_class_totals(
    records: list[dict[str, Any]],
) -> dict[str, dict[str, int]]:
    totals: dict[str, dict[str, int]] = {}
    for artifact_class in sorted(set(ROOT_ARTIFACT_CLASSES.values())):
        selected = [
            record
            for record in records
            if record["artifact_class"] == artifact_class
        ]
        totals[artifact_class] = _storage_totals(
            selected,
            _aggregate_managed_objects(selected),
        )
    return totals


def _archive_entries(
    archive_root: Path,
    workspace_root: Path,
    *,
    global_objects: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    if not archive_root.exists():
        return []
    if not archive_root.is_dir():
        raise BuildStorageError(
            f"managed_archive_root_is_not_directory:{archive_root}"
        )
    entries: list[dict[str, Any]] = []
    for child in sorted(archive_root.iterdir()):
        entry, records = _scan_storage_path(
            child,
            workspace_root,
            artifact_class="deliverable",
        )
        objects = _aggregate_managed_objects(records)
        entry["managed_object_identities"] = [
            str(item["identity"]) for item in objects
        ]
        entry["exclusive_reclaimable_bytes"] = sum(
            int(item["filesystem_allocated_bytes"])
            for item in objects
            if _object_is_exclusive(item, global_objects)
        )
        entries.append(entry)
    return entries


def _object_is_exclusive(
    candidate: dict[str, Any],
    global_objects: dict[str, dict[str, Any]],
) -> bool:
    identity = str(candidate["identity"])
    global_item = global_objects.get(identity)
    if global_item is None:
        return False
    candidate_paths = set(candidate.get("paths", []))
    global_paths = set(global_item.get("paths", []))
    return (
        candidate_paths == global_paths
        and int(global_item["link_count"]) == len(candidate_paths)
    )


def _cleanup_identity_summary(
    candidates: list[dict[str, Any]],
    archive_entries: list[dict[str, Any]],
    global_objects: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    selected_paths = {str(item["path"]) for item in candidates}
    selected_entries = [
        item for item in archive_entries if str(item["path"]) in selected_paths
    ]
    prefixes = tuple(f"{path.rstrip('/')}/" for path in sorted(selected_paths))
    selected_objects: list[dict[str, Any]] = []
    exclusive_bytes = 0
    for item in global_objects.values():
        candidate_paths = [
            path
            for path in item.get("paths", [])
            if any(path.startswith(prefix) for prefix in prefixes)
        ]
        if not candidate_paths:
            continue
        selected_objects.append(item)
        if int(item["link_count"]) == len(candidate_paths):
            exclusive_bytes += int(item["filesystem_allocated_bytes"])
    return {
        "candidate_owned_bytes": sum(
            int(item["managed_unique_bytes"]) for item in selected_entries
        ),
        "exclusive_reclaimable_bytes": exclusive_bytes,
        "reclaimability_status": "measured",
        "candidate_object_count": len(selected_objects),
    }


def _object_baseline(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "identity": item["identity"],
            "logical_bytes": item["logical_bytes"],
            "filesystem_allocated_bytes": item[
                "filesystem_allocated_bytes"
            ],
        }
        for item in objects
    ]


def _object_summary(objects: list[dict[str, Any]]) -> dict[str, Any]:
    identities = sorted(str(item["identity"]) for item in objects)
    digest = hashlib.sha256("\n".join(identities).encode("utf-8")).hexdigest()
    return {
        "object_count": len(objects),
        "logical_bytes": sum(int(item["logical_bytes"]) for item in objects),
        "filesystem_allocated_bytes": sum(
            int(item["filesystem_allocated_bytes"]) for item in objects
        ),
        "identity_digest": f"sha256:{digest}",
    }


def _blocked_measurement_manifest(
    root: Path,
    run_id: str,
    policy: BuildStoragePolicy,
    *,
    error: str,
) -> dict[str, Any]:
    disk_usage = shutil.disk_usage(root)
    payload: dict[str, Any] = {
        "schema": "lumina-lite-build-storage-run/v2",
        "run_id": run_id,
        "producer": "windows-package-build",
        "status": "blocked",
        "started_at": _now(),
        "pid": os.getpid(),
        "workspace_root": str(root),
        "managed_root": str(_owned_path(root, ARCHIVE_ROOT)),
        "registered_roots": [
            {
                "path": relative.as_posix(),
                "artifact_class": ROOT_ARTIFACT_CLASSES[relative],
            }
            for relative in REGISTERED_ROOTS
        ],
        "measurement": {
            "status": "unknown",
            "error": error[:2000],
        },
        "policy": asdict(policy),
        "preflight": {
            "measurement_status": "unknown",
            "expected_new_bytes": policy.expected_new_bytes,
            "free_bytes": disk_usage.free,
            "filesystem_capacity_bytes": disk_usage.total,
            "reasons": [
                {
                    "code": "storage_measurement_unavailable",
                    "detail": error[:2000],
                }
            ],
            "object_baseline": [],
        },
        "active_outputs": [],
        "cleanup": {
            "mode": "report-only",
            "authorized": False,
            "candidates": [],
            "candidate_bytes": 0,
            "candidate_allocated_bytes": 0,
            "candidate_owned_bytes": 0,
            "exclusive_reclaimable_bytes": 0,
            "reclaimability_status": "unknown",
            "candidate_object_count": 0,
        },
    }
    atomic_write_json(_manifest_path(root, run_id), payload)
    return payload


def _workspace_root(value: str | Path) -> Path:
    root = Path(value).resolve(strict=True)
    if not root.is_dir():
        raise BuildStorageError(f"workspace_root_is_not_directory:{root}")
    return root


def _owned_path(root: Path, relative: Path) -> Path:
    candidate = (root / relative).resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise BuildStorageError(f"owned_path_outside_workspace:{candidate}") from exc
    return candidate


def _manifest_path(root: Path, run_id: str) -> Path:
    return _owned_path(root, MANIFEST_ROOT / f"{run_id}.json")


def _run_id(value: str) -> str:
    normalized = str(value or "").strip()
    if not RUN_ID_PATTERN.fullmatch(normalized):
        raise BuildStorageError("invalid_run_id")
    return normalized


def _positive_integer(value: str | None, *, default: int, label: str) -> int:
    selected = default if value is None or not value.strip() else _integer(value, label)
    if selected <= 0:
        raise BuildStorageError(f"{label}_must_be_positive")
    return selected


def _nonnegative_integer(value: str | None, *, default: int, label: str) -> int:
    selected = default if value is None or not value.strip() else _integer(value, label)
    if selected < 0:
        raise BuildStorageError(f"{label}_must_be_nonnegative")
    return selected


def _integer(value: str, label: str) -> int:
    try:
        return int(value)
    except ValueError as exc:
        raise BuildStorageError(f"{label}_must_be_an_integer") from exc


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _print_payload(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Guard and inventory Lumina Lite package-build storage.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("preflight", "finalize"):
        child = subparsers.add_parser(command)
        child.add_argument("--workspace-root", type=Path, required=True)
        child.add_argument("--run-id", required=True)
    finalize_parser = subparsers.choices["finalize"]
    finalize_parser.add_argument(
        "--status",
        choices=("completed", "failed"),
        required=True,
    )
    finalize_parser.add_argument("--failure", default="")
    args = parser.parse_args(argv)
    try:
        if args.command == "preflight":
            payload = preflight_build_storage(
                args.workspace_root,
                run_id=args.run_id,
            )
            _print_payload(payload)
            return 0 if payload["status"] == "passed" else 2
        payload = finalize_build_storage(
            args.workspace_root,
            run_id=args.run_id,
            status=args.status,
            failure=args.failure,
        )
        _print_payload(payload)
        return 0
    except (BuildStorageError, OSError) as exc:
        print(
            json.dumps(
                {"status": "blocked", "error": str(exc)},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
