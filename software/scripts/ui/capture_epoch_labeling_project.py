#!/usr/bin/env python3
"""Capture the real Epoch Labeling page from an isolated V01 project copy."""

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
from PySide6.QtWidgets import QApplication, QScrollArea


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from hmet_analyzer.app.bootstrap import ApplicationBootstrap  # noqa: E402
from hmet_analyzer.app.windows.main_window import MainWindow  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--scroll", choices=("top", "bottom"), default="top")
    parser.add_argument("--open-draft", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=30_000)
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
        bootstrap.analysis_workspace.switch_sub_page(6)

    if not bootstrap.open_existing_project(project_dir, on_opened=_project_opened):
        bootstrap.shutdown(timeout_ms=2_000)
        raise SystemExit(f"Unable to open project: {project_dir}")

    result: dict[str, object] = {"exit_code": 2}
    elapsed_ms = 0
    timer = QTimer()
    timer.setInterval(100)

    def capture(timed_out: bool) -> None:
        timer.stop()
        page = bootstrap.analysis_workspace.epoch_labeling_page
        if args.open_draft and not page.draft_form_widget.isVisible():
            page.begin_add_label()
        # Keep this lookup independent of private layout ordering.
        scroll_area = page.findChild(QScrollArea, "epochScroll")
        if scroll_area is not None:
            bar = scroll_area.verticalScrollBar()
            bar.setValue(bar.maximum() if args.scroll == "bottom" else bar.minimum())
        app.processEvents()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        window.grab().save(str(args.output))
        source = page._source
        result.update(
            {
                "project_dir": str(project_dir),
                "recording_id": getattr(source, "recording_id", None),
                "total_frames": getattr(source, "total_frames", 0) if source else 0,
                "current_frame": page.seek_slider.value(),
                "timeline_component": type(page.timeline).__name__,
                "timed_out": timed_out,
                "output": str(args.output),
                "width": window.width(),
                "height": window.height(),
                "scroll": args.scroll,
            }
        )
        result["exit_code"] = 0 if source is not None and page.canvas._current_image is not None else 2
        bootstrap.shutdown(timeout_ms=2_000)
        app.quit()

    def poll() -> None:
        nonlocal elapsed_ms
        elapsed_ms += timer.interval()
        page = bootstrap.analysis_workspace.epoch_labeling_page
        ready = page._source is not None and page.canvas._current_image is not None
        if ready:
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
