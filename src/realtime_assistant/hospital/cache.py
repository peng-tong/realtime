from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Hashable
from copy import deepcopy
from threading import RLock
from time import monotonic
from typing import Any


class TTLCache:
    """Small thread-safe in-process cache with deep-copied values."""

    def __init__(
        self,
        *,
        maxsize: int,
        ttl: float,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._maxsize = max(1, maxsize)
        self._ttl = max(0.0, ttl)
        self._clock = clock
        self._items: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._lock = RLock()

    def get(self, key: Hashable) -> Any | None:
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            expires_at, value = item
            if expires_at <= self._clock():
                self._items.pop(key, None)
                return None
            self._items.move_to_end(key)
            return deepcopy(value)

    def set(self, key: Hashable, value: Any, *, ttl: float | None = None) -> None:
        lifetime = self._ttl if ttl is None else max(0.0, ttl)
        with self._lock:
            self._items[key] = (self._clock() + lifetime, deepcopy(value))
            self._items.move_to_end(key)
            while len(self._items) > self._maxsize:
                self._items.popitem(last=False)

    def invalidate_group(self, group: str) -> None:
        with self._lock:
            keys = [
                key
                for key in self._items
                if isinstance(key, tuple) and key and key[0] == group
            ]
            for key in keys:
                self._items.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def __len__(self) -> int:
        with self._lock:
            now = self._clock()
            expired = [key for key, (end, _) in self._items.items() if end <= now]
            for key in expired:
                self._items.pop(key, None)
            return len(self._items)
