"""Main Application Entry Point for HMET Analyzer."""

import os
import sys
import threading
from time import perf_counter

from PySide6.QtCore import QEventLoop
from PySide6.QtWidgets import QApplication

from hmet_analyzer.app.application_icon import install_application_icon
from hmet_analyzer.app.bootstrap import ApplicationBootstrap
from hmet_analyzer.app.windows.main_window import MainWindow
from hmet_analyzer.app.theme.fonts import (
    configure_qt_font_engine,
    install_application_fonts,
)
from hmet_analyzer.app.theme.qss import apply_tokens
from hmet_analyzer.app.windows.splash_screen import HmetSplashScreen
from hmet_analyzer.infrastructure.logging.logger import (
    install_qt_message_handler,
    log_event,
    setup_logging,
    shutdown_logging,
)
from hmet_analyzer.version import APP_VERSION, app_version_display


def _resolve_app_version() -> str:
    return app_version_display()


def run() -> None:
    t_run_start = perf_counter()
    # The log directory preference is resolved before anything else so the
    # whole session logs to the user-chosen location (plan step 2).  The
    # HMET_LOG_DIR / HMET_ANALYZER_LOG_DIR environment overrides keep their
    # documented precedence over the saved preference, and any read failure
    # falls back to the built-in per-user directory.
    from hmet_analyzer.app.startup_preferences import (
        load_startup_preferences,
        preferred_log_dir,
    )

    startup_preferences = load_startup_preferences()
    preferred_log_root = preferred_log_dir(startup_preferences)
    paths = setup_logging(log_dir=preferred_log_root or None)
    if preferred_log_root:
        log_event(
            "settings.log_dir_preference_applied",
            "Log directory came from the saved settings preference",
            level="INFO",
            log_dir=str(paths.log_dir),
            takes_effect="this_session",
        )
    log_event(
        "application.starting",
        "Starting HMET Analyzer",
        level="INFO",
        log_dir=str(paths.log_dir),
        session_id=paths.session_id,
    )

    # Background workers run long pure-Python loops (gaze rows, fixation fill,
    # model setup). With the default 5 ms GIL switch interval the GUI thread waits
    # up to 5 ms each time it needs Python (every QML property read, slot and
    # painted item), so one frame can take hundreds of ms and the window, the tour
    # and loading animations freeze (gui_stalls.log, 2026-12-03). 1 ms hands the
    # GIL back sooner. HMET_GIL_SWITCH_MS overrides it (e.g. 5 for the old value).
    try:
        sys.setswitchinterval(max(0.0005, float(os.environ.get("HMET_GIL_SWITCH_MS", "1")) / 1000.0))
    except (TypeError, ValueError):
        sys.setswitchinterval(0.001)

    # Data-source switches: draw the video loading cue before the reload starts.
    from hmet_analyzer.app.viewmodels._base import PageViewModel

    PageViewModel.paint_before_switch_ms = 60

    exit_code = 1
    force_exit = False
    # Sentinel so the failure path can abort the splash even when startup
    # failed before the splash was created.
    splash: HmetSplashScreen | None = None
    try:
        # Configure Windows FreeType font engine before creating QApplication,
        # and create QApplication before installing the Qt message bridge so
        # warnings emitted during widget construction are persisted too.
        configure_qt_font_engine()
        t_qapp_start = perf_counter()
        app = QApplication(sys.argv)
        app.setApplicationName("HMET Analyzer")
        app.setApplicationVersion(APP_VERSION)
        app.setOrganizationName("HMET")
        install_application_icon(app)
        install_qt_message_handler()
        install_application_fonts(app)
        # Install the saved UI language's catalogue before any QML page or
        # the splash is built, so their first qsTr() evaluation is translated.
        from hmet_analyzer.app.i18n import activate_language

        activate_language(startup_preferences.general.ui_language)
        # Opt-in (HMET_GUI_STALL=1) GUI-thread freeze recorder; no-op otherwise.
        from hmet_analyzer.infrastructure.observability.gui_stall_monitor import (
            install_gui_stall_monitor,
        )

        app._hmet_gui_stall_monitor = install_gui_stall_monitor(app, paths.log_dir)
        qapp_init_ms = round((perf_counter() - t_qapp_start) * 1000.0, 2)

        t_theme_start = perf_counter()
        theme_path = os.path.join(os.path.dirname(__file__), "themes", "dark_theme.qss")
        if os.path.exists(theme_path):
            with open(theme_path, "r", encoding="utf-8") as f:
                app.setStyleSheet(apply_tokens(f.read()))
            log_event(
                "ui.theme_loaded",
                "Loaded application stylesheet",
                level="INFO",
                theme_path=theme_path,
            )
        else:
            log_event(
                "ui.theme_missing",
                "Application stylesheet was not found",
                level="WARNING",
                theme_path=theme_path,
            )
        theme_load_ms = round((perf_counter() - t_theme_start) * 1000.0, 2)

        splash = HmetSplashScreen(_resolve_app_version())
        splash.launch()
        QApplication.processEvents()

        def report_startup_progress(fraction: float, text: str) -> None:
            # Stage callbacks fire synchronously during construction; keep
            # the splash painting without accepting user input.
            splash.set_progress(fraction, text)
            QApplication.processEvents(
                QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents
            )

        t_win_create = perf_counter()
        window = MainWindow(
            bootstrap=ApplicationBootstrap(progress_callback=report_startup_progress),
            progress_callback=report_startup_progress,
        )
        main_window_create_ms = round((perf_counter() - t_win_create) * 1000.0, 2)
        # Sequential handover (timing constraint): the splash owns visibility
        # until it has fully closed, so window.show is only wired to
        # splash.closed — never called directly.  If the splash never reaches
        # finish()/abort(), the main window is never shown; startup failure
        # paths raise below and exit the process, so this is acceptable.
        splash.closed.connect(window.show)
        t_show_start = perf_counter()
        splash.finish()
        window_show_ms = round((perf_counter() - t_show_start) * 1000.0, 2)
        total_startup_ms = round((perf_counter() - t_run_start) * 1000.0, 2)
        log_event(
            "application.ready",
            "Main window is ready",
            level="INFO",
            qapp_init_ms=qapp_init_ms,
            theme_load_ms=theme_load_ms,
            main_window_create_ms=main_window_create_ms,
            window_show_ms=window_show_ms,
            total_startup_ms=total_startup_ms,
        )
        exit_code = app.exec()
        log_event("application.event_loop_stopped", "Qt event loop stopped", level="INFO", exit_code=exit_code)
        force_exit = not window.bootstrap.task_runner.wait_before_exit()
    except Exception as exc:
        log_event(
            "application.startup_failed",
            "Application failed at its top-level boundary",
            level="CRITICAL",
            exc=exc,
        )
        if splash is not None:
            splash.abort()
        raise
    finally:
        if force_exit:
            # Closing the log files can hang on the same drive as the task.
            watchdog = threading.Timer(10.0, os._exit, args=(exit_code,))
            watchdog.daemon = True
            watchdog.start()
        shutdown_logging()

    if force_exit:
        # A normal exit would wait for the stuck worker without a timeout.
        os._exit(exit_code)
    sys.exit(exit_code)


if __name__ == "__main__":
    run()
