from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from importlib import metadata
from pathlib import Path
from typing import Any, Sequence

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from lumina_lite.atomic_io import atomic_write_json

INVENTORY_NAME = "THIRD_PARTY_INVENTORY.json"
LICENSE_DIRECTORY_NAME = "third-party-licenses"
NOTICE_NAME = "THIRD_PARTY_NOTICES.md"
QT_FOR_PYTHON_DISTRIBUTIONS = {
    "pyside6",
    "pyside6-addons",
    "pyside6-essentials",
    "shiboken6",
}
LICENSE_TOKENS = ("license", "licence", "copying", "notice", "authors")


class ThirdPartyNoticeError(RuntimeError):
    pass


def generate_third_party_inventory(
    requirements_path: str | Path,
    output_root: str | Path,
    *,
    notice_path: str | Path,
    embedded_runtime_root: str | Path | None = None,
) -> dict[str, Any]:
    requirements = Path(requirements_path).resolve(strict=True)
    notice = Path(notice_path).resolve(strict=True)
    output = Path(output_root).resolve(strict=True)
    if not output.is_dir():
        raise ThirdPartyNoticeError(f"output_root_not_found:{output}")

    notice_target = output / NOTICE_NAME
    license_root = output / LICENSE_DIRECTORY_NAME
    inventory_path = output / INVENTORY_NAME
    if license_root.exists() or inventory_path.exists():
        raise ThirdPartyNoticeError("third_party_output_already_exists")

    direct_requirements = _active_requirements(requirements)
    distributions = _resolve_distributions(direct_requirements)
    if notice_target.exists():
        if notice_target.read_bytes() != notice.read_bytes():
            raise ThirdPartyNoticeError("packaged_third_party_notice_mismatch")
    else:
        shutil.copy2(notice, notice_target)
    license_root.mkdir(parents=True)

    records = [
        _distribution_record(
            distribution,
            license_root,
            direct=canonicalize_name(distribution.metadata["Name"])
            in direct_requirements,
        )
        for distribution in distributions
    ]
    runtime_records = [_python_runtime_record(license_root)]
    if embedded_runtime_root is not None:
        runtime_records.append(
            _embedded_runtime_record(Path(embedded_runtime_root), output)
        )

    inventory: dict[str, Any] = {
        "schema": "lumina-lite-third-party-inventory/v1",
        "requirements": requirements.name,
        "notice": NOTICE_NAME,
        "license_directory": LICENSE_DIRECTORY_NAME,
        "direct_requirements": [
            str(direct_requirements[name]) for name in sorted(direct_requirements)
        ],
        "distributions": records,
        "bundled_runtimes": runtime_records,
    }
    atomic_write_json(inventory_path, inventory)
    return inventory


def _active_requirements(path: Path) -> dict[str, Requirement]:
    environment = _marker_environment()
    active: dict[str, Requirement] = {}
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            requirement = Requirement(line)
        except ValueError as error:
            raise ThirdPartyNoticeError(
                f"invalid_requirement:{path.name}:{line_number}:{error}"
            ) from error
        if requirement.url:
            raise ThirdPartyNoticeError(
                f"direct_url_requirement_not_supported:{requirement.name}"
            )
        if requirement.marker is not None and not requirement.marker.evaluate(
            {**environment, "extra": ""}
        ):
            continue
        active[canonicalize_name(requirement.name)] = requirement
    if not active:
        raise ThirdPartyNoticeError("no_active_runtime_requirements")
    return active


def _resolve_distributions(
    direct_requirements: dict[str, Requirement],
) -> list[metadata.Distribution]:
    environment = _marker_environment()
    pending = list(direct_requirements.values())
    resolved: dict[str, metadata.Distribution] = {}
    while pending:
        requirement = pending.pop(0)
        normalized_name = canonicalize_name(requirement.name)
        if normalized_name in resolved:
            continue
        try:
            distribution = metadata.distribution(requirement.name)
        except metadata.PackageNotFoundError as error:
            raise ThirdPartyNoticeError(
                f"required_distribution_not_installed:{requirement.name}"
            ) from error
        if requirement.specifier and distribution.version not in requirement.specifier:
            raise ThirdPartyNoticeError(
                "installed_distribution_version_mismatch:"
                f"{requirement}:{distribution.version}"
            )
        resolved[normalized_name] = distribution
        for raw_dependency in distribution.requires or ():
            dependency = Requirement(raw_dependency)
            if dependency.marker is not None and not dependency.marker.evaluate(
                {**environment, "extra": ""}
            ):
                continue
            pending.append(dependency)
    return [resolved[name] for name in sorted(resolved)]


