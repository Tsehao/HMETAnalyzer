"""Interactive Web-Mercator GPS trajectory & geofence map item for QML (Phase 1)."""

from __future__ import annotations

import math
from typing import Any, Optional

from PySide6.QtCore import Property, QPointF, QRectF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtQuick import QQuickPaintedItem

from hmet_analyzer.app.theme.fonts import make_ui_font
from hmet_analyzer.app.theme.generated_tokens import COLORS
from hmet_analyzer.app.theme.palette import GEOFENCE, cool_tone
from hmet_analyzer.app.widgets.gps_map_tiles import (
    BasemapTileCache,
    MbtilesMetadata,
    choose_tile_zoom,
    default_basemap_directories,
    resolve_basemap_candidate_directories,
    select_covering_basemap,
    visible_tile_range,
)

_LIGHT = COLORS["light"]
_EARTH_RADIUS_M = 6_371_000.0
_MARGIN_PX = 40.0


def _mercator_xy(latitude: float, longitude: float) -> tuple[float, float]:
    lat_rad = math.radians(max(-85.05112878, min(85.05112878, float(latitude))))
    x = (float(longitude) + 180.0) / 360.0
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0
    return x, y


def _mercator_to_latlon(merc_x: float, merc_y: float) -> tuple[float, float]:
    lon = float(merc_x) * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * float(merc_y)))))
    lat = max(-85.05112878, min(85.05112878, lat))
    lon = max(-180.0, min(180.0, lon))
    return lat, lon


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2.0) ** 2
    return _EARTH_RADIUS_M * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _destination_latlon(lat: float, lon: float, radius_m: float, bearing_deg: float = 90.0) -> tuple[float, float]:
    ang = float(radius_m) / _EARTH_RADIUS_M
    brg = math.radians(bearing_deg)
    phi1 = math.radians(lat)
    lam1 = math.radians(lon)
    phi2 = math.asin(math.sin(phi1) * math.cos(ang) + math.cos(phi1) * math.sin(ang) * math.cos(brg))
    lam2 = lam1 + math.atan2(
        math.sin(brg) * math.sin(ang) * math.cos(phi1),
        math.cos(ang) - math.sin(phi1) * math.sin(phi2),
    )
    return math.degrees(phi2), math.degrees(lam2)


def _point_to_segment_px(p: QPointF, a: QPointF, b: QPointF) -> float:
    dx = b.x() - a.x()
    dy = b.y() - a.y()
    denom = dx * dx + dy * dy
    if denom <= 1e-6:
        return math.hypot(p.x() - a.x(), p.y() - a.y())
    t = max(0.0, min(1.0, ((p.x() - a.x()) * dx + (p.y() - a.y()) * dy) / denom))
    return math.hypot(p.x() - (a.x() + t * dx), p.y() - (a.y() + t * dy))


