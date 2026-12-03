"""MBTiles basemap reading for the GPS trajectory map.

Reads user-provided raster ``.mbtiles`` files (SQLite) with the Python
standard library only.  Two classic pitfalls are handled here: MBTiles rows
use TMS numbering (south-up), and SQLite connections must not cross threads,
so the background loader opens its own connection per batch.

Offline raster packages are selected by coverage and map type. The application
does not download tiles during interactive use.
"""

from __future__ import annotations

import math
import sqlite3
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QImage


@dataclass(frozen=True)
class MbtilesMetadata:
    name: str
    min_zoom: int
    max_zoom: int
    # bounds = (left, bottom, right, top) in degrees, when present.
    bounds: Optional[tuple[float, float, float, float]]
    attribution: Optional[str]
    map_type: str = "satellite"


def tms_to_xyz_row(zoom: int, tms_row: int) -> int:
    """MBTiles stores TMS rows (south-up); rendering needs XYZ (north-up)."""
    return (1 << zoom) - 1 - tms_row


def lon_lat_to_tile_xy(
    zoom: int, longitude: float, latitude: float
) -> tuple[int, int]:
    n = 1 << zoom
    x = int((longitude + 180.0) / 360.0 * n)
    lat_deg = max(-85.05112878, min(85.05112878, latitude))
    lat_rad = math.radians(lat_deg)
    y = int(
        (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi)
        / 2.0
        * n
    )
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


