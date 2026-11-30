"""Onboarding tour for the Epoch Review page (checking and publishing computed intervals)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

EPOCH_REVIEW_GUIDE = PageGuide(
    page_key="epoch-review",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "What this page does"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Check each epoch interval against the scene video and the GPS track, correct its "
            "boundaries where needed, then publish the review for Statistics and Export.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Choose an interval"),
            (
                GuideStep(
                    "epochReview.tabs",
                    QT_TRANSLATE_NOOP("Guide", "Switch between the tabs"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Review is the tab you are on. Labels and GPS Epoch come before it, and "
                        "Experiment design, the fourth tab, defines the factors and levels that "
                        "each interval is coded with.",
                    ),
                ),
                GuideStep(
                    "epochReview.filters",
                    QT_TRANSLATE_NOOP("Guide", "Filter the intervals"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "All, Unreviewed, GPS, Manual and Flagged narrow the list. Flagged holds "
                        "intervals whose overlap was trimmed or that are shorter than 0.4 s, so "
                        "start with those.",
                    ),
                ),
                GuideStep(
                    "epochReview.intervals",
                    QT_TRANSLATE_NOOP("Guide", "Interval queue"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click an interval, or use ↑ and ↓ to move through the queue. Enter "
                        "confirms the current interval and moves on. Next unreviewed jumps to the "
                        "next pending one.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Check the boundaries"),
            (
                GuideStep(
                    "epochReview.stage",
                    QT_TRANSLATE_NOOP("Guide", "Scene video and GPS map"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "The scene video and the GPS map show the selected interval. Start, Mid "
                        "and End (keys 1, 2, 3) jump to its boundaries, Loop interval replays it, "
                        "and I and O set the start or end at the current frame.",
                    ),
                ),
                GuideStep(
                    "epochReview.verify",
                    QT_TRANSLATE_NOOP("Guide", "Verify and correct"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Check the origin and boundary state, then correct the Factor, Level or "
                        "frame range with the steppers or Nudge. Confirm & Next marks the interval "
                        "reviewed. Save Edit keeps a change, and Restore GPS Auto brings back the "
                        "GPS result.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Publish"),
            (
                GuideStep(
                    "epochReview.publish",
                    QT_TRANSLATE_NOOP("Guide", "Confirm & Publish Epoch Review"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Publishing locks every interval for Statistics and Export. Intervals you "
                        "did not change keep their automatic result. Reopen Review unlocks them "
                        "again.",
                    ),
                    "left",
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: Statistics"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "With the review published, open Statistics to build the analysis dataset from these "
            "epochs.",
        ),
    ),
)
