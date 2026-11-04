"""V01 Preprocessing Adapter implementing PreprocessingPort."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.contracts import StartPreprocessingRequest
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.domain.enums import JobStatus
from headgaze_v01.preprocessing.config import (
    InterpolationConfig,
    PreprocessingConfig,
    SmoothingConfig,
    ValidityFilterConfig,
)

from hmet_analyzer.application.dto.analysis import (
    InputStatusView,
    PreprocessingConfigView,
    PreprocessingRunSummaryView,
    ProvenanceView,
)
from hmet_analyzer.application.dto.common import CapabilityState, ProgressSink, ProgressView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.analysis_port import PreprocessingPort
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.infrastructure.v01.cancellation_adapter import to_v01_cancellation_token
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


def to_v01_preprocessing_config(view: PreprocessingConfigView) -> PreprocessingConfig:
    """Convert GUI PreprocessingConfigView to V01 PreprocessingConfig domain model."""
    validity = ValidityFilterConfig(
        enabled=view.validity_filter_enabled,
        method="gaze_valid" if view.validity_filter_enabled and view.validity_filter_method == "gaze_valid" else "none",
    )
    smoothing = SmoothingConfig(
        enabled=view.smoothing_enabled,
        method=view.smoothing_filter if view.smoothing_enabled else "none",
        window_ms=view.smoothing_window_ms if view.smoothing_enabled else None,
    )
    interpolation = InterpolationConfig(
        enabled=view.interpolation_enabled,
        method=view.interpolation_method if view.interpolation_enabled else "none",
        max_gap_ms=view.interpolation_max_gap_ms if view.interpolation_enabled else None,
    )
    return PreprocessingConfig(
        validity=validity,
        smoothing=smoothing,
        interpolation=interpolation,
    )


def _from_v01_preprocessing_config(config: PreprocessingConfig) -> PreprocessingConfigView:
    """Convert V01 PreprocessingConfig back into a GUI config view."""
    validity = config.validity
    smoothing = config.smoothing
    interpolation = config.interpolation
    return PreprocessingConfigView(
        validity_filter_enabled=validity.enabled,
        validity_filter_method=validity.method if validity.enabled else "none",
        smoothing_enabled=smoothing.enabled,
        smoothing_filter=smoothing.method if smoothing.enabled else "moving_average",
        smoothing_window_ms=smoothing.window_ms or 20,
        interpolation_enabled=interpolation.enabled,
        interpolation_method=interpolation.method if interpolation.enabled else "linear",
        interpolation_max_gap_ms=interpolation.max_gap_ms or 100,
    )


class V01PreprocessingAdapter(PreprocessingPort):
    """Adapts HeadGazeEngine preprocessing services to PreprocessingPort."""

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine
        self._drafts: dict[tuple[str, str], PreprocessingConfigView] = {}

    @property
    def capability(self) -> CapabilityState:
        return CapabilityState.REAL

    def validate_config(self, config: PreprocessingConfigView) -> list[UserError]:
        issues: list[UserError] = []
        try:
            to_v01_preprocessing_config(config)
        except (ValidationError, ValueError) as e:
            issues.append(
                UserError(
                    code="INVALID_PREPROCESSING_CONFIG",
                    title="预处理配置无效",
                    message=str(e),
                    retryable=True,
                )
            )
        return issues

    def _draft_path(self, project_id: str, recording_id: str) -> Path:
        rec_dir = self._engine.filesystem_store.recording_path(project_id, recording_id)
        return rec_dir / "preprocessing_draft.json"

    def get_config(self, project_id: str, recording_id: str) -> PreprocessingConfigView:
        key = (project_id, recording_id)
        if key in self._drafts:
            return self._drafts[key]
        path = self._draft_path(project_id, recording_id)
        if path.exists():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                return _from_v01_preprocessing_config(PreprocessingConfig.model_validate(payload))
            except (OSError, ValueError, ValidationError, json.JSONDecodeError) as e:
                raise UserError(
                    code="PREPROCESSING_DRAFT_CORRUPTED",
                    title="预处理草稿文件损坏",
                    message=f"无法读取草稿文件 {path.name}，请检查或重置后再试。",
                    retryable=True,
                ) from e
        return PreprocessingConfigView()

    def save_config(
        self,
        project_id: str,
        recording_id: str,
        config: PreprocessingConfigView,
    ) -> ProvenanceView:
        v01_cfg = to_v01_preprocessing_config(config)
        path = self._draft_path(project_id, recording_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(".tmp")
        tmp_path.write_text(v01_cfg.model_dump_json(indent=2), encoding="utf-8")
        tmp_path.replace(path)
        self._drafts[(project_id, recording_id)] = config
        return ProvenanceView(
            project_id=project_id,
            recording_id=recording_id,
            run_id=None,
            algorithm_or_model="v01_preprocessing",
            version="1.0.0",
            config_hash=v01_cfg.sha256(),
            capability=CapabilityState.REAL,
        )

    def start_run(
        self,
        project_id: str,
        recording_id: str,
        config: PreprocessingConfigView,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> str:
        try:
            v01_token = to_v01_cancellation_token(cancellation)
            v01_cfg = to_v01_preprocessing_config(config)

            def _v01_cb(evt) -> None:
                pv = ProgressView(
                    task_id=evt.job_id,
                    stage=evt.stage,
                    completed=evt.completed_units,
                    total=evt.total_units,
                    percent=evt.percent,
                    message=evt.message_code,
                )
                progress(pv)

            req = StartPreprocessingRequest(
                project_id=project_id,
                recording_id=recording_id,
                config=v01_cfg,
                reuse_existing=True,
            )

            summary = self._engine.start_preprocessing(
                request=req,
                cancellation=v01_token,
                progress_callback=_v01_cb,
            )

            if summary.status == JobStatus.CANCELLED:
                raise UserError(
                    code="PREPROCESSING_CANCELLED",
                    title="预处理已取消",
                    message="用户已取消预处理操作",
                    retryable=True,
                )

            if summary.preprocess_run_id is None:
                raise UserError(
                    code=summary.error_code or "PREPROCESSING_FAILED",
                    title="预处理未完成",
                    message=summary.error_message or "预处理未生成有效产物",
                    retryable=True,
                )

            return summary.preprocess_run_id
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def get_input_status(
        self,
        project_id: str,
        recording_id: str,
        preprocess_run_id: str | None = None,
    ) -> InputStatusView:
        import pyarrow.parquet as pq

        try:
            processed_rows = None
            excluded_rows = None
            reconstructed_rows = None
            actual_prep_run_id = None

            if preprocess_run_id:
                run_dir = self._engine.derived_run_store.preprocessing_run_dir(project_id, recording_id, preprocess_run_id)
                parquet_path = run_dir / "gaze_samples_processed.parquet"
                if not parquet_path.exists():
                    raise UserError("INPUT_NOT_FOUND", "预处理产物未找到", f"未找到预处理数据: {parquet_path}", False)
                meta = pq.read_metadata(parquet_path)
                data_kind = "preprocessed"
                actual_prep_run_id = preprocess_run_id
                run_json_path = run_dir / "run.json"
                if run_json_path.exists():
                    try:
                        with open(run_json_path, "r", encoding="utf-8") as f:
                            run_info = json.load(f)
                        processed_rows = run_info.get("processed_rows")
                        excluded_rows = run_info.get("excluded_rows")
                        reconstructed_rows = run_info.get("reconstructed_rows")
                    except Exception:
                        pass
            else:
                rec_dir = self._engine.filesystem_store.recording_path(project_id, recording_id)
                parquet_path = rec_dir / "gaze_samples.parquet"
                if not parquet_path.exists():
                    raise UserError("INPUT_NOT_FOUND", "原始数据未找到", f"未找到录制数据: {parquet_path}", False)
                meta = pq.read_metadata(parquet_path)
                data_kind = "canonical_raw"

            row_count = meta.num_rows

            # Derive real duration from timestamp column rather than assuming 50Hz
            duration_s = 0.0
            if row_count > 0:
                try:
                    ts_table = pq.read_table(parquet_path, columns=["t_session_us"])
                    ts_col = ts_table["t_session_us"]
                    if len(ts_col) > 1:
                        t_min = ts_col[0].as_py()
                        t_max = ts_col[-1].as_py()
                        if t_max > t_min:
                            duration_s = (t_max - t_min) / 1_000_000.0
                except Exception:
                    duration_s = 0.0

            # Read true scene resolution from recording manifest if present
            scene_res: tuple[int, int] | None = None
            rec_dir = self._engine.filesystem_store.recording_path(project_id, recording_id)
            manifest_file = rec_dir / "manifest.json"
            if manifest_file.exists():
                try:
                    with open(manifest_file, "r", encoding="utf-8") as f:
                        m_data = json.load(f)
                    imp_run = m_data.get("import_run") or {}
                    w = imp_run.get("scene_width_px")
                    h = imp_run.get("scene_height_px")
                    if w is not None and h is not None and w > 0 and h > 0:
                        scene_res = (int(w), int(h))
                except Exception:
                    scene_res = None

            return InputStatusView(
                data_kind=data_kind,
                row_count=row_count,
                duration_s=duration_s,
                time_unit="us",
                is_stale=False,
                schema_version="v1",
                scene_resolution_px=scene_res,
                processed_rows=processed_rows,
                excluded_rows=excluded_rows,
                reconstructed_rows=reconstructed_rows,
                preprocess_run_id=actual_prep_run_id,
            )
        except Exception as e:
            if isinstance(e, UserError):
                raise
            raise UserError("INPUT_STATUS_FAILED", "读取数据状态失败", str(e), True) from e

    def list_runs(
        self,
        project_id: str,
        recording_id: str,
    ) -> list[PreprocessingRunSummaryView]:
        runs_dict = self._engine.derived_run_store.list_preprocessing_runs(project_id, recording_id)
        result: list[PreprocessingRunSummaryView] = []
        for d in runs_dict:
            result.append(
                PreprocessingRunSummaryView(
                    preprocess_run_id=d.get("preprocess_run_id", ""),
                    status=d.get("status", "succeeded"),
                    created_at_utc=d.get("created_at_utc", ""),
                    config_sha256=d.get("config_sha256", ""),
                    processed_rows=d.get("processed_rows", 0),
                    excluded_rows=d.get("excluded_rows", 0),
                    reconstructed_rows=d.get("reconstructed_rows", 0),
                )
            )
        return result

    def get_run(
        self,
        project_id: str,
        recording_id: str,
        preprocess_run_id: str,
    ) -> PreprocessingRunSummaryView:
        runs = self.list_runs(project_id, recording_id)
        for r in runs:
            if r.preprocess_run_id == preprocess_run_id:
                return r
        raise UserError("RUN_NOT_FOUND", "预处理记录未找到", f"未找到预处理 run '{preprocess_run_id}'", False)