class MbtilesTileSource:
    """Synchronous single-file MBTiles reader (call from one thread at a time)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._connection: Optional[sqlite3.Connection] = None
        self.metadata = self._read_metadata()

    # -- metadata ------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        if self._connection is None:
            self._connection = sqlite3.connect(
                f"file:{self.path.as_posix()}?mode=ro", uri=True
            )
        return self._connection

    def _read_metadata(self) -> MbtilesMetadata:
        connection = self._connect()
        rows = dict(connection.execute("SELECT name, value FROM metadata"))
        try:
            min_zoom = int(rows.get("minzoom", 0))
            max_zoom = int(rows.get("maxzoom", 0))
        except ValueError as error:
            raise ValueError(f"Invalid zoom metadata in {self.path.name}") from error
        bounds: Optional[tuple[float, float, float, float]] = None
        raw_bounds = rows.get("bounds")
        if raw_bounds:
            parts = [float(item) for item in raw_bounds.split(",")]
            if len(parts) == 4:
                bounds = (parts[0], parts[1], parts[2], parts[3])
        return MbtilesMetadata(
            name=rows.get("name") or self.path.stem,
            min_zoom=min_zoom,
            max_zoom=max_zoom,
            bounds=bounds,
            attribution=rows.get("attribution"),
            map_type=rows.get("hmet_map_type", "satellite"),
        )

    # -- coverage ------------------------------------------------------
    def covers(
        self,
        lat_min: float,
        lon_min: float,
        lat_max: float,
        lon_max: float,
    ) -> bool:
        bounds = self.metadata.bounds
        if bounds is None:
            return True  # unbounded catalogs claim coverage
        left, bottom, right, top = bounds
        return not (
            lon_max < left or lon_min > right or lat_max < bottom or lat_min > top
        )

    # -- tiles ---------------------------------------------------------
    def tile_bytes(self, zoom: int, x: int, y: int) -> Optional[bytes]:
        row = tms_to_xyz_row(zoom, y)
        connection = self._connect()
        result = connection.execute(
            "SELECT tile_data FROM tiles "
            "WHERE zoom_level = ? AND tile_column = ? AND tile_row = ?",
            (int(zoom), int(x), int(row)),
        ).fetchone()
        if result is None:
            return None
        data = result[0]
        return bytes(data) if data is not None else None

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None


def select_basemap(
    directory: Optional[Path],
    lat_min: float,
    lon_min: float,
    lat_max: float,
    lon_max: float,
    map_type: Optional[str] = None,
) -> Optional[MbtilesTileSource]:
    """Pick the covering .mbtiles with the deepest maxzoom in ``directory``."""
    if directory is None or not directory.is_dir():
        return None
    best: Optional[MbtilesTileSource] = None
    for path in sorted(directory.glob("*.mbtiles")):
        try:
            source = MbtilesTileSource(path)
        except Exception:  # noqa: BLE001 - a corrupt catalog must not block others
            continue
        wrong_type = map_type is not None and source.metadata.map_type != map_type
        if wrong_type or not source.covers(lat_min, lon_min, lat_max, lon_max):
            source.close()
            continue
        if best is None or source.metadata.max_zoom > best.metadata.max_zoom:
            if best is not None:
                best.close()
            best = source
        else:
            source.close()
    return best


def managed_basemap_directory() -> Path:
    r"""Folder that Settings > Import basemap files copies MBTiles into.

    It sits in the per-user HMET folder next to the logs
    (``%LOCALAPPDATA%\HMET Analyzer\basemaps`` when installed), so it
    survives updates and the uninstaller can remove it on request.
    """
    from hmet_analyzer.infrastructure.logging import default_log_dir

    return default_log_dir().parent / "basemaps"


def default_basemap_directories() -> tuple[Path, ...]:
    """Built-in fallback search directories for offline basemaps in order of preference."""
    software_root = Path(__file__).resolve().parents[4]
    candidates = [
        software_root / "basemaps",
        software_root / "assets" / "basemaps",
        software_root.parent / "data" / "basemaps",
    ]
    return tuple(p for p in candidates if p.is_dir())


def resolve_basemap_candidate_directories(
    configured_root: Optional[str] = None,
    env_value: Optional[str] = None,
) -> tuple[Path, ...]:
    """Build candidate directories: configured settings -> env -> imported -> built-ins.

    Deduplicates directories while preserving resolution order.
    """
    seen: set[Path] = set()
    result: list[Path] = []

    def add(candidate: Optional[Path]) -> None:
        if candidate is not None:
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                result.append(resolved)

    text_conf = (configured_root or "").strip()
    if text_conf:
        add(Path(text_conf))

    text_env = (env_value or "").strip()
    if text_env:
        add(Path(text_env))

    managed = managed_basemap_directory()
    if managed.is_dir():
        add(managed)

    for default_dir in default_basemap_directories():
        add(default_dir)

    return tuple(result)


def select_covering_basemap(
    search_directories: Iterable[Optional[Path | str]],
    lat_min: float,
    lon_min: float,
    lat_max: float,
    lon_max: float,
    map_type: Optional[str] = None,
) -> Optional[MbtilesTileSource]:
    """Search directories in order; pick the first directory containing a covering map.

    Inside each directory, the covering .mbtiles with the deepest maxzoom is chosen.
    If a directory has no covering map or does not exist, the search advances to
    subsequent candidate directories.
    """
    for raw in search_directories:
        if raw is None:
            continue
        path = Path(raw)
        if not path.is_dir():
            continue
        source = select_basemap(path, lat_min, lon_min, lat_max, lon_max, map_type)
        if source is not None:
            return source
    return None


def resolve_basemap_directory(env_value: Optional[str]) -> Optional[Path]:
    """Resolve a single directory path from string or env value."""
    text = (env_value or "").strip()
    return Path(text) if text else None


# ----------------------------------------------------------------------
# View math (pure, testable)
# ----------------------------------------------------------------------
def choose_tile_zoom(device_scale: float, min_zoom: int, max_zoom: int) -> int:
    """Pick the tile zoom whose 256px tiles are closest to device scale.

    ``device_scale`` is pixels per Web-Mercator unit; one zoom level covers
    ``256 * 2^z`` pixels per unit.
    """
    import math

    if device_scale <= 0:
        return min_zoom
    zoom = round(math.log2(device_scale / 256.0))
    return max(int(min_zoom), min(int(max_zoom), zoom))


def visible_tile_range(
    center_merc_x: float,
    center_merc_y: float,
    device_scale: float,
    viewport_width: float,
    viewport_height: float,
    zoom: int,
) -> tuple[int, int, int, int]:
    """Return the inclusive (x0, y0, x1, y1) tile window covering the view."""
    n = 1 << zoom
    half_w = (viewport_width / 2.0) / device_scale
    half_h = (viewport_height / 2.0) / device_scale
    x_min = center_merc_x - half_w
    x_max = center_merc_x + half_w
    y_min = center_merc_y - half_h
    y_max = center_merc_y + half_h
    x0 = max(0, int(x_min * n))
    y0 = max(0, int(y_min * n))
    x1 = min(n - 1, int(x_max * n))
    y1 = min(n - 1, int(y_max * n))
    return x0, y0, x1, y1


# ----------------------------------------------------------------------
# Background tile loading with LRU cache
# ----------------------------------------------------------------------
class _TileBatchRunnable(QRunnable):
    def __init__(
        self,
        path: Path,
        keys: tuple[tuple[int, int, int], ...],
        emitter: "_TileBatchEmitter",
    ) -> None:
        super().__init__()
        self._path = path
        self._keys = keys
        self._emitter = emitter

    def run(self) -> None:  # noqa: D102 - QRunnable entry point
        connection: Optional[sqlite3.Connection] = None
        results: list[tuple[int, int, int, Optional[bytes]]] = []
        try:
            connection = sqlite3.connect(
                f"file:{self._path.as_posix()}?mode=ro", uri=True
            )
            for zoom, x, y in self._keys:
                row = tms_to_xyz_row(zoom, y)
                found = connection.execute(
                    "SELECT tile_data FROM tiles "
                    "WHERE zoom_level = ? AND tile_column = ? AND tile_row = ?",
                    (zoom, x, row),
                ).fetchone()
                data = None
                if found is not None and found[0] is not None:
                    data = bytes(found[0])
                results.append((zoom, x, y, data))
        except sqlite3.Error:
            results = [(zoom, x, y, None) for zoom, x, y in self._keys]
        finally:
            if connection is not None:
                connection.close()
        self._emitter.finished.emit(results)


class _TileBatchEmitter(QObject):
    finished = Signal(list)


class BasemapTileCache(QObject):
    """LRU image cache fed by a background sqlite reader.

    All disk IO happens on the global thread pool; the UI thread only
    receives decoded images via ``tiles_ready`` and can cancel pending
    interest by changing the request set.
    """

    tiles_ready = Signal(list)  # [(z, x, y, QImage | None)]
    MAX_ENTRIES = 128

    def __init__(self, source: MbtilesTileSource, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._path = source.path
        self._cache: "OrderedDict[tuple[int, int, int], QImage]" = OrderedDict()
        self._pending: set[tuple[int, int, int]] = set()
        self._retired = False
        self._pool = QThreadPool.globalInstance()
        # One persistent emitter owned by this cache: a batch-local emitter
        # would be garbage-collected before the worker emits, killing the
        # cross-thread connection ("Signal source has been deleted").
        self._emitter = _TileBatchEmitter(self)
        self._emitter.finished.connect(self._on_batch_finished)

    def image(self, key: tuple[int, int, int]) -> Optional[QImage]:
        image = self._cache.get(key)
        if image is not None:
            self._cache.move_to_end(key)
        return image

    def cached_count(self) -> int:
        return len(self._cache)

    def request_tiles(self, keys: Iterable[tuple[int, int, int]]) -> None:
        wanted: list[tuple[int, int, int]] = []
        for key in keys:
            if key in self._cache or key in self._pending:
                continue
            wanted.append(key)
        if not wanted:
            return
        self._pending.update(wanted)
        runnable = _TileBatchRunnable(self._path, tuple(wanted), self._emitter)
        runnable.setAutoDelete(True)
        self._pool.start(runnable)

    def retire(self) -> None:
        """Keep the signal emitter alive until outstanding workers complete."""
        self._retired = True
        if not self._pending:
            self.deleteLater()

    def _on_batch_finished(self, results: list) -> None:
        ready: list[tuple[int, int, int, Optional[QImage]]] = []
        for zoom, x, y, data in results:
            key = (zoom, x, y)
            self._pending.discard(key)
            image: Optional[QImage] = None
            if data:
                candidate = QImage()
                if candidate.loadFromData(data):
                    image = candidate
            if image is not None:
                self._store(key, image)
            ready.append((zoom, x, y, image))
        if self._retired:
            if not self._pending:
                self.deleteLater()
            return
        self.tiles_ready.emit(ready)

    def _store(self, key: tuple[int, int, int], image: QImage) -> None:
        self._cache[key] = image
        self._cache.move_to_end(key)
        while len(self._cache) > self.MAX_ENTRIES:
            self._cache.popitem(last=False)
