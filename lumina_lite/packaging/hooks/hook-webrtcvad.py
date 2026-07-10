from __future__ import annotations

from PyInstaller.utils.hooks import copy_metadata


datas = copy_metadata("webrtcvad-wheels")
hiddenimports = ["_webrtcvad"]
