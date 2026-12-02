"""V01 Adapter implementation for AOIPort."""

from __future__ import annotations

import logging
import hashlib
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence
import numpy as np

from headgaze_v01.api.engine import HeadGazeEngine
from headgaze_v01.api.contracts import (
    ListEventRunsRequest,
    StartDetectionRequest,
    ResolveAnalysisSourceRequest,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.api.aoi import (
    NATIVE_EVENTS_RESOURCE_ID,
    VENDOR_EVENT_CONVERTER_VERSION,
    AoiLocalizationConfig,
    AoiLocalizationResult,
    AoiPhotoBackend,
    AoiReferenceRole,
    AoiScopeMode,
    CutieRuntimeOptions,
    MaskSource,
    PhotoAssetIntegrity,
    PhotoReferenceAssetPayload,
    ReferenceSourceType,
)
from headgaze_v01.api import aoi_assets as reference_assets
from hmet_analyzer.application.aoi_photo_service import decode_photo_file
from hmet_analyzer.application.dto.aoi import (
    AoiAnchorView,
    AoiCandidateView,
    AoiCompositeFixationView,
    AoiCompositePreflightView,
    AoiCompositeRunView,
    AoiDefinitionView,
    AoiPhotoAssetView,
    AoiPhotoReferenceSetView,
    AoiPhotoSaveRequest,
    AoiSemanticBindingView,
    AoiSemanticSaveRequest,
    AoiMappingReadinessView,
    AoiWeightedMappingV3PreflightView,
    AoiLocalizationBatchView,
    AoiLocalizationCandidateView,
    AoiLocalizationResultView,
    AoiMaskRevisionView,
    AoiRecordingOverrideView,
    AoiResolvedReferenceView,
    AoiReferenceView,
    AoiReviewView,
    AoiSegmentedMaskView,
    AoiVariantView,
    MaskSourceView,
    PretrainedYoloModelView,
    RecordingAoiStatusView,
    TrackingRunView,
    TrackerCapabilityView,
    TrackingPreflightView,
    TrackingReadinessView,
)
from hmet_analyzer.application.dto.common import CapabilityState
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.aoi_port import AOIPort
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.infrastructure.v01.cancellation_adapter import (
    to_v01_cancellation_token,
)
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from hmet_analyzer.infrastructure.v01.sync_preview_adapter import V01SyncPreviewAdapter


# Mixin groups composing the adapter; see aoi_adapter_parts/.
from hmet_analyzer.infrastructure.v01.aoi_adapter_parts.view_conversion import ViewConversionMixin
from hmet_analyzer.infrastructure.v01.aoi_adapter_parts.library import LibraryMixin
from hmet_analyzer.infrastructure.v01.aoi_adapter_parts.photo_aoi import PhotoAoiMixin
from hmet_analyzer.infrastructure.v01.aoi_adapter_parts.photo_model import PhotoModelMixin
from hmet_analyzer.infrastructure.v01.aoi_adapter_parts.sam_segmentation import SamSegmentationMixin
from hmet_analyzer.infrastructure.v01.aoi_adapter_parts.aoi_edit_anchors import AoiEditAnchorMixin
from hmet_analyzer.infrastructure.v01.aoi_adapter_parts.localization import LocalizationMixin
from hmet_analyzer.infrastructure.v01.aoi_adapter_parts.mapping_readiness import MappingReadinessMixin
from hmet_analyzer.infrastructure.v01.aoi_adapter_parts.tracking_review import TrackingReviewMixin

logger = logging.getLogger(__name__)



class V01AOIAdapter(
    ViewConversionMixin,
    LibraryMixin,
    PhotoAoiMixin,
    PhotoModelMixin,
    SamSegmentationMixin,
    AoiEditAnchorMixin,
    LocalizationMixin,
    MappingReadinessMixin,
    TrackingReviewMixin,
    AOIPort,
):
    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine
        self._sync_preview = V01SyncPreviewAdapter(engine)

    @property
    def capability(self) -> CapabilityState:
        return CapabilityState.REAL
