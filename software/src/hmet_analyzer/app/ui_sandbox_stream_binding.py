"""Fake stream binding port for the UI sandbox (no Core, no files read).

Holds the GPS / IMU / external events / external video state of the demo recordings
in memory, so the overview's stream columns and the bind, unbind and batch dialogs
can be tried in ``python -m hmet_analyzer.app.ui_sandbox``.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from hmet_analyzer.application.dto.stream_binding import (
    StreamCandidateFileView,
    StreamColumnView,
    StreamFieldView,
    StreamInspectionView,
    StreamPreviewView,
    StreamRuleCheckView,
    StreamRuleOutcomeView,
    StreamRuleView,
    StreamStateView,
)

ROLES = ("gps", "imu", "markers", "external_video")
_RECORDING_S = 15.0
_DELAY_S = 0.25

_FIELDS: dict[str, list[tuple[str, bool, tuple[str, ...]]]] = {
    "gps": [
        ("time", True, ("s", "ms", "us", "ns", "iso")),
        ("latitude", True, ()),
        ("longitude", True, ()),
        ("speed", False, ("m/s", "km/h")),
        ("altitude", False, ()),
    ],
    "imu": [
        ("time", True, ("s", "ms", "us", "ns", "iso")),
        ("accel_x", True, ("m/s2", "g")),
        ("accel_y", True, ("m/s2", "g")),
        ("accel_z", True, ("m/s2", "g")),
        ("gyro_x", False, ("deg/s", "rad/s")),
        ("gyro_y", False, ("deg/s", "rad/s")),
        ("gyro_z", False, ("deg/s", "rad/s")),
    ],
    "markers": [("time", True, ("s", "ms", "us", "ns", "iso")), ("label", True, ()), ("duration", False, ("s", "ms"))],
}
_COLUMNS: dict[str, list[tuple[str, tuple[str, ...]]]] = {
    "gps": [("utc", ("2025-12-01T10:04:31Z", "2025-12-01T10:04:32Z")), ("lat", ("30.2741", "30.2742")),
            ("lon", ("120.1551", "120.1553")), ("speed_kmh", ("42.1", "42.6")), ("alt", ("12.0", "12.1"))],
    "imu": [("t_ms", ("0", "5")), ("ax", ("0.01", "0.02")), ("ay", ("-0.98", "-0.97")), ("az", ("0.10", "0.11")),
            ("gx", ("0.4", "0.3")), ("gy", ("-0.1", "0.0")), ("gz", ("1.2", "1.1"))],
    "markers": [("time_s", ("2.40", "7.85")), ("event", ("brake", "turn_left")), ("dur", ("0.8", "1.4"))],
}
_GUESS: dict[str, dict[str, tuple[str, str | None, str]]] = {
    "gps": {"time": ("utc", "iso", "high"), "latitude": ("lat", None, "high"), "longitude": ("lon", None, "high"),
            "speed": ("speed_kmh", "km/h", "medium")},
    "imu": {"time": ("t_ms", "ms", "medium"), "accel_x": ("ax", "g", "medium"), "accel_y": ("ay", "g", "medium"),
            "accel_z": ("az", "g", "medium"), "gyro_x": ("gx", "deg/s", "medium"), "gyro_y": ("gy", "deg/s", "medium"),
            "gyro_z": ("gz", "deg/s", "medium")},
    "markers": {"time": ("time_s", "s", "high"), "label": ("event", None, "high"), "duration": ("dur", "s", "medium")},
}
_RATES = {"gps": 1.0, "imu": 200.0, "markers": 0.2}


class SandboxStreamBindingPort:
    """In-memory stand-in for V01StreamBindingAdapter."""

    def __init__(self, recordings: dict[str, str]) -> None:
        # recording id -> participant; state: recording id -> role -> [status, file, stale kinds, origin]
        self._participants = dict(recordings)
        self._state: dict[str, dict[str, list[Any]]] = {}
        for rid in recordings:
            self._state[rid] = {role: ["missing", "", (), None] for role in ROLES}
        self._rules: dict[str, StreamRuleView] = {}

    # ---- demo setup and read-back for the sandbox's summary rows

    def seed(self, recording_id: str, role: str, status: str, file_name: str = "", stale: tuple[str, ...] = ()) -> None:
        origin = "binding" if status in ("bound", "broken") else ("device" if status == "native" else None)
        self._state[recording_id][role] = [status, file_name, tuple(stale), origin]

    def summary_fields(self, recording_id: str) -> dict[str, Any]:
        state = self._state.get(recording_id, {})
        return {
            "streams": tuple((role, state[role][0]) for role in ROLES),
            "stream_files": tuple((role, state[role][1]) for role in ROLES if state[role][1]),
            "stale_streams": tuple(role for role in ROLES if state[role][2]),
        }

    # ---- one recording

    def _view(self, recording_id: str, role: str) -> StreamStateView:
        status, file_name, stale, origin = self._state[recording_id][role]
        return StreamStateView(
            role=role, status=status, origin=origin, file_name=file_name or None,
            stale_kinds=tuple(stale), can_unbind=status in ("native", "bound", "broken"),
        )

    def list_streams(self, project_id: str, recording_id: str) -> tuple[StreamStateView, ...]:
        return tuple(self._view(recording_id, role) for role in ROLES)

    def candidate_files(self, project_id: str, recording_id: str, role: str) -> tuple[StreamCandidateFileView, ...]:
        time.sleep(_DELAY_S)
        if role == "external_video":
            return ()
        participant = self._participants.get(recording_id, "P01")
        base = f"F:/HMET_Demo/{recording_id}/source/"
        files = {
            "gps": [(f"Loc_{participant}_20251201.csv", 48_200, 1.0, "gps"), ("notes.txt", 812, 0.0, None)],
            "imu": [(f"imu_{participant}.csv", 2_480_000, 1.0, "imu"), ("notes.txt", 812, 0.0, None)],
            "markers": [(f"events_{participant}.csv", 1_920, 1.0, "markers"), (f"Loc_{participant}_20251201.csv", 48_200, 0.33, "gps")],
        }[role]
        return tuple(
            StreamCandidateFileView(path=base + name, file_name=name, size_bytes=size, likeness=like, looks_like=looks)
            for name, size, like, looks in files
        )

    def inspect_file(self, project_id: str, recording_id: str, role: str, file_path: str) -> StreamInspectionView:
        time.sleep(_DELAY_S)
        name = str(file_path).replace("\\", "/").rsplit("/", 1)[-1]
        if role == "external_video":
            return StreamInspectionView(
                role=role, file_name=name, recording_duration_s=_RECORDING_S,
                video_width=3840, video_height=2160, video_duration_s=_RECORDING_S + 41.0,
            )
        guess = _GUESS[role]
        fields = tuple(
            StreamFieldView(
                key=key, required=required, kind="number", units=units,
                column=guess.get(key, (None, None, "low"))[0], unit=guess.get(key, (None, None, "low"))[1],
                confidence=guess.get(key, (None, None, "low"))[2],
            )
            for key, required, units in _FIELDS[role]
        )
        profile = {
            "reader": {"delimiter": ",", "encoding": "utf-8", "header_line": 0},
            "columns": {key: value[0] for key, value in guess.items()},
            "units": {key: value[1] for key, value in guess.items() if value[1]},
        }
        return StreamInspectionView(
            role=role, file_name=name,
            columns=tuple(StreamColumnView(name=col, sample_values=samples) for col, samples in _COLUMNS[role]),
            fields=fields, profile=profile, timeline_available=True, recording_duration_s=_RECORDING_S,
            recording_start_utc_known=recording_id != "rec_03",
        )

    def preview(self, project_id: str, recording_id: str, role: str, file_path: str, profile: dict, alignment: dict) -> StreamPreviewView:
        time.sleep(_DELAY_S)
        shift = float((alignment or {}).get("offset_ms") or 0.0) / 1000.0
        first, last = -3.0 + shift, _RECORDING_S + 2.0 + shift
        lo, hi = max(first, 0.0), min(last, _RECORDING_S)
        inside = max(0.0, hi - lo)
        rate = _RATES.get(role, 1.0)
        rows = max(1, int((last - first) * rate))
        rows_in = int(inside * rate)
        issues: list[tuple[str, str]] = []
        if rows_in == 0:
            issues.append(("no_overlap", "blocking"))
        elif rows_in / rows < 0.5:
            issues.append(("low_overlap", "warning"))
        status = self._state[recording_id][role][0]
        dependents = ("gps_epochs",) if role == "gps" and status in ("native", "bound") else ()
        sample_cols = [col for col, _ in _COLUMNS[role]][1:4]
        sample = tuple(
            (("t_session_us", str(int((lo + k / rate) * 1_000_000))),) + tuple((col, _COLUMNS[role][j + 1][1][k % 2]) for j, col in enumerate(sample_cols))
            for k in range(min(5, rows_in))
        )
        return StreamPreviewView(
            rows_read=rows, rows_written=rows, rows_in_recording=rows_in,
            inside_ratio=rows_in / rows, recording_coverage=inside / _RECORDING_S, rate_hz=rate,
            issues=tuple(issues), blocking=any(sev == "blocking" for _, sev in issues), dependents=dependents,
            sample_rows=sample, stream_first_s=first, stream_last_s=last, recording_start_s=0.0, recording_end_s=_RECORDING_S,
        )

    def bind(self, project_id: str, recording_id: str, role: str, file_path: str, profile: dict | None = None,
             alignment: dict | None = None, *, accept_stale: bool = False) -> StreamStateView:
        time.sleep(_DELAY_S)
        name = str(file_path).replace("\\", "/").rsplit("/", 1)[-1]
        replaced = self._state[recording_id][role][0] in ("native", "bound")
        stale = ("gps_epochs",) if accept_stale and replaced and role == "gps" else ()
        self._state[recording_id][role] = ["bound", name, stale, "binding"]
        return self._view(recording_id, role)

    def unbind(self, project_id: str, recording_id: str, role: str, *, accept_stale: bool = False) -> StreamStateView:
        time.sleep(_DELAY_S)
        status = self._state[recording_id][role][0]
        new_status = "detached" if status == "native" else "missing"
        stale = ("gps_epochs",) if accept_stale and role == "gps" else ()
        self._state[recording_id][role] = [new_status, "", stale, None]
        return self._view(recording_id, role)

    def dependents(self, project_id: str, recording_id: str, role: str) -> tuple[str, ...]:
        time.sleep(_DELAY_S)
        return ("gps_epochs",) if role == "gps" and self._state[recording_id][role][0] in ("native", "bound") else ()

    def dismiss_stale(self, project_id: str, recording_id: str, role: str) -> StreamStateView:
        self._state[recording_id][role][2] = ()
        return self._view(recording_id, role)

    # ---- project rules

    def list_rules(self, project_id: str) -> tuple[StreamRuleView, ...]:
        return tuple(self._rules.values())

    def rule_from_binding(self, project_id: str, recording_id: str, role: str) -> StreamRuleView:
        file_name = self._state[recording_id][role][1]
        participant = self._participants.get(recording_id, "")
        pattern = "source/" + (file_name.replace(participant, "{participant}") if participant else file_name)
        return StreamRuleView(
            role=role, base="recording", pattern=pattern,
            profile={"reader": {"delimiter": ","}, "columns": {}, "units": {}},
            alignment={"mode": "utc", "offset_ms": 0.0, "session_start_utc": None},
        )

    def save_rule(self, project_id: str, rule: StreamRuleView) -> StreamRuleView:
        self._rules[rule.role] = rule
        return rule

    def delete_rule(self, project_id: str, role: str) -> None:
        self._rules.pop(role, None)

    def match_rule(self, project_id: str, rule: StreamRuleView, recording_ids: tuple[str, ...] | None = None) -> tuple[StreamRuleCheckView, ...]:
        checks = []
        for rid, participant in self._participants.items():
            if recording_ids is not None and rid not in recording_ids:
                continue
            status, current_file = self._state[rid][rule.role][0], self._state[rid][rule.role][1]
            name = rule.pattern.replace("{participant}", participant).split("/")[-1]
            if rid == "rec_04":
                files = (f"F:/HMET_Demo/{rid}/source/{name}", f"F:/HMET_Demo/{rid}/source/{name.replace('.csv', 'a.csv')}")
                checks.append(StreamRuleCheckView(rid, participant, status, "ambiguous", files, files[0]))
            elif current_file == name:
                path = f"F:/HMET_Demo/{rid}/source/{name}"
                checks.append(StreamRuleCheckView(rid, participant, status, "unchanged", (path,), path))
            else:
                path = f"F:/HMET_Demo/{rid}/source/{name}"
                checks.append(StreamRuleCheckView(rid, participant, status, "found", (path,), path))
        return tuple(checks)

    def preview_rule(self, project_id: str, rule: StreamRuleView, recording_ids: tuple[str, ...] | None = None, *,
                     files: dict[str, str] | None = None, should_cancel: Callable[[], bool] | None = None,
                     on_progress: Callable[[int, int], None] | None = None) -> tuple[StreamRuleCheckView, ...]:
        found = [item for item in self.match_rule(project_id, rule, recording_ids) if item.status in ("found", "ambiguous")]
        out = []
        for index, item in enumerate(found):
            if should_cancel and should_cancel():
                break
            time.sleep(_DELAY_S)
            chosen = (files or {}).get(item.recording_id) or item.file
            if item.recording_id == "rec_02":
                status, issues = "warning", ("low_overlap",)
            else:
                status, issues = "ready", ()
            dependents = ("gps_epochs",) if rule.role == "gps" and item.current_status in ("native", "bound") else ()
            out.append(StreamRuleCheckView(
                item.recording_id, item.participant_id, item.current_status, status, item.files, chosen,
                issues, dependents, 12, 0.41 if issues else 0.95,
            ))
            if on_progress:
                on_progress(index + 1, len(found))
        return tuple(out)

    def apply_rule(self, project_id: str, rule: StreamRuleView, recording_ids: tuple[str, ...], *,
                   files: dict[str, str] | None = None, accept_stale: bool = False,
                   should_cancel: Callable[[], bool] | None = None,
                   on_progress: Callable[[int, int], None] | None = None) -> tuple[StreamRuleOutcomeView, ...]:
        self._rules[rule.role] = rule
        outcomes = []
        for index, rid in enumerate(recording_ids):
            time.sleep(_DELAY_S)
            participant = self._participants.get(rid, "")
            path = (files or {}).get(rid) or rule.pattern.replace("{participant}", participant)
            self.bind(project_id, rid, rule.role, path, accept_stale=accept_stale)
            outcomes.append(StreamRuleOutcomeView(rid, "bound", path))
            if on_progress:
                on_progress(index + 1, len(recording_ids))
        return tuple(outcomes)

    def apply_saved_rules(self, project_id: str, recording_ids: tuple[str, ...]) -> tuple[StreamRuleOutcomeView, ...]:
        return ()


__all__ = ["SandboxStreamBindingPort"]
