from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO
from uuid import uuid4

from lumina_lite.companion.lumina_cli_protocol import (
    LUMINA_CLI_PROTOCOL_VERSION,
    LUMINA_CLI_RUNTIME_ID,
    LUMINA_CLI_RUNTIME_VERSION,
)
from lumina_lite.config.lumina_cli_runtime import lumina_cli_command
from lumina_lite.subprocess_environment import (
    platform_process_command,
    start_external_process,
)

Transport = BinaryIO | socket.socket

LUMINA_CLI_PIPE = (
    r"\\.\pipe\lumina-cli-v2"
    if os.name == "nt"
    else "/tmp/lumina-cli-v2.sock"
)
_DAEMON_START_LOCK = threading.Lock()


class LuminaCliRpcError(RuntimeError):
    pass


class _PendingRequest:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: object = None
        self.error = ""


class LuminaCliClient:
    """Persistent Lite client for Lumina CLI's versioned task service."""

    def __init__(
        self,
        *,
        client_id: str | None = None,
        pipe_path: str = LUMINA_CLI_PIPE,
        request_timeout_seconds: float = 10.0,
    ) -> None:
        self.client_id = client_id or f"lite_{uuid4().hex[:16]}"
        self._pipe_path = pipe_path
        self._lock = threading.RLock()
        self._connect_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        self._transport: Transport | None = None
        self._reader_thread: threading.Thread | None = None
        self._pending: dict[int, _PendingRequest] = {}
        self._initialized: dict[str, Any] = {}
        self._request_timeout_seconds = max(
            0.5,
            float(request_timeout_seconds),
        )
        self._next_id = 1
        self._closed = False

    def connect(self) -> dict[str, Any]:
        with self._connect_lock:
            with self._lock:
                if self._closed:
                    raise LuminaCliRpcError("lumina_cli_client_closed")
                if self._transport is not None:
                    return dict(self._initialized)
            transport = self._connect_or_start_daemon()
            with self._lock:
                if self._transport is not None:
                    _close_transport(transport)
                    return dict(self._initialized)
                self._transport = transport
                self._start_reader_locked(transport)
            try:
                initialized = self._validate_runtime_identity(
                    self._request_connected(
                        "initialize",
                        {
                            "protocolVersion": LUMINA_CLI_PROTOCOL_VERSION,
                            "runtimeId": LUMINA_CLI_RUNTIME_ID,
                            "runtimeVersion": LUMINA_CLI_RUNTIME_VERSION,
                            "clientId": self.client_id,
                            "clientName": "Lumina Lite",
                            "clientKind": "lite",
                        },
                    )
                )
                self._request_connected("task.subscribe")
            except Exception:
                self._connection_lost("initialization_failed")
                raise
            with self._lock:
                self._initialized = dict(initialized)
                return dict(self._initialized)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            transport = self._transport
            self._transport = None
            reader = self._reader_thread
            self._reader_thread = None
            pending = tuple(self._pending.values())
            self._pending.clear()
            self._initialized = {}
        for item in pending:
            item.error = "lumina_cli_client_closed"
            item.event.set()
        _wait_for_pipe_reader(reader)
        if transport is not None:
            _close_transport(transport)

    def add_notification_listener(
        self,
        listener: Callable[[dict[str, Any]], None],
    ) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(listener)

        def remove() -> None:
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return remove

    def request(
        self,
        method: str,
        params: dict[str, object] | None = None,
    ) -> object:
        self.connect()
        return self._request_connected(method, params)

    def _request_connected(
        self,
        method: str,
        params: dict[str, object] | None = None,
    ) -> object:
        with self._lock:
            transport = self._transport
            if transport is None:
                raise LuminaCliRpcError("lumina_cli_not_connected")
            request_id = self._next_id
            self._next_id += 1
            pending = _PendingRequest()
            self._pending[request_id] = pending
        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8") + b"\n"
        try:
            with self._write_lock:
                if isinstance(transport, socket.socket):
                    transport.sendall(payload)
                else:
                    transport.write(payload)
        except OSError as exc:
            with self._lock:
                self._pending.pop(request_id, None)
            self._connection_lost(str(exc), expected_transport=transport)
            raise LuminaCliRpcError("lumina_cli_exchange_failed") from exc
        if not pending.event.wait(self._request_timeout_seconds):
            with self._lock:
                self._pending.pop(request_id, None)
            self._connection_lost(
                f"request_timeout:{method}",
                expected_transport=transport,
            )
            raise LuminaCliRpcError(f"lumina_cli_request_timeout:{method}")
        if pending.error:
            raise LuminaCliRpcError(pending.error)
        return pending.result

    def _start_reader_locked(
        self,
        transport: Transport,
    ) -> None:
        reader = threading.Thread(
            target=self._reader_loop,
            args=(transport,),
            name="LuminaCliRpcReader",
            daemon=True,
        )
        self._reader_thread = reader
        reader.start()

    def _reader_loop(
        self,
        transport: Transport,
    ) -> None:
        try:
            while True:
                with self._lock:
                    if self._transport is not transport:
                        return
                if (
                    os.name == "nt"
                    and not isinstance(transport, socket.socket)
                    and not _windows_pipe_has_data(transport)
                ):
                    time.sleep(0.01)
                    continue
                message = self._read_message(transport)
                if isinstance(message.get("method"), str):
                    self._dispatch_notification(message)
                    continue
                raw_request_id = message.get("id")
                if not isinstance(raw_request_id, (int, str)):
                    continue
                try:
                    request_id = int(raw_request_id)
                except ValueError:
                    continue
                with self._lock:
                    pending = self._pending.pop(request_id, None)
                if pending is None:
                    continue
                error = message.get("error")
                if isinstance(error, dict):
                    pending.error = str(
                        error.get("message") or "lumina_cli_rpc_error"
                    )
                else:
                    pending.result = message.get("result")
                pending.event.set()
        except (OSError, ValueError, LuminaCliRpcError) as exc:
            self._connection_lost(
                str(exc),
                expected_transport=transport,
            )

    @staticmethod
    def _validate_runtime_identity(value: object) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise LuminaCliRpcError("lumina_cli_protocol_identity_mismatch")
        result = value
        if result.get("protocolVersion") != LUMINA_CLI_PROTOCOL_VERSION:
            raise LuminaCliRpcError("lumina_cli_protocol_identity_mismatch")
        if result.get("runtimeId") != LUMINA_CLI_RUNTIME_ID:
            raise LuminaCliRpcError("lumina_cli_runtime_identity_mismatch")
        if result.get("runtimeVersion") != LUMINA_CLI_RUNTIME_VERSION:
            raise LuminaCliRpcError("lumina_cli_runtime_version_mismatch")
        return result

    def _connect_or_start_daemon(self) -> Transport:
        try:
            return _open_pipe(self._pipe_path)
        except OSError:
            pass
        with _DAEMON_START_LOCK:
            try:
                return _open_pipe(self._pipe_path)
            except OSError:
                self._start_daemon()
        last_error: OSError | None = None
        for _attempt in range(60):
            time.sleep(0.1)
            try:
                return _open_pipe(self._pipe_path)
            except OSError as exc:
                last_error = exc
        raise LuminaCliRpcError("lumina_cli_daemon_start_timeout") from last_error

    def _start_daemon(self) -> None:
        command = lumina_cli_command()
        if not command:
            raise LuminaCliRpcError("lumina_cli_runtime_not_found")
        launch = platform_process_command([*command, "daemon"])
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            if os.name == "nt"
            else 0
        )
        process = start_external_process(
            launch,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            close_fds=True,
        )
        if process.poll() not in {None, 0}:
            raise LuminaCliRpcError("lumina_cli_daemon_failed_to_start")

    def _read_message(
        self,
        transport: Transport,
    ) -> dict[str, Any]:
        line = (
            _socket_readline(transport)
            if isinstance(transport, socket.socket)
            else transport.readline()
        )
        if not line:
            raise OSError("lumina_cli_connection_closed")
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise LuminaCliRpcError("lumina_cli_invalid_json") from exc
        if not isinstance(message, dict):
            raise LuminaCliRpcError("lumina_cli_invalid_message")
        return message

    def _dispatch_notification(self, message: dict[str, Any]) -> None:
        with self._lock:
            listeners = tuple(self._listeners)
        for listener in listeners:
            try:
                listener(message)
            except Exception:
                continue

    def _connection_lost(
        self,
        detail: str,
        *,
        expected_transport: Transport | None = None,
    ) -> None:
        with self._lock:
            transport = self._transport
            if (
                expected_transport is not None
                and transport is not expected_transport
            ):
                return
            if transport is None:
                return
            self._transport = None
            self._initialized = {}
            reader = self._reader_thread
            self._reader_thread = None
            pending = tuple(self._pending.values())
            self._pending.clear()
        for item in pending:
            item.error = "lumina_cli_connection_lost"
            item.event.set()
        _wait_for_pipe_reader(reader)
        if transport is not None:
            _close_transport(transport)
        del detail


