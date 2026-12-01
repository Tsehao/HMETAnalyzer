"""V01 Preprocessing Adapter implementing PreprocessingPort."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.contracts import JobStatus, StartPreprocessingRequest
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.preprocessing import (
    InterpolationConfig,
    PreprocessingConfig,
    SmoothingConfig,
    ValidityFilterConfig,
)

from hmet_analyzer.application.dto.analysis import (
    InputStatusView,
    PreprocessingConfigView,
    PreprocessingMethodView,
    PreprocessingParameterView,
    PreprocessingRunSummaryView,
    ProvenanceView,
)
from hmet_analyzer.application.core_text import translate_core
from hmet_analyzer.application.dto.common import CapabilityState, ProgressSink, ProgressView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.analysis_port import PreprocessingPort
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.infrastructure.v01.cancellation_adapter import to_v01_cancellation_token
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication

# Method parameter names that map onto stage config fields. Derived from the Core
# models so a new registry parameter that is also a config field needs no change here.
_STAGE_BOOKKEEPING_FIELDS = frozenset({"schema_version", "enabled", "method", "window_unit", "max_gap_unit"})
_SMOOTHING_PARAM_FIELDS = frozenset(SmoothingConfig.model_fields) - _STAGE_BOOKKEEPING_FIELDS
_INTERPOLATION_PARAM_FIELDS = frozenset(InterpolationConfig.model_fields) - _STAGE_BOOKKEEPING_FIELDS


def _stage_params_to_fields(params: dict[str, Any], allowed: frozenset[str]) -> dict[str, Any]:
    """Keep only parameters that are config fields and carry a value."""
    return {key: value for key, value in params.items() if key in allowed and value is not None}


def _config_fields_to_params(config: Any, allowed: frozenset[str]) -> dict[str, float | int]:
    """Collect the non-empty method parameter fields of a stage config."""
    result: dict[str, float | int] = {}
    for name in sorted(allowed):
        value = getattr(config, name, None)
        if value is not None:
            result[name] = value
    return result


def to_v01_preprocessing_config(view: PreprocessingConfigView) -> PreprocessingConfig:
    """Convert GUI PreprocessingConfigView to V01 PreprocessingConfig domain model.

    Parameter values come from ``*_params`` when present; otherwise the legacy
    scalar fields are used, so views without ``*_params`` map exactly as before.
    """
    validity = ValidityFilterConfig(
        enabled=view.validity_filter_enabled,
        method="gaze_valid" if view.validity_filter_enabled and view.validity_filter_method == "gaze_valid" else "none",
        exclude_blinks=view.exclude_blinks,
        blink_padding_ms=view.blink_padding_ms,
        exclude_out_of_frame=view.exclude_out_of_frame,
    )
    smoothing_fields: dict[str, Any] = {
        "window_ms": view.smoothing_window_ms if view.smoothing_enabled else None,
    }
    if view.smoothing_enabled:
        smoothing_fields.update(_stage_params_to_fields(view.smoothing_params, _SMOOTHING_PARAM_FIELDS))
    smoothing = SmoothingConfig(
        enabled=view.smoothing_enabled,
        method=view.smoothing_filter if view.smoothing_enabled else "none",
        **smoothing_fields,
    )
    interpolation_fields: dict[str, Any] = {
        "max_gap_ms": view.interpolation_max_gap_ms if view.interpolation_enabled else None,
    }
    if view.interpolation_enabled:
        interpolation_fields.update(
            _stage_params_to_fields(view.interpolation_params, _INTERPOLATION_PARAM_FIELDS)
        )
    interpolation = InterpolationConfig(
        enabled=view.interpolation_enabled,
        method=view.interpolation_method if view.interpolation_enabled else "none",
        **interpolation_fields,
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
        smoothing_params=_config_fields_to_params(smoothing, _SMOOTHING_PARAM_FIELDS) if smoothing.enabled else {},
        interpolation_params=(
            _config_fields_to_params(interpolation, _INTERPOLATION_PARAM_FIELDS) if interpolation.enabled else {}
        ),
        exclude_blinks=validity.exclude_blinks,
        blink_padding_ms=validity.blink_padding_ms,
        exclude_out_of_frame=validity.exclude_out_of_frame,
    )


def _to_method_view(method: Any) -> PreprocessingMethodView:
    """Map one Core ``PreprocessingMethodDTO`` onto the GUI method view."""
    return PreprocessingMethodView(
        stage=str(method.stage),
        method_id=str(method.method_id),
        display_name=str(translate_core(method.display_name)),
        description=str(translate_core(method.description) or ""),
        parameters=tuple(
            PreprocessingParameterView(
                name=str(p.name),
                label=str(translate_core(p.label)),
                kind=str(p.kind),
                unit=translate_core(p.unit),
                default=p.default,
                minimum=p.minimum,
                maximum=p.maximum,
                required=bool(p.required),
                description=str(translate_core(p.description) or ""),
            )
            for p in method.parameters
        ),
        available=bool(method.available),
        unavailable_reason=translate_core(method.unavailable_reason),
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
        except ValueError as e:  # includes pydantic's ValidationError
            # Show the reason only, not pydantic's dump of the whole input.
            reason = str(e)
            if isinstance(e, ValidationError) and e.errors():
                reason = str(e.errors()[0].get("msg") or reason).removeprefix("Value error, ")
            issues.append(
                UserError(
                    code="INVALID_PREPROCESSING_CONFIG",
                    title=QCoreApplication.translate("V01PreprocessingAdapter", "Invalid preprocessing configuration"),
                    message=QCoreApplication.translate("V01PreprocessingAdapter", "Check the preprocessing settings: {reason}").format(reason=reason),
                    retryable=True,
                )
            )
        return issues

    def list_preprocessing_methods(self) -> list[PreprocessingMethodView]:
        try:
            response = self._engine.list_preprocessing_methods()
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        return [_to_method_view(method) for method in response.methods]

    def _draft_path(self, project_id: str, recording_id: str) -> Path:
        rec_dir = self._engine.recording_path(project_id, recording_id)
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
                    title=QCoreApplication.translate("V01PreprocessingAdapter", "Preprocessing draft file corrupt"),
                    message=QCoreApplication.translate("V01PreprocessingAdapter", "Cannot read the draft file {name}. Check or reset it and try again.").format(name=path.name),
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
                    title=QCoreApplication.translate("V01PreprocessingAdapter", "Preprocessing cancelled"),
                    message=QCoreApplication.translate("V01PreprocessingAdapter", "The preprocessing was cancelled by the user"),
                    retryable=True,
                )

            if summary.preprocess_run_id is None:
                raise UserError(
                    code=summary.error_code or "PREPROCESSING_FAILED",
                    title=QCoreApplication.translate("V01PreprocessingAdapter", "Preprocessing not finished"),
                    message=summary.error_message or QCoreApplication.translate("V01PreprocessingAdapter", "Preprocessing produced no valid output"),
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
        try:
            processed_rows = None
            excluded_rows = None
            reconstructed_rows = None
            actual_prep_run_id = None

            if preprocess_run_id:
                run_dir = self._engine.preprocessing_run_dir(project_id, recording_id, preprocess_run_id)
                parquet_path = run_dir / "gaze_samples_processed.parquet"
                if not parquet_path.exists():
                    raise UserError("INPUT_NOT_FOUND", QCoreApplication.translate("V01PreprocessingAdapter", "Preprocessing output not found"), QCoreApplication.translate("V01PreprocessingAdapter", "Preprocessed data not found: {parquet_path}").format(parquet_path=parquet_path), False)
                row_count = self._engine.read_parquet_row_count(parquet_path)
                data_kind = "preprocessed"
                actual_prep_run_id = preprocess_run_id
                run_counts = self._engine.read_preprocessing_run_counts(run_dir / "run.json")
                processed_rows = run_counts.processed_rows
                excluded_rows = run_counts.excluded_rows
                reconstructed_rows = run_counts.reconstructed_rows
            else:
                rec_dir = self._engine.recording_path(project_id, recording_id)
                parquet_path = rec_dir / "gaze_samples.parquet"
                if not parquet_path.exists():
                    raise UserError("INPUT_NOT_FOUND", QCoreApplication.translate("V01PreprocessingAdapter", "Raw data not found"), QCoreApplication.translate("V01PreprocessingAdapter", "Recording data not found: {parquet_path}").format(parquet_path=parquet_path), False)
                row_count = self._engine.read_parquet_row_count(parquet_path)
                data_kind = "canonical_raw"

            # Derive real duration from timestamp column rather than assuming 50Hz
            duration_s = self._engine.read_session_duration_seconds(parquet_path, row_count)

            # Read true scene resolution from recording manifest if present
            rec_dir = self._engine.recording_path(project_id, recording_id)
            scene_res = self._engine.read_scene_resolution_px(rec_dir / "manifest.json")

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
            raise UserError("INPUT_STATUS_FAILED", QCoreApplication.translate("V01PreprocessingAdapter", "Reading the data status failed"), str(e), True) from e

    def list_runs(
        self,
        project_id: str,
        recording_id: str,
    ) -> list[PreprocessingRunSummaryView]:
        runs_dict = self._engine.list_preprocessing_runs(project_id, recording_id)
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
        raise UserError("RUN_NOT_FOUND", QCoreApplication.translate("V01PreprocessingAdapter", "Preprocessing record not found"), QCoreApplication.translate("V01PreprocessingAdapter", "Preprocessing run '{preprocess_run_id}' not found").format(preprocess_run_id=preprocess_run_id), False)
