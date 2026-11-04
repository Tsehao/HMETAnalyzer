"""Bounded, GUI-thread timeline paint helpers.

The page widgets keep their complete source tuples.  This module only builds
read-only indexes and short-lived render tiles so repainting one visible part
of a long recording does not walk or rasterize the complete timeline.
"""

from __future__ import annotations

import weakref
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from math import ceil
from typing import Any, Generic, TypeVar

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QPainter, QPixmap

_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class _IndexedInterval(Generic[_T]):
    start: float
    end: float
    ordinal: int
    payload: _T


class TimelineIntervalIndex(Generic[_T]):
    """Query half-open intervals and point markers without scanning old rows.

    Positive spans use a max-end segment tree over start-sorted intervals.
    A query therefore prunes subtrees whose intervals all end before the
    visible window, while still finding a long span that began far earlier.
    Zero-length spans are kept in their own sorted point index and follow the
    timeline's existing ``[start, end)`` viewport convention.
    """

    def __init__(self, entries: Iterable[tuple[float, float, _T]] = ()) -> None:
        positive: list[_IndexedInterval[_T]] = []
        points: list[_IndexedInterval[_T]] = []
        for ordinal, (raw_start, raw_end, payload) in enumerate(entries):
            start = float(raw_start)
            end = float(raw_end)
            if end < start:
                start, end = end, start
            record = _IndexedInterval(start, end, ordinal, payload)
            (points if start == end else positive).append(record)

        self._intervals = tuple(
            sorted(positive, key=lambda item: (item.start, item.end, item.ordinal))
        )
        self._starts = tuple(item.start for item in self._intervals)
        self._points = tuple(
            sorted(points, key=lambda item: (item.start, item.end, item.ordinal))
        )
        self._point_starts = tuple(item.start for item in self._points)

        leaf_count = 1
        while leaf_count < len(self._intervals):
            leaf_count <<= 1
        self._leaf_count = leaf_count
        self._max_end = [float("-inf")] * (leaf_count * 2)
        for index, item in enumerate(self._intervals):
            self._max_end[leaf_count + index] = item.end
        for node in range(leaf_count - 1, 0, -1):
            self._max_end[node] = max(
                self._max_end[node * 2],
                self._max_end[node * 2 + 1],
            )

    def __len__(self) -> int:
        return len(self._intervals) + len(self._points)

    def query(
        self,
        start: float,
        end: float,
        *,
        include_points: bool = True,
    ) -> tuple[_T, ...]:
        """Return overlapping items in timeline order, preserving tie order."""
        query_start = float(start)
        query_end = float(end)
        if query_end <= query_start:
            return ()

        limit = bisect_left(self._starts, query_end)
        matches: list[_IndexedInterval[_T]] = []
        if limit:
            self._collect_overlaps(
                node=1,
                left=0,
                right=self._leaf_count,
                limit=limit,
                query_start=query_start,
                matches=matches,
            )

        if include_points:
            point_start = bisect_left(self._point_starts, query_start)
            point_end = bisect_left(self._point_starts, query_end)
            matches.extend(self._points[point_start:point_end])

        matches.sort(key=lambda item: (item.start, item.end, item.ordinal))
        return tuple(item.payload for item in matches)

    def query_at(self, point: float, *, include_point: bool = False) -> tuple[_T, ...]:
        """Return positive spans containing ``point`` and optionally point rows."""
        value = float(point)
        limit = bisect_right(self._starts, value)
        matches: list[_IndexedInterval[_T]] = []
        if limit:
            self._collect_overlaps(
                node=1,
                left=0,
                right=self._leaf_count,
                limit=limit,
                query_start=value,
                matches=matches,
            )
        matches = [item for item in matches if item.end > value]
        if include_point:
            point_start = bisect_left(self._point_starts, value)
            point_end = bisect_right(self._point_starts, value)
            matches.extend(self._points[point_start:point_end])
        matches.sort(key=lambda item: (item.start, item.end, item.ordinal))
        return tuple(item.payload for item in matches)

    def _collect_overlaps(
        self,
        *,
        node: int,
        left: int,
        right: int,
        limit: int,
        query_start: float,
        matches: list[_IndexedInterval[_T]],
    ) -> None:
        if left >= limit or self._max_end[node] <= query_start:
            return
        if right - left == 1:
            if left < len(self._intervals):
                item = self._intervals[left]
                if item.end > query_start:
                    matches.append(item)
            return
        middle = (left + right) // 2
        self._collect_overlaps(
            node=node * 2,
            left=left,
            right=middle,
            limit=limit,
            query_start=query_start,
            matches=matches,
        )
        if middle < limit:
            self._collect_overlaps(
                node=node * 2 + 1,
                left=middle,
                right=right,
                limit=limit,
                query_start=query_start,
                matches=matches,
            )


