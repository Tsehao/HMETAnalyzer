"""Onboarding tours for the Statistics steps between Data sources and Export.

The Statistics page shows one step at a time. ``StatisticsViewModel`` names the
step's tour through ``guide_context`` (``statistics.conditions`` and
``statistics.dataset`` here; ``statistics`` and ``export`` for the first and last
step), so each step opens its own tour the first time it is shown.
"""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

STATISTICS_CONDITIONS_GUIDE = PageGuide(
    page_key="statistics.conditions",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "What this step does"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Conditions & metrics shows how the included recordings are split into conditions and "
            "lets you pick the measures the dataset computes for each epoch × AOI cell.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Check the conditions"),
            (
                GuideStep(
                    "stats.conditions",
                    QT_TRANSLATE_NOOP("Guide", "Conditions and factor coding"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "The factors and levels come from the published Epoch design of the included "
                        "recordings. To change them, edit the epochs; to leave a recording out, untick it "
                        "in Data sources.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Choose the measures"),
            (
                GuideStep(
                    "stats.metrics",
                    QT_TRANSLATE_NOOP("Guide", "Metric library"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Tick the measures you need. The chips above the cards filter by group; Select all "
                        "and Clear act on every available measure.",
                    ),
                ),
                GuideStep(
                    "stats.generatePreview",
                    QT_TRANSLATE_NOOP("Guide", "Generate preview"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click Generate preview to build the dataset with these measures and open the "
                        "Dataset step with its first rows.",
                    ),
                    "bottom",
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: Dataset"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "On the Dataset step, check the rows before you export them.",
        ),
    ),
)

STATISTICS_DATASET_GUIDE = PageGuide(
    page_key="statistics.dataset",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "What this step does"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Dataset shows the first rows of the analysis dataset, so you can check it before the "
            "export.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Check the dataset"),
            (
                GuideStep(
                    "stats.datasetStatus",
                    QT_TRANSLATE_NOOP("Guide", "Status and size"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "The badge says what is happening (building, ready, or why it failed) and the "
                        "counts show the number of columns and rows in the preview.",
                    ),
                ),
                GuideStep(
                    "stats.datasetTable",
                    QT_TRANSLATE_NOOP("Guide", "Dataset preview"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Up to the first 100 rows. Click a column header to sort. While the dataset is "
                        "built, a loading animation covers the table.",
                    ),
                ),
                GuideStep(
                    "stats.materialize",
                    QT_TRANSLATE_NOOP("Guide", "Materialize dataset"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click Materialize dataset to build the dataset again from the current recordings "
                        "and measures. Export uses the last dataset built.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: Export"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Click Next step → to open Export and write the dataset to a folder.",
        ),
    ),
)
