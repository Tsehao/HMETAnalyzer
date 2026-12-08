"""Optional data streams of a recording: list, inspect, check, bind and unbind."""
from __future__ import annotations

from headgaze_v01.api.contracts import (
    ClockAlignmentDTO,
    StreamCandidateFileDTO,
    StreamCheckIssueDTO,
    StreamColumnDTO,
    StreamFieldDTO,
    StreamFileInspectionDTO,
    StreamPreviewDTO,
    StreamProfileDTO,
    StreamRuleCheckDTO,
    StreamRuleDTO,
    StreamRuleOutcomeDTO,
    StreamStateDTO,
)
from headgaze_v01.application.custom_import.rule import TableReader
from headgaze_v01.application.stream_alignment import ClockAlignment
from headgaze_v01.application.stream_binding_service import StreamState
from headgaze_v01.application.stream_binding_rules import StreamRule
from headgaze_v01.application.stream_conversion import STREAM_FIELDS, StreamProfile
from headgaze_v01.application.stream_rule_service import RuleOutcome


def _state_dto(state: StreamState) -> StreamStateDTO:
    return StreamStateDTO(
        role=state.role,
        status=state.status,
        origin=state.origin,
        file_name=state.file_name,
        reason=state.reason,
        stale_kinds=list(state.stale_kinds),
        can_unbind=state.can_unbind,
    )


def _profile(dto: StreamProfileDTO) -> StreamProfile:
    return StreamProfile(reader=TableReader.model_validate(dto.reader), columns=dict(dto.columns), units=dict(dto.units))


def _alignment(dto: ClockAlignmentDTO) -> ClockAlignment:
    return ClockAlignment(mode=dto.mode, offset_ms=dto.offset_ms, session_start_utc=dto.session_start_utc)


