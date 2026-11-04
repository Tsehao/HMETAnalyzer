#!/usr/bin/env python3
"""Capture the real AOI Review page for an existing HMET project.

This is a runtime visual-acceptance utility, not a synthetic page renderer.
It opens the supplied project through :class:`ApplicationBootstrap`, selects
the real Page7 mapping-review route, waits for the versioned Review timeline,
and captures the themed MainWindow.  It is intended for local QA with the
formal project data used by the operator.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Bootstrap the project-managed environment before importing Qt or HMET.
sys.dont_write_bytecode = True
SCRIPTS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS_ROOT))
import dev_env

dev_env.configure_environment()

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from hmet_analyzer.app.bootstrap import ApplicationBootstrap  # noqa: E402
from hmet_analyzer.app.windows.main_window import MainWindow  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project-dir",
        type=Path,
        required=True,
        help="Existing HMET project directory selected from the current workspace.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="PNG path to write after the real Review timeline has loaded.",
    )
    parser.add_argument("--width", type=int, default=1970)
    parser.add_argument("--height", type=int, default=1248)
    parser.add_argument(
        "--timeout-ms",
        type=int,
        default=10_000,
        help="Maximum wait for the real fixation/AOI timeline before failing.",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    args.output = dev_env.managed_output_file(args.output, category="screenshots")
    project_dir = args.project_dir.expanduser().resolve()
    if not project_dir.is_dir():
        raise SystemExit(f"Project directory does not exist: {project_dir}")

    app = QApplication([])
    app.setApplicationName("HMET Analyzer")
    stylesheet = ROOT / "src/hmet_analyzer/app/themes/dark_theme.qss"
    app.setStyleSheet(stylesheet.read_text(encoding="utf-8"))

    bootstrap = ApplicationBootstrap()
    window = MainWindow(bootstrap)
    window.resize(max(1280, args.width), max(720, args.height))
    window.show()

    def _project_opened() -> None:
        bootstrap.analysis_workspace.switch_sub_page(7)

    if not bootstrap.open_existing_project(project_dir, on_opened=_project_opened):
        bootstrap.shutdown(timeout_ms=2_000)
        raise SystemExit(f"Unable to open project: {project_dir}")

    result: dict[str, object] = {"exit_code": 2}
    elapsed_ms = 0
    timer = QTimer()
    timer.setInterval(100)

    def _capture(*, timed_out: bool) -> None:
        timer.stop()
        page = bootstrap.analysis_workspace.aoi_review_page
        timeline = page.page6_timeline
        args.output.parent.mkdir(parents=True, exist_ok=True)
        window.grab().save(str(args.output))
        result.update(
            {
                "project_dir": str(project_dir),
                "recording_id": getattr(page, "_page6_current_recording_id", None),
                "event_spans": len(timeline.event_spans),
                "fixations": len(getattr(timeline, "_fixations", ())),
                "aoi_lanes": len(timeline._paired_track_values()),
                "timeline_geometry": (
                    timeline.x(),
                    timeline.y(),
                    timeline.width(),
                    timeline.height(),
                ),
                "output": str(args.output),
                "timed_out": timed_out,
            }
        )
        result["exit_code"] = 0 if not timed_out else 2
        bootstrap.shutdown(timeout_ms=2_000)
        app.quit()

    def _poll() -> None:
        nonlocal elapsed_ms
        elapsed_ms += timer.interval()
        page = bootstrap.analysis_workspace.aoi_review_page
        timeline = page.page6_timeline
        ready = bool(
            timeline.height() >= 108
            and timeline.event_spans
            and getattr(timeline, "_fixations", ())
            and timeline._paired_track_values()
        )
        if ready:
            _capture(timed_out=False)
        elif elapsed_ms >= max(100, args.timeout_ms):
            _capture(timed_out=True)

    timer.timeout.connect(_poll)
    timer.start()
    app.exec()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
