"""V01 adapter for project stream rules (B5): only the engine facade is used."""

from __future__ import annotations

from typing import Any, Callable

from headgaze_v01.api.contracts import ClockAlignmentDTO, StreamProfileDTO, StreamRuleDTO
from headgaze_v01.api.errors import HeadGazeError

from hmet_analyzer.application.dto.stream_binding import (
    StreamCandidateFileView,
    StreamColumnView,
    StreamFieldView,
    StreamInspectionView,
    StreamPreviewView,
    StreamRuleCheckView,
    StreamRuleOutcomeView,
    StreamRuleView,
    StreamStateView,
)
from hmet_analyzer.application.ports.stream_binding_port import StreamBindingPort
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


def _rule_view(dto: StreamRuleDTO) -> StreamRuleView:
    return StreamRuleView(
        role=dto.role,
        base=dto.base,
        pattern=dto.pattern,
        profile=dto.profile.model_dump(mode="json", exclude={"api_version"}) if dto.profile else None,
        alignment=dto.alignment.model_dump(mode="json", exclude={"api_version"}) if dto.alignment else None,
        auto_apply=dto.auto_apply,
        saved_at_utc=dto.saved_at_utc,
    )


def _rule_dto(view: StreamRuleView) -> StreamRuleDTO:
    return StreamRuleDTO(
        role=view.role,
        base=view.base,
        pattern=view.pattern,
        profile=StreamProfileDTO.model_validate(view.profile) if view.profile else None,
        alignment=ClockAlignmentDTO.model_validate(view.alignment) if view.alignment else None,
        auto_apply=view.auto_apply,
        saved_at_utc=view.saved_at_utc,
    )


def _check_view(dto: Any) -> StreamRuleCheckView:
    return StreamRuleCheckView(
        recording_id=dto.recording_id,
        participant_id=dto.participant_id,
        current_status=dto.current_status,
        status=dto.status,
        files=tuple(dto.files),
        file=dto.file,
        issues=tuple(dto.issues),
        dependents=tuple(dto.dependents),
        rows_in_recording=dto.rows_in_recording,
        inside_ratio=dto.inside_ratio,
        error_code=dto.error_code,
    )


def _outcome_view(dto: Any) -> StreamRuleOutcomeView:
    return StreamRuleOutcomeView(
        recording_id=dto.recording_id, status=dto.status, file=dto.file, reason=dto.reason, message=dto.message
    )


def _state_view(dto: Any) -> StreamStateView:
    return StreamStateView(
        role=dto.role,
        status=dto.status,
        origin=dto.origin,
        file_name=dto.file_name,
        reason=dto.reason,
        stale_kinds=tuple(dto.stale_kinds),
        can_unbind=dto.can_unbind,
    )


def _inspection_view(dto: Any) -> StreamInspectionView:
    return StreamInspectionView(
        role=dto.role,
        file_name=dto.file_name,
        columns=tuple(
            StreamColumnView(name=c.name, inferred_type=c.inferred_type, sample_values=tuple(c.sample_values))
            for c in dto.columns
        ),
        fields=tuple(
            StreamFieldView(
                key=f.key, required=f.required, kind=f.kind, units=tuple(f.units),
                column=f.column, unit=f.unit, confidence=f.confidence,
            )
            for f in dto.fields
        ),
        profile=dto.profile.model_dump(mode="json", exclude={"api_version"}) if dto.profile else None,
        timeline_available=dto.timeline_available,
        recording_duration_s=dto.recording_duration_s,
        recording_start_utc_known=dto.recording_start_utc_known,
        video_width=dto.video_width,
        video_height=dto.video_height,
        video_duration_s=dto.video_duration_s,
    )


def _preview_view(dto: Any) -> StreamPreviewView:
    return StreamPreviewView(
        rows_read=dto.rows_read,
        rows_written=dto.rows_written,
        rows_in_recording=dto.rows_in_recording,
        inside_ratio=dto.inside_ratio,
        recording_coverage=dto.recording_coverage,
        rate_hz=dto.rate_hz,
        issues=tuple((i.code, i.severity) for i in dto.issues),
        blocking=dto.blocking,
        dependents=tuple(dto.dependents),
        skipped=tuple(sorted(dto.skipped.items())),
        sample_rows=tuple(tuple(row.items()) for row in dto.sample_rows),
        stream_first_s=dto.stream_first_s,
        stream_last_s=dto.stream_last_s,
        recording_start_s=dto.recording_start_s,
        recording_end_s=dto.recording_end_s,
    )


def _profile_dto(profile: dict | None) -> StreamProfileDTO | None:
    return StreamProfileDTO.model_validate(profile) if profile else None


def _alignment_dto(alignment: dict | None) -> ClockAlignmentDTO | None:
    return ClockAlignmentDTO.model_validate(alignment) if alignment else None


