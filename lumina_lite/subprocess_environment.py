from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_LAUNCH_ENVIRONMENT_LOCK = threading.RLock()
EXTERNAL_CAPTURE_LIMIT = 1_000_000
_CAPTURE_READ_CHARS = 64 * 1024


class _WindowsBatchCommand(list[str]):
    def __init__(self, values: Sequence[str], raw_command_line: str) -> None:
        super().__init__(values)
        self.raw_command_line = raw_command_line


def platform_process_command(command: Sequence[str]) -> list[str]:
    """Return a launch-safe command for native executables and Windows scripts."""

    values = [str(value) for value in command]
    if os.name != "nt" or not values:
        return values
    suffix = Path(values[0]).suffix.lower()
    if suffix in {".cmd", ".bat"}:
        if any("\0" in value or "\r" in value or "\n" in value for value in values):
            raise ValueError("Windows batch command arguments may not contain line breaks.")
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        inner = " ".join(_quote_windows_batch_argument(value) for value in values)
        raw_command_line = (
            f"{subprocess.list2cmdline([comspec])} "
            f'/d /s /v:off /c "{inner}"'
        )
        return _WindowsBatchCommand(
            [comspec, "/d", "/s", "/v:off", "/c", *values],
            raw_command_line,
        )
    if suffix == ".ps1":
        return [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            *values,
        ]
    return values


def _quote_windows_batch_argument(value: str) -> str:
    # Quotes contain cmd metacharacters. Doubling preserves a literal quote;
    # closing the quote around a caret-escaped percent prevents environment
    # expansion while preserving the percent received by the batch script.
    escaped = value.replace('"', '""').replace("%", '"^%"')
    return f'"{escaped}"'


def start_external_process(
    command: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    **popen_options: Any,
) -> subprocess.Popen[Any]:
    """Create a child while holding the frozen launch guard only for Popen."""

    if os.name != "nt":
        popen_options.setdefault("start_new_session", True)
    process_command: Sequence[str] | str = (
        command.raw_command_line
        if os.name == "nt" and isinstance(command, _WindowsBatchCommand)
        else list(command)
    )
    with external_process_environment(command, env=env) as child_env:
        return subprocess.Popen(
            process_command,
            env=child_env,
            **popen_options,
        )