class TrajectoryMapItem(QQuickPaintedItem):
    """Interactive GPS trajectory & geofence canvas supporting offline MBTiles, zoom/pan, and CAD tools."""

    pointsChanged = Signal()
    pointColorsChanged = Signal()
    currentIndexChanged = Signal()
    satelliteModeChanged = Signal()
    followPositionChanged = Signal()
    showGeofencesChanged = Signal()
    basemapRootChanged = Signal()
    basemapStatusChanged = Signal()
    geofencesChanged = Signal()
    activeToolChanged = Signal()
    selectedZoneChanged = Signal()
    viewStateChanged = Signal()
    drawingChanged = Signal()

    circleDrawn = Signal(float, float, float)
    polygonCompleted = Signal("QVariantList")
    vertexMoved = Signal(str, int, float, float)
    circleResized = Signal(str, float)
    zoneSelected = Signal(str)
    vertexSelected = Signal(str, int)
    trackPointClicked = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAcceptedMouseButtons(Qt.MouseButton.AllButtons)
        self.setAcceptHoverEvents(True)
        self.setFlag(self.Flag.ItemClipsChildrenToShape, True)

        self._points: list[tuple[float, float]] = []
        self._merc_points: list[tuple[float, float]] = []
        self._point_colors: list[str] = []
        self._current_index = -1
        self._satellite_mode = False
        self._follow_position = False
        self._show_geofences = True
        self._basemap_root = ""
        self._basemap_label = "Grid"

        self._geofences: list[dict[str, Any]] = []
        self._active_tool = "pan"  # pan | circle | polygon | edit
        self._selected_zone_id = ""
        self._selected_vertex_index = -1

        self._fit_scale = 256.0 * (1 << 14)
        self._fit_offset_x = 0.0
        self._fit_offset_y = 0.0
        self._zoom_factor = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._cursor_coord_text = "—"
        self._hover_pos: Optional[QPointF] = None

        # Interaction states
        self._panning = False
        self._pan_last: Optional[QPointF] = None
        self._circle_center: Optional[tuple[float, float]] = None
        self._circle_edge: Optional[tuple[float, float]] = None
        self._draft_polygon: list[tuple[float, float]] = []
        self._dragging_handle: Optional[tuple[str, str, int]] = None  # ("vertex"|"center"|"radius", zone_id, idx)

        # Offline MBTiles basemap state
        self._basemap_cache: Optional[BasemapTileCache] = None
        self._basemap_meta: Optional[MbtilesMetadata] = None
        self._basemap_key: Any = None
        self._tile_timer = QTimer(self)
        self._tile_timer.setSingleShot(True)
        self._tile_timer.setInterval(80)
        self._tile_timer.timeout.connect(self._request_visible_tiles)

    # ------------------------------------------------------------------
    # Qt Properties
    # ------------------------------------------------------------------
    @Property("QVariantList", notify=pointsChanged)
    def points(self) -> list[list[float]]:
        return [[lat, lon] for lat, lon in self._points]

    @points.setter
    def points(self, value: list[Any]) -> None:
        parsed: list[tuple[float, float]] = []
        for p in value or ():
            try:
                if isinstance(p, dict):
                    lat, lon = float(p["lat"]), float(p["lon"])
                else:
                    lat, lon = float(p[0]), float(p[1])
                parsed.append((lat, lon))
            except (IndexError, KeyError, TypeError, ValueError):
                continue
        if parsed != self._points:
            self._points = parsed
            self._merc_points = [_mercator_xy(lat, lon) for lat, lon in parsed]
            self._zoom_factor = 1.0
            self._pan_x = 0.0
            self._pan_y = 0.0
            self._fit_view()
            self._refresh_basemap(force=True)
            self.pointsChanged.emit()
            self.viewStateChanged.emit()
            self.update()

    @Property("QVariantList", notify=pointColorsChanged)
    def pointColors(self) -> list[str]:
        return list(self._point_colors)

    @pointColors.setter
    def pointColors(self, value: list[Any]) -> None:
        parsed = [str(c) for c in (value or ())]
        if parsed != self._point_colors:
            self._point_colors = parsed
            self.pointColorsChanged.emit()
            self.update()

    @Property(int, notify=currentIndexChanged)
    def currentIndex(self) -> int:
        return self._current_index

    @currentIndex.setter
    def currentIndex(self, value: int) -> None:
        idx = int(value)
        if idx != self._current_index:
            self._current_index = idx
            if self._follow_position and not self._panning and not self._dragging_handle:
                self._center_on_index(idx)
            self.currentIndexChanged.emit()
            self.update()

    @Property(bool, notify=satelliteModeChanged)
    def satelliteMode(self) -> bool:
        return self._satellite_mode

    @satelliteMode.setter
    def satelliteMode(self, value: bool) -> None:
        flag = bool(value)
        if flag != self._satellite_mode:
            self._satellite_mode = flag
            self._refresh_basemap(force=True)
            self.satelliteModeChanged.emit()
            self.update()

    @Property(bool, notify=followPositionChanged)
    def followPosition(self) -> bool:
        return self._follow_position

    @followPosition.setter
    def followPosition(self, value: bool) -> None:
        flag = bool(value)
        if flag != self._follow_position:
            self._follow_position = flag
            if flag and 0 <= self._current_index < len(self._merc_points):
                self._center_on_index(self._current_index)
            self.followPositionChanged.emit()
            self.update()

    @Property(bool, notify=showGeofencesChanged)
    def showGeofences(self) -> bool:
        return self._show_geofences

    @showGeofences.setter
    def showGeofences(self, value: bool) -> None:
        flag = bool(value)
        if flag != self._show_geofences:
            self._show_geofences = flag
            self.showGeofencesChanged.emit()
            self.update()

    @Property(str, notify=basemapRootChanged)
    def basemapRoot(self) -> str:
        return self._basemap_root

    @basemapRoot.setter
    def basemapRoot(self, value: str) -> None:
        text = str(value or "").strip()
        if text != self._basemap_root:
            self._basemap_root = text
            self._refresh_basemap(force=True)
            self.basemapRootChanged.emit()

    @Property(str, notify=basemapStatusChanged)
    def basemapLabel(self) -> str:
        return self._basemap_label

    @Property("QVariantList", notify=geofencesChanged)
    def geofences(self) -> list[dict[str, Any]]:
        return self._geofences

    @geofences.setter
    def geofences(self, value: list[Any]) -> None:
        self._geofences = [dict(z) for z in (value or ()) if isinstance(z, dict)]
        if not self._points and self._geofences:
            self._fit_view()
        self.geofencesChanged.emit()
        self.update()

    @Property(str, notify=activeToolChanged)
    def activeTool(self) -> str:
        return self._active_tool

    @activeTool.setter
    def activeTool(self, value: str) -> None:
        tool = str(value or "pan").strip().lower()
        if tool not in {"pan", "circle", "polygon", "edit"}:
            tool = "pan"
        if tool != self._active_tool:
            self._active_tool = tool
            self._circle_center = None
            self._circle_edge = None
            self._draft_polygon = []
            self._dragging_handle = None
            self._update_cursor_shape()
            self.activeToolChanged.emit()
            self.drawingChanged.emit()
            self.update()

    @Property(str, notify=selectedZoneChanged)
    def selectedZoneId(self) -> str:
        return self._selected_zone_id

    @selectedZoneId.setter
    def selectedZoneId(self, value: str) -> None:
        zid = str(value or "")
        if zid != self._selected_zone_id:
            self._selected_zone_id = zid
            self.selectedZoneChanged.emit()
            self.update()

    @Property(int, notify=selectedZoneChanged)
    def selectedVertexIndex(self) -> int:
        return self._selected_vertex_index

    @selectedVertexIndex.setter
    def selectedVertexIndex(self, value: int) -> None:
        idx = int(value)
        if idx != self._selected_vertex_index:
            self._selected_vertex_index = idx
            self.selectedZoneChanged.emit()
            self.update()

    @Property(str, notify=viewStateChanged)
    def cursorCoordText(self) -> str:
        return self._cursor_coord_text

    @Property(str, notify=viewStateChanged)
    def zoomText(self) -> str:
        scale = self._effective_scale()
        if scale <= 0:
            return "Z14"
        z = max(1, min(20, round(math.log2(scale / 256.0))))
        return f"Z{z}"

    @Property(int, notify=drawingChanged)
    def drawingVertexCount(self) -> int:
        return len(self._draft_polygon)

    # ------------------------------------------------------------------
    # Slots called from QML toolbar / buttons
    # ------------------------------------------------------------------
    @Slot()
    def zoomIn(self) -> None:
        self._zoom_by(1.35, QPointF(self.width() / 2.0, self.height() / 2.0))

    @Slot()
    def zoomOut(self) -> None:
        self._zoom_by(1.0 / 1.35, QPointF(self.width() / 2.0, self.height() / 2.0))

    @Slot()
    def fitTrack(self) -> None:
        self._zoom_factor = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._fit_view()
        self._schedule_tile_request()
        self.viewStateChanged.emit()
        self.update()

    @Slot()
    def undoDraftVertex(self) -> None:
        if self._draft_polygon:
            self._draft_polygon.pop()
            self.drawingChanged.emit()
            self.update()

    @Slot()
    def clearDraft(self) -> None:
        changed = bool(self._draft_polygon or self._circle_center)
        self._draft_polygon = []
        self._circle_center = None
        self._circle_edge = None
        if changed:
            self.drawingChanged.emit()
            self.update()

    @Slot()
    def finishPolygon(self) -> None:
        if len(self._draft_polygon) >= 3:
            pts = [{"lat": float(lat), "lon": float(lon)} for lat, lon in self._draft_polygon]
            self._draft_polygon = []
            self.drawingChanged.emit()
            self.polygonCompleted.emit(pts)
            self.update()

    # ------------------------------------------------------------------
    # Coordinate & viewport math
    # ------------------------------------------------------------------
    def _effective_scale(self) -> float:
        return self._fit_scale * self._zoom_factor

    def _effective_offset(self) -> tuple[float, float]:
        return (
            self._fit_offset_x * self._zoom_factor + self._pan_x,
            self._fit_offset_y * self._zoom_factor + self._pan_y,
        )

    def _merc_to_px(self, mx: float, my: float) -> QPointF:
        scale = self._effective_scale()
        ox, oy = self._effective_offset()
        return QPointF(mx * scale + ox, my * scale + oy)

    def _latlon_to_px(self, lat: float, lon: float) -> QPointF:
        mx, my = _mercator_xy(lat, lon)
        return self._merc_to_px(mx, my)

    def _px_to_latlon(self, pt: QPointF) -> tuple[float, float]:
        scale = self._effective_scale()
        if scale <= 0:
            return 0.0, 0.0
        ox, oy = self._effective_offset()
        mx = (pt.x() - ox) / scale
        my = (pt.y() - oy) / scale
        return _mercator_to_latlon(mx, my)

    def _fit_view(self) -> None:
        w = max(64.0, float(self.width() or 640.0))
        h = max(64.0, float(self.height() or 400.0))
        mercs = list(self._merc_points)
        for z in self._geofences:
            c = z.get("center")
            if isinstance(c, dict) and c.get("lat") is not None and c.get("lon") is not None:
                mercs.append(_mercator_xy(c["lat"], c["lon"]))
            for v in z.get("vertices") or ():
                if isinstance(v, dict) and v.get("lat") is not None and v.get("lon") is not None:
                    mercs.append(_mercator_xy(v["lat"], v["lon"]))
        if not mercs:
            # Default Hangzhou demo viewport center so blank canvas is well scaled
            cx, cy = _mercator_xy(30.25, 120.16)
            self._fit_scale = 256.0 * (1 << 14)
            self._fit_offset_x = w / 2.0 - cx * self._fit_scale
            self._fit_offset_y = h / 2.0 - cy * self._fit_scale
            return

        xs = [m[0] for m in mercs]
        ys = [m[1] for m in mercs]
        span_x = max(1e-6, max(xs) - min(xs))
        span_y = max(1e-6, max(ys) - min(ys))
        pad_x = min(w * 0.25, max(72.0, w * 0.14))
        pad_y = min(h * 0.26, max(84.0, h * 0.20))
        usable_w = max(20.0, w - 2.0 * pad_x)
        usable_h = max(20.0, h - 2.0 * pad_y)
        self._fit_scale = min(usable_w / span_x, usable_h / span_y)
        self._fit_offset_x = (w - span_x * self._fit_scale) / 2.0 - min(xs) * self._fit_scale
        self._fit_offset_y = (h - span_y * self._fit_scale) / 2.0 - min(ys) * self._fit_scale

    def _center_on_index(self, idx: int) -> None:
        if not (0 <= idx < len(self._merc_points)):
            return
        w = float(self.width())
        h = float(self.height())
        if w <= 8 or h <= 8:
            return
        mx, my = self._merc_points[idx]
        scale = self._effective_scale()
        self._pan_x = w / 2.0 - mx * scale - self._fit_offset_x * self._zoom_factor
        self._pan_y = h / 2.0 - my * scale - self._fit_offset_y * self._zoom_factor
        self._schedule_tile_request()

    def _zoom_by(self, factor: float, anchor: QPointF) -> None:
        new_zoom = max(0.15, min(512.0, self._zoom_factor * factor))
        if abs(new_zoom - self._zoom_factor) < 1e-6:
            return
        old_scale = self._effective_scale()
        ox, oy = self._effective_offset()
        merc_x = (anchor.x() - ox) / old_scale
        merc_y = (anchor.y() - oy) / old_scale
        self._zoom_factor = new_zoom
        new_scale = self._effective_scale()
        self._pan_x = anchor.x() - merc_x * new_scale - self._fit_offset_x * self._zoom_factor
        self._pan_y = anchor.y() - merc_y * new_scale - self._fit_offset_y * self._zoom_factor
        self._schedule_tile_request()
        self.viewStateChanged.emit()
        self.update()

    def geometryChange(self, new_geometry, old_geometry) -> None:  # noqa: N802
        super().geometryChange(new_geometry, old_geometry)
        if new_geometry.size() != old_geometry.size():
            if self._zoom_factor == 1.0 and self._pan_x == 0.0 and self._pan_y == 0.0:
                self._fit_view()
            self._schedule_tile_request()
            self.update()

    # ------------------------------------------------------------------
    # Offline MBTiles basemap
    # ------------------------------------------------------------------
    def _bounds_latlon(self) -> tuple[float, float, float, float]:
        pts = list(self._points)
        for z in self._geofences:
            c = z.get("center")
            if isinstance(c, dict) and c.get("lat") is not None and c.get("lon") is not None:
                pts.append((float(c["lat"]), float(c["lon"])))
            for v in z.get("vertices") or ():
                if isinstance(v, dict) and v.get("lat") is not None and v.get("lon") is not None:
                    pts.append((float(v["lat"]), float(v["lon"])))
        if not pts:
            return 30.20, 120.10, 30.30, 120.22
        lats = [p[0] for p in pts]
        lons = [p[1] for p in pts]
        return min(lats), min(lons), max(lats), max(lons)

    def _refresh_basemap(self, *, force: bool = False) -> None:
        lat_min, lon_min, lat_max, lon_max = self._bounds_latlon()
        map_type = "satellite" if self._satellite_mode else "road"
        key = (self._basemap_root, map_type, round(lat_min, 2), round(lon_min, 2), round(lat_max, 2), round(lon_max, 2))
        if not force and key == self._basemap_key:
            return
        self._basemap_key = key

        dirs = resolve_basemap_candidate_directories(self._basemap_root or None)
        if not dirs:
            dirs = default_basemap_directories()

        src = select_covering_basemap(dirs, lat_min, lon_min, lat_max, lon_max, map_type=map_type)
        if src is None and map_type == "road":
            src = select_covering_basemap(dirs, lat_min, lon_min, lat_max, lon_max, map_type=None)

        if self._basemap_cache is not None:
            self._basemap_cache.retire()
            self._basemap_cache = None
        self._basemap_meta = None

        if src is None:
            label = "Grid"
            if label != self._basemap_label:
                self._basemap_label = label
                self.basemapStatusChanged.emit()
            return

        self._basemap_meta = src.metadata
        self._basemap_cache = BasemapTileCache(src, self)
        self._basemap_cache.tiles_ready.connect(lambda _tiles: self.update())
        src.close()
        label = f"Offline · {self._basemap_meta.name}"
        if label != self._basemap_label:
            self._basemap_label = label
            self.basemapStatusChanged.emit()
        self._schedule_tile_request()

    def _schedule_tile_request(self) -> None:
        if self._basemap_cache is not None:
            self._tile_timer.start()

    def _current_tile_window(self) -> Optional[tuple[int, int, int, int, int]]:
        cache = self._basemap_cache
        meta = self._basemap_meta
        w = float(self.width())
        h = float(self.height())
        if cache is None or meta is None or w <= 8 or h <= 8:
            return None
        dpr = self.window().effectiveDevicePixelRatio() if self.window() else 1.0
        scale = self._effective_scale()
        ox, oy = self._effective_offset()
        zoom = choose_tile_zoom(scale * dpr, meta.min_zoom, meta.max_zoom)
        center_mx = (w / 2.0 - ox) / scale
        center_my = (h / 2.0 - oy) / scale
        x0, y0, x1, y1 = visible_tile_range(center_mx, center_my, scale, w, h, zoom)
        return zoom, x0, y0, x1, y1

    def _request_visible_tiles(self) -> None:
        window = self._current_tile_window()
        if window is None or self._basemap_cache is None:
            return
        zoom, x0, y0, x1, y1 = window
        self._basemap_cache.request_tiles(
            (zoom, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)
        )

    # ------------------------------------------------------------------
    # Interaction helpers & Mouse events
    # ------------------------------------------------------------------
    def _update_cursor_shape(self) -> None:
        if self._panning:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif self._active_tool in {"circle", "polygon"}:
            self.setCursor(Qt.CursorShape.CrossCursor)
        elif self._active_tool == "edit":
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    def _hit_test_handle(self, pos: QPointF) -> Optional[tuple[str, str, int]]:
        if not self._selected_zone_id:
            return None
        zone = next((z for z in self._geofences if str(z.get("zone_id") or "") == self._selected_zone_id), None)
        if not zone:
            return None
        shape = str(zone.get("shape") or "polygon")
        if shape == "circle":
            c = zone.get("center")
            r_m = float(zone.get("radius_m") or 0.0)
            if isinstance(c, dict) and r_m > 0:
                c_px = self._latlon_to_px(c["lat"], c["lon"])
                edge_lat, edge_lon = _destination_latlon(c["lat"], c["lon"], r_m, 90.0)
                e_px = self._latlon_to_px(edge_lat, edge_lon)
                if math.hypot(pos.x() - e_px.x(), pos.y() - e_px.y()) <= 12.0:
                    return ("radius", self._selected_zone_id, 0)
                if math.hypot(pos.x() - c_px.x(), pos.y() - c_px.y()) <= 12.0:
                    return ("center", self._selected_zone_id, 0)
        else:
            for idx, v in enumerate(zone.get("vertices") or ()):
                v_px = self._latlon_to_px(v["lat"], v["lon"])
                if math.hypot(pos.x() - v_px.x(), pos.y() - v_px.y()) <= 12.0:
                    return ("vertex", self._selected_zone_id, idx)
        return None

    def _hit_test_zone(self, pos: QPointF) -> Optional[str]:
        lat, lon = self._px_to_latlon(pos)
        for z in reversed(self._geofences):
            if not z.get("enabled", True):
                continue
            shape = str(z.get("shape") or "polygon")
            if shape == "circle":
                c = z.get("center")
                r_m = float(z.get("radius_m") or 0.0)
                if isinstance(c, dict) and r_m > 0 and _haversine_m(lat, lon, float(c["lat"]), float(c["lon"])) <= r_m * 1.1:
                    return str(z.get("zone_id") or "")
            else:
                verts = [self._latlon_to_px(v["lat"], v["lon"]) for v in (z.get("vertices") or ())]
                if len(verts) >= 3:
                    poly_path = QPainterPath()
                    poly_path.moveTo(verts[0])
                    for vp in verts[1:]:
                        poly_path.lineTo(vp)
                    poly_path.closeSubpath()
                    if poly_path.contains(pos):
                        return str(z.get("zone_id") or "")
        return None

    def wheelEvent(self, event) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 1.25 if delta > 0 else 1.0 / 1.25
        self._zoom_by(factor, QPointF(event.position()))

    def hoverMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        self._hover_pos = pos
        lat, lon = self._px_to_latlon(pos)
        self._cursor_coord_text = f"{lat:.5f}, {lon:.5f}"
        self.viewStateChanged.emit()
        if self._draft_polygon and self._active_tool == "polygon":
            self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        lat, lon = self._px_to_latlon(pos)

        # Middle or right button: pan or undo draft vertex
        if event.button() == Qt.MouseButton.RightButton:
            if self._active_tool == "polygon" and self._draft_polygon:
                self.undoDraftVertex()
                event.accept()
                return
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._pan_last = pos
            self._update_cursor_shape()
            event.accept()
            return

        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        if self._active_tool == "circle":
            self._circle_center = (lat, lon)
            self._circle_edge = (lat, lon)
            self.update()
            event.accept()
            return

        if self._active_tool == "polygon":
            # Close polygon when clicking close to P1 and >= 3 vertices exist
            if len(self._draft_polygon) >= 3:
                p0_px = self._latlon_to_px(*self._draft_polygon[0])
                if math.hypot(pos.x() - p0_px.x(), pos.y() - p0_px.y()) <= 12.0:
                    self.finishPolygon()
                    event.accept()
                    return
            self._draft_polygon.append((lat, lon))
            self.drawingChanged.emit()
            self.update()
            event.accept()
            return

        if self._active_tool == "edit":
            hit_handle = self._hit_test_handle(pos)
            if hit_handle is not None:
                self._dragging_handle = hit_handle
                if hit_handle[0] == "vertex":
                    self._selected_vertex_index = hit_handle[2]
                    self.selectedZoneChanged.emit()
                    self.vertexSelected.emit(hit_handle[1], hit_handle[2])
                event.accept()
                return
            hit_zone = self._hit_test_zone(pos)
            if hit_zone:
                self._selected_zone_id = hit_zone
                self._selected_vertex_index = -1
                self.selectedZoneChanged.emit()
                self.zoneSelected.emit(hit_zone)
                self.update()
                event.accept()
                return

        # Pan mode (or background drag in edit mode)
        self._panning = True
        self._pan_last = pos
        self._pan_start = pos
        self._update_cursor_shape()
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        lat, lon = self._px_to_latlon(pos)
        self._cursor_coord_text = f"{lat:.5f}, {lon:.5f}"

        if self._active_tool == "circle" and self._circle_center is not None:
            self._circle_edge = (lat, lon)
            self.viewStateChanged.emit()
            self.update()
            event.accept()
            return

        if self._dragging_handle is not None:
            kind, zid, idx = self._dragging_handle
            if kind == "vertex":
                self.vertexMoved.emit(zid, idx, lat, lon)
            elif kind == "radius":
                zone = next((z for z in self._geofences if str(z.get("zone_id") or "") == zid), None)
                c = zone.get("center") if zone else None
                if isinstance(c, dict):
                    radius_m = max(5.0, _haversine_m(float(c["lat"]), float(c["lon"]), lat, lon))
                    self.circleResized.emit(zid, radius_m)
            elif kind == "center":
                self.vertexMoved.emit(zid, -1, lat, lon)
            self.viewStateChanged.emit()
            event.accept()
            return

        if self._panning and self._pan_last is not None:
            delta = pos - self._pan_last
            self._pan_x += delta.x()
            self._pan_y += delta.y()
            self._pan_last = pos
            self._schedule_tile_request()
            self.viewStateChanged.emit()
            self.update()
            event.accept()
            return

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        if self._active_tool == "circle" and self._circle_center is not None and event.button() == Qt.MouseButton.LeftButton:
            lat_c, lon_c = self._circle_center
            lat_e, lon_e = self._circle_edge or self._px_to_latlon(pos)
            radius_m = max(15.0, _haversine_m(lat_c, lon_c, lat_e, lon_e))
            self._circle_center = None
            self._circle_edge = None
            self.update()
            self.circleDrawn.emit(lat_c, lon_c, radius_m)
            event.accept()
            return

        if self._dragging_handle is not None:
            self._dragging_handle = None
            event.accept()
            return

        if self._panning:
            moved = (
                math.hypot(pos.x() - self._pan_start.x(), pos.y() - self._pan_start.y())
                if hasattr(self, "_pan_start")
                else 99.0
            )
            self._panning = False
            self._pan_last = None
            self._update_cursor_shape()
            if moved <= 4.0 and event.button() == Qt.MouseButton.LeftButton:
                # Prefer hitting a nearby track point even inside a geofence so
                # clicking the GPS curve always seeks and triggers review feedback.
                hit_track_idx: Optional[int] = None
                if self._merc_points:
                    best_idx = min(
                        range(len(self._merc_points)),
                        key=lambda i: (
                            (self._merc_to_px(*self._merc_points[i]).x() - pos.x()) ** 2
                            + (self._merc_to_px(*self._merc_points[i]).y() - pos.y()) ** 2
                        ),
                    )
                    pt_px = self._merc_to_px(*self._merc_points[best_idx])
                    if math.hypot(pt_px.x() - pos.x(), pt_px.y() - pos.y()) <= 16.0:
                        hit_track_idx = best_idx
                hit_zone = self._hit_test_zone(pos) if self._show_geofences else None
                if hit_track_idx is not None:
                    if hit_zone and hit_zone != self._selected_zone_id:
                        self._selected_zone_id = hit_zone
                        self.selectedZoneChanged.emit()
                        self.zoneSelected.emit(hit_zone)
                    self.trackPointClicked.emit(hit_track_idx)
                elif hit_zone:
                    self._selected_zone_id = hit_zone
                    self.selectedZoneChanged.emit()
                    self.zoneSelected.emit(hit_zone)
            event.accept()
            return

        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if self._active_tool == "polygon" and len(self._draft_polygon) >= 3:
            self.finishPolygon()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def _paint_basemap(self, painter: QPainter, w: float, h: float) -> bool:
        window = self._current_tile_window()
        if window is None or self._basemap_cache is None or self._basemap_meta is None:
            return False
        zoom, x0, y0, x1, y1 = window
        scale = self._effective_scale()
        ox, oy = self._effective_offset()
        n = 1 << zoom
        tile_size = scale / n
        any_tile = False
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                target = QRectF(x * tile_size + ox, y * tile_size + oy, tile_size + 1.0, tile_size + 1.0)
                img = self._basemap_cache.image((zoom, x, y))
                if img is not None and not img.isNull():
                    painter.drawImage(target, img)
                    any_tile = True
                    continue
                if zoom > self._basemap_meta.min_zoom:
                    parent = self._basemap_cache.image((zoom - 1, x // 2, y // 2))
                    if parent is not None and not parent.isNull():
                        sub = QRectF(
                            (x % 2) * parent.width() / 2.0,
                            (y % 2) * parent.height() / 2.0,
                            parent.width() / 2.0,
                            parent.height() / 2.0,
                        )
                        painter.drawImage(target, parent, sub)
                        any_tile = True
        if any_tile and not self._satellite_mode:
            painter.fillRect(QRectF(0, 0, w, h), QColor(248, 250, 252, 72))
        return any_tile

    def _paint_geofences(self, painter: QPainter) -> None:
        if not self._show_geofences or not self._geofences:
            return
        badge_font = make_ui_font(point_size=8, weight=QFont.Weight.Bold)
        for z in self._geofences:
            if not z.get("enabled", True):
                continue
            zid = str(z.get("zone_id") or "")
            selected = zid == self._selected_zone_id
            col = QColor(cool_tone(z.get("color_hex"), GEOFENCE))
            fill = QColor(col)
            fill.setAlpha(48 if selected else 32)
            shape = str(z.get("shape") or "polygon")

            anchor_px: Optional[QPointF] = None
            if shape == "circle":
                c = z.get("center")
                r_m = float(z.get("radius_m") or 0.0)
                if not isinstance(c, dict) or r_m <= 0:
                    continue
                c_px = self._latlon_to_px(float(c["lat"]), float(c["lon"]))
                edge_lat, edge_lon = _destination_latlon(float(c["lat"]), float(c["lon"]), r_m, 90.0)
                e_px = self._latlon_to_px(edge_lat, edge_lon)
                r_px = max(4.0, abs(e_px.x() - c_px.x()))
                painter.setBrush(fill)
                painter.setPen(QPen(col, 2.4 if selected else 1.8, Qt.PenStyle.DashLine))
                painter.drawEllipse(c_px, r_px, r_px)
                if selected:
                    painter.setPen(QPen(col, 1.3, Qt.PenStyle.DotLine))
                    painter.drawLine(c_px, QPointF(c_px.x() + r_px, c_px.y()))
                    painter.setBrush(col)
                    painter.setPen(QPen(QColor("#FFFFFF"), 1.6))
                    painter.drawEllipse(c_px, 4.5, 4.5)
                    painter.setBrush(QColor("#FFFFFF"))
                    painter.setPen(QPen(col, 2.0))
                    painter.drawEllipse(QPointF(c_px.x() + r_px, c_px.y()), 5.0, 5.0)
                anchor_px = QPointF(c_px.x(), c_px.y() - r_px - 14)
            else:
                verts = [self._latlon_to_px(float(v["lat"]), float(v["lon"])) for v in (z.get("vertices") or ())]
                if len(verts) < 3:
                    continue
                path = QPainterPath()
                path.moveTo(verts[0])
                for vp in verts[1:]:
                    path.lineTo(vp)
                path.closeSubpath()
                painter.fillPath(path, fill)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(col, 2.5 if selected else 1.8))
                painter.drawPath(path)

                if selected:
                    painter.setFont(badge_font)
                    for idx, vp in enumerate(verts):
                        active_v = idx == self._selected_vertex_index
                        painter.setBrush(col if active_v else QColor("#FFFFFF"))
                        painter.setPen(QPen(QColor("#FFFFFF") if active_v else col, 2.0))
                        painter.drawEllipse(vp, 5.2, 5.2)
                        pill = QRectF(vp.x() + 7, vp.y() - 15, 22, 14)
                        painter.setBrush(QColor("#E4EFF5" if active_v else "#FFFFFF"))
                        painter.setPen(QPen(col, 1.0))
                        painter.drawRoundedRect(pill, 4, 4)
                        painter.setPen(QColor("#0F172A"))
                        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, f"P{idx + 1}")
                top_pt = min(verts, key=lambda p: p.y())
                anchor_px = QPointF(sum(p.x() for p in verts) / len(verts), top_pt.y() - 16)

            if anchor_px is not None:
                lbl = str(z.get("mapLabel") or z.get("name") or "")
                if lbl:
                    painter.setFont(badge_font)
                    text_w = painter.fontMetrics().horizontalAdvance(lbl) + 18
                    pill = QRectF(anchor_px.x() - text_w / 2.0, anchor_px.y() - 10, text_w, 20)
                    painter.setBrush(QColor("#F5FFFFFF"))
                    painter.setPen(QPen(col, 1.2))
                    painter.drawRoundedRect(pill, 10, 10)
                    painter.setPen(col.darker(120) if not self._satellite_mode else col)
                    painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, lbl)

    def _paint_draft(self, painter: QPainter) -> None:
        if self._circle_center is not None and self._circle_edge is not None:
            c_px = self._latlon_to_px(*self._circle_center)
            e_px = self._latlon_to_px(*self._circle_edge)
            r_px = max(4.0, math.hypot(e_px.x() - c_px.x(), e_px.y() - c_px.y()))
            r_m = _haversine_m(*self._circle_center, *self._circle_edge)
            col = QColor(_LIGHT["primary"])
            fill = QColor(col)
            fill.setAlpha(42)
            painter.setBrush(fill)
            painter.setPen(QPen(col, 2.0, Qt.PenStyle.DashLine))
            painter.drawEllipse(c_px, r_px, r_px)
            painter.drawLine(c_px, e_px)
            lbl = QRectF(e_px.x() + 6, e_px.y() - 10, 56, 18)
            painter.setBrush(QColor("#FFFFFF"))
            painter.setPen(QPen(col, 1.0))
            painter.drawRoundedRect(lbl, 4, 4)
            painter.drawText(lbl, Qt.AlignmentFlag.AlignCenter, f"{r_m:.0f} m")

        if self._draft_polygon:
            col = QColor(_LIGHT["primary"])
            pts = [self._latlon_to_px(lat, lon) for lat, lon in self._draft_polygon]
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(col, 2.2, Qt.PenStyle.DashLine))
            for a, b in zip(pts, pts[1:]):
                painter.drawLine(a, b)
            if self._hover_pos is not None:
                painter.setPen(QPen(col, 1.5, Qt.PenStyle.DotLine))
                painter.drawLine(pts[-1], self._hover_pos)
            for idx, vp in enumerate(pts):
                painter.setBrush(col if idx == 0 else QColor("#FFFFFF"))
                painter.setPen(QPen(QColor("#FFFFFF") if idx == 0 else col, 2.0))
                painter.drawEllipse(vp, 5.0, 5.0)

    def _paint_scale_bar(self, painter: QPainter, w: float, h: float) -> None:
        if len(self._merc_points) == 0 and not self._geofences:
            return
        lat_center, _ = self._px_to_latlon(QPointF(w / 2.0, h / 2.0))
        scale = self._effective_scale()
        if scale <= 0:
            return
        meters_per_px = (math.cos(math.radians(lat_center)) * 2.0 * math.pi * _EARTH_RADIUS_M) / scale
        if meters_per_px <= 0:
            return
        target_m = meters_per_px * 90.0
        nice = 10.0
        for cand in (10, 20, 50, 100, 200, 500, 1000, 2000, 5000):
            if target_m >= cand:
                nice = float(cand)
        bar_px = max(24.0, nice / meters_per_px)
        x0 = w / 2.0 - bar_px / 2.0
        y0 = h - 18.0
        pen_col = QColor("#E2E8F0" if self._satellite_mode else "#475569")
        painter.setPen(QPen(pen_col, 2.0))
        painter.drawLine(QPointF(x0, y0), QPointF(x0 + bar_px, y0))
        painter.drawLine(QPointF(x0, y0 - 4), QPointF(x0, y0))
        painter.drawLine(QPointF(x0 + bar_px, y0 - 4), QPointF(x0 + bar_px, y0))
        lbl = f"{int(nice)} m" if nice < 1000 else f"{nice / 1000.0:g} km"
        painter.setFont(make_ui_font(point_size=8))
        painter.drawText(QRectF(x0 - 12, y0 - 17, bar_px + 24, 14), Qt.AlignmentFlag.AlignCenter, lbl)

    def paint(self, painter: QPainter) -> None:
        w = float(self.width())
        h = float(self.height())
        if w <= 8 or h <= 8:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        bg = QColor("#1E293B" if self._satellite_mode else "#F1F5F9")
        painter.fillRect(0, 0, int(w), int(h), bg)

        drew_tiles = self._paint_basemap(painter, w, h)
        if not drew_tiles:
            grid_pen = QPen(QColor("#334155" if self._satellite_mode else "#E2E8F0"), 1)
            painter.setPen(grid_pen)
            step = 64
            for x in range(step, int(w), step):
                painter.drawLine(x, 0, x, int(h))
            for y in range(step, int(h), step):
                painter.drawLine(0, y, int(w), y)

        self._paint_geofences(painter)

        if len(self._merc_points) >= 2:
            pts = [self._merc_to_px(mx, my) for mx, my in self._merc_points]
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if len(self._point_colors) == len(pts):
                for i in range(len(pts) - 1):
                    col = QColor(self._point_colors[i] or _LIGHT["border-strong"])
                    painter.setPen(QPen(col, 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    painter.drawLine(pts[i], pts[i + 1])
            else:
                path = QPainterPath()
                path.moveTo(pts[0])
                for pt in pts[1:]:
                    path.lineTo(pt)
                painter.setPen(QPen(QColor(_LIGHT["border-strong"]), 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawPath(path)

                cur = max(0, min(len(pts) - 1, self._current_index if self._current_index >= 0 else 0))
                if cur > 0:
                    active_path = QPainterPath()
                    active_path.moveTo(pts[0])
                    for pt in pts[1 : cur + 1]:
                        active_path.lineTo(pt)
                    painter.setPen(QPen(QColor(_LIGHT["primary"]), 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    painter.drawPath(active_path)

            # Start (S) and End (E) trajectory pins
            pin_font = make_ui_font(point_size=8, weight=QFont.Weight.Bold)
            painter.setFont(pin_font)
            for pt, letter, hex_col in (
                (pts[0], "S", "#16A34A"),
                (pts[-1], "E", "#DC2626"),
            ):
                painter.setBrush(QColor(hex_col))
                painter.setPen(QPen(QColor("#FFFFFF"), 2.0))
                painter.drawEllipse(pt, 9.0, 9.0)
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(QRectF(pt.x() - 9, pt.y() - 9, 18, 18), Qt.AlignmentFlag.AlignCenter, letter)

            cur = max(0, min(len(pts) - 1, self._current_index if self._current_index >= 0 else 0))
            cp = pts[cur]
            halo = QColor(_LIGHT["primary"])
            halo.setAlpha(60)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(cp, 13, 13)
            painter.setBrush(QColor(_LIGHT["primary"]))
            painter.setPen(QPen(QColor("#FFFFFF"), 2.2))
            painter.drawEllipse(cp, 6.2, 6.2)

        self._paint_draft(painter)
        self._paint_scale_bar(painter, w, h)
