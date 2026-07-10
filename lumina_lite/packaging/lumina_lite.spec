# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path


ROOT = Path(SPECPATH).parents[1]


a = Analysis(
    [str(ROOT / "lumina_lite" / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / "config" / "lumina-lite.example.toml"), "config"),
        (str(ROOT / "lumina_lite" / "assets"), "lumina_lite/assets"),
    ],
    hiddenimports=[
        "numpy",
        "edge_tts",
        "PySide6.QtMultimedia",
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
    ],
    noarchive=False,
    optimize=0,
)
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
    console=False,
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
