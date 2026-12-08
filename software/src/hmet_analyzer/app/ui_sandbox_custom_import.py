"""Fake custom import flow for the UI sandbox (no Core, no files read).

It mimics ``CustomImportFlow`` closely enough to click through every wizard
step: a Pupil Labs Neon-like sample, a 2 s analysis with progress, a check that
passes with nanoseconds and fails with any other time unit, and coloured
placeholder frames for the spot check.
"""

from __future__ import annotations

import dataclasses
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PySide6.QtGui import QColor, QImage, QPainter

_COLUMNS = ("section id", "recording id", "timestamp [ns]", "gaze x [px]", "gaze y [px]", "worn", "fixation id", "blink id")
_SAMPLES = {
    "timestamp [ns]": ("1764583471204118000", "1764583471209118000", "1764583471214118000"),
    "gaze x [px]": ("812.4", "815.0", "809.7"),
    "gaze y [px]": ("603.9", "601.2", "606.3"),
    "worn": ("1", "1", "0"),
    "fixation id": ("12", "12", "13"),
    "blink id": ("", "", ""),
}
_FILES = [
    ("gaze.csv", "table", 48_200_000),
    ("world_timestamps.csv", "table", 612_000),
    ("fixations.csv", "table", 9_100_000),
    ("blinks.csv", "table", 210_000),
    ("events.csv", "table", 4_000),
    ("2026-12-01_10-04-31_7f3a.mp4", "video", 1_400_000_000),
    ("info.json", "other", 2_000),
]


@dataclasses.dataclass(frozen=True)
class _Draft:
    vendor_hint: str
    files: Any
    video: Any
    rows: tuple
    sniffed: tuple
    model_used: bool
    elapsed_s: float = 2.0
    notes: tuple = ()


