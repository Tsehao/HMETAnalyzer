"""View-model for the QML GPS Epoch page (Phase 1 Geofence Redesign)."""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections.abc import Iterable, Mapping
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from hmet_analyzer.app.theme.generated_tokens import COLORS
from hmet_analyzer.app.theme.palette import AOI_DEFAULT, COOL_CATEGORICAL, GEOFENCE, MANUAL, cool_tone
from hmet_analyzer.app.viewmodels._base import GUARD_SELECT_RECORDS
from hmet_analyzer.app.viewmodels.epoch_labels_vm import EpochLabelsViewModel
from hmet_analyzer.app.viewmodels.timeline_model import build_event_lanes
from hmet_analyzer.application.dto.epoch import (
    EpochFactorView,
    EpochLevelView,
    SaveEpochDesignCommand,
)

_LIGHT = COLORS["light"]
_EARTH_RADIUS_M = 6_371_000.0
_ZONE_PALETTE = COOL_CATEGORICAL
_ASCII_FACTOR_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_ASCII_DIGITS_RE = re.compile(r"^[0-9]+$")


def _factor_letter(index: int) -> str:
    n = max(0, int(index))
    chars: list[str] = []
    while True:
        n, rem = divmod(n, 26)
        chars.append(chr(ord("A") + rem))
        if n == 0:
            break
        n -= 1
    return "".join(reversed(chars))


def _format_cond_name(factor_name: str, level_name: str) -> str:
    f_clean = str(factor_name or "").strip()
    l_clean = str(level_name or "").strip()
    if not f_clean:
        return l_clean
    if not l_clean:
        return f_clean
    if _ASCII_FACTOR_RE.match(f_clean) and _ASCII_DIGITS_RE.match(l_clean):
        return f"{f_clean}{l_clean}"
    return f"{f_clean} {l_clean}"


def _design_code_map(design: Any) -> dict[tuple[str, str], str]:
    codes: dict[tuple[str, str], str] = {}
    if design is None:
        return codes
    active_factors = sorted(
        [f for f in getattr(design, "factors", ()) or () if getattr(f, "active", True)],
        key=lambda f: (int(getattr(f, "order", 0)), str(getattr(f, "factor_id", ""))),
    )
    for f_idx, factor in enumerate(active_factors):
        fid = str(getattr(factor, "factor_id", "") or "")
        if not fid:
            continue
        f_code = _factor_letter(f_idx)
        active_levels = sorted(
            [lv for lv in getattr(factor, "levels", ()) or () if getattr(lv, "active", True)],
            key=lambda lv: (int(getattr(lv, "order", 0)), str(getattr(lv, "level_id", ""))),
        )
        for l_idx, level in enumerate(active_levels):
            lid = str(getattr(level, "level_id", "") or "")
            if lid:
                codes[(fid, lid)] = f"{f_code}{l_idx + 1}"
    return codes


def _val(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2.0) ** 2
    return _EARTH_RADIUS_M * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _point_in_zone_dict(lat: float, lon: float, zone: Mapping[str, Any]) -> bool:
    if not zone.get("enabled", True):
        return False
    buf = max(0.0, float(zone.get("buffer_m") or 0.0))
    if str(zone.get("shape") or "polygon") == "circle":
        c = zone.get("center")
        r_m = float(zone.get("radius_m") or 0.0)
        if not isinstance(c, Mapping) or r_m <= 0:
            return False
        return _haversine_m(lat, lon, float(c["lat"]), float(c["lon"])) <= r_m + buf

    verts = [v for v in (zone.get("vertices") or ()) if isinstance(v, Mapping)]
    if len(verts) < 3:
        return False
    ref_lat = sum(float(v["lat"]) for v in verts) / len(verts)
    ref_lon = sum(float(v["lon"]) for v in verts) / len(verts)
    cos_lat = math.cos(math.radians(ref_lat))
    px = math.radians(lon - ref_lon) * _EARTH_RADIUS_M * cos_lat
    py = math.radians(lat - ref_lat) * _EARTH_RADIUS_M
    poly = [
        (
            math.radians(float(v["lon"]) - ref_lon) * _EARTH_RADIUS_M * cos_lat,
            math.radians(float(v["lat"]) - ref_lat) * _EARTH_RADIUS_M,
        )
        for v in verts
    ]
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-18) + xi):
            inside = not inside
        j = i
    if inside:
        return True
    if buf <= 0.0:
        return False
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        dx, dy = bx - ax, by - ay
        denom = dx * dx + dy * dy
        t = 0.0 if denom <= 1e-12 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denom))
        if math.hypot(px - (ax + t * dx), py - (ay + t * dy)) <= buf:
            return True
    return False


