#!/usr/bin/env python3
"""Capture the real Page9 Statistics surface from an existing HMET project.

This utility intentionally opens the supplied project through the normal
``ApplicationBootstrap`` flow.  It is therefore suitable for visual
acceptance of a currently available project and does not create or modify
project files.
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
        help="PNG path to write after the real Page9 source catalog is loaded.",
    )
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--timeout-ms", type=int, default=30_000)
    parser.add_argument(
        "--step",
        type=int,
        choices=range(4),
        default=0,
        help="Page9 workflow step to capture: 0 recordings, 1 conditions, 2 preview, 3 export.",
    )
    parser.add_argument(
        "--select-metric",
        default="",
        help="Optionally select one catalog metric before capture, e.g. fixation_count.",
    )
    parser.add_argument(
        "--scroll-bottom",
        action="store_true",
        help="Capture the bottom of the scrollable Page9 surface instead of the top.",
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
    window.resize(max(1024, args.width), max(720, args.height))
    window.show()

    def _project_opened() -> None:
        bootstrap.router.navigate(PrimaryRoute.RESULTS)

    if not bootstrap.open_existing_project(project_dir, on_opened=_project_opened):
        bootstrap.shutdown(timeout_ms=2_000)
        raise SystemExit(f"Unable to open project: {project_dir}")

    result: dict[str, object] = {"exit_code": 2}
    elapsed_ms = 0
    timer = QTimer()
    timer.setInterval(100)

    def capture(*, timed_out: bool) -> None:
        timer.stop()
        page = bootstrap.results_workspace
        page._apply_page9_step(args.step)
        if args.select_metric:
            page._apply_page9_metric_selection((args.select_metric,))
        scrollbar = page.page9_content_scroll.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum() if args.scroll_bottom else scrollbar.minimum())
        app.processEvents()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        window.grab().save(str(args.output))
        factors = tuple(page.factor_mapping_editor.factor_definitions())
        result.update(
            {
                "project_dir": str(project_dir),
                "project_id": bootstrap.state.active_project_id,
                "participant": page.page9_participant_combo.currentText(),
                "page9_step": args.step,
                "recording_rows": page.page9_inclusion_table.rowCount(),
                "sources_loaded": page._page9_sources_loaded,
                "recording_ids": [
                    str(getattr(source, "recording_id", ""))
                    for source in page._page9_sources
                ],
                "factor_names": [factor.display_name for factor in factors],
                "factor_levels": [
                    level.display_name for factor in factors for level in factor.levels
                ],
                "metric_count": len(page._page9_metrics),
                "metric_button": page.page9_metric_select_button.text(),
                "dataset_only": page.page9_inferential_card.isHidden()
                and page.page9_run_analysis_button.isHidden()
                and not page.page9_run_analysis_button.isEnabled(),
                "dataset_spec_ready": page.page9_dataset_spec() is not None,
                "preview_status": page.page9_preview_count.text(),
                "timed_out": timed_out,
                "output": str(args.output),
                "width": window.width(),
                "height": window.height(),
            }
        )
        result["exit_code"] = (
            0
            if not timed_out
            and page._page9_sources_loaded
            and page.page9_inclusion_table.rowCount()
            else 2
        )
        bootstrap.shutdown(timeout_ms=2_000)
        app.quit()

    def poll() -> None:
        nonlocal elapsed_ms
        elapsed_ms += timer.interval()
        page = bootstrap.results_workspace
        ready = (
            bool(page._page9_metrics)
            and page._page9_sources_loaded
            and page.page9_inclusion_table.rowCount() > 0
        )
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
