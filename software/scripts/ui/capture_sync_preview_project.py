#!/usr/bin/env python3
"""Capture Page10 from the normal HMET bootstrap using a real project.

The script deliberately goes through ``ApplicationBootstrap.open_existing_project``
and captures the themed ``MainWindow`` after the real scene/action decoders have
published their first frames.  It is intended for visual acceptance of a
recording selected from the supplied project, not for synthetic widget previews.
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


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--recording-id", default="")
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
        if args.recording_id:
            # Use the same project-controller selection path as the
            # operator's recording picker; this callback runs only after the
            # asynchronous project snapshot has supplied an active project.
            bootstrap.project_controller.select_recording(
                str(bootstrap.state.active_project_id), args.recording_id
            )
        bootstrap.router.navigate(PrimaryRoute.ANALYSIS)
        bootstrap.analysis_workspace.switch_sub_page(2)

    if not bootstrap.open_existing_project(project_dir, on_opened=_project_opened):
        bootstrap.shutdown(timeout_ms=2_000)
        raise SystemExit(f"Unable to open project: {project_dir}")

    result: dict[str, object] = {"exit_code": 2}
    errors: list[str] = []
    bootstrap.sync_preview_controller.error_occurred.connect(
        lambda error: errors.append(
            f"{getattr(error, 'code', 'ERROR')}: {getattr(error, 'message', error)}"
        )
    )
    bootstrap.sync_preview_controller.external_error.connect(
        lambda error: errors.append(
            f"{getattr(error, 'code', 'EXTERNAL_ERROR')}: {getattr(error, 'message', error)}"
        )
    )
    elapsed_ms = 0
    timer = QTimer()
    timer.setInterval(100)

    def capture(*, timed_out: bool) -> None:
        timer.stop()
        page = bootstrap.analysis_workspace.sync_preview_page
        surface = page.page10_surface
        source = getattr(surface, "_source", None)
        pair = getattr(surface, "_sync_pair", None)
        external_canvas = surface.page10_external_video_canvas
        scene_canvas = surface.page10_scene_video_canvas
        args.output.parent.mkdir(parents=True, exist_ok=True)
        app.processEvents()
        window.grab().save(str(args.output))
        result.update(
            {
                "project_dir": str(project_dir),
                "project_id": bootstrap.state.active_project_id,
                "recording_id": getattr(source, "recording_id", None),
                "requested_recording_id": args.recording_id or None,
                "scene_frame_ready": getattr(scene_canvas, "_frame_image", None) is not None,
                "external_frame_ready": getattr(external_canvas, "_frame_image", None) is not None,
                "external_state": getattr(getattr(surface, "_external_playback_state", None), "value", None),
                "external_video_path": getattr(getattr(pair, "action", None), "local_video_path", None),
                "external_availability": getattr(pair, "availability", None),
                "timed_out": timed_out,
                "output": str(args.output),
                "width": window.width(),
                "height": window.height(),
                "errors": errors,
            }
        )
        result["exit_code"] = 0 if not timed_out and result["external_frame_ready"] else 2
        bootstrap.shutdown(timeout_ms=2_000)
        app.quit()

    def poll() -> None:
        nonlocal elapsed_ms
        elapsed_ms += timer.interval()
        surface = bootstrap.analysis_workspace.sync_preview_page.page10_surface
        external_canvas = surface.page10_external_video_canvas
        pair = getattr(surface, "_sync_pair", None)
        ready = bool(
            pair is not None
            and getattr(pair, "action", None) is not None
            and getattr(surface, "_source", None) is not None
            and getattr(external_canvas, "_frame_image", None) is not None
            and getattr(surface.page10_scene_video_canvas, "_frame_image", None) is not None
        )
        if ready:
            capture(timed_out=False)
        elif elapsed_ms >= max(100, args.timeout_ms):
            capture(timed_out=True)

    timer.timeout.connect(poll)
    timer.start()
    app.exec()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
