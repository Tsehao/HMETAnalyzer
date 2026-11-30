"""Review reference save and load.

Methods are moved verbatim from review_revision_service.py.  Mixed into
ReviewRevisionService; this module must not import the facade.
"""

from __future__ import annotations

import hashlib
from typing import Sequence
import numpy as np
from headgaze_v01.application.aoi.models import ReviewReference, ReviewSourceSnapshot
from headgaze_v01.application.aoi.rle import decode_mask
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.application.aoi.review_revision_parts._types import ReviewRevisionValidationError


class ReferenceMixin:
    """Review reference save and load."""

    def save_reference(
        self,
        source: ReviewSourceSnapshot,
        *,
        target_aoi_id: str,
        source_frame_index: int,
        mask_rle: str,
        frame_width: int,
        frame_height: int,
        source_method: str = "SAM2",
        model_name: str = "SAM2",
        model_version: str = "",
        checkpoint: str = "",
        prompt_points: Sequence[tuple[float, float]] = (),
        point_labels: Sequence[int] = (),
        scope_recording_ids: Sequence[str] = (),
    ) -> ReviewReference:
        """Persist an accepted Review-only SAM reference with source lineage.

        The reference is deliberately stored below ``derived/aoi/review`` and
        never passed through AOI Library's canonical-reference writer.  It is
        therefore safe to use for a later REBUILD draft without changing the
        project definition or the immutable automatic mapping.
        """
        target = str(target_aoi_id or "").strip()
        if not target:
            raise ReviewRevisionValidationError("accepted Review reference requires a target AOI")
        frame = int(source_frame_index)
        width = int(frame_width)
        height = int(frame_height)
        if frame < 0 or (source.total_frames and frame >= source.total_frames):
            raise ReviewRevisionValidationError("reference frame is outside the selected source")
        if width <= 0 or height <= 0:
            raise ReviewRevisionValidationError("reference frame dimensions must be positive")
        mask_text = str(mask_rle or "").strip()
        if not mask_text:
            raise ReviewRevisionValidationError("accepted Review reference requires a non-empty mask")
        try:
            decoded = decode_mask(mask_text)
        except (TypeError, ValueError, OverflowError) as error:
            raise ReviewRevisionValidationError("accepted Review reference has an invalid mask") from error
        if decoded.shape != (height, width) or not np.any(decoded > 0):
            raise ReviewRevisionValidationError("accepted Review reference mask dimensions or content are invalid")
        points = tuple((float(x), float(y)) for x, y in prompt_points)
        labels = tuple(int(label) for label in point_labels)
        if len(points) != len(labels):
            raise ReviewRevisionValidationError("reference prompt points and labels must have the same length")
        scope = tuple(dict.fromkeys(str(item).strip() for item in scope_recording_ids if str(item).strip()))
        if scope and source.recording_id not in scope:
            raise ReviewRevisionValidationError("reference scope excludes the selected recording")
        reference = ReviewReference(
            reference_id=f"REVIEW_REF_{new_ulid()}",
            target_aoi_id=target,
            source_project_id=source.project_id,
            source_recording_id=source.recording_id,
            source_frame_index=frame,
            source_video_sha256=source.video_sha256,
            frame_width=width,
            frame_height=height,
            mask_rle=mask_text,
            mask_sha256=hashlib.sha256(mask_text.encode("utf-8")).hexdigest(),
            source_method=str(source_method or "SAM2"),
            model_name=str(model_name or "SAM2"),
            model_version=str(model_version or ""),
            checkpoint=str(checkpoint or ""),
            prompt_points=points,
            point_labels=labels,
            scope_recording_ids=scope,
        )
        reference_path = (
            self._recording_dir(source.project_id, source.recording_id)
            / "derived"
            / "aoi"
            / "review"
            / "references"
            / f"{reference.reference_id}.json"
        )
        self._store.write_json_atomic(reference_path, reference)
        return reference

    def load_reference(
        self,
        project_id: str,
        recording_id: str,
        reference_id: str,
    ) -> ReviewReference:
        """Load one persisted accepted reference without guessing a source."""
        normalized = str(reference_id or "").strip()
        if not normalized or "/" in normalized or "\\" in normalized or ".." in normalized:
            raise ReviewRevisionValidationError("reference ID is invalid")
        path = (
            self._recording_dir(project_id, recording_id)
            / "derived"
            / "aoi"
            / "review"
            / "references"
            / f"{normalized}.json"
        )
        try:
            return self._store.read_json_model(path, ReviewReference)
        except Exception as error:
            raise ReviewRevisionValidationError(
                f"accepted Review reference '{normalized}' was not found"
            ) from error