def _open_pipe(path: str) -> Transport:
    if os.name == "nt":
        return open(Path(path), "r+b", buffering=0)
    unix_family = getattr(socket, "AF_UNIX", None)
    if unix_family is None:
        raise OSError("lumina_cli_unix_socket_unavailable")
    transport = socket.socket(unix_family, socket.SOCK_STREAM)
    try:
        transport.connect(path)
    except OSError:
        transport.close()
        raise
    return transport


def _close_transport(transport: Transport) -> None:
    try:
        if isinstance(transport, socket.socket):
            transport.shutdown(socket.SHUT_RDWR)
            transport.close()
        else:
            transport.close()
    except OSError:
        pass


def _wait_for_pipe_reader(reader: threading.Thread | None) -> None:
    if (
        reader is not None
        and reader is not threading.current_thread()
        and reader.is_alive()
    ):
        reader.join(timeout=0.25)


def _windows_pipe_has_data(transport: BinaryIO) -> bool:
    import ctypes
    import msvcrt

    try:
        get_osfhandle = getattr(msvcrt, "get_osfhandle", None)
        if not callable(get_osfhandle):
            raise OSError("windows_pipe_api_unavailable")
        handle = get_osfhandle(transport.fileno())
    except (OSError, ValueError) as exc:
        raise OSError("lumina_cli_connection_closed") from exc
    available = ctypes.c_ulong()
    windll = getattr(ctypes, "windll", None)
    kernel32 = getattr(windll, "kernel32", None)
    peek_named_pipe = getattr(kernel32, "PeekNamedPipe", None)
    if not callable(peek_named_pipe):
        raise OSError("windows_pipe_api_unavailable")
    ok = peek_named_pipe(
        ctypes.c_void_p(handle),
        None,
        0,
        None,
        ctypes.byref(available),
        None,
    )
    if not ok:
        raise OSError("lumina_cli_connection_closed")
    return bool(available.value)


def _socket_readline(transport: socket.socket) -> bytes:
    line = bytearray()
    while True:
        chunk = transport.recv(1)
        if not chunk:
            return bytes(line)
        line.extend(chunk)
        if chunk == b"\n":
            return bytes(line)
