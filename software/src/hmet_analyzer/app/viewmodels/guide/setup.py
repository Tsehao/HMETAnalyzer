"""First-run setup tours: shown while required models or libraries are missing.

A fresh install has none of the third-party models and source libraries; each is
downloaded from Settings > Model checkpoints.  While any required one is missing,
SettingsViewModel sets guide_context() so these tours replace the Welcome tour
and give the Settings page a tour.  Once everything is in place the context is
cleared and the normal Welcome tour returns.
"""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

SETUP_WELCOME_KEY = "welcome.setup"
SETUP_SETTINGS_KEY = "settings.setup"

SETUP_WELCOME_GUIDE = PageGuide(
    page_key=SETUP_WELCOME_KEY,
    version=1,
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
                        "Click Settings. It opens on Model checkpoints, where every missing item "
                        "has a Download button.",
                    ),
                ),
                GuideStep(
                    None,
                    QT_TRANSLATE_NOOP("Guide", "Download and agree"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click Download on each item. A window like this one shows the source, "
                        "size, folder and license. Read it and click I agree to start.",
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
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Download the missing components"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "The items marked Missing are needed for analysis. Download each one here; "
            "this is needed only once per computer.",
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
                    "settings.modelDownload",
                    QT_TRANSLATE_NOOP("Guide", "Download the models"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click Download on each model marked Missing. One download runs at a time.",
                    ),
                ),
                GuideStep(
                    None,
                    QT_TRANSLATE_NOOP("Guide", "Read and agree"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Before a download starts, this window shows the source, size, folder and "
                        "license. Click I agree to start. Some licenses also ask you to tick a box.",
                    ),
                    illustration="consent",
                ),
                GuideStep(
                    "settings.libraryDownload",
                    QT_TRANSLATE_NOOP("Guide", "Download the libraries"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Do the same for each item under Third-party open-source libraries.",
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
