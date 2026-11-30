"""Source capability checks: pinned artifacts, metric capabilities and physical source capabilities.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from collections.abc import Mapping
from pathlib import Path
import pyarrow.parquet as pq
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.application.dataset_compiler import LEGACY_FEATURE_METRICS
from headgaze_v01.application.statistics_models import RecordingSourceSnapshot, StatisticsDatasetRecipe, ValidationFinding, ValidationSeverity
from headgaze_v01.application.statistics_registry import missing_capabilities
from headgaze_v01.application.statistics_parts._shared import (
    METRIC_REGISTRY,
)


class SourceValidationMixin:
    def _validate_pinned_artifacts(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
        recipe: StatisticsDatasetRecipe | None = None,
    ) -> list[ValidationFinding]:
        """Validate physical schemas only when the recording is materialized.

        Unit/contract fixtures often use an injected ``artifact_loader`` and
        intentionally do not create a recording directory.  In that mode the
        snapshot-level checks above remain authoritative.  For a real project
        directory, however, validation must fail before materialization when a
        pinned artifact or its minimum schema has disappeared.
        """

        root = self.store.filesystem_store.projects_dir() / str(project_id) / "recordings"
        recording_dir = root / str(snapshot.recording_id)
        if not recording_dir.exists():
            return []
        findings: list[ValidationFinding] = []

        def finding(code: str, message: str, action: str) -> None:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code=code,
                    recording_id=snapshot.recording_id,
                    message=message,
                    resolution_action=action,
                )
            )

        external = str(snapshot.analysis_source_id or "original_scene") != "original_scene"
        if external:
            source = self._resolve_analysis_source(project_id, snapshot)
            if source is None or not bool(getattr(source, "available", False)):
                finding(
                    "ANALYSIS_SOURCE_NOT_READY",
                    f"The pinned external source '{snapshot.analysis_source_id}' is unavailable.",
                    "Return to Sync, publish a QA-passing source, and pin it again.",
                )
            else:
                source_artifacts = dict(getattr(source, "artifact_paths", {}) or {})
                for key, label in (
                    ("fixation_transfer_csv", "fixation transfer"),
                    ("event_time_projection_csv", "event projection"),
                ):
                    path = Path(str(source_artifacts.get(key) or ""))
                    if not path.is_file():
                        finding(
                            "ANALYSIS_SOURCE_ARTIFACT_MISSING",
                            f"The external source {label} artifact is missing.",
                            "Re-run Sync and publish a complete immutable source bundle.",
                        )
                video_path = Path(str(getattr(source, "video_path", "") or ""))
                if not video_path.is_file():
                    finding(
                        "ANALYSIS_SOURCE_ARTIFACT_MISSING",
                        "The external source video artifact is missing.",
                        "Repair the Sync source bundle or select another READY source.",
                    )
        else:
            gaze_path = recording_dir / "gaze_samples.parquet"
            if not gaze_path.exists():
                finding(
                    "GAZE_ARTIFACT_MISSING",
                    "The pinned recording has no canonical gaze_samples.parquet artifact.",
                    "Re-import or repair the recording before building the dataset.",
                )
            else:
                try:
                    gaze_fields = set(pq.read_schema(gaze_path).names)
                except Exception as error:
                    finding(
                        "SOURCE_SCHEMA_INVALID",
                        f"The canonical gaze artifact cannot be read: {error}",
                        "Repair the gaze artifact or select another recording.",
                    )
                else:
                    missing_fields = {"scene_frame_index", "gaze_valid"} - gaze_fields
                    if missing_fields:
                        finding(
                            "SOURCE_SCHEMA_INVALID",
                            "Canonical gaze schema is missing: " + ", ".join(sorted(missing_fields)),
                            "Re-import the recording with the V01 canonical gaze schema.",
                        )

            event_paths = (
                recording_dir / "derived" / "events" / snapshot.event_run_id / "events.parquet",
                recording_dir / "derived" / "event_runs" / snapshot.event_run_id / "events.parquet",
            )
            event_path = next((path for path in event_paths if path.exists()), None)
            if event_path is None:
                finding(
                    "EVENT_ARTIFACT_MISSING",
                    f"Pinned Event run '{snapshot.event_run_id}' has no events.parquet artifact.",
                    "Select a completed Event run and pin it again.",
                )
            else:
                try:
                    event_fields = set(pq.read_schema(event_path).names)
                except Exception as error:
                    finding(
                        "SOURCE_SCHEMA_INVALID",
                        f"The pinned Event artifact cannot be read: {error}",
                        "Repair the Event artifact or select another completed run.",
                    )
                else:
                    missing_fields = {"event_id", "event_type"} - event_fields
                    if missing_fields:
                        finding(
                            "SOURCE_SCHEMA_INVALID",
                            "Pinned Event schema is missing: " + ", ".join(sorted(missing_fields)),
                            "Regenerate the Event artifact with event_id and event_type columns.",
                        )

        if snapshot.mapping_status == "VERIFIED":
            mapping_path: Path | None = None
            if external and not snapshot.mapping_artifact_ref:
                finding(
                    "AOI_ARTIFACT_SOURCE_PIN_REQUIRED",
                    "External Statistics requires an explicitly source-pinned AOI mapping artifact.",
                    "Run AOI Define/Mapping for the selected external source, approve its version, and pin it again.",
                )
            try:
                if not (external and not snapshot.mapping_artifact_ref):
                    for filename in ("masks.parquet", "track_state.parquet"):
                        candidate = self._mapping_artifact_file(project_id, snapshot, filename)
                        if candidate.exists():
                            mapping_path = candidate
                            break
            except HeadGazeError:
                mapping_path = None
            if mapping_path is None:
                finding(
                    "AOI_ARTIFACT_MISSING",
                    "The verified AOI mapping artifact referenced by the recipe is missing.",
                    "Reopen AOI Review, approve a mapping version, and pin it again.",
                )
            else:
                try:
                    mapping_fields = set(pq.read_schema(mapping_path).names)
                except Exception as error:
                    finding(
                        "SOURCE_SCHEMA_INVALID",
                        f"The pinned AOI mapping artifact cannot be read: {error}",
                        "Repair the mapping artifact or select another approved version.",
                    )
                else:
                    required = {"frame_idx", "aoi_id"}
                    missing_fields = required - mapping_fields
                    if missing_fields:
                        finding(
                            "SOURCE_SCHEMA_INVALID",
                            "Pinned AOI mapping schema is missing: " + ", ".join(sorted(missing_fields)),
                            "Regenerate the AOI mapping artifact with frame_idx and aoi_id columns.",
                        )
                    if snapshot.mapping_review_data_hash:
                        digest = self._sha256_file(mapping_path)
                        if digest != snapshot.mapping_review_data_hash:
                            finding(
                                "MAPPING_ARTIFACT_CHANGED",
                                "The reviewed AOI mapping artifact changed after the recipe was pinned.",
                                "Pin the current approved mapping version and validate again.",
                            )
                    if external:
                        self._append_external_mapping_findings(
                            findings,
                            snapshot,
                            mapping_path,
                            project_id,
                            finding,
                        )
                    if recipe is not None and any(
                        "aoi_membership" in descriptor.required_features
                        for descriptor in self.compiler.selected_metrics(recipe.feature_ids)
                    ) and "aoi_id" in mapping_fields:
                        try:
                            mapping_ids = {
                                str(item.get("aoi_id") or "").strip().upper()
                                for item in pq.read_table(mapping_path, columns=["aoi_id"]).to_pylist()
                                if str(item.get("aoi_id") or "").strip()
                            }
                        except Exception:
                            mapping_ids = set()
                        if not mapping_ids or mapping_ids.issubset({"UNMAPPED", "N/A", "NA"}):
                            findings.append(
                                ValidationFinding(
                                    severity=ValidationSeverity.WARNING,
                                    code="AOI_MAPPING_NO_ASSIGNED_CELLS",
                                    recording_id=snapshot.recording_id,
                                    message="The pinned AOI mapping contains no usable AOI IDs for an AOI-dependent metric.",
                                    resolution_action="Review the AOI mapping snapshot or choose a non-AOI metric.",
                                    navigation_target="analysis.aoi_tracking",
                                )
                            )

        return findings

    def _validate_metric_capabilities(
        self,
        recipe: StatisticsDatasetRecipe,
        snapshot: RecordingSourceSnapshot,
    ) -> list[ValidationFinding]:
        """Check metric input capabilities against the selected recording."""

        capabilities = self._physical_source_capabilities(recipe.project_id, snapshot)
        if capabilities is None:
            return []
        findings: list[ValidationFinding] = []
        metric_ids: list[str] = []
        for feature_id in recipe.feature_ids:
            identifier = str(feature_id).strip()
            if METRIC_REGISTRY.get(identifier) is not None:
                metric_ids.append(identifier)
            else:
                metric_ids.extend(LEGACY_FEATURE_METRICS.get(identifier, ()))
        for metric_id in dict.fromkeys(metric_ids):
            descriptor = METRIC_REGISTRY.get(metric_id)
            if descriptor is None or not descriptor.is_available():
                continue
            missing = missing_capabilities(descriptor.required_features, capabilities)
            if missing:
                is_figure = descriptor.output_kind == "figure"
                findings.append(
                    ValidationFinding(
                        severity=(ValidationSeverity.ERROR if is_figure else ValidationSeverity.WARNING),
                        code=("FIGURE_CAPABILITY_REQUIRED" if is_figure else "STATISTICS_CAPABILITY_MISSING"),
                        recording_id=snapshot.recording_id,
                        feature_id=metric_id,
                        message=(
                            f"Metric '{metric_id}' requires source capabilities: "
                            + ", ".join(missing)
                        ),
                        resolution_action=(
                            "Pin a verified effective fixation-to-AOI Mapping/Review for this source before selecting the graph."
                            if is_figure
                            else "The selected metric will be exported with an explicit MISSING status for unavailable source inputs."
                        ),
                    )
                )
        return findings

    def _resolve_analysis_source(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ):
        """Resolve an explicit source without ever falling back to original."""
        source_id = str(snapshot.analysis_source_id or "original_scene")
        if source_id == "original_scene" or self._analysis_source_service is None:
            return None
        try:
            return self._analysis_source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=str(project_id or ""),
                    recording_id=snapshot.recording_id,
                    source_id=source_id,
                )
            )
        except Exception:
            return None

    def _physical_source_capabilities(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ) -> set[str] | None:
        root = self.store.filesystem_store.projects_dir() / str(project_id) / "recordings"
        recording_dir = root / str(snapshot.recording_id)
        if not recording_dir.exists():
            return None
        external = str(snapshot.analysis_source_id or "original_scene") != "original_scene"
        if external:
            capabilities: set[str] = set()
            source = self._resolve_analysis_source(project_id, snapshot)
            if source is None or not bool(getattr(source, "available", False)):
                return capabilities
            try:
                transfer_rows = tuple(
                    self._analysis_source_service.fixation_transfer_rows(
                        project_id,
                        snapshot.recording_id,
                        snapshot.analysis_source_id,
                    )
                )
            except Exception:
                transfer_rows = ()
            # Capability describes the presence of the canonical source
            # reader, not whether its QA verdict is currently positive.  A
            # transfer row marked UNMAPPED (or requiring manual review) is
            # still a source observation and must remain available to
            # Statistics for diagnostics/audit.
            if transfer_rows:
                capabilities.add("gaze")
                capabilities.add("events")  # fixation transfer is event-scoped
            try:
                projection_rows = tuple(
                    self._analysis_source_service.event_time_projection_rows(
                        project_id,
                        snapshot.recording_id,
                        snapshot.analysis_source_id,
                    )
                )
            except Exception:
                projection_rows = ()
            # Do not make event capability depend on projection_status.  The
            # canonical projection reader intentionally returns unprojected
            # rows with their stable event IDs for downstream QC.
            if projection_rows:
                capabilities.add("events")

            mapping_path = None
            if snapshot.mapping_artifact_ref:
                try:
                    mapping_path = self._mapping_artifact_file(
                        project_id, snapshot, "track_state.parquet"
                    )
                except HeadGazeError:
                    mapping_path = None
            if mapping_path is not None and mapping_path.exists():
                try:
                    rows = pq.read_table(
                        mapping_path,
                        columns=["analysis_source_id", "state", "aoi_id"],
                    ).to_pylist()
                except Exception:
                    rows = []
                if rows and all(
                    str(row.get("analysis_source_id") or "") == snapshot.analysis_source_id
                    for row in rows
                ):
                    capabilities.add("aoi_membership")
            if self._has_pinned_effective_fixation_assignment(project_id, snapshot):
                capabilities.add("effective_fixation_assignment")
                capabilities.add("fixations")
            if snapshot.epoch_v2_revision_id:
                capabilities.add("epochs")
            return capabilities
        capabilities: set[str] = set()
        if snapshot.epoch_v2_revision_id:
            capabilities.add("epochs")
        gaze_path = recording_dir / "gaze_samples.parquet"
        if gaze_path.exists():
            capabilities.add("gaze")
            try:
                fields = set(pq.read_schema(gaze_path).names)
            except Exception:
                fields = set()
            if {"left_pupil_size_mm", "right_pupil_size_mm"} & fields:
                capabilities.add("pupil")
        event_paths = (
            recording_dir / "derived" / "events" / snapshot.event_run_id / "events.parquet",
            recording_dir / "derived" / "event_runs" / snapshot.event_run_id / "events.parquet",
        )
        if any(path.exists() for path in event_paths):
            capabilities.add("events")
        try:
            mapping_path = self._mapping_artifact_file(project_id, snapshot, "track_state.parquet")
        except HeadGazeError:
            mapping_path = recording_dir / "derived" / "aoi" / "track_state.parquet"
        if mapping_path.exists() and snapshot.mapping_status == "VERIFIED":
            capabilities.add("aoi_membership")
        if self._has_pinned_effective_fixation_assignment(project_id, snapshot):
            capabilities.add("effective_fixation_assignment")
            capabilities.add("fixations")
        return capabilities
