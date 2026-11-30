"""Onboarding tour for the Recordings page (filter, list, trash)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

RECORDINGS_GUIDE = PageGuide(
    page_key="recordings",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Manage the imported recordings"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Every recording imported into this project is listed here. Filter the list, "
            "open a recording's details, and restore or delete recordings.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Find a recording"),
            (
                GuideStep(
                    "recordings.filter",
                    QT_TRANSLATE_NOOP("Guide", "Filter"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Type part of a recording name, ID, adapter or status to narrow the list.",
                    ),
                ),
                GuideStep(
                    "recordings.count",
                    QT_TRANSLATE_NOOP("Guide", "Match count"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Shows how many recordings match the filter, out of all recordings in the project.",
                    ),
                ),
                GuideStep(
                    "recordings.list",
                    QT_TRANSLATE_NOOP("Guide", "Recording list"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click a row to open its details on the right: ID, status, adapter, "
                        "creation time, sample counts and Delete recording.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Clean up and restore"),
            (
                GuideStep(
                    "recordings.trash",
                    QT_TRANSLATE_NOOP("Guide", "Trash"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "The Trash button lists deleted recordings. Click Restore to bring one back "
                        "with its analysis results.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: Events"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Once the recordings look right, go to Events in the sidebar to detect fixations, "
            "saccades and blinks.",
        ),
    ),
)
