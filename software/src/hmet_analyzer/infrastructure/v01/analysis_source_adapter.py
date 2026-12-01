"""Adapter for the V01 post-Sync analysis-source contract."""

from __future__ import annotations

from headgaze_v01.api.contracts import (
    GetAnalysisSourceRequest,
    ListAnalysisSourcesRequest,
    ResolveAnalysisSourceRequest,
    SetActiveAnalysisSourceRequest,
)
from headgaze_v01.api.errors import HeadGazeError

from hmet_analyzer.application.dto.analysis_source import (
    AnalysisSourceSelectionView,
    AnalysisSourceView,
)
from hmet_analyzer.application.dto.sync_preview import SceneVideoDescriptorView
from hmet_analyzer.application.ports.analysis_source_port import AnalysisSourcePort
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from hmet_analyzer.application.core_text import translate_core


class V01AnalysisSourceAdapter(AnalysisSourcePort):
    """Keep source path/catalog semantics inside the V01 adapter boundary."""

    def __init__(self, engine) -> None:
        self._engine = engine
        self._active_sources: dict[tuple[str, str], str] = {}

    @staticmethod
    def _view(item) -> AnalysisSourceView:
        # ``artifact_paths`` and manifest paths remain backend-only.  A stable
        # opaque artifact reference can be added later without exposing paths
        # to widgets; video_path is retained only for the existing decoder
        # contract and is never read by this adapter itself.
        artifact_ref = str(item.transfer_run_id or item.source_id)
        return AnalysisSourceView(
            project_id=item.project_id,
            recording_id=item.recording_id,
            source_id=item.source_id,
            kind=item.kind,
            display_name=translate_core(item.display_name),
            status=item.status,
            available=item.available,
            unavailable_reason=translate_core(item.unavailable_reason),
            video_path=item.video_path,
            video_file_name=item.video_file_name,
            video_sha256=item.video_sha256,
            width_px=item.width_px,
            height_px=item.height_px,
            duration_us=item.duration_us,
            fps=item.fps,
            total_frames=item.total_frames,
            frame_index_base=item.frame_index_base,
            coordinate_space=item.coordinate_space,
            gaze_capabilities=tuple(item.gaze_capabilities),
            event_capabilities=tuple(item.event_capabilities),
            transfer_run_id=item.transfer_run_id,
            event_run_id=item.event_run_id,
            alignment_id=item.alignment_id,
            event_projection_id=item.event_projection_id,
            manifest_sha256=item.manifest_sha256,
            artifact_ref=artifact_ref,
            created_at_utc=item.created_at_utc,
            provenance=dict(item.provenance),
            selected=item.selected,
            video_identity_key=getattr(item, "video_identity_key", None),
            full_source_id=getattr(item, "full_source_id", None),
            selectable=bool(getattr(item, "selectable", True)),
        )

    @staticmethod
    def _replacement_id(item) -> str | None:
        """Full source that replaces ``item`` in the menus, if any."""

        if getattr(item, "selectable", True):
            return None
        return getattr(item, "full_source_id", None)

    def list_sources(self, project_id: str, recording_id: str | None = None):
        try:
            response = self._engine.list_analysis_sources(
                ListAnalysisSourcesRequest(project_id=project_id, recording_id=recording_id)
            )
            # A replaced source stays listed only while a page still shows it;
            # the next load switches that page to the full source.
            return tuple(
                self._view(item)
                for item in response.sources
                if self._replacement_id(item) is None
                or self._active_sources.get((item.project_id, item.recording_id))
                == item.source_id
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def get_source(self, project_id: str, recording_id: str, source_id: str):
        try:
            return self._view(
                self._engine.get_analysis_source(
                    GetAnalysisSourceRequest(
                        project_id=project_id,
                        recording_id=recording_id,
                        source_id=source_id,
                    )
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def resolve_source(self, project_id: str, recording_id: str, source_id: str | None = None):
        if source_id is None:
            source_id = self._active_sources.get((project_id, recording_id))
        try:
            return self._view(
                self._engine.resolve_analysis_source(
                    ResolveAnalysisSourceRequest(
                        project_id=project_id,
                        recording_id=recording_id,
                        source_id=source_id,
                    )
                )
            )
        except HeadGazeError as error:
            if source_id and (str(source_id).startswith("sync:") or "sync" in str(source_id).lower()):
                try:
                    from headgaze_v01.api.contracts import GetSyncVideoPairRequest
                    from datetime import datetime, timezone
                    pair = self._engine.get_sync_video_pair(
                        GetSyncVideoPairRequest(project_id=project_id, recording_id=recording_id)
                    )
                    if pair.action is not None and pair.action.video_available:
                        action = pair.action
                        return AnalysisSourceView(
                            project_id=action.project_id,
                            recording_id=action.recording_id,
                            source_id=source_id,
                            kind="synced_external",
                            display_name=action.display_label,
                            status="SYNC_PENDING",
                            available=True,
                            unavailable_reason=None,
                            video_path=action.local_video_path,
                            video_file_name=action.file_name,
                            video_sha256=action.video_sha256,
                            width_px=action.width_px,
                            height_px=action.height_px,
                            duration_us=action.duration_us,
                            fps=action.fps,
                            total_frames=action.total_frames,
                            frame_index_base=action.frame_index_base,
                            coordinate_space=f"{action.width_px}x{action.height_px}",
                            gaze_capabilities=(),
                            event_capabilities=(),
                            transfer_run_id=None,
                            event_run_id=None,
                            alignment_id=None,
                            event_projection_id=None,
                            manifest_sha256=None,
                            artifact_ref=source_id,
                            created_at_utc=datetime.now(timezone.utc).isoformat(),
                            provenance={},
                            selected=True,
                        )
                except Exception:
                    pass
            raise map_v01_error(error) from error

    def set_active_source(self, project_id: str, recording_id: str, source_id: str):
        self._active_sources[(project_id, recording_id)] = source_id
        try:
            item = self._engine.set_active_analysis_source(
                SetActiveAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=source_id,
                )
            )
            # Core may save the full source in place of the requested one.
            self._active_sources[(project_id, recording_id)] = item.active_source_id
            return AnalysisSourceSelectionView(
                project_id=item.project_id,
                recording_id=item.recording_id,
                active_source_id=item.active_source_id,
                source_kind=item.source_kind,
                source_status=item.source_status,
                updated_at_utc=item.updated_at_utc,
            )
        except HeadGazeError as error:
            if source_id and (str(source_id).startswith("sync:") or "sync" in str(source_id).lower()):
                try:
                    from headgaze_v01.api.contracts import GetSyncVideoPairRequest
                    from datetime import datetime, timezone
                    pair = self._engine.get_sync_video_pair(
                        GetSyncVideoPairRequest(project_id=project_id, recording_id=recording_id)
                    )
                    if pair.action is not None and pair.action.video_available:
                        return AnalysisSourceSelectionView(
                            project_id=project_id,
                            recording_id=recording_id,
                            active_source_id=source_id,
                            source_kind="synced_external",
                            source_status="SYNC_PENDING",
                            updated_at_utc=datetime.now(timezone.utc).isoformat(),
                        )
                except Exception:
                    pass
            raise map_v01_error(error) from error

    def get_default_source_id(self, project_id: str, recording_id: str) -> str:
        sources = self.list_sources(project_id, recording_id)
        selected = next((s for s in sources if getattr(s, "selected", False)), None)
        if selected is not None:
            return selected.source_id
        synced = next(
            (
                s
                for s in sources
                if getattr(s, "kind", "") == "synced_external" and getattr(s, "available", False)
            ),
            None,
        )
        if synced is not None:
            return synced.source_id
        return "original_scene"

    def get_video_descriptor(
        self, project_id: str, recording_id: str, source_id: str | None = None
    ) -> SceneVideoDescriptorView:
        """Return a decoder descriptor for the explicitly resolved source.

        The descriptor is still produced by the adapter boundary.  Widgets
        and controllers never inspect a manifest or CSV themselves.
        """
        if source_id is None:
            source_id = self._active_sources.get((project_id, recording_id))
            if source_id is None:
                source_id = self.get_default_source_id(project_id, recording_id)
                self._active_sources[(project_id, recording_id)] = source_id
        try:
            source = self._engine.resolve_analysis_source(
                ResolveAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=source_id,
                )
            )
            replacement_id = self._replacement_id(source)
            if replacement_id:
                # Same video and frames; only the full source is offered now.
                source = self._engine.resolve_analysis_source(
                    ResolveAnalysisSourceRequest(
                        project_id=project_id,
                        recording_id=recording_id,
                        source_id=replacement_id,
                    )
                )
                if self._active_sources.get((project_id, recording_id)) == source_id:
                    self._active_sources[(project_id, recording_id)] = replacement_id
            return SceneVideoDescriptorView(
                project_id=source.project_id,
                recording_id=source.recording_id,
                display_label=source.display_name,
                local_video_path=source.video_path,
                file_name=source.video_file_name,
                width_px=source.width_px,
                height_px=source.height_px,
                duration_us=source.duration_us,
                fps=source.fps,
                total_frames=source.total_frames,
                frame_index_base=source.frame_index_base,
                video_sha256=source.video_sha256,
                video_available=source.available,
                unavailable_reason=translate_core(source.unavailable_reason),
                frame_count_source="analysis_source_manifest" if source.total_frames > 0 else None,
                frame_count_exact=source.total_frames > 0,
                video_fingerprint_source=(
                    "analysis_source_manifest"
                    if (source.video_sha256 and len(source.video_sha256) == 64)
                    else None
                ),
                video_fingerprint_reliable=bool(
                    source.video_sha256 and len(source.video_sha256) == 64
                ),
                analysis_source_id=source.source_id,
                analysis_source_kind=source.kind,
                transfer_run_id=source.transfer_run_id,
                event_run_id=source.event_run_id,
                alignment_id=source.alignment_id,
                event_projection_id=source.event_projection_id,
            )
        except HeadGazeError as error:
            if source_id and (str(source_id).startswith("sync:") or "sync" in str(source_id).lower()):
                try:
                    from headgaze_v01.api.contracts import GetSyncVideoPairRequest
                    pair = self._engine.get_sync_video_pair(
                        GetSyncVideoPairRequest(project_id=project_id, recording_id=recording_id)
                    )
                    if pair.action is not None and pair.action.video_available:
                        action = pair.action
                        return SceneVideoDescriptorView(
                            project_id=action.project_id,
                            recording_id=action.recording_id,
                            display_label=action.display_label,
                            local_video_path=action.local_video_path,
                            file_name=action.file_name,
                            width_px=action.width_px,
                            height_px=action.height_px,
                            duration_us=action.duration_us,
                            fps=action.fps,
                            total_frames=action.total_frames,
                            frame_index_base=action.frame_index_base,
                            video_sha256=action.video_sha256,
                            video_available=action.video_available,
                            unavailable_reason=None,
                            frame_count_source=action.frame_count_source,
                            frame_count_exact=action.frame_count_exact,
                            video_fingerprint_source=action.video_fingerprint_source,
                            video_fingerprint_reliable=action.video_fingerprint_reliable,
                            analysis_source_id=source_id,
                            analysis_source_kind="synced_external",
                        )
                except Exception:
                    pass
            raise map_v01_error(error) from error

    def fixation_transfer_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ):
        return self._engine.fixation_transfer_rows(
            project_id,
            recording_id,
            source_id,
            start_frame_index=start_frame_index,
            frame_count=frame_count,
        )

    def gaze_transfer_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ):
        if hasattr(self._engine, "gaze_transfer_rows"):
            return self._engine.gaze_transfer_rows(
                project_id,
                recording_id,
                source_id,
                start_frame_index=start_frame_index,
                frame_count=frame_count,
            )
        return ()

    def gaze_transfer_display_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ):
        if hasattr(self._engine, "gaze_transfer_display_rows"):
            return self._engine.gaze_transfer_display_rows(
                project_id,
                recording_id,
                source_id,
                start_frame_index=start_frame_index,
                frame_count=frame_count,
            )
        return self.gaze_transfer_rows(
            project_id,
            recording_id,
            source_id,
            start_frame_index=start_frame_index,
            frame_count=frame_count,
        )

    def event_time_projection_rows(self, project_id: str, recording_id: str, source_id: str):
        return self._engine.event_time_projection_rows(
            project_id, recording_id, source_id
        )