class GpsEpochViewModel(EpochLabelsViewModel):
    """Pure Python + QtCore view-model preserving ``GpsEpochPage``'s contract and adding Geofence automation."""

    # --- Extra GpsEpochPage signals ---
    back_to_epoch_requested = Signal()
    recording_context_requested = Signal(str)
    annotation_lock_prompted = Signal()
    geofence_set_save_requested = Signal(object)
    geofence_preview_requested = Signal()
    geofence_compute_requested = Signal(object)

    # --- Local QML notify signals (never pass parent Signals in subclass @Property!) ---
    gpsChanged = Signal()
    mapOptionsChanged = Signal()
    geofencesChanged = Signal()
    geofencePreviewChanged = Signal()
    mapToolChanged = Signal()
    inspectorTabChanged = Signal()
    gpsSectionsChanged = Signal()
    gpsDesignChanged = Signal()
    gpsDraftChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._raw_track_points: list[dict[str, Any]] = []
        self._track_times_us: list[int] = []
        self._track_points: list[list[float]] = []
        self._track_point_colors: list[str] = []
        self._track_index = 0
        self._speed_text = "—"
        self._accel_text = "—"
        self._coord_text = "—"
        self._heading_text = "—"
        self._accuracy_text = "—"
        self._gps_track_loaded = False

        self._satellite_mode = False
        self._follow_position = False
        self._epochs_on_track = True
        self._show_geofences = True
        self._pip_visible = True
        self._active_tool = "pan"
        self._inspector_tab = 0

        self._frame_index_provider: Any = None
        self._basemap_root_provider: Any = None
        self._peer_notice = ""
        self._peer_notice_detail = ""

        # Geofence library & preview state
        self._geofence_revision_id = ""
        self._geofences: list[dict[str, Any]] = []
        self._selected_zone_id = ""
        self._selected_vertex_index = -1
        self._preview_candidates: list[dict[str, Any]] = []
        self._preview_hit_counts: dict[str, int] = {}
        self._preview_dur_ms: dict[str, int] = {}
        self._geofence_computing = False
        self._geofence_compute_status = ""
        self._undo_stack: list[list[dict[str, Any]]] = []

    def gps_track_loaded(self) -> bool:
        return self._gps_track_loaded

    def showEvent(self, *_args: Any) -> None:  # noqa: N802
        pass

    def hideEvent(self, *_args: Any) -> None:  # noqa: N802
        pass

    def set_event_run_context(self, *_args: Any) -> None:
        self.sourceChanged.emit()

    def set_frame_index_provider(self, provider: Any) -> None:
        self._frame_index_provider = provider

    def set_peer_source_notice(self, message: str | None = None, detail: str = "") -> None:
        self._peer_notice = str(message or "")
        self._peer_notice_detail = str(detail or "")
        if self._peer_notice:
            self.set_notice(self._peer_notice)

    def reset_project_context(self, *_args: Any) -> None:
        self._raw_track_points = []
        self._track_times_us = []
        self._track_points = []
        self._track_point_colors = []
        self._track_index = 0
        self._gps_track_loaded = False
        self._speed_text = "—"
        self._accel_text = "—"
        self._coord_text = "—"
        self._heading_text = "—"
        self._accuracy_text = "—"
        self._geofence_revision_id = ""
        self._geofences = []
        self._selected_zone_id = ""
        self._selected_vertex_index = -1
        self._preview_candidates = []
        self._preview_hit_counts = {}
        self._preview_dur_ms = {}
        self._undo_stack = []
        self._set_selection_hint(False)
        self.gpsChanged.emit()
        self.geofencesChanged.emit()
        self.geofencePreviewChanged.emit()

    def set_basemap_root_provider(self, provider: Any) -> None:
        self._basemap_root_provider = provider
        self.mapOptionsChanged.emit()

    def set_experiment_design(self, design: Any) -> None:
        super().set_experiment_design(design)
        if not self.hasValidDesign and self._active_tool in {"circle", "polygon"}:
            self._active_tool = "pan"
            self.mapToolChanged.emit()
        self._redecorate_geofences()
        self.gpsDesignChanged.emit()
        self.gpsDraftChanged.emit()
        self.geofencesChanged.emit()
        self.gpsSectionsChanged.emit()

    @Slot(str)
    def selectFactor(self, factor_id: str) -> None:
        super().selectFactor(factor_id)
        self.gpsDraftChanged.emit()

    @Slot(str)
    def selectLevel(self, level_id: str) -> None:
        super().selectLevel(level_id)
        self.gpsDraftChanged.emit()

    def set_section_revision(self, revision: Any) -> None:
        super().set_section_revision(revision)
        self.gpsSectionsChanged.emit()

    def set_gps_track(self, track: Any, *, error_message: str | None = None) -> None:
        if error_message:
            self.set_error(error_message)
        raw_points = _val(track, "points", track) if track is not None else ()
        parsed: list[dict[str, Any]] = []
        coords: list[list[float]] = []
        times: list[int] = []
        if raw_points:
            for idx, p in enumerate(raw_points):
                lat = _val(p, "lat", _val(p, "latitude"))
                lon = _val(p, "lon", _val(p, "longitude"))
                if lat is None or lon is None:
                    continue
                t_us = _val(p, "t_session_us")
                if t_us is None:
                    t_us = idx * 1_000_000
                parsed.append(
                    {
                        "t_session_us": int(t_us),
                        "lat": float(lat),
                        "lon": float(lon),
                        "speed_mps": _val(p, "speed_mps"),
                        "bearing_deg": _val(p, "bearing_deg"),
                        "accuracy_m": _val(p, "accuracy_m"),
                    }
                )
        parsed.sort(key=lambda row: row["t_session_us"])
        for row in parsed:
            coords.append([row["lat"], row["lon"]])
            times.append(row["t_session_us"])
        self._raw_track_points = parsed
        self._track_points = coords
        self._track_times_us = times
        self._gps_track_loaded = track is not None and bool(coords)
        self._track_index = 0
        self._update_telemetry_at(0)
        self._recompute_track_colors()
        self.gpsChanged.emit()

    def _update_telemetry_at(self, idx: int) -> None:
        if not self._raw_track_points or not (0 <= idx < len(self._raw_track_points)):
            self._speed_text = "—"
            self._heading_text = "—"
            self._accuracy_text = "—"
            self._coord_text = "—"
            return
        pt = self._raw_track_points[idx]
        self._coord_text = f"{pt['lat']:.5f}, {pt['lon']:.5f}"
        spd = pt.get("speed_mps")
        self._speed_text = f"{float(spd) * 3.6:.1f} km/h" if spd is not None else "—"
        brg = pt.get("bearing_deg")
        self._heading_text = f"{float(brg):.0f}°" if brg is not None else "—"
        acc = pt.get("accuracy_m")
        self._accuracy_text = f"±{float(acc):.1f} m" if acc is not None else "—"

    def set_presentation(self, presentation: Any) -> None:
        super().set_presentation(presentation)
        if not self._track_points:
            return
        t_us = getattr(presentation, "frame_time_us", None) if presentation is not None else None
        if t_us is not None and self._track_times_us:
            idx = max(0, min(len(self._track_times_us) - 1, bisect_right(self._track_times_us, int(t_us)) - 1))
        elif self._total_frames > 0:
            frac = min(1.0, max(0.0, self._current_frame / max(1, self._total_frames - 1)))
            idx = min(len(self._track_points) - 1, int(round(frac * (len(self._track_points) - 1))))
        else:
            idx = 0
        self._track_index = idx
        self._update_telemetry_at(idx)
        self.gpsChanged.emit()

    # ------------------------------------------------------------------
    # Geofence Set & Preview sync from Bridge / Core
    # ------------------------------------------------------------------
    def _level_lookup(self) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
        factor_names: dict[str, str] = {}
        level_names: dict[tuple[str, str], str] = {}
        for f in getattr(self._design, "factors", ()) or ():
            fid = str(getattr(f, "factor_id", "") or "")
            fname = str(getattr(f, "display_name", "") or "")
            factor_names[fid] = fname
            for lv in getattr(f, "levels", ()) or ():
                lid = str(getattr(lv, "level_id", "") or "")
                level_names[(fid, lid)] = str(getattr(lv, "display_name", "") or "")
        return factor_names, level_names

    def _serialize_zone_dict(self, item: Any, index: int = 0) -> dict[str, Any]:
        zid = str(_val(item, "zone_id") or _val(item, "id") or f"gz_{index + 1}")
        name = str(_val(item, "name") or self.tr("Zone {value}").format(value=index + 1))
        shape = str(_val(item, "shape") or "polygon")
        center_raw = _val(item, "center")
        center = (
            {"lat": float(_val(center_raw, "lat")), "lon": float(_val(center_raw, "lon"))}
            if center_raw is not None and _val(center_raw, "lat") is not None
            else None
        )
        verts = [
            {"lat": float(_val(v, "lat")), "lon": float(_val(v, "lon"))}
            for v in (_val(item, "vertices") or ())
            if _val(v, "lat") is not None and _val(v, "lon") is not None
        ]
        return {
            "zone_id": zid,
            "name": name,
            "shape": "circle" if shape == "circle" else "polygon",
            "center": center,
            "radius_m": float(_val(item, "radius_m") or 80.0) if shape == "circle" else None,
            "vertices": verts,
            "factor_id": str(_val(item, "factor_id") or ""),
            "level_id": str(_val(item, "level_id") or ""),
            "priority": int(_val(item, "priority") or 1),
            "min_dwell_ms": int(_val(item, "min_dwell_ms") if _val(item, "min_dwell_ms") is not None else 500),
            "gap_merge_ms": int(_val(item, "gap_merge_ms") if _val(item, "gap_merge_ms") is not None else 1500),
            "buffer_m": float(_val(item, "buffer_m") if _val(item, "buffer_m") is not None else 3.0),
            "color_hex": str(_val(item, "color_hex") or _ZONE_PALETTE[index % len(_ZONE_PALETTE)]),
            "enabled": bool(_val(item, "enabled", True)),
        }

    def _redecorate_geofences(self) -> None:
        f_names, l_names = self._level_lookup()
        code_map = _design_code_map(self._design)
        decorated: list[dict[str, Any]] = []
        for idx, z in enumerate(self._geofences):
            entry = dict(z)
            fid = str(entry.get("factor_id") or "")
            lid = str(entry.get("level_id") or "")
            hits = int(self._preview_hit_counts.get(entry["zone_id"], 0))
            dur_s = float(self._preview_dur_ms.get(entry["zone_id"], 0)) / 1000.0
            cond_code = code_map.get((fid, lid), "") if (fid and lid) else ""
            entry["conditionCode"] = cond_code
            if fid and lid:
                fn = f_names.get(fid, fid)
                ln = l_names.get((fid, lid), lid)
                compact = _format_cond_name(fn, ln)
                if cond_code and compact == cond_code:
                    bind = cond_code
                    map_lbl = cond_code
                elif cond_code:
                    bind = f"{cond_code} · {fn} → {ln}"
                    map_lbl = f"{cond_code} · {ln}"
                else:
                    bind = f"{fn} → {ln}"
                    map_lbl = f"Z{idx + 1} · {ln}"
            else:
                bind = self.tr("Define Factor & Level to bind")
                map_lbl = f"Z{idx + 1} · {entry['name']}"
            if hits > 0:
                bind = self.tr("{bind} · {hits} hit{value} ({dur_s:.1f}s)").format(bind=bind, hits=hits, value='s' if hits != 1 else '', dur_s=dur_s)
            entry["bindSummary"] = bind
            entry["mapLabel"] = map_lbl
            entry["shapeTag"] = (
                self.tr("Circ · {value}m").format(value=int(round(float(entry.get('radius_m') or 0))))
                if entry.get("shape") == "circle"
                else self.tr("Poly · {value}").format(value=len(entry.get('vertices') or ()))
            )
            decorated.append(entry)
        self._geofences = decorated
        if self._geofences and not any(z["zone_id"] == self._selected_zone_id for z in self._geofences):
            self._selected_zone_id = self._geofences[0]["zone_id"]
            self._selected_vertex_index = -1

    def _recompute_track_colors(self) -> None:
        if not self._raw_track_points:
            if self._track_point_colors:
                self._track_point_colors = []
                self.gpsChanged.emit()
            return
        active = [z for z in self._geofences if z.get("enabled", True)]
        if not active:
            self._track_point_colors = []
            self.gpsChanged.emit()
            return
        ordered = sorted(enumerate(active), key=lambda pair: (int(pair[1].get("priority") or 1), pair[0]))
        cols: list[str] = []
        default_col = _LIGHT["border-strong"]
        for pt in self._raw_track_points:
            matched_col = default_col
            for _idx, z in ordered:
                if _point_in_zone_dict(pt["lat"], pt["lon"], z):
                    matched_col = cool_tone(z.get("color_hex"), GEOFENCE)
                    break
            cols.append(matched_col)
        self._track_point_colors = cols
        self.gpsChanged.emit()

    def geofence_zone_payloads(self) -> list[dict[str, Any]]:
        return [
            {
                "zone_id": z["zone_id"],
                "name": z["name"],
                "shape": z["shape"],
                "center": z.get("center"),
                "radius_m": z.get("radius_m"),
                "vertices": z.get("vertices") or [],
                "factor_id": z.get("factor_id") or "",
                "level_id": z.get("level_id") or "",
                "priority": int(z.get("priority") or 1),
                "min_dwell_ms": int(z.get("min_dwell_ms") if z.get("min_dwell_ms") is not None else 500),
                "gap_merge_ms": int(z.get("gap_merge_ms") if z.get("gap_merge_ms") is not None else 1500),
                "buffer_m": float(z.get("buffer_m") if z.get("buffer_m") is not None else 3.0),
                "color_hex": str(z.get("color_hex") or GEOFENCE),
                "enabled": bool(z.get("enabled", True)),
            }
            for z in self._geofences
        ]

    def set_geofence_set(self, geofence_set: Any) -> None:
        if geofence_set is None:
            self._geofence_revision_id = ""
            self._geofences = []
        else:
            self._geofence_revision_id = str(_val(geofence_set, "geofence_revision_id") or "")
            raw_zones = _val(geofence_set, "zones", geofence_set) if not isinstance(geofence_set, list) else geofence_set
            self._geofences = [
                self._serialize_zone_dict(z, idx) for idx, z in enumerate(raw_zones or ())
            ]
        self._redecorate_geofences()
        self._recompute_track_colors()
        self.geofencesChanged.emit()

    def set_geofence_preview(self, preview: Any) -> None:
        if preview is None:
            self._preview_candidates = []
            self._preview_hit_counts = {}
            self._preview_dur_ms = {}
        else:
            cands = _val(preview, "candidates") or ()
            self._preview_candidates = [
                {
                    "candidate_id": str(_val(c, "candidate_id") or ""),
                    "zone_id": str(_val(c, "zone_id") or ""),
                    "zone_name": str(_val(c, "zone_name") or ""),
                    "display_name": str(_val(c, "display_name") or _val(c, "zone_name") or ""),
                    "color_hex": str(_val(c, "color_hex") or GEOFENCE),
                    "start_frame_idx": int(_val(c, "start_frame_idx") or 0),
                    "end_frame_idx": int(_val(c, "end_frame_idx") or 0),
                    "start_time_us": int(_val(c, "start_time_us") or 0),
                    "end_time_exclusive_us": int(_val(c, "end_time_exclusive_us") or 0),
                    "duration_ms": int(_val(c, "duration_ms") or 0),
                }
                for c in cands
            ]
            self._preview_hit_counts = dict(_val(preview, "zone_hit_counts") or {})
            self._preview_dur_ms = dict(_val(preview, "zone_duration_ms") or {})
        self._redecorate_geofences()
        self._rebuild_timeline_lanes()
        self.geofencesChanged.emit()
        self.geofencePreviewChanged.emit()

    def set_geofence_computing(self, running: bool, status_text: str = "") -> None:
        self._geofence_computing = bool(running)
        self._geofence_compute_status = str(status_text or "")
        self.geofencePreviewChanged.emit()

    def _push_undo(self) -> None:
        snap = [dict(z, vertices=[dict(v) for v in z.get("vertices") or ()], center=dict(z["center"]) if z.get("center") else None) for z in self._geofences]
        self._undo_stack.append(snap)
        if len(self._undo_stack) > 20:
            self._undo_stack.pop(0)

    def _commit_geofences_change(self, *, save: bool = True) -> None:
        self._redecorate_geofences()
        self._recompute_track_colors()
        self._rebuild_timeline_lanes()
        self.geofencesChanged.emit()
        if save:
            self.geofence_set_save_requested.emit(self.geofence_zone_payloads())
        else:
            self.geofence_preview_requested.emit()

    def _rebuild_timeline_lanes(self) -> None:
        lanes = build_event_lanes(self._timeline_events)
        mapped: list[list[float]] = []
        fixation_blocks: list[list[float]] = []
        for fixation in self._timeline_fixations:
            onset = getattr(fixation, "onset_us", None) if not isinstance(fixation, Mapping) else fixation.get("onset_us")
            offset = getattr(fixation, "offset_us", None) if not isinstance(fixation, Mapping) else fixation.get("offset_us")
            if onset is None or offset is None:
                continue
            block = [float(onset) / 1_000_000.0, float(offset) / 1_000_000.0]
            fixation_blocks.append(block)
            decision = str((getattr(fixation, "effective_decision", None) if not isinstance(fixation, Mapping) else fixation.get("effective_decision")) or "AUTO").upper()
            aoi_id = (getattr(fixation, "effective_aoi_id", None) if not isinstance(fixation, Mapping) else fixation.get("effective_aoi_id")) or (
                getattr(fixation, "automatic_aoi_id", None) if not isinstance(fixation, Mapping) else fixation.get("automatic_aoi_id")
            )
            if aoi_id and decision not in {"UNASSIGNED", "MANUAL_UNASSIGNED", "NON_FIXATION"}:
                mapped.append(block)
        if not lanes[0]["blocks"]:
            lanes[0]["blocks"] = fixation_blocks
        lanes.append({"name": "AOI", "color": AOI_DEFAULT, "blocks": mapped})

        gf_blocks = [
            {
                "start": float(c["start_time_us"]) / 1_000_000.0,
                "end": float(c["end_time_exclusive_us"]) / 1_000_000.0,
                "color": cool_tone(c["color_hex"], GEOFENCE),
                "label": c["display_name"],
            }
            for c in self._preview_candidates
        ]
        lanes.append({"name": self.tr("Geofence"), "color": GEOFENCE, "blocks": gf_blocks})

        if self._show_epochs:
            cond_colors = {
                str(getattr(c, "condition_id", "")): cool_tone(getattr(c, "color_hex", ""), default=_LIGHT["primary"])
                for c in (getattr(self._section_revision, "conditions", ()) or ())
            }
            cond_names = {
                str(getattr(c, "condition_id", "")): str(getattr(c, "display_name", "") or "")
                for c in (getattr(self._section_revision, "conditions", ()) or ())
            }
            epochs: list[dict[str, Any]] = []
            for sec in getattr(self._section_revision, "sections", ()) or ():
                s_us = getattr(sec, "start_time_us", None)
                e_us = getattr(sec, "end_time_exclusive_us", None)
                if s_us is not None and e_us is not None:
                    start_s, end_s = s_us / 1_000_000.0, e_us / 1_000_000.0
                else:
                    sf = getattr(sec, "start_frame_idx", 0)
                    ef = getattr(sec, "end_frame_idx", 0)
                    start_s, end_s = sf / max(1.0, self._fps), (ef + 1) / max(1.0, self._fps)
                origin = str(getattr(sec, "origin", "manual") or "manual")
                cid = str(getattr(sec, "condition_id", "") or "")
                epochs.append(
                    {
                        "start": start_s,
                        "end": end_s,
                        "color": MANUAL if origin == "manual" else cond_colors.get(cid, _LIGHT["primary"]),
                        "label": cond_names.get(cid, ""),
                        "manual": origin == "manual",
                    }
                )
            lanes.append({"name": self.tr("Epoch"), "color": _LIGHT["primary"], "blocks": epochs})
        self._timeline_lanes = lanes
        self.timelineChanged.emit()

    # ------------------------------------------------------------------
    # Qt Properties for QML
    # ------------------------------------------------------------------

    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == GUARD_SELECT_RECORDS:
            return self.tr("Check the recordings to compute"), super()._guard_text(key)[1]
        if key == "need_design":
            return (
                self.tr("Define Factors & Levels first"),
                self.tr(
                    "You can define Factors & Levels directly in the highlighted panel on the right "
                    "(or inherit them from Labels / Experiment design). Saved conditions follow A1, A2, B1… coding."
                ),
            )
        if key == "no_sections":
            return (
                self.tr("Save an interval first"),
                self.tr(
                    "Compute the epochs from the geofences, or save a manual interval, before you mark "
                    "the recording complete."
                ),
            )
        return super()._guard_text(key)

    def _guard_action(self, key: str) -> tuple[str, str]:
        if key == "need_design":
            return self.tr("Open Experiment design"), "#design-tab"
        return super()._guard_action(key)

    @Property("QVariantList", notify=gpsChanged)
    def trackPoints(self) -> list[list[float]]:
        return self._track_points

    @Property("QVariantList", notify=gpsChanged)
    def trackPointColors(self) -> list[str]:
        return self._track_point_colors

    @Property(int, notify=gpsChanged)
    def trackIndex(self) -> int:
        return self._track_index

    @Property(str, notify=gpsChanged)
    def speedText(self) -> str:
        return self._speed_text

    @Property(str, notify=gpsChanged)
    def accelText(self) -> str:
        return self._accel_text

    @Property(str, notify=gpsChanged)
    def coordText(self) -> str:
        return self._coord_text

    @Property(str, notify=gpsChanged)
    def headingText(self) -> str:
        return self._heading_text

    @Property(str, notify=gpsChanged)
    def accuracyText(self) -> str:
        return self._accuracy_text

    @Property(bool, notify=gpsDesignChanged)
    def hasValidDesign(self) -> bool:
        for factor in self._active_factors():
            if any(getattr(lv, "active", True) for lv in getattr(factor, "levels", ()) or ()):
                return True
        return False

    @Property(str, notify=gpsDraftChanged)
    def activeTargetCode(self) -> str:
        fid, lid = self._default_binding()
        if not fid or not lid:
            return ""
        return _design_code_map(self._design).get((fid, lid), "")

    @Property(str, notify=gpsDraftChanged)
    def activeTargetLabel(self) -> str:
        fid, lid = self._default_binding()
        if not fid or not lid:
            return ""
        f_names, l_names = self._level_lookup()
        fn = f_names.get(fid, fid)
        ln = l_names.get((fid, lid), lid)
        code = _design_code_map(self._design).get((fid, lid), "")
        compact = _format_cond_name(fn, ln)
        if code and compact == code:
            return code
        if code:
            return f"{code} · {fn} → {ln}"
        return compact

    @Property(bool, notify=mapOptionsChanged)
    def satelliteMode(self) -> bool:
        return self._satellite_mode

    @Property(bool, notify=mapOptionsChanged)
    def followPosition(self) -> bool:
        return self._follow_position

    @Property(bool, notify=mapOptionsChanged)
    def epochsOnTrack(self) -> bool:
        return self._epochs_on_track

    @Property(bool, notify=mapOptionsChanged)
    def showGeofences(self) -> bool:
        return self._show_geofences

    @Property(bool, notify=mapOptionsChanged)
    def pipVisible(self) -> bool:
        return self._pip_visible

    @Property(str, notify=mapOptionsChanged)
    def basemapRoot(self) -> str:
        if callable(self._basemap_root_provider):
            try:
                return str(self._basemap_root_provider() or "")
            except Exception:
                return ""
        return ""

    @Property(str, notify=mapToolChanged)
    def activeTool(self) -> str:
        return self._active_tool

    @Property(int, notify=inspectorTabChanged)
    def inspectorTab(self) -> int:
        return self._inspector_tab



    def set_selected_recording_ids(self, recording_ids: Any) -> None:
        super().set_selected_recording_ids(recording_ids)
        if self._selected_recording_ids_set:
            self._set_selection_hint(False)

    @Slot("QVariantList")
    def setCheckedIndexes(self, indexes: list[int]) -> None:
        super().setCheckedIndexes(indexes)
        if self._selected_recording_ids_set:
            self._set_selection_hint(False)

    @Property("QVariantList", notify=geofencesChanged)
    def geofences(self) -> list[dict[str, Any]]:
        # Screen copies carry the cool tone; _geofences keeps the stored colour that gets saved.
        return [dict(z, color_hex=cool_tone(z.get("color_hex"), GEOFENCE)) for z in self._geofences]

    @Property(str, notify=geofencesChanged)
    def selectedZoneId(self) -> str:
        return self._selected_zone_id

    @Property(int, notify=geofencesChanged)
    def selectedVertexIndex(self) -> int:
        return self._selected_vertex_index

    @Property("QVariantMap", notify=geofencesChanged)
    def selectedZone(self) -> dict[str, Any]:
        for z in self._geofences:
            if z["zone_id"] == self._selected_zone_id:
                return dict(z)
        return {}

    @Property("QVariantList", notify=geofencesChanged)
    def levelOptionsForSelectedZone(self) -> list[dict[str, str]]:
        z = self.selectedZone
        fid = str(z.get("factor_id") or "")
        if not fid or self._design is None:
            return []
        factor = next((f for f in self._active_factors() if f.factor_id == fid), None)
        if factor is None:
            return []
        return [
            {"value": lv.level_id, "text": lv.display_name}
            for lv in sorted(
                [item for item in getattr(factor, "levels", ()) if getattr(item, "active", True)],
                key=lambda item: (getattr(item, "order", 0), item.level_id),
            )
        ]

    @Property(int, notify=geofencePreviewChanged)
    def previewCandidateCount(self) -> int:
        return len(self._preview_candidates)

    @Property(bool, notify=geofencePreviewChanged)
    def geofenceComputing(self) -> bool:
        return self._geofence_computing

    @Property(str, notify=geofencePreviewChanged)
    def geofenceComputeStatus(self) -> str:
        return self._geofence_compute_status

    @Property("QVariantList", notify=gpsSectionsChanged)
    def savedSectionsWithOrigin(self) -> list[dict[str, Any]]:
        if self._section_revision is None:
            return []
        cond_map = {
            str(getattr(c, "condition_id", "") or ""): str(getattr(c, "display_name", "") or "")
            for c in getattr(self._section_revision, "conditions", ()) or ()
        }
        cond_assigns = {
            str(getattr(c, "condition_id", "") or ""): tuple(getattr(c, "assignments", ()) or ())
            for c in getattr(self._section_revision, "conditions", ()) or ()
        }
        code_map = _design_code_map(self._design)
        f_names, l_names = self._level_lookup()
        rows: list[dict[str, Any]] = []
        for sec in getattr(self._section_revision, "sections", ()) or ():
            origin = str(getattr(sec, "origin", "manual") or "manual")
            is_gps = origin == "gps_geofence"
            cid = str(getattr(sec, "condition_id", "") or "")
            assigns = tuple(getattr(sec, "assignments", ()) or ()) or cond_assigns.get(cid, ())
            cond_code = ""
            if assigns:
                a0 = assigns[0]
                afid = str(getattr(a0, "factor_id", "") or "")
                alid = str(getattr(a0, "level_id", "") or "")
                if not afid and alid:
                    for fid_k, lid_k in code_map:
                        if lid_k == alid:
                            afid = fid_k
                            break
                if afid and alid:
                    cond_code = code_map.get((afid, alid), "")
            label = cond_map.get(cid, "") if cid else ""
            if not label:
                label = " · ".join(
                    str(getattr(a, "level_name", "") or getattr(a, "level_id", "") or "")
                    for a in assigns
                    if getattr(a, "level_name", "") or getattr(a, "level_id", "")
                )
            label = label or cid or str(getattr(sec, "section_id", "") or "")
            if cond_code and label != cond_code and not label.startswith(f"{cond_code} "):
                label = f"{cond_code} · {label}"
            rows.append(
                {
                    "id": str(getattr(sec, "section_id", "") or ""),
                    "label": label,
                    "conditionCode": cond_code,
                    "range": f"F{sec.start_frame_idx}–{sec.end_frame_idx}",
                    "origin": "GPS" if is_gps else self.tr("Manual"),
                    "originTone": "info" if is_gps else "warning",
                }
            )
        return rows

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot(int)
    def setMapStyleIndex(self, idx: int) -> None:
        self._satellite_mode = int(idx) == 1
        self.mapOptionsChanged.emit()

    @Slot()
    def toggleFollowPosition(self) -> None:
        self._follow_position = not self._follow_position
        self.mapOptionsChanged.emit()

    @Slot()
    def toggleEpochsOnTrack(self) -> None:
        self._epochs_on_track = not self._epochs_on_track
        self.mapOptionsChanged.emit()

    @Slot()
    def toggleGeofences(self) -> None:
        self._show_geofences = not self._show_geofences
        self.mapOptionsChanged.emit()

    @Slot()
    def togglePip(self) -> None:
        self._pip_visible = not self._pip_visible
        self.mapOptionsChanged.emit()

    @Slot(str)
    def promptDesignRequired(self, action_label: str = "") -> None:
        action = str(action_label or "").strip()
        msg = (
            self.tr("Cannot perform '{action}' yet — please define and save at least one Factor & Level first (e.g. A / 1).").format(action=action)
            if action
            else self.tr("Please define and save at least one Factor & Level first before using GPS geofence tools.")
        )
        self.set_notice(msg)
        # The right-panel Factor & Level gate is the framed item (GpsEpochPage GuardHint).
        self.setInspectorTab(0)
        self._show_guard("need_design")

    @Slot(str)
    def setActiveTool(self, tool: str) -> None:
        norm = str(tool or "pan").strip().lower()
        if norm in {"circle", "polygon"} and not self.hasValidDesign:
            if self._active_tool != "pan":
                self._active_tool = "pan"
            self.mapToolChanged.emit()
            self.promptDesignRequired(f"{norm.capitalize()} drawing")
            return
        if norm in {"pan", "circle", "polygon", "edit"} and norm != self._active_tool:
            self._active_tool = norm
            self.mapToolChanged.emit()

    @Slot(int)
    def setInspectorTab(self, idx: int) -> None:
        norm = 1 if int(idx) == 1 else 0
        if norm != self._inspector_tab:
            self._inspector_tab = norm
            self.inspectorTabChanged.emit()

    @Slot(int)
    def seekToTrackIndex(self, idx: int) -> None:
        if not (0 <= idx < len(self._raw_track_points)):
            return
        pt = self._raw_track_points[idx]
        self._track_index = idx
        self._update_telemetry_at(idx)
        for z in sorted(self._geofences, key=lambda item: int(item.get("priority") or 1)):
            if z.get("enabled", True) and _point_in_zone_dict(pt["lat"], pt["lon"], z):
                if z["zone_id"] != self._selected_zone_id:
                    self._selected_zone_id = z["zone_id"]
                    self.geofencesChanged.emit()
                break
        self.gpsChanged.emit()
        if self._total_frames > 0:
            t_us = pt["t_session_us"]
            frame = int(round((max(0, t_us) / 1_000_000.0) * max(1.0, self._fps)))
            self.seekToFrame(min(self._total_frames - 1, max(0, frame)))
        else:
            self.set_notice(self.tr("Video frames of this recording are not loaded yet, so this GPS track point cannot be located."))

    @Slot(str)
    def selectZone(self, zone_id: str) -> None:
        zid = str(zone_id or "")
        if zid != self._selected_zone_id:
            self._selected_zone_id = zid
            self._selected_vertex_index = -1
            self.geofencesChanged.emit()

    @Slot(str, int)
    def selectVertex(self, zone_id: str, vertex_idx: int) -> None:
        self._selected_zone_id = str(zone_id or self._selected_zone_id)
        self._selected_vertex_index = int(vertex_idx)
        self.geofencesChanged.emit()

    def _default_binding(self) -> tuple[str, str]:
        if self._selected_factor_id and self._selected_level_id:
            return self._selected_factor_id, self._selected_level_id
        factors = self._active_factors()
        if not factors:
            return "", ""
        f = factors[0]
        levels = [lv for lv in getattr(f, "levels", ()) if getattr(lv, "active", True)]
        return f.factor_id, (levels[0].level_id if levels else "")

    def _auto_zone_name(self, fid: str, lid: str, idx: int) -> str:
        f_names, l_names = self._level_lookup()
        fn = f_names.get(fid, "")
        ln = l_names.get((fid, lid), "")
        cond_code = _design_code_map(self._design).get((fid, lid), "")
        compact = _format_cond_name(fn, ln)
        if cond_code and compact == cond_code:
            base = cond_code
        elif cond_code and ln:
            base = f"{cond_code} · {ln}"
        elif compact:
            base = compact
        else:
            base = self.tr("Zone {value}").format(value=idx + 1)
        existing = {z["name"] for z in self._geofences}
        if base not in existing:
            return base
        n = 2
        while f"{base} #{n}" in existing:
            n += 1
        return f"{base} #{n}"

    @Slot(float, float, float)
    def addCircleGeofence(self, lat: float, lon: float, radius_m: float) -> None:
        if not self.hasValidDesign:
            self.promptDesignRequired(self.tr("Circle geofence"))
            return
        self._push_undo()
        idx = len(self._geofences)
        fid, lid = self._default_binding()
        zone = {
            "zone_id": f"gz_{idx + 1}_{abs(hash((lat, lon, idx))) % 10000:04d}",
            "name": self._auto_zone_name(fid, lid, idx),
            "shape": "circle",
            "center": {"lat": round(float(lat), 6), "lon": round(float(lon), 6)},
            "radius_m": round(max(10.0, float(radius_m)), 1),
            "vertices": [],
            "factor_id": fid,
            "level_id": lid,
            "priority": idx + 1,
            "min_dwell_ms": 500,
            "gap_merge_ms": 1500,
            "buffer_m": 3.0,
            "color_hex": _ZONE_PALETTE[idx % len(_ZONE_PALETTE)],
            "enabled": True,
        }
        self._geofences.append(zone)
        self._selected_zone_id = zone["zone_id"]
        self._selected_vertex_index = -1
        self._active_tool = "edit"
        self.mapToolChanged.emit()
        self._commit_geofences_change(save=True)

    @Slot("QVariantList")
    def addPolygonGeofence(self, vertices: list[Any]) -> None:
        if not self.hasValidDesign:
            self.promptDesignRequired(self.tr("Polygon geofence"))
            return
        pts = [
            {"lat": round(float(v["lat"]), 6), "lon": round(float(v["lon"]), 6)}
            for v in (vertices or ())
            if isinstance(v, Mapping) and v.get("lat") is not None and v.get("lon") is not None
        ]
        if len(pts) < 3:
            return
        self._push_undo()
        idx = len(self._geofences)
        fid, lid = self._default_binding()
        zone = {
            "zone_id": f"gz_{idx + 1}_{abs(hash((pts[0]['lat'], pts[0]['lon'], idx))) % 10000:04d}",
            "name": self._auto_zone_name(fid, lid, idx),
            "shape": "polygon",
            "center": None,
            "radius_m": None,
            "vertices": pts,
            "factor_id": fid,
            "level_id": lid,
            "priority": idx + 1,
            "min_dwell_ms": 500,
            "gap_merge_ms": 1500,
            "buffer_m": 3.0,
            "color_hex": _ZONE_PALETTE[idx % len(_ZONE_PALETTE)],
            "enabled": True,
        }
        self._geofences.append(zone)
        self._selected_zone_id = zone["zone_id"]
        self._selected_vertex_index = -1
        self._active_tool = "edit"
        self.mapToolChanged.emit()
        self._commit_geofences_change(save=True)

    @Slot(str)
    def addBlankZone(self, shape: str = "polygon") -> None:
        if not self.hasValidDesign:
            self.promptDesignRequired(self.tr("Add {value} zone").format(value='circle' if shape == 'circle' else 'polygon'))
            return
        # Center on current vehicle GPS point or Hangzhou default
        if self._raw_track_points:
            pt = self._raw_track_points[min(max(0, self._track_index), len(self._raw_track_points) - 1)]
            clat, clon = pt["lat"], pt["lon"]
        else:
            clat, clon = 30.25, 120.16
        if shape == "circle":
            self.addCircleGeofence(clat, clon, 80.0)
        else:
            dlat, dlon = 0.0005, 0.0006
            self.addPolygonGeofence(
                [
                    {"lat": clat + dlat, "lon": clon - dlon},
                    {"lat": clat + dlat, "lon": clon + dlon},
                    {"lat": clat - dlat, "lon": clon + dlon},
                    {"lat": clat - dlat, "lon": clon - dlon},
                ]
            )

    @Slot()
    def deleteSelectedZone(self) -> None:
        if self._selected_zone_id:
            self.deleteZone(self._selected_zone_id)

    @Slot(str)
    def deleteZone(self, zone_id: str) -> None:
        zid = str(zone_id or "")
        if not any(z["zone_id"] == zid for z in self._geofences):
            return
        self._push_undo()
        self._geofences = [z for z in self._geofences if z["zone_id"] != zid]
        if self._selected_zone_id == zid:
            self._selected_zone_id = self._geofences[0]["zone_id"] if self._geofences else ""
            self._selected_vertex_index = -1
        self._commit_geofences_change(save=True)

    @Slot()
    def undoLastGeofenceEdit(self) -> None:
        if not self._undo_stack:
            return
        self._geofences = self._undo_stack.pop()
        self._commit_geofences_change(save=True)

    def _selected_zone_ref(self) -> dict[str, Any] | None:
        for z in self._geofences:
            if z["zone_id"] == self._selected_zone_id:
                return z
        return None

    @Slot(str)
    def updateSelectedZoneName(self, name: str) -> None:
        z = self._selected_zone_ref()
        clean = str(name or "").strip()
        if z is not None and clean and z["name"] != clean:
            self._push_undo()
            z["name"] = clean
            self._commit_geofences_change(save=True)

    @Slot(str, str)
    def updateSelectedZoneBinding(self, factor_id: str, level_id: str) -> None:
        z = self._selected_zone_ref()
        if z is None:
            return
        fid = str(factor_id or "").strip()
        lid = str(level_id or "").strip()
        if fid and not lid:
            factor = next((f for f in self._active_factors() if f.factor_id == fid), None)
            levels = [lv for lv in getattr(factor, "levels", ()) if getattr(lv, "active", True)] if factor else []
            lid = levels[0].level_id if levels else ""
        z["factor_id"] = fid
        z["level_id"] = lid
        self._commit_geofences_change(save=True)

    @Slot(str, str)
    def updateSelectedZoneCenter(self, lat_str: str, lon_str: str) -> None:
        z = self._selected_zone_ref()
        if z is None or z.get("shape") != "circle":
            return
        try:
            lat = max(-90.0, min(90.0, float(lat_str)))
            lon = max(-180.0, min(180.0, float(lon_str)))
        except (TypeError, ValueError):
            return
        self._push_undo()
        z["center"] = {"lat": round(lat, 6), "lon": round(lon, 6)}
        self._commit_geofences_change(save=True)

    @Slot(str)
    def updateSelectedZoneRadius(self, radius_str: str) -> None:
        z = self._selected_zone_ref()
        if z is None or z.get("shape") != "circle":
            return
        try:
            r_m = max(5.0, float(radius_str))
        except (TypeError, ValueError):
            return
        self._push_undo()
        z["radius_m"] = round(r_m, 1)
        self._commit_geofences_change(save=True)

    @Slot(int, str, str)
    def updateSelectedZoneVertex(self, index: int, lat_str: str, lon_str: str) -> None:
        z = self._selected_zone_ref()
        if z is None or z.get("shape") != "polygon":
            return
        verts = z.get("vertices") or []
        if not (0 <= index < len(verts)):
            return
        try:
            lat = max(-90.0, min(90.0, float(lat_str)))
            lon = max(-180.0, min(180.0, float(lon_str)))
        except (TypeError, ValueError):
            return
        self._push_undo()
        verts[index] = {"lat": round(lat, 6), "lon": round(lon, 6)}
        self._commit_geofences_change(save=True)

    @Slot()
    def addVertexToSelectedZone(self) -> None:
        z = self._selected_zone_ref()
        if z is None or z.get("shape") != "polygon":
            return
        verts = z.get("vertices") or []
        if len(verts) < 2:
            return
        self._push_undo()
        last = verts[-1]
        first = verts[0]
        verts.append(
            {
                "lat": round((float(last["lat"]) + float(first["lat"])) / 2.0, 6),
                "lon": round((float(last["lon"]) + float(first["lon"])) / 2.0, 6),
            }
        )
        self._selected_vertex_index = len(verts) - 1
        self._commit_geofences_change(save=True)

    @Slot(int)
    def removeVertexFromSelectedZone(self, index: int) -> None:
        z = self._selected_zone_ref()
        if z is None or z.get("shape") != "polygon":
            return
        verts = z.get("vertices") or []
        if len(verts) <= 3 or not (0 <= index < len(verts)):
            return
        self._push_undo()
        verts.pop(index)
        self._selected_vertex_index = min(self._selected_vertex_index, len(verts) - 1)
        self._commit_geofences_change(save=True)

    @Slot(str)
    def pasteVerticesToSelectedZone(self, text: str) -> None:
        """Parse pasted ``lat, lon`` lines and apply to selected polygon (or circle center)."""
        z = self._selected_zone_ref()
        if z is None:
            return
        pts: list[dict[str, float]] = []
        for line in str(text or "").replace(";", "\n").splitlines():
            parts = [p.strip() for p in line.replace("\t", ",").replace(" ", ",").split(",") if p.strip()]
            if len(parts) < 2:
                continue
            try:
                lat = max(-90.0, min(90.0, float(parts[0])))
                lon = max(-180.0, min(180.0, float(parts[1])))
                pts.append({"lat": round(lat, 6), "lon": round(lon, 6)})
            except ValueError:
                continue
        if not pts:
            return
        self._push_undo()
        if z.get("shape") == "circle":
            z["center"] = pts[0]
        elif len(pts) >= 3:
            z["vertices"] = pts
        self._commit_geofences_change(save=True)

    @Slot(str, int, float, float)
    def moveMapHandle(self, zone_id: str, vertex_idx: int, lat: float, lon: float) -> None:
        z = next((item for item in self._geofences if item["zone_id"] == zone_id), None)
        if z is None:
            return
        if z.get("shape") == "circle" or vertex_idx < 0:
            z["center"] = {"lat": round(float(lat), 6), "lon": round(float(lon), 6)}
        else:
            verts = z.get("vertices") or []
            if 0 <= vertex_idx < len(verts):
                verts[vertex_idx] = {"lat": round(float(lat), 6), "lon": round(float(lon), 6)}
        self._commit_geofences_change(save=False)

    @Slot(str, float)
    def resizeCircleHandle(self, zone_id: str, radius_m: float) -> None:
        z = next((item for item in self._geofences if item["zone_id"] == zone_id), None)
        if z is None or z.get("shape") != "circle":
            return
        z["radius_m"] = round(max(5.0, float(radius_m)), 1)
        self._commit_geofences_change(save=False)

    @Slot(float, float, float, int)
    def updateSelectedZoneRules(
        self,
        min_dwell_s: float,
        gap_merge_s: float,
        buffer_m: float,
        priority: int,
    ) -> None:
        z = self._selected_zone_ref()
        if z is None:
            return
        self._push_undo()
        z["min_dwell_ms"] = max(0, int(round(float(min_dwell_s) * 1000.0)))
        z["gap_merge_ms"] = max(0, int(round(float(gap_merge_s) * 1000.0)))
        z["buffer_m"] = max(0.0, float(buffer_m))
        z["priority"] = max(1, int(priority))
        self._commit_geofences_change(save=True)

    @Slot(str, str)
    def quickAddFactor(self, factor_name: str, first_level_name: str) -> None:
        """Create a new Factor + initial Level directly from GPS Epoch inspector."""
        fname = str(factor_name or "").strip()
        lname = str(first_level_name or "").strip() or self.tr("Level 1")
        if not fname:
            return
        existing_factors = []
        for f in getattr(self._design, "factors", ()) or ():
            levels = tuple(
                EpochLevelView(lv.level_id, lv.display_name, lv.order, getattr(lv, "active", True))
                for lv in getattr(f, "levels", ())
            )
            existing_factors.append(
                EpochFactorView(f.factor_id, f.display_name, f.order, getattr(f, "active", True), levels)
            )
        new_factor = EpochFactorView(
            "",
            fname,
            len(existing_factors),
            True,
            (EpochLevelView("", lname, 0, True),),
        )
        existing_factors.append(new_factor)
        project_id = self._project_id or getattr(self._design, "project_id", "") or ""
        expected = getattr(self._design, "design_revision_id", None)
        self.save_design_requested.emit(
            SaveEpochDesignCommand(
                project_id=project_id,
                expected_design_revision_id=expected,
                factors=tuple(existing_factors),
            )
        )

    @Slot(str, str)
    def quickAddLevel(self, factor_id: str, level_name: str) -> None:
        """Add a new Level to an existing Factor directly from GPS Epoch inspector."""
        fid = str(factor_id or "").strip()
        lname = str(level_name or "").strip()
        if not fid or not lname or self._design is None:
            return
        updated_factors = []
        found = False
        for f in getattr(self._design, "factors", ()) or ():
            levels = [
                EpochLevelView(lv.level_id, lv.display_name, lv.order, getattr(lv, "active", True))
                for lv in getattr(f, "levels", ())
            ]
            if f.factor_id == fid:
                levels.append(EpochLevelView("", lname, len(levels), True))
                found = True
            updated_factors.append(
                EpochFactorView(f.factor_id, f.display_name, f.order, getattr(f, "active", True), tuple(levels))
            )
        if not found:
            return
        project_id = self._project_id or getattr(self._design, "project_id", "") or ""
        expected = getattr(self._design, "design_revision_id", None)
        self.save_design_requested.emit(
            SaveEpochDesignCommand(
                project_id=project_id,
                expected_design_revision_id=expected,
                factors=tuple(updated_factors),
            )
        )

    @Slot()
    def computeEpochsFromGeofences(self) -> None:
        if not self.hasValidDesign:
            self.promptDesignRequired(self.tr("Compute Epochs from Geofences"))
            return
        targets = [row["id"] for row in self._recordings if row["id"] in self._selected_recording_ids_set]
        if not targets:
            self._set_selection_hint(bool(self._recordings))
            self.set_notice(self.tr("Check at least one recording on the left to compute."))
            return
        self._set_selection_hint(False)
        primary_id = self._selected_recording_id if self._selected_recording_id in targets else targets[0]
        self.geofence_compute_requested.emit(
            {
                "recording_ids": targets,
                "primary_recording_id": primary_id,
                "zones": self.geofence_zone_payloads(),
            }
        )

    @Slot()
    def backToEpochLabels(self) -> None:
        self.back_to_epoch_requested.emit()
