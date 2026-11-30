"""Onboarding tour for the Overview page (project status and the sidebar)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

OVERVIEW_GUIDE = PageGuide(
    page_key="overview",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Check where the project stands"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "This page shows how far each recording has come and where to continue. "
            "Use it to find the next recording that needs work.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Read the project status"),
            (
                GuideStep(
                    "overview.kpis",
                    QT_TRANSLATE_NOOP("Guide", "Progress counters"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "The number of recordings in the project, then how many have ready events, "
                        "AOI mapping and labelled epochs.",
                    ),
                ),
                GuideStep(
                    "overview.pipeline",
                    QT_TRANSLATE_NOOP("Guide", "Pipeline by recording"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "One row per recording, showing the step it has reached. "
                        "Rows that stop early still need work.",
                    ),
                ),
                GuideStep(
                    "overview.quality",
                    QT_TRANSLATE_NOOP("Guide", "Gaze data quality"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Share of valid gaze samples per recording. Green is 90% or more, amber "
                        "75% to 90%, red below 75%. Check red recordings before you trust their results.",
                    ),
                ),
                GuideStep(
                    "shell.sidebar",
                    QT_TRANSLATE_NOOP("Guide", "Sidebar order"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Work through the analysis steps from top to bottom. "
                        "The status dot beside a step shows its progress.",
                    ),
                ),
                GuideStep(
                    "overview.continue",
                    QT_TRANSLATE_NOOP("Guide", "Go on to analysis"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "The Continue: Analysis → button opens the analysis section, where the "
                        "steps run from Events to Export.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next step"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "No recordings yet? Open Import in the sidebar first. Otherwise review the "
            "Recordings page, then continue with Events.",
        ),
    ),
)
