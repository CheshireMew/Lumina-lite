from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace

from lumina_lite.desktop import global_hotkeys
from lumina_lite.desktop.global_hotkeys import WM_HOTKEY, WindowsGlobalHotkeys
from lumina_lite.desktop.i18n import translator
from lumina_lite.desktop.presentation import agent_task_workbench


def test_agent_task_workbench_opens_only_artifacts_inside_workspace(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    artifact = workspace / "result.txt"
    artifact.write_text("done", encoding="utf-8")

    result = agent_task_workbench(
        {
            "task_id": "task_1",
            "workspace_root": str(workspace),
            "status": "completed",
            "artifacts": [
                {"relative_path": "result.txt", "change": "created"},
                {"relative_path": "../outside.txt", "change": "modified"},
            ],
            "verification": [
                {"name": "compile", "status": "passed"},
                {"name": "tests", "status": "failed"},
            ],
        },
        translator("zh-CN"),
    )

    assert result["artifacts"][0]["can_open"] is True
    assert result["artifacts"][1]["absolute_path"] == ""
    assert result["failed_check_count"] == 1


def test_windows_global_hotkeys_register_dispatch_and_unregister(monkeypatch) -> None:
    calls: list[tuple[str, int]] = []

    class FakeUser32:
        def RegisterHotKey(self, _window, hotkey_id, _modifiers, _key) -> int:
            calls.append(("register", hotkey_id))
            return 1

        def UnregisterHotKey(self, _window, hotkey_id) -> int:
            calls.append(("unregister", hotkey_id))
            return 1

    class FakeApplication:
        def installNativeEventFilter(self, _filter) -> None:
            calls.append(("install", 0))

        def removeNativeEventFilter(self, _filter) -> None:
            calls.append(("remove", 0))

    application = FakeApplication()
    monkeypatch.setattr(global_hotkeys.sys, "platform", "win32")
    monkeypatch.setattr(
        global_hotkeys.ctypes,
        "windll",
        SimpleNamespace(user32=FakeUser32()),
    )
    monkeypatch.setattr(
        global_hotkeys,
        "QCoreApplication",
        SimpleNamespace(instance=lambda: application),
    )
    dispatched: list[str] = []
    manager = WindowsGlobalHotkeys(
        open_chat=lambda: dispatched.append("open_chat"),
        toggle_voice=lambda: dispatched.append("toggle_voice"),
        stop_speech=lambda: dispatched.append("stop_speech"),
        toggle_avatar=lambda: dispatched.append("toggle_avatar"),
    )

    assert manager.configure(True) == ()
    message = wintypes.MSG()
    message.message = WM_HOTKEY
    message.wParam = 0x4C01
    handled, _result = manager.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message))
    manager.stop()

    assert handled is True
    assert dispatched == ["open_chat"]
    assert len([item for item in calls if item[0] == "register"]) == 4
    assert len([item for item in calls if item[0] == "unregister"]) == 4
    assert calls[0][0] == "install"
    assert calls[-1][0] == "remove"
