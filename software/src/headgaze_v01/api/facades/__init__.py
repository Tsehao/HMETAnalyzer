"""Per-domain mixin classes composed into ``HeadGazeEngine``."""

from headgaze_v01.api.facades.composite import CompositeFacade
from headgaze_v01.api.facades.projects import ProjectFacade
from headgaze_v01.api.facades.data import DataFacade
from headgaze_v01.api.facades.statistics import StatisticsFacade
from headgaze_v01.api.facades.preprocessing_events import PreprocessingEventsFacade
from headgaze_v01.api.facades.sync import SyncFacade
from headgaze_v01.api.facades.aoi import AoiFacade
from headgaze_v01.api.facades.aoi_library import AoiLibraryFacade
from headgaze_v01.api.facades.aoi_tracking import AoiTrackingFacade
from headgaze_v01.api.facades.review import ReviewFacade
from headgaze_v01.api.facades.sources import SourcesFacade
from headgaze_v01.api.facades.epochs import EpochFacade
from headgaze_v01.api.facades.paths import PathsFacade
from headgaze_v01.api.facades.mapping_versions import MappingVersionsFacade
from headgaze_v01.api.facades.review_workflow import ReviewWorkflowFacade

__all__ = [
    "CompositeFacade",
    "ProjectFacade",
    "DataFacade",
    "StatisticsFacade",
    "PreprocessingEventsFacade",
    "SyncFacade",
    "AoiFacade",
    "AoiLibraryFacade",
    "AoiTrackingFacade",
    "ReviewFacade",
    "SourcesFacade",
    "EpochFacade",
    "PathsFacade",
    "MappingVersionsFacade",
    "ReviewWorkflowFacade",
]