class TimelineStaticTileCache:
    """A byte-bounded LRU of static canvas tiles, rendered on the GUI thread."""

    TILE_WIDTH = 512
    # At 2.5x DPR a 512x112 tile occupies ~1.37 MiB. Sixteen MiB retains
    # the complete visible 940px working set and a few adjacent tiles while
    # keeping the per-canvas cache explicitly bounded.
    MAX_BYTES = 16 * 1024 * 1024

    def __init__(
        self,
        *,
        tile_width: int = TILE_WIDTH,
        max_bytes: int = MAX_BYTES,
    ) -> None:
        self.tile_width = max(32, int(tile_width))
        self.max_bytes = max(0, int(max_bytes))
        self._tiles: OrderedDict[tuple[Any, ...], tuple[QPixmap, int]] = OrderedDict()
        self._cached_bytes = 0
        self._signature: tuple[Any, ...] | None = None
        self._prefetch_pending = False
        self._visible_tile_indices: frozenset[int] = frozenset()
        self.render_count = 0

    @property
    def cached_bytes(self) -> int:
        return self._cached_bytes

    @property
    def cached_tile_count(self) -> int:
        return len(self._tiles)

    def clear(self) -> None:
        self._tiles.clear()
        self._cached_bytes = 0
        self._signature = None

    def paint(
        self,
        painter: QPainter,
        region: QRect | QRectF,
        *,
        owner: Any,
        width: int,
        height: int,
        device_pixel_ratio: float,
        signature: tuple[Any, ...],
        style_signature: tuple[Any, ...],
        render_tile: Callable[[QPainter, QRectF], None],
    ) -> tuple[int, int] | None:
        """Blit tiles intersecting a dirty region and queue one next tile."""
        width = max(0, int(width))
        height = max(0, int(height))
        dpr = max(0.25, float(device_pixel_ratio))
        full_signature = (
            signature,
            style_signature,
            width,
            height,
            dpr,
            self.tile_width,
        )
        if full_signature != self._signature:
            self._tiles.clear()
            self._cached_bytes = 0
            self._signature = full_signature
        if width <= 0 or height <= 0:
            return None

        physical_tile_width = max(1, round(self.tile_width * dpr))
        logical_tile_width = physical_tile_width / dpr
        left = max(0, int(region.left()))
        # QRect uses an inclusive right coordinate, whereas QRectF uses the
        # geometric edge. Be conservative at fractional tile boundaries: a
        # one-logical-pixel dirty region can cover a physical pixel on both
        # sides of an aligned tile edge at non-integral DPR.
        if isinstance(region, QRect):
            region_right = int(region.x()) + int(region.width())
        else:
            region_right = ceil(region.right())
        right = min(width, region_right)
        if right <= left:
            return None
        first_tile = int(left // logical_tile_width)
        tile_count = max(1, ceil(width / logical_tile_width))
        last_tile = min(tile_count - 1, ceil(right / logical_tile_width) - 1)
        visible_tile_indices = frozenset(range(first_tile, last_tile + 1))
        self._visible_tile_indices = visible_tile_indices
        for tile_index in range(first_tile, last_tile + 1):
            tile_left = tile_index * logical_tile_width
            tile_width = min(logical_tile_width, max(0.0, width - tile_left))
            pixmap = self._tile(
                tile_index,
                width=width,
                height=height,
                dpr=dpr,
                tile_left=tile_left,
                tile_width=tile_width,
                signature=full_signature,
                render_tile=render_tile,
                protected_tile_indices=visible_tile_indices,
            )
            # Tile origins are aligned to physical device pixels. The final
            # tile may extend by a fraction of a logical pixel so its partial
            # edge pixel can retain the same antialias coverage as a fresh
            # full-width render; the renderer itself draws only canvas content.
            painter.drawPixmap(QPointF(tile_left, 0.0), pixmap)

        if last_tile + 1 < tile_count:
            self._queue_prefetch(
                last_tile + 1,
                owner=owner,
                width=width,
                height=height,
                dpr=dpr,
                logical_tile_width=logical_tile_width,
                signature=full_signature,
                render_tile=render_tile,
            )
        return first_tile, last_tile

    def _queue_prefetch(
        self,
        tile_index: int,
        *,
        owner: Any,
        width: int,
        height: int,
        dpr: float,
        logical_tile_width: float,
        signature: tuple[Any, ...],
        render_tile: Callable[[QPainter, QRectF], None],
    ) -> None:
        if self._prefetch_pending:
            return
        key = (signature, tile_index)
        tile_width = min(
            logical_tile_width,
            max(0.0, width - tile_index * logical_tile_width),
        )
        if (
            key in self._tiles
            or tile_index in self._visible_tile_indices
            or not self._can_cache_tile(tile_width, height, dpr)
        ):
            return
        self._prefetch_pending = True
        owner_ref = weakref.ref(owner)

        def render_adjacent() -> None:
            self._prefetch_pending = False
            current_owner = owner_ref()
            if current_owner is None or self._signature != signature:
                return
            try:
                if not current_owner.isVisible():
                    return
                if tile_index in self._visible_tile_indices:
                    return
                prefetch_width = min(
                    logical_tile_width,
                    max(0.0, width - tile_index * logical_tile_width),
                )
                if not self._can_cache_tile(prefetch_width, height, dpr):
                    return
                self._tile(
                    tile_index,
                    width=width,
                    height=height,
                    dpr=dpr,
                    tile_left=tile_index * logical_tile_width,
                    tile_width=prefetch_width,
                    signature=signature,
                    render_tile=render_tile,
                    protected_tile_indices=self._visible_tile_indices,
                )
            except RuntimeError:
                # A page can be removed while its queued prefetch is pending.
                return

        QTimer.singleShot(0, render_adjacent)

    def _can_cache_tile(self, tile_width: float, height: int, dpr: float) -> bool:
        physical_width = max(1, ceil(tile_width * dpr))
        physical_height = max(1, ceil(height * dpr))
        byte_size = physical_width * physical_height * 4
        if byte_size > self.max_bytes:
            return False
        required_reclaim = max(0, self._cached_bytes + byte_size - self.max_bytes)
        reclaimable = sum(
            size
            for key, (_pixmap, size) in self._tiles.items()
            if int(key[1]) not in self._visible_tile_indices
        )
        return required_reclaim <= reclaimable

    def _tile(
        self,
        tile_index: int,
        *,
        width: int,
        height: int,
        dpr: float,
        tile_left: float,
        tile_width: float,
        signature: tuple[Any, ...],
        render_tile: Callable[[QPainter, QRectF], None],
        protected_tile_indices: frozenset[int],
    ) -> QPixmap:
        key = (signature, int(tile_index))
        cached = self._tiles.get(key)
        if cached is not None:
            self._tiles.move_to_end(key)
            return cached[0]

        physical_width = max(1, ceil(tile_width * dpr))
        physical_height = max(1, ceil(height * dpr))
        pixmap = QPixmap(physical_width, physical_height)
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        tile_painter = QPainter(pixmap)
        try:
            tile_painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            tile_rect = QRectF(tile_left, 0.0, tile_width, float(height))
            tile_painter.translate(-tile_left, 0.0)
            render_tile(tile_painter, tile_rect)
        finally:
            tile_painter.end()
        self.render_count += 1

        byte_size = physical_width * physical_height * 4
        if byte_size <= self.max_bytes:
            while self._tiles and self._cached_bytes + byte_size > self.max_bytes:
                old_key = next(
                    (
                        candidate
                        for candidate in self._tiles
                        if int(candidate[1]) not in protected_tile_indices
                    ),
                    None,
                )
                if old_key is None:
                    break
                _old_pixmap, old_size = self._tiles.pop(old_key)
                self._cached_bytes -= old_size
            if self._cached_bytes + byte_size <= self.max_bytes:
                self._tiles[key] = (pixmap, byte_size)
                self._cached_bytes += byte_size
        return pixmap
