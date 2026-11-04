from __future__ import annotations

from headgaze_v01.adapters.base import AdapterInspection
from headgaze_v01.api.contracts import (
    InspectionIssueDTO,
    SourceFileInspection,
    SourceInspection,
)
from headgaze_v01.domain.enums import Severity

def map_adapter_inspection_to_dto(inspection: AdapterInspection) -> SourceInspection:
    file_inspections = [
        SourceFileInspection(
            relative_path=f.relative_path,
            size_bytes=f.size_bytes,
            exists=f.exists,
            file_kind=f.file_kind,
        )
        for f in inspection.files
    ]
    
    valid_severities = set(s.value for s in Severity)
    
    blocking_issues = [
        InspectionIssueDTO(
            code=issue.code,
            severity=Severity(issue.severity) if issue.severity in valid_severities else Severity.ERROR,
            message=issue.message,
            params=dict(issue.params),
        )
        for issue in inspection.blocking_issues
    ]
    warnings = [
        InspectionIssueDTO(
            code=issue.code,
            severity=Severity(issue.severity) if issue.severity in valid_severities else Severity.WARNING,
            message=issue.message,
            params=dict(issue.params),
        )
        for issue in inspection.warnings
    ]
    return SourceInspection(
        adapter_id=inspection.adapter_id,
        adapter_version=inspection.adapter_version,
        matched=inspection.matched,
        confidence=inspection.confidence,
        files=file_inspections,
        gaze_rows_estimated=inspection.gaze_rows_estimated,
        scene_duration_s=inspection.scene_duration_s,
        scene_width=inspection.scene_width,
        scene_height=inspection.scene_height,
        blocking_issues=blocking_issues,
        warnings=warnings,
        ignored_pii_fields=list(inspection.ignored_pii_fields),
    )