class SandboxCustomImportFlow:
    """In-memory stand-in for the Bridge flow."""

    def __init__(self) -> None:
        self._devices: list[Any] = [
            SimpleNamespace(
                adapter_id="custom_demo0001",
                display_name="Lab Neon",
                vendor_name="Pupil Labs",
                model_name="Neon",
                created_at="2026-12-03T10:00:00Z",
            )
        ]

    # --- devices
    def list_devices(self) -> list[Any]:
        return list(self._devices)

    def rename(self, adapter_id: str, name: str) -> Any:
        for item in self._devices:
            if item.adapter_id == adapter_id:
                item.display_name = name
                return item
        raise KeyError(adapter_id)

    def delete(self, adapter_id: str) -> Path:
        self._devices = [item for item in self._devices if item.adapter_id != adapter_id]
        return Path("deleted") / f"{adapter_id}.json"

    def save(self, rule: Any) -> str:
        self._devices = [item for item in self._devices if item.adapter_id != rule.adapter_id]
        self._devices.append(rule)
        return rule.adapter_id

    # --- wizard
    def list_files(self, folder: Path) -> list[Any]:
        return [SimpleNamespace(path=p, kind=k, size_bytes=s) for p, k, s in _FILES]

    def _rows(self) -> tuple:
        table_cols = list(_COLUMNS)
        numeric = [c for c in table_cols if c not in ("section id", "recording id")]

        def row(target, sources, params, confidence, options):
            return SimpleNamespace(
                target=target, sources=tuple(sources), params=params, confidence=confidence,
                origin="model", note_code=None, options=options,
            )

        return (
            row("timestamp", ["timestamp [ns]"], {"unit": "ns"}, "high", {"sources": table_cols}),
            row("gaze", ["gaze x [px]", "gaze y [px]"], {"space": "px"}, "high", {"sources": table_cols}),
            row("validity", ["worn"], {"kind": "flag", "valid_values": ["1"]}, "high", {"sources": table_cols}),
            row("left_pupil", [], {}, "low", {"sources": numeric}),
            row("right_pupil", [], {}, "low", {"sources": numeric}),
        )

    def analyze(self, folder: Path, *, vendor_hint: str, cancel=None, progress=None) -> Any:
        steps = [
            ("list", 0, 0), ("sniff", 0, 5), ("sniff", 4, 5), ("model_loading", 0, 0),
            ("model:gemma-4-e4b-it-Q4_K_M.gguf", 22, 43), ("files", 0, 1),
            ("field:timestamp", 0, 5), ("field:gaze", 1, 5), ("field:validity", 2, 5),
            ("field:left_pupil", 3, 5),
        ]
        for stage, done, total in steps:
            if cancel and cancel():
                raise _FlowCancelled()
            if progress:
                progress(stage, done, total)
            time.sleep(0.25)
        summary = SimpleNamespace(path="gaze.csv", samples=dict(_SAMPLES))
        return _Draft(
            vendor_hint=vendor_hint,
            files=SimpleNamespace(gaze="gaze.csv", video=_FILES[5][0], frames="world_timestamps.csv"),
            video=SimpleNamespace(width=1600, height=1200, total_frames=9000, duration_s=300.0),
            rows=self._rows(),
            sniffed=(summary,),
            model_used=True,
        )

    def reselect(self, draft: Any, folder: Path, *, gaze, video, frames) -> Any:
        time.sleep(0.2)
        files = SimpleNamespace(gaze=gaze, video=video, frames=frames)
        return dataclasses.replace(draft, files=files)

    def build_rule(self, draft: Any, *, edits=None, display_name: str, vendor_name: str, model_name: str = "", adapter_id=None) -> Any:
        edits = edits or {}
        unit = edits.get("timestamp", {}).get("params", {}).get("unit", "ns")
        gaze = edits.get("gaze", {}).get("sources", ["x", "y"])
        if len(gaze) != 2 or not all(gaze):
            return SimpleNamespace(rule=None, issues=(SimpleNamespace(code="mapping_incomplete", field="gaze"),))
        rule = SimpleNamespace(
            adapter_id=adapter_id or f"custom_demo{int(time.time()) % 100000:05d}",
            display_name=display_name,
            vendor_name=vendor_name,
            model_name=model_name,
            created_at="2026-12-06T12:00:00Z",
            unit=unit,
        )
        return SimpleNamespace(rule=rule, issues=())

    def trial(self, rule: Any, folder: Path) -> Any:
        time.sleep(0.6)
        good = rule.unit == "ns"
        issues = []
        if not good:
            issues = [
                SimpleNamespace(code="sample_rate_out_of_range", severity="blocking", params={}),
                SimpleNamespace(code="frame_overlap_low", severity="blocking", params={}),
            ]
        points = [(i * 900, i * 27, 400.0 + i * 140, 520.0 + (i % 3) * 90) for i in range(6)]
        report = SimpleNamespace(
            rows_read=1000,
            rows_valid=940,
            time_span_s=4.695 if good else 4.695e6,
            valid_ratio=0.94,
            in_bounds_ratio=0.99,
            sample_rate_hz=200.0 if good else 200.0 * 1e-6,
            overlap_ratio=1.0 if good else 0.0,
            sample_points=points,
            issues=issues,
        )
        return SimpleNamespace(report=report, scene_width=1600, scene_height=1200, issues=(), blocking=not good)


class _FlowCancelled(Exception):
    pass


_FlowCancelled.__name__ = "FlowCancelled"


def sandbox_frame_grabber(video_path: str, width: int, height: int, frame_index: int) -> Any:
    """A flat coloured picture per frame, shaped like ``DecodedVideoFrame``."""
    w, h = 640, 480
    image = QImage(w, h, QImage.Format.Format_ARGB32)
    hue = (frame_index * 47) % 360
    image.fill(QColor.fromHsv(hue, 60, 120))
    painter = QPainter(image)
    painter.fillRect(0, int(h * 0.62), w, int(h * 0.38), QColor.fromHsv(hue, 40, 70))
    painter.end()
    return SimpleNamespace(
        bgra_bytes=bytes(image.constBits()),
        width_px=w,
        height_px=h,
        bytes_per_line=image.bytesPerLine(),
    )


__all__ = ["SandboxCustomImportFlow", "sandbox_frame_grabber"]
