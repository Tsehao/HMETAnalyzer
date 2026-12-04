"""Page onboarding tours, keyed by shell page key (``ShellController.currentKey``)."""

from __future__ import annotations

from hmet_analyzer.app.viewmodels.guide.aoi_define import AOI_DEFINE_GUIDE
from hmet_analyzer.app.viewmodels.guide.aoi_review import AOI_REVIEW_GUIDE
from hmet_analyzer.app.viewmodels.guide.epoch_labels import EPOCH_LABELS_GUIDE
from hmet_analyzer.app.viewmodels.guide.epoch_review import EPOCH_REVIEW_GUIDE
from hmet_analyzer.app.viewmodels.guide.events import EVENTS_GUIDE
from hmet_analyzer.app.viewmodels.guide.export import EXPORT_GUIDE
from hmet_analyzer.app.viewmodels.guide.gps_epoch import GPS_EPOCH_GUIDE
from hmet_analyzer.app.viewmodels.guide.import_page import IMPORT_GUIDE
from hmet_analyzer.app.viewmodels.guide.model import (
    GUIDE_TR_CONTEXT,
    FlatGuideStep,
    GuideStage,
    GuideStep,
    PageGuide,
)
from hmet_analyzer.app.viewmodels.guide.data_manager import DATA_MANAGER_GUIDE
from hmet_analyzer.app.viewmodels.guide.overview import OVERVIEW_GUIDE
from hmet_analyzer.app.viewmodels.guide.recordings import RECORDINGS_GUIDE
from hmet_analyzer.app.viewmodels.guide.run_monitor import RUN_MONITOR_GUIDE
from hmet_analyzer.app.viewmodels.guide.setup import SETUP_SETTINGS_GUIDE, SETUP_WELCOME_GUIDE
from hmet_analyzer.app.viewmodels.guide.statistics import STATISTICS_GUIDE
from hmet_analyzer.app.viewmodels.guide.statistics_steps import (
    STATISTICS_CONDITIONS_GUIDE,
    STATISTICS_DATASET_GUIDE,
)
from hmet_analyzer.app.viewmodels.guide.sync import SYNC_GUIDE
from hmet_analyzer.app.viewmodels.guide.welcome import WELCOME_GUIDE

GUIDES: dict[str, PageGuide] = {
    guide.page_key: guide
    for guide in (
        WELCOME_GUIDE,
        SETUP_WELCOME_GUIDE,
        SETUP_SETTINGS_GUIDE,
        OVERVIEW_GUIDE,
        DATA_MANAGER_GUIDE,
        RECORDINGS_GUIDE,
        IMPORT_GUIDE,
        EVENTS_GUIDE,
        SYNC_GUIDE,
        AOI_DEFINE_GUIDE,
        AOI_REVIEW_GUIDE,
        EPOCH_LABELS_GUIDE,
        GPS_EPOCH_GUIDE,
        EPOCH_REVIEW_GUIDE,
        RUN_MONITOR_GUIDE,
        STATISTICS_GUIDE,
        STATISTICS_CONDITIONS_GUIDE,
        STATISTICS_DATASET_GUIDE,
        EXPORT_GUIDE,
    )
}

__all__ = [
    "GUIDES",
    "GUIDE_TR_CONTEXT",
    "FlatGuideStep",
    "GuideStage",
    "GuideStep",
    "PageGuide",
]
