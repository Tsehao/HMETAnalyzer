"""Onboarding tour for the AOI Review page (mapped fixations, corrections, publishing)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

AOI_REVIEW_GUIDE = PageGuide(
    page_key="aoi-review",
    version=2,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Check the mapped fixations"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Check each fixation that was mapped to an AOI, correct the wrong ones, then publish "
            "the reviewed results. Start with the low-confidence fixations flagged for review.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Find the fixations to check"),
            (
                GuideStep(
                    "aoiReview.version",
                    QT_TRANSLATE_NOOP("Guide", "Mapping version"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Pick the mapping version to review. The trash button deletes the selected "
                        "version, and only works when more than one version exists.",
                    ),
                ),
                GuideStep(
                    "aoiReview.kpis",
                    QT_TRANSLATE_NOOP("Guide", "Counts in the header"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "VERSION, FIXATIONS and LOW CONF summarise this review. LOW CONF counts the "
                        "fixations flagged for review and is highlighted while any remain.",
                    ),
                ),
                GuideStep(
                    "aoiReview.nav",
                    QT_TRANSLATE_NOOP("Guide", "Move between fixations"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "‹ Prev and Next › step through the fixations in time order. The left and "
                        "right arrow keys do the same.",
                    ),
                ),
                GuideStep(
                    "aoiReview.timeline",
                    QT_TRANSLATE_NOOP("Guide", "Timeline"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Each fixation is coloured by confidence: High, Med, Low or Manual. Click the "
                        "timeline to jump; the fixation under the playhead becomes the current one.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Correct the AOI"),
            (
                GuideStep(
                    "aoiReview.targetAoi",
                    QT_TRANSLATE_NOOP("Guide", "Choose the right AOI"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click an AOI card, or press ↑ and ↓ to move through the AOI library. Press 1 "
                        "to 9 to assign the AOI in that position to the current fixation.",
                    ),
                ),
                GuideStep(
                    "aoiReview.actions",
                    QT_TRANSLATE_NOOP("Guide", "Confirm the AOI, then go to the next"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Confirm AOI accepts the AOI shown above for this fixation. Next low-conf, "
                        "beside it, jumps to the next fixation whose score is close to its match "
                        "cutoff; the range above it sets how close. Below, Delete AOI removes this "
                        "fixation's AOI but keeps the AOI in the library, and Restore auto brings "
                        "back the automatic result.",
                    ),
                ),
                GuideStep(
                    "aoiReview.staged",
                    QT_TRANSLATE_NOOP("Guide", "Staged changes"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Your fixation decisions that are not published yet are counted under the "
                        "finish button. Apply appears next to the AOI review title only when a pending "
                        "draft needs to be executed.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Publish the review"),
            (
                GuideStep(
                    "aoiReview.publish",
                    QT_TRANSLATE_NOOP("Guide", "Confirm review complete"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Publishes the reviewed version of this recording. Fixations you did not edit "
                        "keep their automatic AOI mapping.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: Frame Epoch"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Once the review is published, go to Frame Epoch to mark the experimental intervals. "
            "To map again, use the AOI Define button at the top right.",
        ),
    ),
)
