"""Rules of the photo-model check before a mapping run. No Qt here, so the rules can be tested alone.

The ViewModel uses these functions to decide which AOIs need the photo model, which dialog phase
to show for a status, and what the training dialog says (estimate, skip option, reason).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

PHOTO_YOLO_BACKEND = "CUSTOM_YOLO_SEG"

REASON_NEVER = "never"
REASON_PHOTOS_CHANGED = "photos_changed"
REASON_NEW_AOIS = "new_aois"

# What produced a status. Mapping may start only after a Run/Retry check or a confirm that reports READY.
REASON_RUN = "run"
REASON_CONFIRMED = "confirmed"
REASON_TRAINED = "trained"
REASON_PREVIEWED = "previewed"
REASON_CANCELLED = "cancelled"
REASON_FAILED = "failed"
REASON_DISCARDED = "discarded"
MAPPING_REASONS = frozenset({REASON_RUN, REASON_CONFIRMED})


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _backend_of(variant: Any) -> str:
    photo_set = _attr(variant, "photo_reference_set")
    if photo_set is None:
        return ""
    backend = _attr(photo_set, "backend", "")
    return str(getattr(backend, "value", backend) or "")


def is_photo_yolo_aoi(aoi: Any) -> bool:
    """True when an active variant of the AOI uses the photo-trained model."""
    return any(
        _attr(variant, "active", True) and _backend_of(variant) == PHOTO_YOLO_BACKEND
        for variant in tuple(_attr(aoi, "variants", ()) or ())
    )


def photo_count_of(aoi: Any) -> int:
    """Photos behind the model variant of the AOI: its reference ids, else the recorded training count."""
    for variant in tuple(_attr(aoi, "variants", ()) or ()):
        if not _attr(variant, "active", True) or _backend_of(variant) != PHOTO_YOLO_BACKEND:
            continue
        photo_set = _attr(variant, "photo_reference_set")
        reference_ids = tuple(_attr(photo_set, "reference_ids", ()) or ())
        return len(reference_ids) or int(_attr(photo_set, "training_image_count", 0) or 0)
    return 0


def variant_covers_recording(variant: Any, recording_id: str) -> bool:
    """Same rule as AoiController: an active variant covers ALL recordings or the listed ones."""
    if not _attr(variant, "active", True):
        return False
    scope_mode = str(_attr(variant, "scope_mode", "ALL") or "ALL").upper()
    if scope_mode in ("ALL", "ALL_RECORDINGS"):
        return True
    recording_ids = {
        str(value).strip() for value in (_attr(variant, "recording_ids", ()) or ()) if str(value).strip()
    }
    canonical = str(_attr(variant, "canonical_recording_id", "") or "").strip()
    if canonical:
        recording_ids.add(canonical)
    for override in _attr(variant, "overrides", ()) or ():
        override_recording = str(_attr(override, "recording_id", "") or "").strip()
        if _attr(override, "active", True) and override_recording:
            recording_ids.add(override_recording)
    return recording_id in recording_ids


def aoi_applies_to_checked(aoi: Any, checked_ids: Iterable[str]) -> bool:
    """True when the enabled AOI covers at least one checked recording."""
    if not _attr(aoi, "enabled", True):
        return False
    checked = tuple(checked_ids)
    variants = tuple(_attr(aoi, "variants", ()) or ())
    if not variants:
        return bool(checked)
    return any(variant_covers_recording(variant, rec) for variant in variants for rec in checked)


def photo_yolo_scope(aois: Iterable[Any], checked_ids: Iterable[str]) -> tuple[str, ...]:
    """Ids of the photo-model AOIs that apply to a checked recording, sorted."""
    checked = tuple(checked_ids)
    return tuple(
        sorted(
            str(_attr(aoi, "aoi_id", "") or "")
            for aoi in aois
            if is_photo_yolo_aoi(aoi) and aoi_applies_to_checked(aoi, checked)
        )
    )


def preview_recording_id(aois: Iterable[Any], checked_ids_in_order: Iterable[str], scope_ids: Iterable[str]) -> str:
    """The first checked recording (in page order) to which a photo-model AOI in scope applies."""
    scope = set(scope_ids)
    aoi_list = tuple(aois)
    for rec in checked_ids_in_order:
        for aoi in aoi_list:
            if str(_attr(aoi, "aoi_id", "") or "") in scope and aoi_applies_to_checked(aoi, (rec,)):
                return rec
    return ""


def training_reason(states: Iterable[str]) -> str:
    """Why training is needed: photos changed, some AOIs are new, or the model was never trained."""
    values = tuple(states)
    if "STALE" in values:
        return REASON_PHOTOS_CHANGED
    if "READY" in values:
        return REASON_NEW_AOIS
    return REASON_NEVER


def whole_minutes(seconds: int) -> int:
    """Seconds as whole minutes, never less than 1."""
    return max(1, (int(seconds) + 30) // 60)


def skip_is_offered(aois: Iterable[Any], checked_ids: Iterable[str], ready_photo_ids: Iterable[str]) -> bool:
    """Skipping needs another AOI that can run: a ready photo-model AOI or a non-photo AOI."""
    checked = tuple(checked_ids)
    ready = set(ready_photo_ids)
    for aoi in aois:
        aoi_id = str(_attr(aoi, "aoi_id", "") or "")
        if is_photo_yolo_aoi(aoi):
            if aoi_id in ready:
                return True
            continue
        if aoi_applies_to_checked(aoi, checked):
            return True
    return False