class StreamsFacade:
    """Mixin for ``HeadGazeEngine``: optional data streams (``self.stream_binding_service``)."""

    def list_recording_streams(self, project_id: str, recording_id: str) -> list[StreamStateDTO]:
        """Each optional stream's status; cheap enough for an overview table."""
        return [_state_dto(item) for item in self.stream_binding_service.list_streams(project_id, recording_id)]

    def list_stream_candidate_files(self, project_id: str, recording_id: str, role: str) -> list[StreamCandidateFileDTO]:
        """Unused files in the recording's source folder, most likely first (none for video)."""
        return [
            StreamCandidateFileDTO(
                path=str(item.path),
                file_name=item.file_name,
                size_bytes=item.size_bytes,
                likeness=item.likeness,
                looks_like=item.looks_like,
                detached_role=item.detached_role,
            )
            for item in self.stream_binding_service.candidate_files(project_id, recording_id, role)
        ]

    def inspect_stream_file(self, project_id: str, recording_id: str, role: str, file_path: str) -> StreamFileInspectionDTO:
        """Read a candidate file and suggest its columns, units and clock."""
        found = self.stream_binding_service.inspect_file(project_id, recording_id, role, file_path)
        timeline = found.timeline
        dto = StreamFileInspectionDTO(
            role=found.role,
            file_name=found.file_name,
            timeline_available=timeline is not None,
            recording_duration_s=timeline.duration_s if timeline else None,
            recording_start_utc_known=bool(timeline and timeline.start_utc_ns is not None),
            video_width=found.video_width,
            video_height=found.video_height,
            video_duration_s=found.video_duration_s,
        )
        suggestion = found.suggestion
        if suggestion is None:
            return dto
        columns = [
            StreamColumnDTO(
                name=column.name,
                inferred_type=column.inferred_type,
                sample_values=[str(record.get(column.name, "")) for record in suggestion.table.sample_records[:3]],
            )
            for column in suggestion.table.columns
        ]
        fields = [
            StreamFieldDTO(
                key=spec.key,
                required=spec.required,
                kind=spec.kind,
                units=list(spec.units),
                column=suggestion.fields[spec.key].column,
                unit=suggestion.fields[spec.key].unit,
                confidence=suggestion.fields[spec.key].confidence,
            )
            for spec in STREAM_FIELDS[found.role]
        ]
        profile = suggestion.profile
        return dto.model_copy(update={
            "columns": columns,
            "fields": fields,
            "profile": StreamProfileDTO(
                reader=profile.reader.model_dump(mode="json"), columns=dict(profile.columns), units=dict(profile.units)
            ),
        })

    def preview_stream_binding(
        self,
        project_id: str,
        recording_id: str,
        role: str,
        file_path: str,
        profile: StreamProfileDTO,
        alignment: ClockAlignmentDTO,
    ) -> StreamPreviewDTO:
        """Convert and check without changing the recording."""
        preview = self.stream_binding_service.preview(
            project_id, recording_id, role, file_path, _profile(profile), _alignment(alignment)
        )
        report, check = preview.report, preview.check
        return StreamPreviewDTO(
            rows_read=report.rows_read,
            rows_written=report.rows_written,
            skipped=dict(report.skipped),
            rows_in_recording=check.rows_in_recording,
            inside_ratio=check.inside_ratio,
            recording_coverage=check.recording_coverage,
            rate_hz=check.rate_hz,
            issues=[StreamCheckIssueDTO(code=i.code, severity=i.severity) for i in check.issues],
            blocking=check.blocking,
            dependents=list(preview.dependents),
            sample_rows=[dict(row) for row in preview.sample_rows],
            stream_first_s=None if report.session_first_us is None else report.session_first_us / 1e6,
            stream_last_s=None if report.session_last_us is None else report.session_last_us / 1e6,
            recording_start_s=preview.timeline.start_us / 1e6 if preview.timeline else None,
            recording_end_s=preview.timeline.end_us / 1e6 if preview.timeline else None,
        )

    def bind_recording_stream(
        self,
        project_id: str,
        recording_id: str,
        role: str,
        file_path: str,
        profile: StreamProfileDTO | None = None,
        alignment: ClockAlignmentDTO | None = None,
        *,
        accept_stale: bool = False,
    ) -> StreamStateDTO:
        """Bind a file (a video needs no profile or alignment)."""
        state = self.stream_binding_service.bind(
            project_id,
            recording_id,
            role,
            file_path,
            _profile(profile) if profile is not None else None,
            _alignment(alignment) if alignment is not None else None,
            accept_stale=accept_stale,
        )
        return _state_dto(state)

    def unbind_recording_stream(
        self, project_id: str, recording_id: str, role: str, *, accept_stale: bool = False
    ) -> StreamStateDTO:
        """Stop using a stream's file; the file itself stays."""
        return _state_dto(self.stream_binding_service.unbind(project_id, recording_id, role, accept_stale=accept_stale))

    def stream_binding_dependents(self, project_id: str, recording_id: str, role: str) -> list[str]:
        """Result kinds that a change to this stream would mark as out of date."""
        return list(self.stream_binding_service.dependents(project_id, recording_id, role))

    def dismiss_stale_stream_results(self, project_id: str, recording_id: str, role: str) -> StreamStateDTO:
        """Clear the out-of-date note for one stream."""
        return _state_dto(self.stream_binding_service.dismiss_stale(project_id, recording_id, role))

    # ------------------------------------------------- project rules (B5)

    def list_stream_rules(self, project_id: str) -> list[StreamRuleDTO]:
        """Saved rules, one per stream at most."""
        return [_rule_dto(rule) for rule in self.stream_rule_service.list_rules(project_id)]

    def stream_rule_from_binding(self, project_id: str, recording_id: str, role: str) -> StreamRuleDTO:
        """A rule that would find this recording's bound file again (not saved)."""
        return _rule_dto(self.stream_rule_service.rule_from_binding(project_id, recording_id, role))

    def save_stream_rule(self, project_id: str, rule: StreamRuleDTO) -> StreamRuleDTO:
        return _rule_dto(self.stream_rule_service.save_rule(project_id, _rule(rule)))

    def delete_stream_rule(self, project_id: str, role: str) -> None:
        self.stream_rule_service.delete_rule(project_id, role)

    def match_stream_rule(
        self, project_id: str, rule: StreamRuleDTO, recording_ids: list[str] | None = None
    ) -> list[StreamRuleCheckDTO]:
        """Find each recording's file by name only (fast; reads no data)."""
        return [
            StreamRuleCheckDTO(
                recording_id=item.recording_id,
                participant_id=item.participant_id,
                current_status=item.current_status,
                status="unchanged" if item.unchanged else item.status,
                files=list(item.files),
                file=item.files[0] if item.status == "found" else None,
            )
            for item in self.stream_rule_service.match(project_id, _rule(rule), recording_ids)
        ]

    def preview_stream_rule(
        self,
        project_id: str,
        rule: StreamRuleDTO,
        recording_ids: list[str] | None = None,
        *,
        files: dict[str, str] | None = None,
        should_cancel=None,
        on_progress=None,
    ) -> list[StreamRuleCheckDTO]:
        """Check every found file like the binding dialog does; changes nothing."""
        checks = self.stream_rule_service.preview(
            project_id, _rule(rule), recording_ids, files=files, should_cancel=should_cancel, on_progress=on_progress
        )
        return [
            StreamRuleCheckDTO(
                recording_id=item.recording_id,
                participant_id=item.participant_id,
                current_status=item.current_status,
                status=item.status,
                files=list(item.files),
                file=item.file,
                issues=list(item.issues),
                dependents=list(item.dependents),
                rows_in_recording=item.rows_in_recording,
                inside_ratio=item.inside_ratio,
                error_code=item.error_code,
            )
            for item in checks
        ]

    def apply_stream_rule(
        self,
        project_id: str,
        rule: StreamRuleDTO,
        recording_ids: list[str],
        *,
        files: dict[str, str] | None = None,
        accept_stale: bool = False,
        should_cancel=None,
        on_progress=None,
    ) -> list[StreamRuleOutcomeDTO]:
        """Bind the rule's file in each listed recording."""
        outcomes = self.stream_rule_service.apply(
            project_id,
            _rule(rule),
            recording_ids,
            files=files,
            accept_stale=accept_stale,
            should_cancel=should_cancel,
            on_progress=on_progress,
        )
        return [_outcome_dto(item) for item in outcomes]

    def apply_saved_stream_rules(self, project_id: str, recording_ids: list[str]) -> list[StreamRuleOutcomeDTO]:
        """After an import: bind still-missing streams whose saved rule finds one clean file."""
        return [_outcome_dto(item) for item in self.stream_rule_service.apply_saved_rules(project_id, recording_ids)]


