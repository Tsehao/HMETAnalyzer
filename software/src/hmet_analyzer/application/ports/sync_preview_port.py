from __future__ import annotations

from typing import Any, Protocol

from hmet_analyzer.application.dto.analysis import EventRunDetailView
from hmet_analyzer.application.dto.sync_preview import (
    AlignmentResultView,
    EventSourceOptionView,
    ExternalAnalysisSourceDescriptorView,
    FrameOverlayWindowView,
    GazeTransferRequestView,
    GazeTransferResultView,
    GazeTransferSampleView,
    RecordingVideoChoiceView,
    SceneVideoDescriptorView,
    SyncAlignmentRequestView,
    SyncPreviewSettingsView,
    SyncVideoPairView,
    SourceIdentityVerificationView,
)
from hmet_analyzer.application.dto.common import ProgressSink
from hmet_analyzer.application.ports.cancellation_port import CancellationPort



class SyncPreviewPort(Protocol):
    def verify_source_identity(
        self,
        project_id: str,
        recording_id: str,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> SourceIdentityVerificationView: ...

    def list_recording_choices(self, project_id: str) -> list[RecordingVideoChoiceView]: ...

    def get_scene_video(self, project_id: str, recording_id: str) -> SceneVideoDescriptorView: ...

    def list_completed_event_runs(self, project_id: str, recording_id: str) -> list[EventRunDetailView]: ...

    def list_event_sources(self, project_id: str, recording_id: str) -> list[EventSourceOptionView]: ...

    def get_overlay_window(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str | None,
        start_frame_index: int,
        frame_count: int,
    ) -> FrameOverlayWindowView: ...

    def get_settings(self, project_id: str, recording_id: str) -> SyncPreviewSettingsView: ...

    def save_settings(
        self,
        project_id: str,
        recording_id: str,
        settings: SyncPreviewSettingsView,
    ) -> SyncPreviewSettingsView: ...

    def get_video_pair(self, project_id: str, recording_id: str) -> SyncVideoPairView: ...

    def link_external_video(self, project_id: str, recording_id: str, video_path: str) -> str: ...

    def unlink_external_video(self, project_id: str, recording_id: str) -> None: ...

    def run_alignment(
        self,
        request: SyncAlignmentRequestView,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> AlignmentResultView: ...

    def confirm_alignment(self, alignment: AlignmentResultView) -> AlignmentResultView: ...

    def run_gaze_transfer(
        self,
        request: GazeTransferRequestView,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> GazeTransferResultView: ...

    def get_alignment(
        self, project_id: str, recording_id: str
    ) -> AlignmentResultView | None: ...

    def get_gaze_transfer(
        self, project_id: str, recording_id: str
    ) -> GazeTransferResultView | None: ...

    def get_external_gaze_window(
        self,
        project_id: str,
        recording_id: str,
        start_frame_index: int,
        frame_count: int,
        transfer_output_dir: str | None = None,
    ) -> tuple[GazeTransferSampleView, ...]: ...

    def materialize_action_dataset(
        self,
        project_id: str,
        recording_id: str,
        transfer_run_id: str | None = None,
        operator: str = "user",
    ) -> dict[str, Any]: ...

    def build_external_analysis_source(
        self,
        descriptor: ExternalAnalysisSourceDescriptorView,
        operator: str = "user",
        progress: ProgressSink | None = None,
    ) -> dict[str, Any]: ...
