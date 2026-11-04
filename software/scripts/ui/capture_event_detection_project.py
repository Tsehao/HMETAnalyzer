#!/usr/bin/env python3
"""Capture the real Golden Page (event detection) surface of an HMET project.

This utility opens the supplied project through the normal
``ApplicationBootstrap`` flow, switches to the Analysis workspace's event
detection page (stack index 1, the "Event detection" dock item) and grabs the
window.  It is read-only visual QA tooling for the light-UI migration: it does
not create or modify project files.

Output: ``window.grab()`` written to ``--output`` plus one JSON diagnostics
object on stdout (project id, screenshot path, window size, card alignment,
scroll state).  Exit code 0 on success, 2 when the page data did not become
ready within ``--timeout-ms`` (a capture is still written for inspection).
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
from hmet_analyzer.app.navigation.route_ids import PrimaryRoute  # noqa: E402
from hmet_analyzer.app.windows.main_window import MainWindow  # noqa: E402

# Quiet period after the page data is ready, matching the visual settle the
# production Page5 QA captures used before grabbing the window.
SETTLE_MS = 2_000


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
        help="PNG path to write after the event detection page has settled.",
    )
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--timeout-ms", type=int, default=60_000)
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
    window.resize(max(1024, args.width), max(720, args.height))
    window.show()

    def _project_opened() -> None:
        bootstrap.router.navigate(PrimaryRoute.ANALYSIS)
        bootstrap.analysis_workspace.switch_sub_page(1)

    if not bootstrap.open_existing_project(project_dir, on_opened=_project_opened):
        bootstrap.shutdown(timeout_ms=2_000)
        raise SystemExit(f"Unable to open project: {project_dir}")

    result: dict[str, object] = {"exit_code": 2}
    elapsed_ms = 0
    settle_remaining_ms: int | None = None
    timer = QTimer()
    timer.setInterval(100)

    def capture(*, timed_out: bool) -> None:
        timer.stop()
        page = bootstrap.analysis_workspace.event_detection_page
        # Narrow captures scroll the compact section layout to its horizontal
        # end, mirroring the production Page5 baseline captures.
        horizontal_scroll = page.scroll.horizontalScrollBar()
        if args.width <= 1024 and horizontal_scroll.maximum() > 0:
            horizontal_scroll.setValue(horizontal_scroll.maximum())
        app.processEvents()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        window.grab().save(str(args.output))
        alignment = {}
        for key, widget in {
            "navigation": window.analysis_left_navigation.surface,
            "recordings": page._page5_recordings_card,
            "video": page._page5_video_card,
            "operations": page._page5_operation_card,
        }.items():
            origin = widget.mapTo(window, widget.rect().topLeft())
            alignment[key] = [origin.x(), origin.y(), widget.width(), widget.height()]
        result.update(
            {
                "project_dir": str(project_dir),
                "project_id": bootstrap.state.active_project_id,
                "recording_id": page._current_recording_id,
                "scene_source_loaded": page._scene_source is not None,
                "event_count": len(page._scene_events),
                "horizontal_scroll_max": horizontal_scroll.maximum(),
                "horizontal_scroll_value": horizontal_scroll.value(),
                "alignment": alignment,
                "timed_out": timed_out,
                "output": str(args.output),
                "width": window.width(),
                "height": window.height(),
            }
        )
        result["exit_code"] = (
            0
            if not timed_out
            and bool(page._current_recording_id)
            and page._scene_source is not None
            else 2
        )
        bootstrap.shutdown(timeout_ms=2_000)
        app.quit()

    def poll() -> None:
        nonlocal elapsed_ms, settle_remaining_ms
        elapsed_ms += timer.interval()
        page = bootstrap.analysis_workspace.event_detection_page
        ready = (
            bool(page._current_recording_id)
            and page._scene_source is not None
            and len(page._scene_events) > 0
        )
        if ready:
            if settle_remaining_ms is None:
                settle_remaining_ms = SETTLE_MS
            settle_remaining_ms -= timer.interval()
            if settle_remaining_ms > 0:
                return
            capture(timed_out=False)
        elif elapsed_ms >= args.timeout_ms:
            capture(timed_out=True)

    timer.timeout.connect(poll)
    timer.start()
    app.exec()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