class V01StreamBindingAdapter(StreamBindingPort):
    def __init__(self, engine) -> None:
        self._engine = engine

    # ---------------------------------------------------- one recording

    def list_streams(self, project_id: str, recording_id: str) -> tuple[StreamStateView, ...]:
        try:
            return tuple(_state_view(item) for item in self._engine.list_recording_streams(project_id, recording_id))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def candidate_files(self, project_id: str, recording_id: str, role: str) -> tuple[StreamCandidateFileView, ...]:
        try:
            items = self._engine.list_stream_candidate_files(project_id, recording_id, role)
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return tuple(
            StreamCandidateFileView(
                path=item.path, file_name=item.file_name, size_bytes=item.size_bytes,
                likeness=item.likeness, looks_like=item.looks_like, detached_role=item.detached_role,
            )
            for item in items
        )

    def inspect_file(self, project_id: str, recording_id: str, role: str, file_path: str) -> StreamInspectionView:
        try:
            return _inspection_view(self._engine.inspect_stream_file(project_id, recording_id, role, str(file_path)))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def preview(
        self, project_id: str, recording_id: str, role: str, file_path: str, profile: dict, alignment: dict
    ) -> StreamPreviewView:
        try:
            return _preview_view(
                self._engine.preview_stream_binding(
                    project_id, recording_id, role, str(file_path), _profile_dto(profile), _alignment_dto(alignment)
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def bind(
        self,
        project_id: str,
        recording_id: str,
        role: str,
        file_path: str,
        profile: dict | None = None,
        alignment: dict | None = None,
        *,
        accept_stale: bool = False,
    ) -> StreamStateView:
        try:
            return _state_view(
                self._engine.bind_recording_stream(
                    project_id, recording_id, role, str(file_path),
                    _profile_dto(profile), _alignment_dto(alignment), accept_stale=accept_stale,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def unbind(self, project_id: str, recording_id: str, role: str, *, accept_stale: bool = False) -> StreamStateView:
        try:
            return _state_view(self._engine.unbind_recording_stream(project_id, recording_id, role, accept_stale=accept_stale))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def dependents(self, project_id: str, recording_id: str, role: str) -> tuple[str, ...]:
        try:
            return tuple(self._engine.stream_binding_dependents(project_id, recording_id, role))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def dismiss_stale(self, project_id: str, recording_id: str, role: str) -> StreamStateView:
        try:
            return _state_view(self._engine.dismiss_stale_stream_results(project_id, recording_id, role))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    # ---------------------------------------------------- project rules

    def list_rules(self, project_id: str) -> tuple[StreamRuleView, ...]:
        try:
            return tuple(_rule_view(item) for item in self._engine.list_stream_rules(project_id))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def rule_from_binding(self, project_id: str, recording_id: str, role: str) -> StreamRuleView:
        try:
            return _rule_view(self._engine.stream_rule_from_binding(project_id, recording_id, role))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def save_rule(self, project_id: str, rule: StreamRuleView) -> StreamRuleView:
        try:
            return _rule_view(self._engine.save_stream_rule(project_id, _rule_dto(rule)))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def delete_rule(self, project_id: str, role: str) -> None:
        try:
            self._engine.delete_stream_rule(project_id, role)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def match_rule(
        self, project_id: str, rule: StreamRuleView, recording_ids: tuple[str, ...] | None = None
    ) -> tuple[StreamRuleCheckView, ...]:
        try:
            ids = list(recording_ids) if recording_ids is not None else None
            return tuple(_check_view(item) for item in self._engine.match_stream_rule(project_id, _rule_dto(rule), ids))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def preview_rule(
        self,
        project_id: str,
        rule: StreamRuleView,
        recording_ids: tuple[str, ...] | None = None,
        *,
        files: dict[str, str] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[StreamRuleCheckView, ...]:
        try:
            checks = self._engine.preview_stream_rule(
                project_id,
                _rule_dto(rule),
                list(recording_ids) if recording_ids is not None else None,
                files=files,
                should_cancel=should_cancel,
                on_progress=on_progress,
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return tuple(_check_view(item) for item in checks)

    def apply_rule(
        self,
        project_id: str,
        rule: StreamRuleView,
        recording_ids: tuple[str, ...],
        *,
        files: dict[str, str] | None = None,
        accept_stale: bool = False,
        should_cancel: Callable[[], bool] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[StreamRuleOutcomeView, ...]:
        try:
            outcomes = self._engine.apply_stream_rule(
                project_id,
                _rule_dto(rule),
                list(recording_ids),
                files=files,
                accept_stale=accept_stale,
                should_cancel=should_cancel,
                on_progress=on_progress,
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return tuple(_outcome_view(item) for item in outcomes)

    def apply_saved_rules(self, project_id: str, recording_ids: tuple[str, ...]) -> tuple[StreamRuleOutcomeView, ...]:
        try:
            outcomes = self._engine.apply_saved_stream_rules(project_id, list(recording_ids))
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return tuple(_outcome_view(item) for item in outcomes)


__all__ = ["V01StreamBindingAdapter"]
