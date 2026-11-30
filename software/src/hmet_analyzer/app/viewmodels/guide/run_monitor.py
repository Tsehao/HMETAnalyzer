"""Onboarding tour for the Run Monitor page (tracker and scope, preflight, run progress)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

RUN_MONITOR_GUIDE = PageGuide(
    page_key="run-monitor",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Configure, check and run"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Choose the tracker and mapping scope, run the preflight checks, then start the run "
            "and follow its progress and log.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Configure and check"),
            (
                GuideStep(
                    "runMonitor.config",
                    QT_TRANSLATE_NOOP("Guide", "Tracker and scope"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Tracker picks Cutie or SAM2. Keep Mapping scope on Full video: Custom range "
                        "has no frame fields on this page yet. Changing either one runs the preflight "
                        "again.",
                    ),
                ),
                GuideStep(
                    "runMonitor.preflight",
                    QT_TRANSLATE_NOOP("Guide", "Preflight"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Checks the gaze stream, the tracking model and blocking issues. The badge "
                        "reads Passed when every check passes; Run preflight repeats the check.",
                    ),
                ),
                GuideStep(
                    "runMonitor.start",
                    QT_TRANSLATE_NOOP("Guide", "Start run"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Starts AOI tracking and mapping with the tracker and scope above. While a run "
                        "is active, the same button reads Cancel and stops it.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Follow the run"),
            (
                GuideStep(
                    "runMonitor.progress",
                    QT_TRANSLATE_NOOP("Guide", "Overall progress"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "The ring shows the progress of the whole run. Each row below shows one "
                        "recording's progress and status.",
                    ),
                ),
                GuideStep(
                    "runMonitor.tasks",
                    QT_TRANSLATE_NOOP("Guide", "Active tasks"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Lists every task the app is running, including AOI mapping, Sync and SAM2 "
                        "jobs, not only this run.",
                    ),
                ),
                GuideStep(
                    "runMonitor.log",
                    QT_TRANSLATE_NOOP("Guide", "Run log"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Progress messages, warnings and errors from the run are logged here. When a "
                        "run fails, read the log first.",
                    ),
                ),
                GuideStep(
                    "runMonitor.openReview",
                    QT_TRANSLATE_NOOP("Guide", "Open review"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Enabled after a run finishes. It opens AOI Review on the first recording of "
                        "that run.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: AOI Review"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Check the mapped fixations on AOI Review: correct the wrong AOIs, then publish the review.",
        ),
    ),
)
