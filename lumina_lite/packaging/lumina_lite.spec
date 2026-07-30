# -*- mode: python ; coding: utf-8 -*-

import json
import os
from pathlib import Path


ROOT = Path(SPECPATH).parents[1]
LUMINA_CLI_BUNDLE = Path(os.environ["LUMINA_CLI_BUNDLE_ROOT"]).resolve()


# PyInstaller's PySide6 hooks collect every optional plugin shipped by the
# installed wheel and then follow its native dependencies.  Keep the complete
# accepted Qt module/plugin boundary in one data file: both this spec and the
# post-build verifier consume it, so an upgrade cannot silently add a plugin
# chain just because it was added to PySide6's hook.
QT_RUNTIME_ALLOWLIST_PATH = Path(SPECPATH) / "qt_runtime_allowlist.json"
with QT_RUNTIME_ALLOWLIST_PATH.open(encoding="utf-8") as allowlist_file:
    qt_runtime_allowlist = json.load(allowlist_file)
ALLOWED_QT_MODULE_FILES = {name.lower() for name in qt_runtime_allowlist["module_files"]}
ALLOWED_QT_PLUGIN_FILES = {
    name.replace("/", "\\").lower() for name in qt_runtime_allowlist["plugin_files"]
}


def _normalized_destination(entry):
    return entry[0].replace("/", "\\").lower()


def _keep_qt_binary(entry):
    destination = _normalized_destination(entry)
    filename = destination.rsplit("\\", 1)[-1]
    plugin_prefix = "pyside6\\plugins\\"
    if destination.startswith(plugin_prefix):
        return destination[len(plugin_prefix) :] in ALLOWED_QT_PLUGIN_FILES
    if destination.startswith("pyside6\\") and (
        (filename.startswith("qt6") and filename.endswith(".dll"))
        or (filename.startswith("qt") and filename.endswith(".pyd"))
    ):
        return filename in ALLOWED_QT_MODULE_FILES
    return True


def _keep_qt_data(entry):
    destination = _normalized_destination(entry)
    # Qt translation catalogs are inert unless a QTranslator loads them.  The
    # application owns localization in desktop/i18n.py and never loads these.
    return not destination.startswith("pyside6\\translations\\")


a = Analysis(
    [str(ROOT / "lumina_lite" / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / "config" / "lumina-lite.example.toml"), "config"),
        (str(ROOT / "lumina_lite" / "assets"), "lumina_lite/assets"),
        (str(ROOT / "lumina_lite" / "desktop" / "qml"), "lumina_lite/desktop/qml"),
        (str(LUMINA_CLI_BUNDLE), "lumina-cli"),
    ],
    hiddenimports=[
        "numpy",
        "edge_tts",
        "PySide6.QtMultimedia",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuickControls2",
        "sounddevice",
        "soundfile",
        "webrtcvad",
        "sherpa_onnx",
    ],
    hookspath=[str(ROOT / "lumina_lite" / "packaging" / "hooks")],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "pandas",
        "matplotlib",
        "PySide6.QtMultimediaWidgets",
    ],
    noarchive=False,
    optimize=0,
)
a.binaries = [entry for entry in a.binaries if _keep_qt_binary(entry)]
a.datas = [entry for entry in a.datas if _keep_qt_data(entry)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LuminaLite",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    # Preserve standard streams for diagnostics and child-process coordination,
    # while hiding the console created for normal GUI startup.
    console=True,
    hide_console="hide-early",
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="LuminaLite",
)
