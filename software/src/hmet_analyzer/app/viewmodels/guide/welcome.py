"""Onboarding tour for the Welcome page (project entry, shown without the sidebar)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

WELCOME_GUIDE = PageGuide(
    page_key="welcome",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Start or open a project"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Every recording and analysis result is kept in a project folder. "
            "Create a new project or open an existing one to begin.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Start a project"),
            (
                GuideStep(
                    "welcome.newProject",
                    QT_TRANSLATE_NOOP("Guide", "New project"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Creates a project. Set the project name, device type, data source folder "
                        "and analysis folder. The raw recordings are referenced, not copied.",
                    ),
                    "bottom",
                ),
                GuideStep(
                    "welcome.openProject",
                    QT_TRANSLATE_NOOP("Guide", "Open project"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Opens a project folder you already have. A folder picker appears; "
                        "choose the project folder.",
                    ),
                ),
                GuideStep(
                    "welcome.recent",
                    QT_TRANSLATE_NOOP("Guide", "Recent projects"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "The last three projects you opened. Click one to open it straight away.",
                    ),
                ),
                GuideStep(
                    "welcome.settings",
                    QT_TRANSLATE_NOOP("Guide", "Settings"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Before you start, check Interface language, New-project default location "
                        "and External video search basenames.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: Import"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Once a project is open, go to Import in the sidebar to bring in the raw recordings.",
        ),
    ),
)
