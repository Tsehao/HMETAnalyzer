"""Imported offline GPS basemaps (raster MBTiles files).

The GPS map draws raster ``.mbtiles`` files (SQLite with PNG/JPEG/WebP tiles in
Web Mercator). This module checks a file before it is imported, copies it into
the app's basemap folder, and lists or removes imported files. Standard library
only; callers run ``import_basemap`` off the GUI thread because files can be
several GB.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

RASTER_FORMATS = frozenset({"png", "jpg", "jpeg", "webp"})
_COPY_CHUNK = 8 * 1024 * 1024


class BasemapError(ValueError):
    """A file that the GPS map cannot use; ``reason`` is a short code for the UI."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class BasemapInfo:
    file_name: str
    path: str
    name: str
    map_type: str
    tile_format: str
    min_zoom: int
    max_zoom: int
    # (left, bottom, right, top) in degrees, when the file states them.
    bounds: tuple[float, float, float, float] | None
    size_bytes: int


def _image_format(blob: bytes) -> str:
    if blob.startswith(b"\x89PNG"):
        return "png"
    if blob.startswith(b"\xff\xd8"):
        return "jpg"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "webp"
    if blob[:2] == b"\x1f\x8b" or blob[:1] in (b"\x1a", b"\x0a"):
        return "pbf"
    return ""


def inspect_basemap(path: str | Path) -> BasemapInfo:
    """Read and check one MBTiles file; raise ``BasemapError`` when unusable."""
    file_path = Path(path)
    if file_path.suffix.lower() != ".mbtiles":
        raise BasemapError("not_mbtiles", file_path.name)
    if not file_path.is_file():
        raise BasemapError("missing", str(file_path))
    try:
        connection = sqlite3.connect(f"file:{file_path.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as error:
        raise BasemapError("unreadable", str(error)) from error
    try:
        try:
            rows = dict(connection.execute("SELECT name, value FROM metadata"))
            sample = connection.execute("SELECT tile_data FROM tiles LIMIT 1").fetchone()
            zooms = connection.execute("SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles").fetchone()
        except sqlite3.Error as error:
            raise BasemapError("not_mbtiles", str(error)) from error
    finally:
        connection.close()
    if sample is None or sample[0] is None:
        raise BasemapError("empty", file_path.name)
    declared = str(rows.get("format", "") or "").strip().lower()
    detected = _image_format(bytes(sample[0])[:16])
    tile_format = detected or declared
    if tile_format == "pbf" or declared in {"pbf", "mvt"}:
        raise BasemapError("vector", file_path.name)
    if tile_format not in RASTER_FORMATS:
        raise BasemapError("format", tile_format or "?")

    def _zoom(key: str, fallback: object) -> int:
        try:
            return int(rows.get(key, fallback))
        except (TypeError, ValueError):
            return int(fallback or 0)

    bounds = None
    raw_bounds = str(rows.get("bounds", "") or "")
    try:
        parts = [float(item) for item in raw_bounds.split(",")] if raw_bounds else []
    except ValueError:
        parts = []
    if len(parts) == 4:
        bounds = (parts[0], parts[1], parts[2], parts[3])
    return BasemapInfo(
        file_name=file_path.name,
        path=str(file_path),
        name=str(rows.get("name") or file_path.stem),
        map_type=str(rows.get("hmet_map_type", "satellite") or "satellite"),
        tile_format="jpg" if tile_format == "jpeg" else tile_format,
        min_zoom=_zoom("minzoom", zooms[0] if zooms else 0),
        max_zoom=_zoom("maxzoom", zooms[1] if zooms else 0),
        bounds=bounds,
        size_bytes=file_path.stat().st_size,
    )


def list_basemaps(directory: str | Path) -> list[BasemapInfo]:
    """Usable basemaps in ``directory`` (unreadable files are left out)."""
    folder = Path(directory)
    if not folder.is_dir():
        return []
    result: list[BasemapInfo] = []
    for path in sorted(folder.glob("*.mbtiles")):
        try:
            result.append(inspect_basemap(path))
        except BasemapError:
            continue
    return result


def _free_name(folder: Path, file_name: str) -> Path:
    target = folder / file_name
    stem, suffix = target.stem, target.suffix
    index = 2
    while target.exists():
        target = folder / f"{stem} ({index}){suffix}"
        index += 1
    return target


def import_basemap(
    source: str | Path,
    directory: str | Path,
    *,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> BasemapInfo:
    """Check ``source`` and copy it into ``directory`` under a free file name.

    The copy goes to a hidden temporary file first, so a cancelled or failed
    copy never leaves a half-written basemap that the map would try to read.
    """
    info = inspect_basemap(source)
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    target = _free_name(folder, Path(source).name)
    temp = folder / f".{target.name}.part"
    total = info.size_bytes
    done = 0
    try:
        with open(source, "rb") as reader, open(temp, "wb") as writer:
            while True:
                if cancelled is not None and cancelled():
                    raise BasemapError("cancelled")
                chunk = reader.read(_COPY_CHUNK)
                if not chunk:
                    break
                writer.write(chunk)
                done += len(chunk)
                if progress is not None:
                    progress(done, total)
        os.replace(temp, target)
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
    shutil.copystat(source, target, follow_symlinks=True)
    return inspect_basemap(target)


def remove_basemap(directory: str | Path, file_name: str) -> bool:
    """Delete one imported file; only plain ``.mbtiles`` names inside ``directory``."""
    folder = Path(directory).resolve()
    name = Path(str(file_name)).name
    if not name.lower().endswith(".mbtiles"):
        return False
    target = (folder / name).resolve()
    if target.parent != folder or not target.is_file():
        return False
    target.unlink()
    return True


MAP_TYPES = ("satellite", "road")


def set_map_type(directory: str | Path, file_name: str, map_type: str) -> BasemapInfo:
    """Mark an imported file as a satellite or street (``road``) basemap.

    Writes ``hmet_map_type`` into the imported copy's metadata; the GPS map's
    satellite view uses satellite files, its street view prefers road files.
    """
    if map_type not in MAP_TYPES:
        raise BasemapError("format", map_type)
    folder = Path(directory).resolve()
    target = (folder / Path(str(file_name)).name).resolve()
    if target.parent != folder or not target.is_file():
        raise BasemapError("missing", str(file_name))
    connection = sqlite3.connect(target)
    try:
        connection.execute("DELETE FROM metadata WHERE name = 'hmet_map_type'")
        connection.execute("INSERT INTO metadata (name, value) VALUES ('hmet_map_type', ?)", (map_type,))
        connection.commit()
    except sqlite3.Error as error:
        raise BasemapError("unreadable", str(error)) from error
    finally:
        connection.close()
    return inspect_basemap(target)
