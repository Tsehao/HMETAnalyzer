from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

# The Overview page's Data management drawer (opened by "Manage data…" or a stage
# page's "Manage versions…"). Started through guide_context(), not a sidebar page.
DATA_MANAGER_GUIDE = PageGuide(
    page_key="overview.data_manager",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Manage this project's data"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Every time a step is run again, the earlier result is kept. This panel shows "
            "all of them for one recording, so you can remove the ones you no longer need.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Read the processing flow"),
            (
                GuideStep(
                    "dataManager.recording",
                    QT_TRANSLATE_NOOP("Guide", "Pick a recording"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Each recording has its own tree. Switch to another recording here.",
                    ),
                ),
                GuideStep(
                    "dataManager.tree",
                    QT_TRANSLATE_NOOP("Guide", "Processing flow"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Each row is one analysis step, from the recording at the top down to "
                        "statistics. A line joins a result to the result it was built from. "
                        "Click a card to highlight the path it came from.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Remove results"),
            (
                GuideStep(
                    "dataManager.delete",
                    QT_TRANSLATE_NOOP("Guide", "Delete a result"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click the trash button on a card, then click Confirm remove. If other "
                        "results were built from that card, you are asked first, because they "
                        "are removed with it.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Original files stay safe"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Deleted results go to the project's .trash folder. The original recording, the "
            "scene video and the eye tracker's own events are protected and cannot be deleted.",
        ),
    ),
)
