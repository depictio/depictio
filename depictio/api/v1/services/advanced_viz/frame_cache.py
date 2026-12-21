"""A short-lived in-process cache of the frames ``POST /advanced_viz/data_arrow`` reads.

A semantic-zoom tile asks the Arrow route twice for the same table: a
``head_rows`` request (the cells the overview draws first) and then the whole
frame. Each one used to read, reduce and sort the table on its own. Both now
share one read through this cache.

Entries are whole frames, so the cache is bounded by *count* (``max_entries``)
and by *time* (``ttl_s``): at most ``max_entries`` frames of up to
``performance.advanced_viz_arrow_max_rows`` rows stay in memory per API worker
process, each for ``ttl_s`` seconds. Two identical requests that arrive together
build the frame once (the second waits on the first's build lock).

Pure Python, no FastAPI.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any


class FrameCache:
    """TTL + max-entries cache with single-flight builds. Thread-safe."""

    def __init__(self, max_entries: int = 2) -> None:
        self._max_entries = max(1, max_entries)
        self._entries: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self._builds: dict[str, list] = {}  # key -> [Lock, waiters]

    def _get(self, key: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry[0] <= now:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return entry[1]

    def _put(self, key: str, value: Any, ttl_s: float) -> None:
        now = time.monotonic()
        with self._lock:
            self._entries[key] = (now + ttl_s, value)
            self._entries.move_to_end(key)
            for stale in [k for k, (exp, _) in self._entries.items() if exp <= now]:
                del self._entries[stale]
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def get_or_build(self, key: str, ttl_s: float, build: Callable[[], Any]) -> Any:
        """The cached value for ``key``, built (once, even concurrently) on a miss.

        ``ttl_s <= 0`` turns the cache off: ``build`` runs every time.
        """
        if ttl_s <= 0:
            return build()
        hit = self._get(key)
        if hit is not None:
            return hit
        with self._lock:
            slot = self._builds.setdefault(key, [threading.Lock(), 0])
            slot[1] += 1
        try:
            with slot[0]:
                hit = self._get(key)
                if hit is not None:
                    return hit
                value = build()
                self._put(key, value, ttl_s)
                return value
        finally:
            with self._lock:
                slot[1] -= 1
                if slot[1] == 0:
                    self._builds.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


#: The Arrow route's cache (process-wide, two frames).
arrow_frame_cache = FrameCache(max_entries=2)
