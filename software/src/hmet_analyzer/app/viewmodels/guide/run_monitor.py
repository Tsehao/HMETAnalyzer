"""Onboarding tour for the Run Monitor page (run history and the session terminal)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

RUN_MONITOR_GUIDE = PageGuide(
    page_key="run-monitor",
    version=2,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "What ran, and what it printed"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "This page lists the runs since the app started and shows the terminal output. "
            "Start runs on their own pages; come here to follow them or to find an error.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Follow and report"),
            (
                GuideStep(
                    "runMonitor.stats",
                    QT_TRANSLATE_NOOP("Guide", "At a glance"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Running, finished and failed runs, and the errors the terminal has shown "
                        "since the app started.",
                    ),
                ),
                GuideStep(
                    "runMonitor.history",
                    QT_TRANSLATE_NOOP("Guide", "Run history"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Every task of this launch, such as AOI mapping, Sync and event detection, "
                        "with its start time and how long it took. The arrow folds the pane; drag "
                        "the bar below it to share the height with the terminal.",
                    ),
                ),
                GuideStep(
                    "runMonitor.terminal",
                    QT_TRANSLATE_NOOP("Guide", "Terminal"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "What the app prints while it works. Warnings & errors hides the rest. "
                        "Export log saves the whole session as a text file to read in any editor "
                        "or send with a bug report; clearing the view does not shorten the export.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "When something fails"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Switch the terminal to Warnings & errors to find the message, then use Export log "
            "to keep the full session for a bug report.",
        ),
    ),
)
