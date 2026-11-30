"""Onboarding tour for the Export step of the Statistics page (step 4 of 4)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

EXPORT_GUIDE = PageGuide(
    page_key="export",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "What this page does"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Export writes the analysis dataset you materialized to a folder. Set the output on the "
            "left, check the data on the right, then export.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Set the output"),
            (
                GuideStep(
                    "export.target",
                    QT_TRANSLATE_NOOP("Guide", "Target"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Pick Statistics software or Report figures. Your choice is saved, but both write "
                        "the same CSV for now, so it does not change the file yet.",
                    ),
                ),
                GuideStep(
                    "export.layout",
                    QT_TRANSLATE_NOOP("Guide", "Layout"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Pick Long format for one row per AOI, or Wide format to put the AOI measures side "
                        "by side in columns.",
                    ),
                ),
                GuideStep(
                    "export.format",
                    QT_TRANSLATE_NOOP("Guide", "File format"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Pick a file format. The export writes CSV whichever you pick; Excel and JSONL are "
                        "not applied yet.",
                    ),
                ),
                GuideStep(
                    "export.location",
                    QT_TRANSLATE_NOOP("Guide", "Save location"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Type or paste the folder that receives the files. If it is empty, a folder dialog "
                        "opens when you export.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Check the data"),
            (
                GuideStep(
                    "export.bundle",
                    QT_TRANSLATE_NOOP("Guide", "Bundle summary"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Check the bundle before you export: the recordings and metrics included, the table "
                        "size and the outputs.",
                    ),
                ),
                GuideStep(
                    "export.preview",
                    QT_TRANSLATE_NOOP("Guide", "Export preview"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Check the first rows of the dataset. If the table is empty, press Generate preview "
                        "on the Dataset step first.",
                    ),
                ),
                GuideStep(
                    "export.distribution",
                    QT_TRANSLATE_NOOP("Guide", "Distribution"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Check the samples, mean, SD and range for the metric column you choose. Each bar is "
                        "a group or value range, so use the chart to spot an empty or odd group.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Save the export"),
            (
                GuideStep(
                    "export.provenance",
                    QT_TRANSLATE_NOOP("Guide", "Provenance file"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "This switch records the source versions, the algorithm and the mapping run. The "
                        "export writes this record either way, so turning the switch off does not change the "
                        "output yet.",
                    ),
                ),
                GuideStep(
                    "export.run",
                    QT_TRANSLATE_NOOP("Guide", "Export analysis dataset"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click Export analysis dataset to write the dataset to the save location as CSV. It "
                        "needs a materialized dataset; without one the page reports “Generate a dataset "
                        "before exporting.”",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Analysis complete"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Export is the last step of the flow. To change the dataset, press Back to Dataset in the "
            "header.",
        ),
    ),
)
