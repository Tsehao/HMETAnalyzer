"""Photo model adapter methods: status, training, preview, confirm and discard (Core photo_yolo)."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional, Sequence

from PySide6.QtCore import QT_TRANSLATE_NOOP

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.api.text import CoreText
from hmet_analyzer.application.core_text import translate_core
from hmet_analyzer.application.dto.aoi import (
    PhotoModelAoiView,
    PhotoModelPreviewAoiView,
    PhotoModelPreviewView,
    PhotoModelStatusView,
)
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.infrastructure.v01.aoi_adapter_parts._shared import logger
from hmet_analyzer.infrastructure.v01.cancellation_adapter import to_v01_cancellation_token
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


def _progress_sink(
    progress: Optional[Callable[[int, int, str], None]],
) -> Optional[Callable[[int, int, Any], None]]:
    """Translate Core stage text before the application sees it."""
    if progress is None:
        return None

    def _report(completed: int, total: int, stage: Any) -> None:
        progress(int(completed), int(total), str(translate_core(stage)))

    return _report


def _preview_view(payload: Mapping[str, Any] | None) -> Optional[PhotoModelPreviewView]:
    """Convert a Core preview dict; a damaged or missing preview becomes None (logged)."""
    if not payload:
        return None
    try:
        return PhotoModelPreviewView(
            recording_id=str(payload["recording_id"]),
            frames_checked=int(payload["frames_checked"]),
            aois=tuple(
                PhotoModelPreviewAoiView(
                    aoi_id=str(item["aoi_id"]),
                    name=str(item["name"]),
                    color_hex=str(item["color"]),
                    found=int(item["found"]),
                )
                for item in payload.get("aois") or ()
            ),
            image_paths=tuple(str(item["file"]) for item in payload.get("images") or ()),
        )
    except (KeyError, TypeError, ValueError) as error:
        logger.warning("photo_model_preview_unreadable: %s", error)
        return None


def _status_view(project_id: str, payload: Mapping[str, Any]) -> PhotoModelStatusView:
    aois = tuple(
        PhotoModelAoiView(
            aoi_id=str(item["aoi_id"]),
            name=str(item["name"]),
            photo_count=int(item["photo_count"]),
            state=str(item["state"]),
        )
        for item in payload.get("aois") or ()
    )
    active = payload.get("active_revision_id")
    pending = payload.get("pending_revision_id")
    return PhotoModelStatusView(
        project_id=str(project_id),
        state=str(payload["state"]),
        aois=aois,
        active_revision_id=str(active) if active else None,
        pending_revision_id=str(pending) if pending else None,
        photo_count=int(payload.get("photo_count") or 0),
        estimated_seconds_min=int(payload.get("estimated_seconds_min") or 0),
        estimated_seconds_max=int(payload.get("estimated_seconds_max") or 0),
        preview=_preview_view(payload.get("pending_preview")),
    )


class PhotoModelMixin:
    """Photo model methods of the AOI port."""

    def get_photo_model_status(
        self,
        project_id: str,
        aoi_ids: Optional[Sequence[str]] = None,
    ) -> PhotoModelStatusView:
        try:
            payload = self._engine.get_photo_model_status(
                project_id,
                aoi_ids=None if aoi_ids is None else [str(value) for value in aoi_ids],
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        return _status_view(project_id, payload)

    def train_photo_model(
        self,
        project_id: str,
        *,
        assume_no_overlap: bool,
        progress: Optional[Callable[[int, int, str], None]] = None,
        cancellation: Optional[CancellationPort] = None,
    ) -> str:
        try:
            manifest = self._engine.train_photo_model(
                project_id,
                assume_no_overlap=bool(assume_no_overlap),
                progress_callback=_progress_sink(progress),
                cancellation=to_v01_cancellation_token(cancellation),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        return str(manifest["revision_id"])

    def build_photo_model_preview(
        self,
        project_id: str,
        revision_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        progress: Optional[Callable[[int, int, str], None]] = None,
        cancellation: Optional[CancellationPort] = None,
    ) -> PhotoModelPreviewView:
        try:
            token = to_v01_cancellation_token(cancellation)
            report = _progress_sink(progress)
            # Same event-run rule as run_composite_mapping for a call without a prepared scope or event run.
            event_run_id = None
            if self._is_original_scene_scope(analysis_source_id, None) and not self._is_concrete_event_run_id(None):
                event_run_id = self._resolve_default_mapping_event_run(
                    project_id,
                    recording_id,
                    None,
                    progress=report,
                    cancellation=token,
                )
            payload = self._engine.build_photo_model_preview(
                project_id,
                revision_id,
                recording_id,
                analysis_source_id=analysis_source_id,
                event_run_id=event_run_id,
                progress_callback=report,
                cancellation=token,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        preview = _preview_view(payload)
        if preview is None:
            raise map_v01_error(
                HeadGazeError(
                    ErrorCode.INTERNAL_ERROR,
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The preview could not be read after it was built.")),
                )
            )
        return preview

    def confirm_photo_model(self, project_id: str, revision_id: str) -> None:
        try:
            self._engine.confirm_photo_model(project_id, revision_id)
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def discard_photo_model(self, project_id: str, revision_id: str) -> None:
        try:
            self._engine.discard_photo_model(project_id, revision_id)
        except HeadGazeError as err:
            raise map_v01_error(err) from err
