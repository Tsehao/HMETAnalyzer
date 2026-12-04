"""Onboarding tour for the Epoch Labels page (labelling intervals on the Labels tab)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

EPOCH_LABELS_GUIDE = PageGuide(
    page_key="epoch-labels",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "What this page does"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Split a recording's timeline into intervals (epochs), each tagged with an experiment "
            "condition. Statistics later summarises the data by these intervals.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Prepare"),
            (
                GuideStep(
                    "epochLabels.records",
                    QT_TRANSLATE_NOOP("Guide", "Pick a recording"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click a recording to open it. Its video, timeline and saved epochs "
                        "load on this page.",
                    ),
                ),
                GuideStep(
                    "epochLabels.design",
                    QT_TRANSLATE_NOOP("Guide", "Define the design first"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Before labelling, open the Factor list on the right and use + Add factor at "
                        "its bottom, for example road type, then add its levels in the Level list, "
                        "for example school zone.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Label an interval"),
            (
                GuideStep(
                    "epochLabels.video",
                    QT_TRANSLATE_NOOP("Guide", "Find the moment"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Space plays or pauses. The arrow keys step one frame, and Shift with an "
                        "arrow key steps ten.",
                    ),
                ),
                GuideStep(
                    "epochLabels.transport",
                    QT_TRANSLATE_NOOP("Guide", "Mark the start and end"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Press In (I) on the first frame of the interval and Out (O) on the last "
                        "frame. The In and Out buttons do the same.",
                    ),
                ),
                GuideStep(
                    "epochLabels.frames",
                    QT_TRANSLATE_NOOP("Guide", "Check the frame range"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "START FRAME and END FRAME hold the interval. Type a frame number and press "
                        "Enter, step one frame with + and − on the left, or press Current on the "
                        "right to take the paused video frame. Save stays disabled while the end "
                        "is before the start.",
                    ),
                ),
                GuideStep(
                    "epochLabels.factor",
                    QT_TRANSLATE_NOOP("Guide", "Factor and level"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Choose the condition this interval belongs to: the factor first, then "
                        "its level, for example A1 or B2. + at the bottom of a list adds one; the "
                        "minus beside an item removes it while no saved epoch uses it.",
                    ),
                ),
                GuideStep(
                    "epochLabels.save",
                    QT_TRANSLATE_NOOP("Guide", "Save the epoch"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Saves the interval with Ctrl+S. The button reads Save epoch, or Update "
                        "epoch when you are editing an interval from the list below.",
                    ),
                    "left",
                ),
                GuideStep(
                    "epochLabels.markers",
                    QT_TRANSLATE_NOOP("Guide", "Generate from markers"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Creates intervals from event markers in one go. Choose the marker source, "
                        "define rules with a START code, an END code and a condition, then preview "
                        "and save.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Check and finish"),
            (
                GuideStep(
                    "epochLabels.saved",
                    QT_TRANSLATE_NOOP("Guide", "Saved epochs"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Each saved interval is listed here with its range. Click one to edit it, "
                        "or the × to delete it.",
                    ),
                ),
                GuideStep(
                    "epochLabels.finalize",
                    QT_TRANSLATE_NOOP("Guide", "Mark recording complete"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "When every interval is in place, mark the recording complete to lock its "
                        "epochs. Reopen unlocks them.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: GPS Epoch or Review"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "If the recording has GPS data, the GPS Epoch tab can cut intervals from geofences. "
            "Otherwise open the Review tab to check the intervals.",
        ),
    ),
)
