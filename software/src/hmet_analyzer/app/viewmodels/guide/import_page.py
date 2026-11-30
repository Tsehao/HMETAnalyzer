"""Onboarding tour for the Import page (source, validation, import)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

IMPORT_GUIDE = PageGuide(
    page_key="import",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Import the raw export"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Bring the device's raw export folder into this project as standard recording packages. "
            "Work through the three stages in order.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Choose the source"),
            (
                GuideStep(
                    "import.adapter",
                    QT_TRANSLATE_NOOP("Guide", "Device adapter"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Pick the device that recorded the data (Sol Glasses, AIS Glasses, or MindLink), "
                        "or choose Auto-detect to identify the export format automatically.",
                    ),
                ),
                GuideStep(
                    "import.source",
                    QT_TRANSLATE_NOOP("Guide", "Source folder"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Type the path, click Browse…, or drop the raw export folder onto the box below.",
                    ),
                ),
                GuideStep(
                    "import.inspect",
                    QT_TRANSLATE_NOOP("Guide", "Inspect Source Data"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Checks the folder with the chosen adapter without importing it. "
                        "It is enabled once a source folder is set.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Validate"),
            (
                GuideStep(
                    "import.checklist",
                    QT_TRANSLATE_NOOP("Guide", "Validation checklist"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Each check is marked passed, failed or pending. Start Import stays disabled "
                        "until the folder matches the adapter with no blocking issues.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Import"),
            (
                GuideStep(
                    "import.start",
                    QT_TRANSLATE_NOOP("Guide", "Start Import"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Imports the folder into this project. Cancel stops a running import, "
                        "and Retry appears after a failed one.",
                    ),
                ),
                GuideStep(
                    "import.progress",
                    QT_TRANSLATE_NOOP("Guide", "Progress"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Shows the current stage and percentage. The same task is listed under "
                        "Tasks in the top bar.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: Recordings"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "When the import finishes, check the new recordings on the Recordings page, "
            "then move on to Events.",
        ),
    ),
)