def _distribution_record(
    distribution: metadata.Distribution,
    license_root: Path,
    *,
    direct: bool,
) -> dict[str, Any]:
    name = str(distribution.metadata["Name"])
    normalized_name = canonicalize_name(name)
    target_root = license_root / normalized_name
    target_root.mkdir()

    metadata_license = (
        _metadata_value(distribution, "License-Expression")
        or _metadata_value(distribution, "License")
    ).strip()
    classifiers = sorted(
        value.removeprefix("License :: ").strip()
        for value in distribution.metadata.get_all("Classifier", [])
        if value.startswith("License :: ")
    )
    copied_files: list[dict[str, Any]] = []
    for package_path in sorted(
        distribution.files or (),
        key=lambda value: str(value).casefold(),
    ):
        if not _is_license_path(str(package_path)):
            continue
        source = Path(str(distribution.locate_file(package_path))).resolve()
        if not source.is_file():
            continue
        relative = _safe_relative_path(str(package_path))
        destination = target_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied_files.append(
            {
                "path": destination.relative_to(license_root.parent).as_posix(),
                "sha256": _sha256(destination),
            }
        )

    metadata_summary = target_root / "METADATA-LICENSE.txt"
    summary_lines = [
        f"Distribution: {name}",
        f"Version: {distribution.version}",
        f"License-Expression/License: {metadata_license or '(not declared)'}",
    ]
    if classifiers:
        summary_lines.append(f"License classifiers: {'; '.join(classifiers)}")
    if normalized_name in QT_FOR_PYTHON_DISTRIBUTIONS:
        summary_lines.extend(
            (
                "Lumina Lite release selection: GPL-3.0-only",
                "Complete selected license text: ../../LICENSE",
            )
        )
    metadata_summary.write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
    copied_files.append(
        {
            "path": metadata_summary.relative_to(license_root.parent).as_posix(),
            "sha256": _sha256(metadata_summary),
        }
    )
    if not metadata_license and not classifiers and len(copied_files) == 1:
        raise ThirdPartyNoticeError(f"license_evidence_missing:{name}")

    return {
        "name": name,
        "canonical_name": normalized_name,
        "version": distribution.version,
        "direct": direct,
        "license": _compact_license(metadata_license),
        "license_classifiers": classifiers,
        "project_url": _project_url(distribution),
        "license_evidence": copied_files,
    }


def _python_runtime_record(license_root: Path) -> dict[str, Any]:
    source = Path(sys.base_prefix) / "LICENSE.txt"
    if not source.is_file():
        raise ThirdPartyNoticeError(f"python_runtime_license_not_found:{source}")
    target_root = license_root / "python"
    target_root.mkdir()
    destination = target_root / "LICENSE.txt"
    shutil.copy2(source, destination)
    return {
        "name": "CPython",
        "version": ".".join(str(value) for value in sys.version_info[:3]),
        "license": "Python-2.0",
        "location": "PyInstaller embedded Python runtime",
        "license_evidence": [
            {
                "path": destination.relative_to(license_root.parent).as_posix(),
                "sha256": _sha256(destination),
            }
        ],
    }


def _embedded_runtime_record(runtime_root: Path, output_root: Path) -> dict[str, Any]:
    resolved = runtime_root.resolve(strict=True)
    try:
        location = resolved.relative_to(output_root).as_posix()
    except ValueError as error:
        raise ThirdPartyNoticeError(
            f"embedded_runtime_outside_output:{resolved}"
        ) from error
    evidence: list[dict[str, str]] = []
    for name in ("LICENSE", NOTICE_NAME):
        path = resolved / name
        if not path.is_file():
            raise ThirdPartyNoticeError(
                f"embedded_runtime_license_material_missing:{path}"
            )
        evidence.append(
            {
                "path": path.relative_to(output_root).as_posix(),
                "sha256": _sha256(path),
            }
        )
    return {
        "name": "Lumina CLI",
        "version": "verified by scripts/verify_lumina_cli_runtime.ps1",
        "license": "declared by the embedded runtime",
        "location": location,
        "license_evidence": evidence,
    }


def _is_license_path(raw_path: str) -> bool:
    normalized = raw_path.replace("\\", "/")
    parts = [part.casefold() for part in normalized.split("/") if part]
    if any(part in {"license", "licenses", "licensing"} for part in parts[:-1]):
        return True
    filename = parts[-1] if parts else ""
    return any(token in filename for token in LICENSE_TOKENS)


def _safe_relative_path(raw_path: str) -> Path:
    normalized = raw_path.replace("\\", "/")
    parts = [
        re.sub(r"[^A-Za-z0-9._-]+", "_", part)
        for part in normalized.split("/")
        if part not in {"", ".", ".."}
    ]
    if not parts:
        raise ThirdPartyNoticeError(f"invalid_license_path:{raw_path}")
    return Path(*parts)


def _compact_license(value: str) -> str:
    if not value:
        return ""
    first_line = value.splitlines()[0].strip()
    if len(value.splitlines()) > 1:
        return f"{first_line} (complete text preserved in license evidence)"
    return first_line


def _project_url(distribution: metadata.Distribution) -> str:
    preferred: dict[str, str] = {}
    for raw_value in distribution.metadata.get_all("Project-URL", []):
        label, separator, url = raw_value.partition(",")
        if separator:
            preferred[label.strip().casefold()] = url.strip()
    for label in ("source", "repository", "homepage", "documentation"):
        if preferred.get(label):
            return preferred[label]
    return _metadata_value(distribution, "Home-page").strip()


def _metadata_value(distribution: metadata.Distribution, name: str) -> str:
    value = distribution.metadata[name]
    return "" if value is None else str(value)


def _marker_environment() -> dict[str, str]:
    return {key: str(value) for key, value in default_environment().items()}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate exact third-party license evidence for a release tree."
    )
    parser.add_argument("--requirements", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--notice", required=True)
    parser.add_argument("--embedded-runtime-root", default="")
    return parser


def main(arguments: Sequence[str] | None = None) -> int:
    parser = _parser()
    options = parser.parse_args(arguments)
    try:
        inventory = generate_third_party_inventory(
            options.requirements,
            options.output_root,
            notice_path=options.notice,
            embedded_runtime_root=options.embedded_runtime_root or None,
        )
    except (OSError, ThirdPartyNoticeError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}))
        return 2
    print(
        json.dumps(
            {
                "status": "completed",
                "distribution_count": len(inventory["distributions"]),
                "runtime_count": len(inventory["bundled_runtimes"]),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
