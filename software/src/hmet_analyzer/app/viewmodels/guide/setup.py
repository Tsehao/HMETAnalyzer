"""First-run setup tours: shown while required models or libraries are missing.

A fresh install has none of the third-party models and source libraries; they
are downloaded from Settings > Model checkpoints, usually with one Batch
download.  While any required one is missing, SettingsViewModel sets
guide_context() so these tours replace the Welcome tour and give the Settings
page a tour.  Once everything is in place the context is cleared and the normal
Welcome tour returns.
"""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

SETUP_WELCOME_KEY = "welcome.setup"
SETUP_SETTINGS_KEY = "settings.setup"

SETUP_WELCOME_GUIDE = PageGuide(
    page_key=SETUP_WELCOME_KEY,
    version=2,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Download the components first"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Some models and libraries HMET needs are not on this computer yet. "
            "Download them in Settings before you create a project.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Get ready to analyse"),
            (
                GuideStep(
                    "welcome.settings",
                    QT_TRANSLATE_NOOP("Guide", "Open Settings"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click Settings. It opens on Model checkpoints, where Batch download "
                        "gets every missing item at once.",
                    ),
                ),
                GuideStep(
                    None,
                    QT_TRANSLATE_NOOP("Guide", "Download and agree"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click Batch download, tick the items you need or select all missing "
                        "items, then read the terms once, tick to confirm and start. Each item "
                        "can also be downloaded with its own Download button.",
                    ),
                    illustration="consent",
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Step one: downloads"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Do the downloads first. When every item is ready, this page shows the normal "
            "start tips and you can create a project.",
        ),
    ),
)

SETUP_SETTINGS_GUIDE = PageGuide(
    page_key=SETUP_SETTINGS_KEY,
    version=2,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Download the missing components"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "The items marked Missing are needed for analysis. Download them once per "
            "computer with Batch download.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Download"),
            (
                GuideStep(
                    "settings.downloadFolder",
                    QT_TRANSLATE_NOOP("Guide", "Download folder"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Files are saved here. Change the folder before you start if this disk "
                        "has little free space.",
                    ),
                ),
                GuideStep(
                    "settings.batchDownload",
                    QT_TRANSLATE_NOOP("Guide", "Batch download"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click Batch download, then tick the cards you need or select all missing "
                        "items. The selected items download one after another in a single batch.",
                    ),
                ),
                GuideStep(
                    None,
                    QT_TRANSLATE_NOOP("Guide", "Read and agree"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Read the terms once for the whole batch, tick the confirmations, then "
                        "click Agree and download. A single item can still be "
                        "downloaded with its own Download button.",
                    ),
                    illustration="consent",
                ),
                GuideStep(
                    None,
                    QT_TRANSLATE_NOOP("Guide", "Follow progress"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Follow progress from the task button at the top right. You can switch "
                        "pages, but keep HMET open until the batch ends.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Then create a project"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "When every item shows Ready, Linked or Default, these tips stop appearing. "
            "Go back to the Welcome page to create a project.",
        ),
    ),
)
