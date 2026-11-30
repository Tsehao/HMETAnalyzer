"""Onboarding tour for the Sync page."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

SYNC_GUIDE = PageGuide(
    page_key="sync",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "What this page does"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Sync lines up the external camera with the eye tracker's scene video in time, "
            "then transfers every gaze point into the external camera image. "
            "You work through two steps: time alignment, then gaze mapping.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Compare the videos"),
            (
                GuideStep(
                    "sync.records",
                    QT_TRANSLATE_NOOP("Guide", "Pick recordings"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click a row to preview it. Tick the checkboxes to choose which "
                        "recordings to process; tick several to run them as a batch.",
                    ),
                ),
                GuideStep(
                    "sync.videos",
                    QT_TRANSLATE_NOOP("Guide", "Scene and external camera"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Left is the eye tracker's scene camera, right is the external camera. "
                        "After alignment both should show the same moment.",
                    ),
                ),
                GuideStep(
                    "sync.transport",
                    QT_TRANSLATE_NOOP("Guide", "Play and step frames"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Space plays or pauses, the arrow keys step one frame. "
                        "Use it to check that both videos move together.",
                    ),
                    "top",
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Time alignment"),
            (
                GuideStep(
                    "sync.step1",
                    QT_TRANSLATE_NOOP("Guide", "Step 1 · Time alignment"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Finds the time offset between the two cameras by matching their motion. "
                        "The summary line shows the current result.",
                    ),
                    "left",
                ),
                GuideStep(
                    "sync.range",
                    QT_TRANSLATE_NOOP("Guide", "Alignment range"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "30 s to 120 s match only the start and estimate the rest. "
                        "Full matches the whole video and can also correct clock drift; "
                        "use it for long drives.",
                    ),
                    "left",
                ),
                GuideStep(
                    "sync.footer",
                    QT_TRANSLATE_NOOP("Guide", "Run the alignment"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Starts alignment for the ticked recordings. If it fails, open "
                        "Manual start frames above and set a matching frame in each video.",
                    ),
                    "left",
                ),
                GuideStep(
                    "sync.offset",
                    QT_TRANSLATE_NOOP("Guide", "Check the offset"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "The time offset and gaze transfer state of the selected recording. "
                        "Confirm the alignment once both videos match.",
                    ),
                    "bottom",
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Gaze mapping"),
            (
                GuideStep(
                    "sync.step2",
                    QT_TRANSLATE_NOOP("Guide", "Step 2 · Gaze mapping"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Unlocks after time alignment. Choose the input events from the Events "
                        "page and a mapping method; Full-sample mapping is recommended.",
                    ),
                    "left",
                ),
                GuideStep(
                    "sync.footer",
                    QT_TRANSLATE_NOOP("Guide", "Map, then create the source"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "In step 2 this button starts the mapping. When it finishes, "
                        "Create source builds the external-camera source used for AOI work.",
                    ),
                    "left",
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: AOI Define"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Once the source is created, go to AOI Define to mark areas of interest "
            "on the external camera video.",
        ),
    ),
)
