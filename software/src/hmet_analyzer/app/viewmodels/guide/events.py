"""Onboarding tour for the Events page (recordings, detector settings, results)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

EVENTS_GUIDE = PageGuide(
    page_key="events",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Detect eye events"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Detect fixations, saccades and blinks from the gaze data. "
            "The later Sync and AOI steps use these results.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Choose recordings and source"),
            (
                GuideStep(
                    "events.recordList",
                    QT_TRANSLATE_NOOP("Guide", "Recording list"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click a row to preview it. Tick the boxes to choose the recordings to process; "
                        "ticking several runs them as a batch.",
                    ),
                ),
                GuideStep(
                    "events.source",
                    QT_TRANSLATE_NOOP("Guide", "Event source"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Recompute, the default, detects events from the gaze data. "
                        "Device native uses the events the eye tracker recorded.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Detector settings"),
            (
                GuideStep(
                    "events.detector",
                    QT_TRANSLATE_NOOP("Guide", "Detector"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "I-VT splits samples by angular speed. Velocity threshold (deg/s) marks "
                        "saccades; Min fixation (ms) drops shorter fixations.",
                    ),
                ),
                GuideStep(
                    "events.preprocessing",
                    QT_TRANSLATE_NOOP("Guide", "Preprocessing"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Cleans the gaze data before detection: validity filter, smoothing and gap "
                        "filling. Expand it to switch stages on or off.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Run and check"),
            (
                GuideStep(
                    "events.run",
                    QT_TRANSLATE_NOOP("Guide", "Detect events"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Runs detection on the ticked recordings. The highlighted row is only a preview, "
                        "so tick at least one recording first.",
                    ),
                ),
                GuideStep(
                    "events.kpis",
                    QT_TRANSLATE_NOOP("Guide", "Result counts"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Counts of fixations, saccades and blinks in the latest result.",
                    ),
                ),
                GuideStep(
                    "events.durationChart",
                    QT_TRANSLATE_NOOP("Guide", "Fixation duration"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Fixation lengths after removing values beyond ±3 SD. A single spike or a long "
                        "tail suggests the thresholds need another look.",
                    ),
                ),
                GuideStep(
                    "events.mainSequence",
                    QT_TRANSLATE_NOOP("Guide", "Saccade main sequence"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Saccade velocity against amplitude, with the fitted curve. Points far from the "
                        "curve suggest the settings do not fit this recording.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: Sync or AOI Define"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "The Next: Sync → button opens Sync. Without an external camera, skip Sync and open "
            "AOI Define from the sidebar.",
        ),
    ),
)
