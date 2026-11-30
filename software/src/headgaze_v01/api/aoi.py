"""Public AOI type and constant surface for the app bridge and tests.

Re-exports the pure enums, dataclasses and constants the bridge needs for
mapping DTOs.  Bridge code imports these names from here instead of the Core
application modules.  AOI computation and file access go through
``HeadGazeEngine`` methods instead.
"""

from __future__ import annotations

from headgaze_v01.application.aoi.localization_service import (
    AoiLocalizationConfig,
    AoiLocalizationResult,
)
from headgaze_v01.application.aoi.library_service import PhotoReferenceAssetPayload
from headgaze_v01.application.aoi.mask_inspection import RleMaskGeometry
from headgaze_v01.application.aoi.models import (
    AoiPhotoBackend,
    AoiReferenceRole,
    AoiScopeMode,
    MaskSource,
    ReferenceSourceType,
)
from headgaze_v01.application.aoi.photo_asset_validation import PhotoAssetIntegrity
from headgaze_v01.application.aoi.trackers.cutie_runtime_options import CutieRuntimeOptions
from headgaze_v01.application.recording_resource_service import NATIVE_EVENTS_RESOURCE_ID
from headgaze_v01.events.vendor import VENDOR_EVENT_CONVERTER_VERSION

__all__ = [
    "AoiLocalizationConfig",
    "AoiLocalizationResult",
    "AoiPhotoBackend",
    "AoiReferenceRole",
    "AoiScopeMode",
    "CutieRuntimeOptions",
    "MaskSource",
    "NATIVE_EVENTS_RESOURCE_ID",
    "PhotoAssetIntegrity",
    "PhotoReferenceAssetPayload",
    "ReferenceSourceType",
    "RleMaskGeometry",
    "VENDOR_EVENT_CONVERTER_VERSION",
]