def _rule_dto(rule: StreamRule) -> StreamRuleDTO:
    return StreamRuleDTO(
        role=rule.role,
        base=rule.base,
        pattern=rule.pattern,
        profile=_profile_dto(rule.profile) if rule.profile else None,
        alignment=ClockAlignmentDTO(**{k: v for k, v in rule.alignment.items() if k in ("mode", "offset_ms", "session_start_utc")}) if rule.alignment else None,
        auto_apply=rule.auto_apply,
        saved_at_utc=rule.saved_at_utc,
    )


def _rule(dto: StreamRuleDTO) -> StreamRule:
    payload = {
        "role": dto.role,
        "base": dto.base,
        "pattern": dto.pattern,
        "profile": _profile(dto.profile).model_dump(mode="json") if dto.profile else None,
        "alignment": _alignment(dto.alignment).model_dump(mode="json") if dto.alignment else None,
        "auto_apply": dto.auto_apply,
    }
    if dto.saved_at_utc:
        payload["saved_at_utc"] = dto.saved_at_utc
    return StreamRule.model_validate(payload)


def _outcome_dto(item: RuleOutcome) -> StreamRuleOutcomeDTO:
    return StreamRuleOutcomeDTO(
        recording_id=item.recording_id, status=item.status, file=item.file, reason=item.reason, message=item.message
    )


def _profile_dto(profile: dict) -> StreamProfileDTO:
    stored = StreamProfile.model_validate(profile)
    return StreamProfileDTO(
        reader=stored.reader.model_dump(mode="json"), columns=dict(stored.columns), units=dict(stored.units)
    )
