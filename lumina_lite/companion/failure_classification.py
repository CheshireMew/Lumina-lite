from __future__ import annotations

DEPENDENCY_FAILURE_MARKERS = (
    "modulenotfounderror",
    "no module named",
    "importerror:",
    "cannot find module",
    "command not found",
    "is not recognized as an internal or external command",
    "no such file or directory",
    "enoent",
    "could not find a version that satisfies the requirement",
)

CONFIGURATION_FAILURE_MARKERS = (
    "config file not found",
    "configuration file not found",
    "missing config",
    "missing configuration",
    "no such config",
    "failed to load config",
    "toml decode",
    "tomldecodeerror",
    "configuration is incomplete",
)

AUTHENTICATION_FAILURE_MARKERS = (
    "api key",
    "not logged in",
    "login required",
    "authentication",
)


def looks_like_dependency_failure(output: str) -> bool:
    text = output.lower()
    return any(marker in text for marker in DEPENDENCY_FAILURE_MARKERS)


def looks_like_configuration_failure(
    output: str,
    *,
    include_authentication: bool = False,
) -> bool:
    text = output.lower()
    markers: tuple[str, ...] = CONFIGURATION_FAILURE_MARKERS
    if include_authentication:
        markers += AUTHENTICATION_FAILURE_MARKERS
    return any(marker in text for marker in markers)
