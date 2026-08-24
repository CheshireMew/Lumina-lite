from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path

from PySide6.QtGui import QImage, QImageReader

DEFAULT_CACHE_BYTES = 32 * 1024 * 1024
MAX_AVATAR_FRAME_FILE_BYTES = 16 * 1024 * 1024
MAX_AVATAR_FRAME_DIMENSION = 8_192
MAX_AVATAR_FRAME_PIXELS = 16_777_216
QIMAGE_ALLOCATION_LIMIT_MIB = 96

# This also protects Qt Quick Image decoding, which uses Qt image readers
# outside SharedImageCache.
QImageReader.setAllocationLimit(QIMAGE_ALLOCATION_LIMIT_MIB)


class AvatarImageBoundaryError(ValueError):
    def __init__(self, reason_code: str, detail: str) -> None:
        super().__init__(detail)
        self.reason_code = reason_code
        self.detail = detail


def validate_avatar_image_header(
    path: str | Path,
    *,
    file_size: int | None = None,
) -> None:
    source = Path(path)
    observed_size = source.stat().st_size if file_size is None else file_size
    if observed_size > MAX_AVATAR_FRAME_FILE_BYTES:
        raise AvatarImageBoundaryError(
            "frame_file_too_large",
            f"Avatar image exceeds the {MAX_AVATAR_FRAME_FILE_BYTES}-byte "
            f"file limit: {source}",
        )
    reader = QImageReader(str(source))
    size = reader.size()
    width = size.width()
    height = size.height()
    if width <= 0 or height <= 0:
        raise AvatarImageBoundaryError(
            "invalid_image_header",
            f"Avatar image header cannot be decoded: {source}",
        )
    if (
        width > MAX_AVATAR_FRAME_DIMENSION
        or height > MAX_AVATAR_FRAME_DIMENSION
        or width * height > MAX_AVATAR_FRAME_PIXELS
    ):
        raise AvatarImageBoundaryError(
            "frame_dimensions_too_large",
            f"Avatar image dimensions exceed the "
            f"{MAX_AVATAR_FRAME_DIMENSION}-pixel side or "
            f"{MAX_AVATAR_FRAME_PIXELS}-pixel area limit: "
            f"{source} ({width}x{height})",
        )


class SharedImageCache:
    def __init__(self, max_bytes: int = DEFAULT_CACHE_BYTES) -> None:
        self._max_bytes = max(1, max_bytes)
        self._entries: OrderedDict[str, tuple[QImage, int]] = OrderedDict()
        self._bytes = 0
        self._lock = threading.RLock()

    def load(self, path: str | Path) -> QImage:
        source = Path(path)
        try:
            stat = source.stat()
        except OSError:
            return QImage()
        key = f"{source.resolve()}|{stat.st_mtime_ns}|{stat.st_size}"
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached[0]
        try:
            validate_avatar_image_header(
                source,
                file_size=stat.st_size,
            )
        except (OSError, AvatarImageBoundaryError):
            return QImage()
        image = QImageReader(str(source)).read()
        if image.isNull():
            return image
        cost = max(1, image.sizeInBytes())
        if cost > self._max_bytes:
            return image
        with self._lock:
            existing = self._entries.pop(key, None)
            if existing is not None:
                self._bytes -= existing[1]
            while self._entries and self._bytes + cost > self._max_bytes:
                _, (_, removed_cost) = self._entries.popitem(last=False)
                self._bytes -= removed_cost
            self._entries[key] = (image, cost)
            self._bytes += cost
        return image

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0

    def metrics(self) -> dict[str, int]:
        with self._lock:
            return {
                "frames": len(self._entries),
                "bytes": self._bytes,
                "max_bytes": self._max_bytes,
            }


shared_image_cache = SharedImageCache()
