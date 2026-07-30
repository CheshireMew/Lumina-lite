from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

logger = logging.getLogger("lumina_lite.desktop.single_instance")

ACTIVATE_MESSAGE = b"LUMINA_LITE_ACTIVATE_V1"
_CONNECT_TIMEOUT_MS = 250


class _ExistingInstanceNotified(RuntimeError):
    pass


class SingleInstanceGuard(QObject):
    """Owns the config and data boundaries before runtime construction."""

    activation_requested = Signal()

    def __init__(
        self,
        *,
        config_path: str | Path,
        data_dir: str | Path,
    ) -> None:
        super().__init__()
        self._server_names = instance_server_names(
            config_path=config_path,
            data_dir=data_dir,
        )
        self._servers: list[QLocalServer] = []
        self._clients: set[QLocalSocket] = set()
        self._client_payloads: dict[QLocalSocket, bytearray] = {}
        self._rejected_clients: set[QLocalSocket] = set()

    @property
    def server_names(self) -> tuple[str, ...]:
        return self._server_names

    def acquire_or_notify(self) -> bool:
        """Return true only for the process that owns every truth boundary."""

        if self._notify_existing():
            return False
        try:
            for name in self._server_names:
                server = self._listen(name)
                if server is None:
                    raise RuntimeError(
                        f"single_instance_boundary_unavailable:{name}"
                    )
                self._servers.append(server)
        except _ExistingInstanceNotified:
            self.close()
            return False
        except Exception:
            self.close()
            raise
        return True

    def close(self) -> None:
        for client in tuple(self._clients):
            client.abort()
            client.deleteLater()
        self._clients.clear()
        self._client_payloads.clear()
        self._rejected_clients.clear()
        for server in reversed(self._servers):
            server.close()
            server.deleteLater()
        self._servers.clear()

    def _notify_existing(
        self,
        names: tuple[str, ...] | None = None,
    ) -> bool:
        for name in names or self._server_names:
            socket = QLocalSocket()
            socket.connectToServer(name)
            if not socket.waitForConnected(_CONNECT_TIMEOUT_MS):
                socket.abort()
                continue
            written = socket.write(ACTIVATE_MESSAGE)
            socket.flush()
            if written == len(ACTIVATE_MESSAGE) and socket.bytesToWrite() > 0:
                socket.waitForBytesWritten(_CONNECT_TIMEOUT_MS)
            write_complete = (
                written == len(ACTIVATE_MESSAGE)
                and socket.bytesToWrite() == 0
            )
            socket.disconnectFromServer()
            if not write_complete:
                socket.abort()
                logger.warning(
                    "Existing Lumina Lite instance notification could not "
                    "write the complete activation protocol | boundary=%s",
                    name,
                )
                continue
            logger.info(
                "Existing Lumina Lite instance notified | boundary=%s",
                name,
            )
            return True
        return False

    def _listen(self, name: str) -> QLocalServer | None:
        server = QLocalServer(self)
        if not server.listen(name):
            if self._notify_existing((name,)):
                server.deleteLater()
                raise _ExistingInstanceNotified(name)
            # A dead process can leave a Unix-domain socket name behind.  Only
            # remove it after a connection attempt proved no owner exists.
            QLocalServer.removeServer(name)
            if not server.listen(name):
                server.deleteLater()
                return None
        server.newConnection.connect(
            lambda bound_server=server: self._accept_connections(
                bound_server
            )
        )
        return server

    def _accept_connections(self, server: QLocalServer) -> None:
        while server.hasPendingConnections():
            client = server.nextPendingConnection()
            if client is None:
                continue
            self._clients.add(client)
            self._client_payloads[client] = bytearray()
            client.readyRead.connect(
                lambda bound_client=client: self._consume_client(
                    bound_client
                )
            )
            client.disconnected.connect(
                lambda bound_client=client: self._release_client(
                    bound_client
                )
            )
            if client.bytesAvailable():
                self._consume_client(client)

    def _consume_client(self, client: QLocalSocket) -> None:
        payload = self._client_payloads.get(client)
        if payload is None or client in self._rejected_clients:
            return
        maximum = len(ACTIVATE_MESSAGE)
        while client.bytesAvailable() > 0:
            remaining_with_overflow_probe = (maximum + 1) - len(payload)
            if remaining_with_overflow_probe <= 0:
                self._reject_client(client)
                return
            chunk = bytes(client.read(remaining_with_overflow_probe).data())
            if not chunk:
                return
            payload.extend(chunk)
            if len(payload) > maximum:
                self._reject_client(client)
                return
            if not ACTIVATE_MESSAGE.startswith(payload):
                self._reject_client(client)
                return

    def _reject_client(self, client: QLocalSocket) -> None:
        self._rejected_clients.add(client)
        client.abort()

    def _release_client(self, client: QLocalSocket) -> None:
        self._consume_client(client)
        payload = self._client_payloads.pop(client, bytearray())
        rejected = client in self._rejected_clients
        self._rejected_clients.discard(client)
        self._clients.discard(client)
        if not rejected and bytes(payload) == ACTIVATE_MESSAGE:
            self.activation_requested.emit()
        elif payload and not rejected:
            logger.warning(
                "Rejected incomplete single-instance activation protocol | "
                "received_bytes=%s expected_bytes=%s",
                len(payload),
                len(ACTIVATE_MESSAGE),
            )
        client.deleteLater()


def instance_server_names(
    *,
    config_path: str | Path,
    data_dir: str | Path,
) -> tuple[str, ...]:
    config_boundary = _canonical_boundary(config_path)
    data_boundary = _canonical_boundary(data_dir)
    return (
        _server_name("config", config_boundary),
        _server_name("data", data_boundary),
    )


def _canonical_boundary(value: str | Path) -> str:
    path = Path(value).expanduser()
    try:
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError):
        resolved = path.absolute()
    return os.path.normcase(os.path.normpath(str(resolved)))


def _server_name(kind: str, boundary: str) -> str:
    digest = hashlib.sha256(
        f"{kind}\0{boundary}".encode("utf-8", errors="strict")
    ).hexdigest()[:32]
    return f"lumina-lite-{kind}-{digest}"
