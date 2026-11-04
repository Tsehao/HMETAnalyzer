"""Bounded, thread-safe cache for parsed immutable run artifacts.

Entries are keyed by ``(resolved path, st_mtime_ns, st_size, kind)``.  A file
that is rewritten gets a new key, so a stale parse is never returned; the old
entry simply ages out of the LRU.  ``kind`` names the parser and any extra
inputs the parse depends on (for example an index digest), so one file can be
cached under several interpretations without collisions.

Failure behaviour is deliberately unchanged for callers:

* If the path cannot be resolved or stat'ed (for example a missing file), the
  loader runs directly and nothing is cached.  Its exceptions propagate.
* If the loader raises, nothing is cached and the exception propagates.

Limits and caveats:

* Freshness is judged by mtime and size only.  A same-size rewrite that also
  restores the original mtime would be served stale.  Run artifacts are
  written once under a fresh run id, which is why this is acceptable.
* Directory mtimes are never used, so the cache does not depend on NTFS
  directory-timestamp behaviour.
* The memory budget is an estimate: ``size_factor`` times the file size, not a
  measured Python heap size.  Entries whose estimate exceeds the byte budget are
  not cached at all.
* The loader runs outside the lock, so two threads that miss on the same key at
  the same moment may both parse it.  The second store replaces the first.

Cached values are shared between callers.  Callers must treat them as
read-only, or copy them first (see ``copy_rows``).
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Hashable, TypeVar, Union

__all__ = [
    "ArtifactReadCache",
    "cached_read",
    "clear_cache",
    "copy_rows",
    "default_cache",
]

T = TypeVar("T")
PathLike = Union[str, "os.PathLike[str]"]

DEFAULT_MAX_ENTRIES = 64
DEFAULT_MAX_TOTAL_BYTES = 384 * 1024 * 1024


class ArtifactReadCache:
    """LRU cache bounded by entry count and by an estimated byte total."""

    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        if max_total_bytes < 1:
            raise ValueError("max_total_bytes must be at least 1")
        self._max_entries = int(max_entries)
        self._max_total_bytes = int(max_total_bytes)
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, int, int, str], tuple[object, int]] = OrderedDict()
        self._total_bytes = 0

    def read(
        self,
        path: PathLike,
        kind: str,
        loader: Callable[[], T],
        *,
        size_factor: int = 1,
    ) -> T:
        """Return ``loader()``, reusing a previous result while the file is unchanged."""
        try:
            resolved = Path(path).resolve()
            stat = os.stat(resolved)
        except OSError:
            return loader()

        key = (str(resolved), stat.st_mtime_ns, stat.st_size, str(kind))
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None:
                self._entries.move_to_end(key)
                return hit[0]  # type: ignore[return-value]

        value = loader()
        estimate = max(0, stat.st_size) * max(1, int(size_factor))
        if estimate <= self._max_total_bytes:
            with self._lock:
                self._store(key, value, estimate)
        return value

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._total_bytes = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    @property
    def estimated_bytes(self) -> int:
        with self._lock:
            return self._total_bytes

    def _store(self, key: Hashable, value: object, estimate: int) -> None:
        previous = self._entries.pop(key, None)
        if previous is not None:
            self._total_bytes -= previous[1]
        self._entries[key] = (value, estimate)
        self._total_bytes += estimate
        while self._entries and (
            len(self._entries) > self._max_entries or self._total_bytes > self._max_total_bytes
        ):
            _evicted_key, (_evicted_value, evicted_size) = self._entries.popitem(last=False)
            self._total_bytes -= evicted_size


_DEFAULT_CACHE = ArtifactReadCache()


def default_cache() -> ArtifactReadCache:
    """Return the process-wide cache shared by the artifact readers."""
    return _DEFAULT_CACHE


def cached_read(
    path: PathLike,
    kind: str,
    loader: Callable[[], T],
    *,
    size_factor: int = 1,
) -> T:
    """Module-level convenience wrapper around the shared cache."""
    return _DEFAULT_CACHE.read(path, kind, loader, size_factor=size_factor)


def clear_cache() -> None:
    """Drop every cached artifact (used by tests)."""
    _DEFAULT_CACHE.clear()


def copy_rows(rows):
    """Return fresh row dicts so a caller may mutate them without touching the cache.

    ``csv.DictReader`` stores surplus cells as a list under the ``None`` key, so
    that list is copied as well.
    """
    fresh = []
    for row in rows:
        copied = dict(row)
        extra = copied.get(None)
        if isinstance(extra, list):
            copied[None] = list(extra)
        fresh.append(copied)
    return fresh
