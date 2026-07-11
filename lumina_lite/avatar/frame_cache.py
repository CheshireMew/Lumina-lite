from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path

from PySide6.QtGui import QImage

DEFAULT_CACHE_BYTES = 128 * 1024 * 1024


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
        image = QImage(str(source))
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


shared_image_cache = SharedImageCache()