def run_external_process(
    command: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    input: str | bytes | None = None,
    capture_output: bool = False,
    timeout: float | None = None,
    check: bool = False,
    cancel_event: threading.Event | None = None,
    **popen_options: Any,
) -> subprocess.CompletedProcess[Any]:
    """Run an external child without holding the frozen DLL launch guard.

    This mirrors the subset of :func:`subprocess.run` used by Lumina. The
    process is created through :func:`start_external_process`, so the global
    Windows DLL-directory change and launch lock end immediately after Popen.
    Waiting for a slow installer or probe therefore cannot block DLL loading in
    Qt or another application thread.
    """

    if input is not None:
        if "stdin" in popen_options:
            raise ValueError("stdin and input arguments may not both be used.")
        popen_options["stdin"] = subprocess.PIPE
    if capture_output:
        if "stdout" in popen_options or "stderr" in popen_options:
            raise ValueError("stdout and stderr may not be used with capture_output.")
        popen_options["stdout"] = subprocess.PIPE
        popen_options["stderr"] = subprocess.PIPE
    elif cancel_event is not None:
        raise ValueError("cancel_event requires capture_output=True.")

    process = start_external_process(
        command,
        env=env,
        **popen_options,
    )
    if (
        capture_output
        and getattr(process, "stdout", None) is not None
        and getattr(process, "stderr", None) is not None
    ):
        stdout, stderr = _bounded_communicate(
            process,
            input=input,
            timeout=timeout,
            text_mode=bool(
                popen_options.get("text")
                or popen_options.get("universal_newlines")
            ),
            cancel_event=cancel_event,
        )
        bounded_completed: subprocess.CompletedProcess[Any] = subprocess.CompletedProcess(
            list(command),
            process.returncode,
            stdout,
            stderr,
        )
        if check:
            bounded_completed.check_returncode()
        return bounded_completed
    try:
        stdout, stderr = process.communicate(input=input, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        terminate_external_process(process)
        stdout, stderr = process.communicate()
        exc.stdout = stdout
        exc.stderr = stderr
        raise
    except BaseException:
        terminate_external_process(process)
        raise

    completed: subprocess.CompletedProcess[Any] = subprocess.CompletedProcess(
        list(command),
        process.returncode,
        stdout,
        stderr,
    )
    if check:
        completed.check_returncode()
    return completed


class _BoundedCapture:
    def __init__(self, limit: int) -> None:
        self._head_limit = max(1, limit // 2)
        self._tail_limit = max(1, limit - self._head_limit)
        self._head: Any = None
        self._tail: Any = None
        self._total = 0
        self._binary = False
        self._lock = threading.Lock()

    def append(self, value: Any) -> None:
        if not value:
            return
        if not isinstance(value, (str, bytes)):
            raise TypeError("Captured process output must be text or bytes.")
        with self._lock:
            if self._head is None:
                self._binary = isinstance(value, bytes)
                self._head = b"" if self._binary else ""
                self._tail = b"" if self._binary else ""
            elif isinstance(value, bytes) is not self._binary:
                raise TypeError("Captured process output changed type.")
            self._total += len(value)
            head_remaining = max(0, self._head_limit - len(self._head))
            if head_remaining:
                self._head += value[:head_remaining]
                value = value[head_remaining:]
            if value:
                self._tail = (self._tail + value)[-self._tail_limit :]

    def value(self, *, binary_default: bool) -> Any:
        with self._lock:
            if self._head is None:
                return b"" if binary_default else ""
            omitted = max(0, self._total - len(self._head) - len(self._tail))
            if not omitted:
                return self._head + self._tail
            marker = f"\n...[external process output truncated {omitted} units]...\n"
            if self._binary:
                return self._head + marker.encode("ascii") + self._tail
            return self._head + marker + self._tail


def _bounded_communicate(
    process: subprocess.Popen[Any],
    *,
    input: str | bytes | None,
    timeout: float | None,
    text_mode: bool,
    cancel_event: threading.Event | None,
) -> tuple[Any, Any]:
    stdout_buffer = _BoundedCapture(EXTERNAL_CAPTURE_LIMIT)
    stderr_buffer = _BoundedCapture(EXTERNAL_CAPTURE_LIMIT)
    reader_errors: list[BaseException] = []
    error_lock = threading.Lock()

    def read_stream(stream: Any, target: _BoundedCapture) -> None:
        try:
            while True:
                chunk = stream.read(_CAPTURE_READ_CHARS)
                if not chunk:
                    return
                target.append(chunk)
        except BaseException as exc:
            with error_lock:
                reader_errors.append(exc)

    readers = [
        threading.Thread(
            target=read_stream,
            args=(process.stdout, stdout_buffer),
            daemon=True,
        ),
        threading.Thread(
            target=read_stream,
            args=(process.stderr, stderr_buffer),
            daemon=True,
        ),
    ]
    for reader in readers:
        reader.start()
    if input is not None and process.stdin is not None:
        try:
            process.stdin.write(input)
            process.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
    try:
        if cancel_event is None:
            process.wait(timeout=timeout)
        else:
            deadline = (
                None
                if timeout is None
                else time.monotonic() + max(0.0, timeout)
            )
            while process.poll() is None:
                if cancel_event.is_set():
                    raise InterruptedError("External process was cancelled.")
                wait_timeout = 0.1
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        assert timeout is not None
                        raise subprocess.TimeoutExpired(
                            getattr(process, "args", []),
                            timeout,
                        )
                    wait_timeout = min(wait_timeout, remaining)
                try:
                    process.wait(timeout=wait_timeout)
                except subprocess.TimeoutExpired:
                    continue
    except subprocess.TimeoutExpired as exc:
        terminate_external_process(process)
        for reader in readers:
            reader.join(timeout=2)
        exc.stdout = stdout_buffer.value(binary_default=not text_mode)
        exc.stderr = stderr_buffer.value(binary_default=not text_mode)
        raise
    except InterruptedError:
        terminate_external_process(process)
        for reader in readers:
            reader.join(timeout=2)
        raise
    except BaseException:
        terminate_external_process(process)
        for reader in readers:
            reader.join(timeout=2)
        raise
    for reader in readers:
        reader.join(timeout=2)
    if any(reader.is_alive() for reader in readers):
        terminate_external_process(process)
        raise RuntimeError("External process output readers did not stop.")
    if reader_errors:
        error = reader_errors[0]
        if isinstance(error, Exception):
            raise error
        raise RuntimeError("External process output reader failed.")
    return (
        stdout_buffer.value(binary_default=not text_mode),
        stderr_buffer.value(binary_default=not text_mode),
    )


def find_external_executable(
    executable: str,
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    command = [executable]
    with external_process_environment(command, env=env) as child_env:
        search_environment = os.environ if child_env is None else child_env
        return shutil.which(
            executable,
            path=search_environment.get("PATH"),
        )


def terminate_external_process(
    process: subprocess.Popen[Any],
    *,
    tree: bool = True,
    wait_timeout: float = 2,
) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt" and tree:
        command = ["taskkill", "/PID", str(process.pid), "/T", "/F"]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            taskkill = start_external_process(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            try:
                taskkill.wait(timeout=wait_timeout)
            except subprocess.TimeoutExpired:
                taskkill.kill()
                taskkill.wait(timeout=wait_timeout)
        except (OSError, subprocess.TimeoutExpired):
            pass
    elif os.name != "nt" and tree:
        kill_process_group = getattr(os, "killpg", None)
        if callable(kill_process_group):
            try:
                kill_process_group(process.pid, 15)
            except ProcessLookupError:
                process.terminate()
        else:
            process.terminate()
    else:
        process.terminate()
    try:
        process.wait(timeout=wait_timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=wait_timeout)
        except subprocess.TimeoutExpired:
            return


@contextmanager
def external_process_environment(
    command: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> Iterator[dict[str, str] | None]:
    """Yield an environment and launch guard safe for frozen child processes.

    External programs receive the host library-search environment rather than
    PyInstaller's bundled library-search paths.
    """

    supplied_env = dict(env) if env is not None else None
    if not getattr(sys, "frozen", False):
        yield supplied_env
        return

    prepared = dict(os.environ if supplied_env is None else supplied_env)
    _restore_host_library_environment(prepared)
    if os.name != "nt":
        yield prepared
        return

    bundle_root = _bundle_root()
    with _LAUNCH_ENVIRONMENT_LOCK:
        _set_windows_dll_directory(None)
        try:
            yield prepared
        finally:
            _set_windows_dll_directory(
                str(bundle_root) if bundle_root is not None else None
            )


def _restore_host_library_environment(environment: dict[str, str]) -> None:
    bundle_root = _bundle_root()
    if bundle_root is not None:
        path_entries = environment.get("PATH", "").split(os.pathsep)
        environment["PATH"] = os.pathsep.join(
            entry
            for entry in path_entries
            if entry and not _is_bundle_path(entry, bundle_root)
        )
    original = environment.get("LD_LIBRARY_PATH_ORIG")
    if original is None:
        environment.pop("LD_LIBRARY_PATH", None)
    else:
        environment["LD_LIBRARY_PATH"] = original


def _bundle_root() -> Path | None:
    value = getattr(sys, "_MEIPASS", "")
    if not value:
        return None
    try:
        return Path(str(value)).resolve(strict=False)
    except (OSError, RuntimeError):
        return Path(str(value))


def _is_bundle_path(value: str, bundle_root: Path) -> bool:
    try:
        candidate = Path(value).resolve(strict=False)
        candidate.relative_to(bundle_root)
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def _set_windows_dll_directory(value: str | None) -> None:
    import ctypes

    win_dll = getattr(ctypes, "WinDLL", None)
    if not callable(win_dll):
        raise OSError("windows_dll_api_unavailable")
    kernel32 = win_dll("kernel32", use_last_error=True)
    set_directory = kernel32.SetDllDirectoryW
    set_directory.argtypes = [ctypes.c_wchar_p]
    set_directory.restype = ctypes.c_int
    if not set_directory(value):
        get_last_error = getattr(ctypes, "get_last_error", None)
        error = get_last_error() if callable(get_last_error) else 0
        raise OSError(error, "SetDllDirectoryW failed")
