"""Deterministic export of finalized Epoch V2 sections."""

from __future__ import annotations

import csv
import hashlib
import shutil
from pathlib import Path
from typing import Iterable

from headgaze_v01.api.contracts import EpochExportResultDTO, ExportEpochSectionsRequest
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.epoch_models import EpochExportFile, EpochExportManifest, EpochSectionRevision, EpochV2RevisionStatus, condition_factor_ids, find_overlapping_pair
from headgaze_v01.application.epoch_naming import build_design_code_map
from headgaze_v01.application.epoch_v2_service import EpochV2Service
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.infrastructure.epoch_store import EpochStore
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import ensure_path_budget


class EpochExportService:
    """Export one fixed, finalized revision without reading mutable UI state."""

    def __init__(self, filesystem_store: FilesystemStore) -> None:
        self._store = EpochStore(filesystem_store)
        self._v2 = EpochV2Service(filesystem_store)

    def export_sections(self, request: ExportEpochSectionsRequest) -> EpochExportResultDTO:
        staging: Path | None = None
        try:
            revision = self._store.load_section_revision(
                request.project_id,
                request.recording_id,
                request.epoch_revision_id,
                request.analysis_source_id,
            )
            self._validate_revision(revision)
            # The design can gain or hide factors without a new revision ID, so
            # take its current copy: codes (A1, B2, ...) then match between the
            # recordings that share it.
            current_design = self._store.load_design(
                request.project_id, revision.design_revision_id
            )
            if current_design is not None:
                revision = revision.model_copy(update={"design": current_design})
            export_id = f"ex_{new_ulid()[:12]}"
            root = self._store._v2_recording_dir(request.project_id, request.recording_id) / "x"
            target = root / export_id
            staging = root / f".stg_{new_ulid()[:12]}"
            ensure_path_budget((root, target, staging, staging / "manifest.json"), operation="export Epoch V2 sections")
            root.mkdir(parents=True, exist_ok=True)
            if staging.exists():
                import shutil
                shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True, exist_ok=False)
            sidecars = self._store.load_generation_sidecars(
                request.project_id,
                request.recording_id,
                revision.epoch_revision_id,
            )
            factor_codes, level_codes = build_design_code_map(revision.design)
            origins_map: dict[str, str] = {}
            raw_origins = sidecars.get("section_origins.json")
            if raw_origins:
                try:
                    import json as _json
                    for entry in _json.loads(raw_origins):
                        sid = str(entry.get("section_id") or "")
                        org = str(entry.get("origin") or "")
                        if sid and org and not entry.get("deleted"):
                            origins_map[sid] = org
                except Exception:
                    origins_map = {}

            files: list[EpochExportFile] = []
            files.append(self._write_sections_csv(staging, revision, level_codes=level_codes, origins_map=origins_map))
            files.append(self._write_section_factors_csv(staging, revision, level_codes=level_codes))
            files.append(self._write_factors_csv(staging, revision, factor_codes=factor_codes))
            files.append(self._write_levels_csv(staging, revision, factor_codes=factor_codes, level_codes=level_codes))
            exported_conditions = []
            for condition in revision.conditions:
                payload = condition.model_dump(mode="json")
                if condition.assignments:
                    a0 = condition.assignments[0]
                    payload["condition_code"] = level_codes.get((a0.factor_id, a0.level_id), ("", "", ""))[2]
                else:
                    payload["condition_code"] = ""
                exported_conditions.append(payload)
            self._write_json(staging / "conditions.json", exported_conditions)
            files.append(self._file_info(staging / "conditions.json", 0))
            # Marker-generation provenance sidecars ride along when the
            # revision was produced (wholly or partly) from experiment
            # markers; legacy revisions simply export without them.
            for name, text in sorted(sidecars.items()):
                (staging / name).write_text(text, encoding="utf-8")
                files.append(self._file_info(staging / name, 0))
            manifest = EpochExportManifest(
                export_id=export_id,
                project_id=revision.project_id,
                recording_id=revision.recording_id,
                analysis_source_id=revision.analysis_source_id,
                epoch_revision_id=revision.epoch_revision_id,
                design_revision_id=revision.design_revision_id,
                video_sha256=revision.video_sha256,
                files=tuple(files),
            )
            (staging / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
            staging.replace(target)
            return EpochExportResultDTO(export_dir=str(target), manifest=manifest.model_dump(mode="json"))
        except HeadGazeError:
            if staging is not None and staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            raise
        except Exception as error:
            if staging is not None and staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            raise HeadGazeError(ErrorCode.EPOCH_EXPORT_FAILED, f"Epoch export failed: {error}", recoverable=True) from error

    @staticmethod
    def _validate_revision(revision: EpochSectionRevision) -> None:
        if revision.status != EpochV2RevisionStatus.FINALIZED:
            raise HeadGazeError(ErrorCode.EPOCH_NOT_FINALIZABLE, "Only a finalized Epoch revision can be exported.")
        if any(section.start_time_us is None or section.end_time_exclusive_us is None for section in revision.sections):
            raise HeadGazeError(ErrorCode.EPOCH_TIME_UNRESOLVED, "The Epoch revision contains unresolved time boundaries.")
        conditions = {condition.condition_id: condition for condition in revision.conditions}
        factors = {factor.factor_id: factor for factor in revision.design.factors}
        seen_sections: set[str] = set()
        # Intervals of different factors may overlap; one factor's may not.
        if find_overlapping_pair(revision.sections, condition_factor_ids(revision.conditions)) is not None:
            raise HeadGazeError(ErrorCode.EPOCH_SECTION_OVERLAP, "Epoch export contains overlapping sections of the same factor.")
        for section in sorted(revision.sections, key=lambda item: (item.start_frame_idx, item.section_id)):
            if section.project_id != revision.project_id or section.recording_id != revision.recording_id:
                raise HeadGazeError(ErrorCode.EPOCH_EXPORT_FAILED, "Epoch section provenance does not match the revision.")
            if section.design_revision_id != revision.design_revision_id or section.video_sha256 != revision.video_sha256:
                raise HeadGazeError(ErrorCode.EPOCH_EXPORT_FAILED, "Epoch section design/video identity does not match the revision.")
            if section.section_id in seen_sections:
                raise HeadGazeError(ErrorCode.EPOCH_EXPORT_FAILED, "Epoch export contains duplicate section IDs.")
            seen_sections.add(section.section_id)
            condition = conditions.get(section.condition_id)
            if condition is None or condition.project_id != revision.project_id or condition.design_revision_id != revision.design_revision_id:
                raise HeadGazeError(ErrorCode.EPOCH_EXPORT_FAILED, "Epoch section references an unknown condition.")
            if len(condition.assignments) != 1:
                raise HeadGazeError(
                    ErrorCode.EPOCH_CONDITION_INVALID,
                    "EPOCH_RESELECTION_REQUIRED: this historical condition does not contain exactly one Factor-Level pair. Preserve the revision and reselect one pair before exporting.",
                )
            for assignment in condition.assignments:
                factor = factors.get(assignment.factor_id)
                if factor is None or not any(level.level_id == assignment.level_id and level.active for level in factor.levels):
                    raise HeadGazeError(ErrorCode.EPOCH_CONDITION_INVALID, "Epoch export contains an invalid factor-level assignment.")

    @staticmethod
    def _write_json(path: Path, payload: object) -> None:
        import json
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _write_csv(path: Path, fieldnames: list[str], rows: Iterable[dict[str, object]]) -> int:
        count = 0
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({key: ("" if value is None else value) for key, value in row.items()})
                count += 1
        return count

    @staticmethod
    def _file_info(path: Path, row_count: int) -> EpochExportFile:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return EpochExportFile(relative_path=path.name, sha256=digest, row_count=row_count)

    def _write_sections_csv(
        self,
        root: Path,
        revision: EpochSectionRevision,
        *,
        level_codes: dict[tuple[str, str], tuple[str, str, str]] | None = None,
        origins_map: dict[str, str] | None = None,
    ) -> EpochExportFile:
        conditions = {condition.condition_id: condition for condition in revision.conditions}
        factors = {factor.factor_id: factor for factor in revision.design.factors}
        code_map = level_codes or {}
        origin_lookup = origins_map or {}
        fields = ["project_id", "recording_id", "analysis_source_id", "analysis_source_kind", "section_id", "condition_id", "condition_name", "condition_code", "factor_code", "factor_name", "level_code", "level_name", "origin", "design_revision_id", "epoch_revision_id", "start_frame_idx", "end_frame_idx", "frame_index_base", "start_time_us", "end_time_exclusive_us", "duration_us", "time_domain", "time_quality", "video_sha256", "event_projection_id"]
        rows = []
        for section in sorted(revision.sections, key=lambda item: (item.start_frame_idx, item.section_id)):
            condition = conditions[section.condition_id]
            f_code = l_code = c_code = f_name = l_name = ""
            if condition.assignments:
                a0 = condition.assignments[0]
                f_code, l_code, c_code = code_map.get((a0.factor_id, a0.level_id), ("", "", ""))
                factor = factors.get(a0.factor_id)
                if factor is not None:
                    f_name = factor.display_name
                    lvl = next((lv for lv in factor.levels if lv.level_id == a0.level_id), None)
                    if lvl is not None:
                        l_name = lvl.display_name
            rows.append({
                "project_id": section.project_id,
                "recording_id": section.recording_id,
                "analysis_source_id": section.analysis_source_id,
                "analysis_source_kind": section.analysis_source_kind,
                "section_id": section.section_id,
                "condition_id": section.condition_id,
                "condition_name": condition.display_name,
                "condition_code": c_code,
                "factor_code": f_code,
                "factor_name": f_name,
                "level_code": l_code,
                "level_name": l_name,
                "origin": origin_lookup.get(section.section_id, "manual"),
                "design_revision_id": section.design_revision_id,
                "epoch_revision_id": revision.epoch_revision_id,
                "start_frame_idx": section.start_frame_idx,
                "end_frame_idx": section.end_frame_idx,
                "frame_index_base": section.frame_index_base,
                "start_time_us": section.start_time_us,
                "end_time_exclusive_us": section.end_time_exclusive_us,
                "duration_us": section.end_time_exclusive_us - section.start_time_us,
                "time_domain": section.time_domain,
                "time_quality": section.time_quality.value,
                "video_sha256": section.video_sha256,
                "event_projection_id": section.event_projection_id,
            })
        path = root / "sections.csv"
        count = self._write_csv(path, fields, rows)
        return self._file_info(path, count)

    def _write_section_factors_csv(
        self,
        root: Path,
        revision: EpochSectionRevision,
        *,
        level_codes: dict[tuple[str, str], tuple[str, str, str]] | None = None,
    ) -> EpochExportFile:
        conditions = {condition.condition_id: condition for condition in revision.conditions}
        factors = {factor.factor_id: factor for factor in revision.design.factors}
        code_map = level_codes or {}
        fields = ["project_id", "recording_id", "analysis_source_id", "epoch_revision_id", "section_id", "condition_id", "condition_code", "design_revision_id", "factor_id", "factor_code", "factor_name", "level_id", "level_code", "level_name"]
        rows = []
        for section in sorted(revision.sections, key=lambda item: (item.start_frame_idx, item.section_id)):
            condition = conditions[section.condition_id]
            for assignment in sorted(condition.assignments, key=lambda item: item.factor_id):
                factor = factors[assignment.factor_id]
                level = next(level for level in factor.levels if level.level_id == assignment.level_id)
                f_code, l_code, c_code = code_map.get((factor.factor_id, level.level_id), ("", "", ""))
                rows.append({"project_id": revision.project_id, "recording_id": revision.recording_id, "analysis_source_id": revision.analysis_source_id, "epoch_revision_id": revision.epoch_revision_id, "section_id": section.section_id, "condition_id": condition.condition_id, "condition_code": c_code, "design_revision_id": revision.design_revision_id, "factor_id": factor.factor_id, "factor_code": f_code, "factor_name": factor.display_name, "level_id": level.level_id, "level_code": l_code, "level_name": level.display_name})
        path = root / "section_factors.csv"
        count = self._write_csv(path, fields, rows)
        return self._file_info(path, count)

    def _write_factors_csv(
        self,
        root: Path,
        revision: EpochSectionRevision,
        *,
        factor_codes: dict[str, str] | None = None,
    ) -> EpochExportFile:
        f_map = factor_codes or {}
        fields = ["project_id", "design_revision_id", "factor_id", "factor_code", "factor_name", "order", "active"]
        rows = [{"project_id": revision.project_id, "design_revision_id": revision.design_revision_id, "factor_id": factor.factor_id, "factor_code": f_map.get(factor.factor_id, ""), "factor_name": factor.display_name, "order": factor.order, "active": factor.active} for factor in sorted(revision.design.factors, key=lambda item: (item.order, item.factor_id))]
        path = root / "factors.csv"
        count = self._write_csv(path, fields, rows)
        return self._file_info(path, count)

    def _write_levels_csv(
        self,
        root: Path,
        revision: EpochSectionRevision,
        *,
        factor_codes: dict[str, str] | None = None,
        level_codes: dict[tuple[str, str], tuple[str, str, str]] | None = None,
    ) -> EpochExportFile:
        f_map = factor_codes or {}
        l_map = level_codes or {}
        fields = ["project_id", "design_revision_id", "factor_id", "factor_code", "factor_name", "level_id", "level_code", "condition_code", "level_name", "order", "active"]
        rows = []
        for factor in sorted(revision.design.factors, key=lambda item: (item.order, item.factor_id)):
            for level in sorted(factor.levels, key=lambda item: (item.order, item.level_id)):
                _, l_code, c_code = l_map.get((factor.factor_id, level.level_id), ("", "", ""))
                rows.append({"project_id": revision.project_id, "design_revision_id": revision.design_revision_id, "factor_id": factor.factor_id, "factor_code": f_map.get(factor.factor_id, ""), "factor_name": factor.display_name, "level_id": level.level_id, "level_code": l_code, "condition_code": c_code, "level_name": level.display_name, "order": level.order, "active": level.active})
        path = root / "levels.csv"
        count = self._write_csv(path, fields, rows)
        return self._file_info(path, count)
