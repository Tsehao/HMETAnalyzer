"""Onboarding tour for the Statistics page (Data sources step, then the step selector)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

STATISTICS_GUIDE = PageGuide(
    page_key="statistics",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "What this page does"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Statistics builds one analysis dataset from labelled epochs, AOI mapping and events. "
            "Work through the four steps in the header in order: Data sources, Conditions & metrics, "
            "Dataset and Export.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Check the recordings"),
            (
                GuideStep(
                    "stats.summary",
                    QT_TRANSLATE_NOOP("Guide", "Recording counts"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Read these counts first. Total is every recording in the project, Ready can enter "
                        "statistics, Included are the ones you have ticked, and Blocked are not ready yet.",
                    ),
                ),
                GuideStep(
                    "stats.readiness",
                    QT_TRANSLATE_NOOP("Guide", "Readiness and eligibility"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Check each row. A recording can enter statistics only when its status is READY. "
                        "Ready (Base) means base metrics are available; AOI metrics still need the AOI review.",
                    ),
                ),
                GuideStep(
                    "stats.blocking",
                    QT_TRANSLATE_NOOP("Guide", "Blocking stage"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Read the last column for the reason a recording is blocked and the stage where it "
                        "is stuck. For an epoch block, click Go to Epoch to open the Epoch page.",
                    ),
                ),
                GuideStep(
                    "stats.selectReady",
                    QT_TRANSLATE_NOOP("Guide", "Select all ready"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click Select all ready to tick every READY recording at once, or Clear to untick "
                        "them all. Only ticked recordings feed the conditions and the dataset.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Refresh and move on"),
            (
                GuideStep(
                    "stats.refresh",
                    QT_TRANSLATE_NOOP("Guide", "Refresh status"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click Refresh status to rerun the readiness check for every recording, for example "
                        "after you fix a blocked recording on another page.",
                    ),
                ),
                GuideStep(
                    "stats.stepper",
                    QT_TRANSLATE_NOOP("Guide", "Step selector"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click a step to open it. Conditions & metrics picks the dependent measures and "
                        "shows the factor coding from the published epochs. Dataset previews the table "
                        "and materializes it, and Export needs that dataset.",
                    ),
                ),
                GuideStep(
                    "stats.next",
                    QT_TRANSLATE_NOOP("Guide", "Next step"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click Next step → to move one step forward. ← Previous appears on Conditions & "
                        "metrics and Dataset to go back. On Export, the same button reads Back to Dataset.",
                    ),
                    "bottom",
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: Export"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "When the dataset is materialized, open the Export step to write it to a folder.",
        ),
    ),
)
