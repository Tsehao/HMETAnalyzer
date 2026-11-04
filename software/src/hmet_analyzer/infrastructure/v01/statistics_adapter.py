"""HeadGaze V01 adapter for the StatisticsPort boundary."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Sequence

import pyarrow.parquet as pq

from headgaze_v01.api.contracts import (
    ExportAnalysisDatasetRequest,
    GetAnalysisDatasetRecipeRequest,
    GetAnalysisDatasetPreviewRequest,
    GetAnalysisDatasetSummaryRequest,
    GetAnalysisDatasetReadinessRequest,
    GetAnalysisDatasetExportReceiptRequest,
    ListAnalysisDatasetExportReceiptsRequest,
    ListAnalysisDatasetRecipesRequest,
    ListAnalysisDatasetSummariesRequest,
    GetEpochDesignRequest,
    GetEpochSectionRevisionRequest,
    ListEventRunsRequest,
    ListRecordingsRequest,
    MaterializeAnalysisDatasetRequest,
    SaveAnalysisDatasetRecipeRequest,
    ValidateAnalysisDatasetRecipeRequest,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.review_revision_service import ReviewRevisionService
from headgaze_v01.application.statistics_models import (
    GroupStatisticsComputationRequest,
    RecipeValidationView,
    StatisticsComputationSpec,
    StatisticsDatasetRecipe,
    StatisticsDatasetPreviewPage,
    StatisticsDatasetSummary,
    StatisticsDatasetExportOptions,
    StatisticsDatasetExportReceipt,
    StatisticsDatasetReadiness,
    StatisticsResultBundle,
)
from headgaze_v01.application.statistics_registry import (
    MetricRegistry,
    PresetRegistry,
    build_metric_registry,
    build_preset_registry,
    missing_capabilities,
)
from headgaze_v01.application.relative_media import (
    load_relative_media_manifest,
    relative_source_identity_status,
    resolve_declared_media_path,
)
from headgaze_v01.domain.manifests import RecordingManifest

from hmet_analyzer.application.dto.common import CapabilityState, ProgressSink, ProgressView
from hmet_analyzer.application.dto.aoi import AoiDefinitionView
from hmet_analyzer.application.dto.analysis_source import AnalysisSourceView
from hmet_analyzer.application.dto.statistics import (
    AoiMappingSourceView,
    AnalysisDatasetExportReceiptView,
    EpochV2CatalogView,
    EpochV2ConditionView,
    EpochV2FactorView,
    EpochV2LevelView,
    EpochV2SectionView,
    GroupCompatibilityView,
    MetricDescriptorView,
    ParticipantChoiceView,
    RecordingStatisticsSourceView,
    StatisticsPresetView,
    SourceCandidateView,
    StatisticsDatasetView,
    StatisticsExportReceiptView,
    StatisticsExportRequestView,
    StatisticsRecipeView,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.ports.statistics_port import StatisticsPort
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


# Reason sentences for ``RecordingStatisticsSourceView.readiness_code``.  The
# precedence itself lives in ``V01StatisticsAdapter._readiness_for_source``;
# this table only keeps the wording in one place.  A failed Epoch read must
# never reuse the "this source has no intervals" sentence: the two states need
# different user actions.
_READINESS_REASONS: dict[str, str] = {
    "NO_EVENTS": "缺少可用事件运行",
    "SOURCE_UNAVAILABLE": "当前分析源不可用",
    "SOURCE_INCOMPATIBLE": "视频或来源与冻结快照不一致",
    "EPOCH_UNKNOWN": "未读取到 Epoch V2 目录",
    "EPOCH_UNAVAILABLE": "Epoch V2 目录不可用",
    "EPOCH_READ_ERROR": "Epoch 区间读取失败（不是没有区间）",
    "EPOCH_SOURCE_MISMATCH": "Epoch 区间属于另一个分析源",
    "EPOCH_NO_SECTIONS": "当前分析源没有 Epoch 区间",
    "EPOCH_NOT_FINALIZED": "Epoch 区间尚未确认（{status}）",
}


def _is_sha256_digest(value: object) -> bool:
    """Return whether a source-provided fingerprint is a complete SHA-256."""
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(character in "0123456789abcdef" for character in value.casefold())


class V01StatisticsAdapter(StatisticsPort):
    """Keep UI source selection explicit while delegating storage to V01."""

    def __init__(self, engine) -> None:
        self._engine = engine
        self._metric_registry: MetricRegistry = build_metric_registry()
        self._preset_registry: PresetRegistry = build_preset_registry(self._metric_registry)
        mapping_versions = getattr(engine, "mapping_version_service", None)
        self._review_revisions = (
            ReviewRevisionService(
                engine.store,
                mapping_versions,
                getattr(engine, "analysis_source_service", None),
            )
            if mapping_versions is not None and hasattr(engine, "store")
            else None
        )
        statistics_service = getattr(engine, "statistics_service", None)
        setter = getattr(statistics_service, "set_effective_mapping_loader", None)
        if callable(setter) and self._review_revisions is not None:
            setter(self._load_effective_mapping)
        fixation_setter = getattr(
            statistics_service, "set_effective_fixation_aoi_loader", None
        )
        if callable(fixation_setter) and self._review_revisions is not None:
            fixation_setter(self._load_effective_fixation_aoi_assignments)

    @property
    def capability(self) -> CapabilityState:
        return CapabilityState.REAL

    @staticmethod
    def _path_safe_dataset(dataset):
        """Strip internal project artifact paths before crossing into Qt."""

        path_fields = (
            "manifest_path",
            "source_snapshot_path",
            "observations_path",
            "cell_summaries_path",
            "quality_report_path",
            "analysis_long_path",
            "figure_specs_path",
            "analysis_cell_path",
            "unmapped_observations_path",
            "exclusion_report_path",
            "data_dictionary_path",
            "data_dictionary_json_path",
        )
        update = {name: "" for name in path_fields if hasattr(dataset, name)}
        return dataset.model_copy(update=update) if update else dataset

    def list_metric_catalog(
        self,
        capabilities: Sequence[str] | None = None,
    ) -> tuple[MetricDescriptorView, ...]:
        # Keep catalog projection in one V01 registry.  Adapter and compiler
        # therefore cannot drift into separate metric definitions.
        available_features = {str(item) for item in capabilities} if capabilities is not None else None
        return tuple(
            MetricDescriptorView(
                metric_id=item.metric_id,
                display_name=item.display_name,
                category=item.category,
                unit=item.unit,
                value_type=item.value_type,
                required_features=item.required_features,
                supported_analysis_units=item.supported_analysis_units,
                definition=item.definition,
                denominator_semantics=item.denominator_semantics,
                # Scalar measures remain selectable and carry cell-level
                # missing statuses. A figure needs the actual pinned
                # fixation-assignment capability before it can exist, so its
                # source gate disables selection when the selected catalog
                # cannot prove that capability.
                availability=(
                    item.is_available()
                    and (
                        item.output_kind != "figure"
                        or (
                            available_features is not None
                            and not bool(missing_capabilities(item.required_features, available_features))
                        )
                    )
                ),
                unavailable_reason=(
                    item.unavailable_reason
                    if not item.is_available()
                    else (
                        "Requires completed event data and a valid pinned effective fixation-to-AOI Mapping/Review for the selected source."
                        if item.output_kind == "figure"
                        and (
                            available_features is None
                            or bool(missing_capabilities(item.required_features, available_features))
                        )
                        else None
                    )
                    if item.output_kind == "figure"
                    else (
                        "Selected source will report MISSING without: "
                        + ", ".join(missing_capabilities(item.required_features, available_features))
                        if available_features is not None
                        and missing_capabilities(item.required_features, available_features)
                        else None
                    )
                ),
                version=item.version,
                producer_version=item.producer_version,
                zero_semantics=item.zero_semantics,
                missing_semantics=item.missing_semantics,
                not_applicable_semantics=item.not_applicable_semantics,
                analysis_role=item.analysis_role or "dependent",
                dimension_scope=item.dimension_scope or "global",
                supported_representations=item.supported_representations,
                default_aggregation=item.default_aggregation or "mean",
                measure_level=item.measure_level or "scale",
                output_kind=item.output_kind,
            )
            for item in self._metric_registry.definitions
        )

    def list_presets(
        self,
        capabilities: Sequence[str] | None = None,
    ) -> tuple[StatisticsPresetView, ...]:
        """Return recipe templates without creating a recipe or touching project data."""
        # Presets are projected from the same registry as metric catalog.
        return tuple(
            StatisticsPresetView(
                preset_id=item.preset_id,
                display_name=item.display_name,
                description=item.description,
                scope=item.scope,
                metric_ids=item.metric_ids,
                recommended_analysis_unit=item.recommended_analysis_unit,
                figure_type=item.figure_type,
                required_features=item.required_features,
                availability=self._preset_registry.availability(item, capabilities)[0],
                unavailable_reason=self._preset_registry.availability(item, capabilities)[1],
                version=item.version,
            )
            for item in self._preset_registry.definitions
        )

    def list_participants(self, project_id: str) -> tuple[ParticipantChoiceView, ...]:
        try:
            recordings = self._engine.list_recordings(ListRecordingsRequest(project_id=project_id, limit=500, offset=0)).recordings
            grouped: dict[str, list[object]] = {}
            labels: dict[str, str] = {}
            for item in recordings:
                display_label = self._recording_display_label(project_id, item.recording_id, item)
                participant_id = self._participant_key(item, display_label)
                grouped.setdefault(participant_id, []).append(item)
                labels.setdefault(participant_id, display_label)
            return tuple(
                ParticipantChoiceView(
                    participant_id=participant_id,
                    display_name=labels.get(participant_id, participant_id),
                    recording_count=len(items),
                )
                for participant_id, items in sorted(grouped.items())
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def list_recording_sources(
        self, project_id: str, participant_id: str
    ) -> tuple[RecordingStatisticsSourceView, ...]:
        try:
            recordings = self._engine.list_recordings(ListRecordingsRequest(project_id=project_id, limit=500, offset=0)).recordings
            selected = [
                item for item in recordings
                if self._participant_key(
                    item,
                    self._recording_display_label(project_id, item.recording_id, item),
                ) == participant_id
            ]
            return self._build_recording_source_views(project_id, selected)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def list_project_recording_sources(
        self, project_id: str
    ) -> tuple[RecordingStatisticsSourceView, ...]:
        """List every project recording without a participant filter.

        The multi-recording Page9 workflow selects recordings directly from
        the project catalog; the participant stays an optional provenance
        attribute of each pinned snapshot instead of a required entry filter.
        """
        try:
            recordings = self._engine.list_recordings(ListRecordingsRequest(project_id=project_id, limit=500, offset=0)).recordings
            return self._build_recording_source_views(project_id, recordings)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def _build_recording_source_views(
        self, project_id: str, recordings
    ) -> tuple[RecordingStatisticsSourceView, ...]:
        aoi_definitions = self._list_aoi_definitions(project_id)
        result: list[RecordingStatisticsSourceView] = []
        for recording in recordings:
            participant_id = self._participant_key(
                recording,
                self._recording_display_label(project_id, recording.recording_id, recording),
            )
            result.append(
                self._source_for_recording(
                    project_id,
                    recording.recording_id,
                    participant_id,
                    recording,
                    aoi_definitions=aoi_definitions,
                )
            )
        return tuple(result)

    def _participant_key(self, recording, display_label: str) -> str:
        """Return the stable grouping key used by recipe/source lookups."""
        return str(getattr(recording, "participant_id", None) or display_label or recording.recording_id)

    def _recording_display_label(self, project_id: str, recording_id: str, recording) -> str:
        """Resolve the imported child-folder label used by prior analysis pages.

        New manifests persist ``participant_id``; older imports keep the same
        value in the canonical ``participant_label`` column.  Statistics
        resolves this in the adapter so Page9 never reads V01 files directly.
        """
        persisted = str(getattr(recording, "participant_id", None) or "").strip()
        if persisted:
            return persisted
        store = getattr(self._engine, "store", None) or getattr(self._engine, "filesystem_store", None)
        if store is not None:
            recording_dir = store.recording_path(project_id, recording_id)
            for candidate in (
                recording_dir / "gaze_samples.parquet",
                recording_dir / "canonical" / "gaze_samples.parquet",
            ):
                if not candidate.exists():
                    continue
                try:
                    table = pq.read_table(candidate, columns=["participant_label"])
                    if table.num_rows and "participant_label" in table.column_names:
                        label = str(table["participant_label"][0].as_py() or "").strip()
                        if label:
                            return label
                except Exception:
                    # A broken optional label must not prevent source listing;
                    # the UUID remains the honest identity fallback.
                    continue
        return str(recording_id)

    def _source_for_recording(
        self,
        project_id: str,
        recording_id: str,
        participant_id: str,
        recording,
        *,
        aoi_definitions: tuple[AoiDefinitionView, ...] = (),
    ):
        display_label = self._recording_display_label(project_id, recording_id, recording)
        analysis_sources = self._analysis_sources_for_recording(project_id, recording_id)
        active_analysis_source = next(
            (
                item
                for item in analysis_sources
                if bool(getattr(item, "selected", False))
            ),
            next(
                (
                    item
                    for item in analysis_sources
                    if str(getattr(item, "source_id", "")) == "original_scene"
                ),
                None,
            ),
        )
        active_source_id = str(
            getattr(active_analysis_source, "source_id", "original_scene")
            or "original_scene"
        )
        active_source_kind = str(
            getattr(active_analysis_source, "kind", "original_scene")
            or "original_scene"
        )
        # A resolved source row is authoritative.  When no row resolves at all,
        # a real source catalog (resolver present but empty for this recording)
        # means the pinned source is unusable, while a legacy engine without a
        # catalog still means the implicit — and available — original scene.
        if active_analysis_source is None:
            source_available = not callable(
                getattr(self._engine, "list_analysis_sources", None)
            )
        else:
            source_available = bool(
                getattr(
                    active_analysis_source,
                    "available",
                    active_source_kind == "original_scene",
                )
            )
        source_event_run_id = self._event_source_identity(active_analysis_source)
        source_frame_index_base = int(
            getattr(active_analysis_source, "frame_index_base", 0) or 0
        )
        event_candidates: list[SourceCandidateView] = []
        try:
            event_runs = self._engine.list_event_runs(ListEventRunsRequest(project_id=project_id, recording_id=recording_id)).event_runs
        except HeadGazeError:
            event_runs = []
        for index, run in enumerate(event_runs):
            event_candidates.append(
                SourceCandidateView(
                    source_id=run.event_run_id,
                    status=str(getattr(run, "status", "COMPLETED")).upper(),
                    created_at_utc=str(getattr(run, "created_at_utc", "")),
                    display_summary=str(getattr(run, "algorithm_id", "event")),
                    algorithm_hash=str(getattr(run, "parameters_sha256", None) or ""),
                    suggested=index == len(event_runs) - 1,
                )
            )
        if (
            active_source_kind == "synced_external"
            and source_event_run_id
            and not any(item.source_id == source_event_run_id for item in event_candidates)
            and "event_time_projection"
            in tuple(getattr(active_analysis_source, "event_capabilities", ()) or ())
        ):
            # External EVT rows live in the immutable Sync source bundle and
            # do not necessarily have a native ``list_event_runs`` record.
            # Materialize an exact source candidate from that manifest pin;
            # this is not a latest-run fallback and remains unavailable when
            # the projection capability is absent.  A vendor-native source
            # intentionally has no EventService run ID; ``vendor_native`` is
            # the stable source-local identity recorded in the Sync manifest.
            event_candidates.append(
                SourceCandidateView(
                    source_id=source_event_run_id,
                    status="COMPLETED",
                    created_at_utc=str(
                        getattr(active_analysis_source, "created_at_utc", "") or ""
                    ),
                    display_summary="Sync event projection",
                    algorithm_hash="",
                    suggested=True,
                )
            )

        review = None
        try:
            review = self._engine.aoi_review_service.get_review(project_id, recording_id)
        except Exception:
            review = None
        aoi_mapping = None
        recording_dir = self._engine.store.recording_path(project_id, recording_id)
        graph_path = recording_dir / "derived" / "aoi" / "review" / "mapping_graph.json"
        approved_version = None
        if graph_path.exists():
            get_approved = self._engine.mapping_version_service.get_approved_version_for_recording
            try:
                approved_version = get_approved(
                    project_id,
                    recording_id,
                    active_source_id,
                )
            except TypeError:
                # Legacy injected services may not accept a source argument;
                # the explicit source check below keeps that compatibility
                # fallback fail-closed.
                approved_version = get_approved(project_id, recording_id)
            if approved_version is not None and str(
                getattr(approved_version, "analysis_source_id", "original_scene")
                or "original_scene"
            ) != active_source_id:
                approved_version = None
            if approved_version is not None:
                mapping_hash = self._mapping_artifact_hash(
                    project_id, recording_id, approved_version.version_id
                )
                try:
                    effective_snapshot = self._effective_snapshot_for_version(
                        project_id, recording_id, approved_version
                    )
                except Exception:
                    # A source-specific version can be listed before its
                    # Review snapshot is complete.  Keep Page9 truthful and
                    # let the domain validator report BLOCKED/INVALID rather
                    # than failing source discovery or falling back to the
                    # original-scene snapshot.
                    effective_snapshot = None
                aoi_mapping = AoiMappingSourceView(
                    recording_id=recording_id,
                    mapping_lineage_revision_id=approved_version.version_id,
                    mapping_verification_id=f"MAPPING_APPROVAL_{approved_version.version_id}",
                    mapping_review_data_hash=mapping_hash,
                    status="VERIFIED",
                    verified_at_utc=approved_version.created_at_utc,
                    verified_by=approved_version.created_by,
                    mapping_run_id=approved_version.mapping_run_id,
                    mapping_version_id=approved_version.version_id,
                    mapping_version_status=approved_version.status.value.upper(),
                    approved_for_statistics=approved_version.approved_for_statistics,
                    review_enabled=True,
                    mapping_effective_snapshot_hash=(
                        effective_snapshot.snapshot_hash
                        if effective_snapshot is not None
                        else None
                    ),
                    analysis_source_id=str(
                        getattr(approved_version, "analysis_source_id", active_source_id)
                        or active_source_id
                    ),
                    analysis_source_kind=str(
                        getattr(approved_version, "analysis_source_kind", active_source_kind)
                        or active_source_kind
                    ),
                    source_video_sha256=getattr(
                        approved_version, "source_video_sha256", None
                    ) or (
                        getattr(active_analysis_source, "video_sha256", None)
                        if active_source_kind == "synced_external"
                        else None
                    ),
                    transfer_run_id=getattr(approved_version, "transfer_run_id", None) or (
                        getattr(active_analysis_source, "transfer_run_id", None)
                        if active_source_kind == "synced_external"
                        else None
                    ),
                    alignment_id=getattr(approved_version, "alignment_id", None) or (
                        getattr(active_analysis_source, "alignment_id", None)
                        if active_source_kind == "synced_external"
                        else None
                    ),
                    event_projection_id=getattr(approved_version, "event_projection_id", None) or (
                        getattr(active_analysis_source, "event_projection_id", None)
                        if active_source_kind == "synced_external"
                        else None
                    ),
                )
            else:
                aoi_mapping = AoiMappingSourceView(
                    recording_id=recording_id,
                    mapping_lineage_revision_id="UNAPPROVED_MAPPING",
                    mapping_verification_id="",
                    mapping_review_data_hash="",
                    status="REVIEW_REQUIRED",
                    mapping_version_status="NEEDS_VERIFICATION",
                    review_enabled=True,
                    analysis_source_id=active_source_id,
                    analysis_source_kind=active_source_kind,
                    source_video_sha256=(
                        getattr(active_analysis_source, "video_sha256", None)
                        if active_source_kind == "synced_external"
                        else None
                    ),
                    transfer_run_id=(
                        getattr(active_analysis_source, "transfer_run_id", None)
                        if active_source_kind == "synced_external"
                        else None
                    ),
                    alignment_id=(
                        getattr(active_analysis_source, "alignment_id", None)
                        if active_source_kind == "synced_external"
                        else None
                    ),
                    event_projection_id=(
                        getattr(active_analysis_source, "event_projection_id", None)
                        if active_source_kind == "synced_external"
                        else None
                    ),
                )
        elif review is not None:
            aoi_mapping = AoiMappingSourceView(
                recording_id=recording_id,
                mapping_lineage_revision_id=(
                    getattr(review, "mapping_lineage_revision_id", None)
                    or f"MAPREV_{recording_id}_{getattr(review, 'current_data_revision', 0)}"
                ),
                mapping_verification_id=(
                    getattr(review, "verification_id", None)
                    or f"VERIFY_{getattr(review, 'verified_data_hash', '') or 'missing'}"
                ),
                mapping_review_data_hash=getattr(review, "verified_data_hash", "") or "",
                status=str(getattr(review, "status", "UNREVIEWED")),
                verified_at_utc=getattr(review, "verified_at_utc", None),
                verified_by=getattr(review, "verified_by", None),
                analysis_source_id=active_source_id,
                analysis_source_kind=active_source_kind,
            )

        source_hash = str(
            getattr(active_analysis_source, "video_sha256", "") or ""
        ).strip().casefold()
        if _is_sha256_digest(source_hash):
            # The V01 source catalog already carries the authoritative
            # fingerprint when identity has been verified. Reuse it instead
            # of reading a multi-gigabyte video again during statistics
            # catalog construction.
            video_hash = source_hash
        elif active_analysis_source is not None and active_source_kind != "original_scene":
            # A derived/synced source must never inherit the original scene's
            # fingerprint when its own pinned source identity is unavailable.
            video_hash = ""
        else:
            video_hash = self._video_fingerprint(project_id, recording_id, recording)
        total_frames = recording.scene_frames_total or 0
        if active_analysis_source is not None:
            source_frames = int(getattr(active_analysis_source, "total_frames", 0) or 0)
            if source_frames > 0:
                total_frames = source_frames
        event = event_candidates[-1] if event_candidates else None
        if active_source_kind == "synced_external":
            # A synced source is a closed bundle: its projected event rows are
            # only valid for the event identity recorded in the source
            # manifest.  Never silently substitute the latest native event
            # run; ``_event_source_identity`` supplies ``vendor_native`` for
            # the explicit vendor fallback case.
            event = (
                next(
                    (
                        candidate
                        for candidate in event_candidates
                        if candidate.source_id == source_event_run_id
                    ),
                    None,
                )
                if source_event_run_id
                else None
            )
        elif source_event_run_id:
            selected_event_id = source_event_run_id
            event = next(
                (candidate for candidate in event_candidates if candidate.source_id == selected_event_id),
                event,
            )
        default_snapshot = None
        epoch_v2 = self._epoch_v2_catalog_for_recording(
            project_id, recording_id, active_source_id
        )
        if event is not None:
            # A recording with usable events but no AOI mapping is still a
            # valid statistics source: the request decides whether AOI is
            # required.  The mapping pins stay empty instead of being faked.
            from headgaze_v01.application.statistics_models import RecordingSourceSnapshot
            default_snapshot = RecordingSourceSnapshot(
                recording_id=recording_id,
                participant_id=participant_id,
                recording_name=display_label or participant_id or recording_id,
                event_run_id=event.source_id,
                event_run_state=event.status,
                event_algorithm_hash=event.algorithm_hash,
                event_artifacts_available=(
                    self._event_artifacts_available(project_id, recording_id, event.source_id)
                    if active_source_kind == "original_scene"
                    else bool(
                        active_analysis_source is not None
                        and getattr(active_analysis_source, "event_projection_id", None)
                        and "event_time_projection"
                        in tuple(
                            getattr(active_analysis_source, "event_capabilities", ())
                            or ()
                        )
                    )
                ),
                mapping_lineage_revision_id=(
                    aoi_mapping.mapping_lineage_revision_id
                    if aoi_mapping is not None
                    else ""
                ),
                mapping_verification_id=(
                    aoi_mapping.mapping_verification_id
                    if aoi_mapping is not None
                    else ""
                ),
                mapping_review_data_hash=(
                    aoi_mapping.mapping_review_data_hash
                    if aoi_mapping is not None
                    else ""
                ),
                # Never claim VERIFIED without a mapping; the domain's AOI
                # dependency check reads this status.
                mapping_status=(
                    aoi_mapping.status if aoi_mapping is not None else "UNREVIEWED"
                ),
                mapping_run_id=(
                    aoi_mapping.mapping_run_id if aoi_mapping is not None else None
                ),
                mapping_version_id=(
                    aoi_mapping.mapping_version_id
                    if aoi_mapping is not None
                    else None
                ),
                mapping_version_status=(
                    aoi_mapping.mapping_version_status
                    if aoi_mapping is not None
                    else None
                ),
                mapping_approved_for_statistics=(
                    aoi_mapping.approved_for_statistics
                    if aoi_mapping is not None
                    else False
                ),
                mapping_review_enabled=(
                    aoi_mapping.review_enabled if aoi_mapping is not None else False
                ),
                mapping_artifact_ref=(approved_version.artifact_ref if approved_version is not None else None),
                mapping_effective_snapshot_hash=(
                    aoi_mapping.mapping_effective_snapshot_hash
                    if aoi_mapping is not None
                    else None
                ),
                epoch_v2_revision_id=(
                    epoch_v2.revision_id
                    if epoch_v2 is not None and epoch_v2.revision_id
                    else None
                ),
                epoch_v2_revision_status=(
                    epoch_v2.status
                    if epoch_v2 is not None and epoch_v2.status not in {"", "UNAVAILABLE"}
                    else None
                ),
                epoch_design_revision_id=(
                    epoch_v2.design_revision_id
                    if epoch_v2 is not None and epoch_v2.design_revision_id
                    else None
                ),
                video_sha256=video_hash,
                total_frames=total_frames,
                frame_index_base=source_frame_index_base,
                analysis_source_id=active_source_id,
                analysis_source_kind=active_source_kind,
                analysis_source_status=str(
                    getattr(active_analysis_source, "status", "ORIGINAL_READY")
                    if active_analysis_source is not None
                    else "ORIGINAL_READY"
                ),
                analysis_source_manifest_sha256=(
                    getattr(active_analysis_source, "manifest_sha256", None)
                    if active_analysis_source is not None
                    else None
                ),
                sync_transfer_run_id=(
                    getattr(active_analysis_source, "transfer_run_id", None)
                    if active_source_kind == "synced_external"
                    else None
                ),
                sync_alignment_id=(
                    getattr(active_analysis_source, "alignment_id", None)
                    if active_source_kind == "synced_external"
                    else None
                ),
                sync_event_projection_id=(
                    getattr(active_analysis_source, "event_projection_id", None)
                    or f"event_projection:{getattr(active_analysis_source, 'transfer_run_id', '')}"
                    if active_source_kind == "synced_external"
                    and getattr(active_analysis_source, "transfer_run_id", None)
                    else None
                ),
                source_schema_versions=(
                    {"analysis_source": "analysis-source/v1"}
                    if active_source_kind == "synced_external"
                    else {}
                ),
            )
        # Base admission (plan §3.3): usable event/time domain plus confirmed
        # V2 condition ranges.  AOI readiness is a *dependency of the request*,
        # reported through ``aoi_ready``/``readiness_reason``, never an
        # unconditional inclusion gate for overall event metrics.  For a synced
        # external source, a VERIFIED mapping must still match the active synced
        # source; an absent or unverified mapping simply means ``aoi_ready`` is
        # False until the operator requests AOI-scoped metrics.
        source_artifacts_compatible = (
            active_source_kind != "synced_external"
            or aoi_mapping is None
            or str(getattr(aoi_mapping, "status", "") or "").upper() != "VERIFIED"
            or (
                aoi_mapping.approved_for_statistics
                and aoi_mapping.analysis_source_id == active_source_id
                and aoi_mapping.analysis_source_kind == "synced_external"
            )
        )
        status = (
            "READY"
            if default_snapshot is not None
            and source_available
            and source_artifacts_compatible
            and epoch_v2 is not None
            and bool(getattr(epoch_v2, "finalized", False))
            else "BLOCKED"
        )
        # The single primary readiness finding for this recording/source.  It is
        # purely informational here: ``status`` keeps its existing coarse
        # semantics, and an unverified AOI mapping is reported through
        # ``aoi_ready`` instead of overwriting the primary reason.
        readiness_code, readiness_reason = self._readiness_for_source(
            event_candidates=event_candidates,
            source_available=source_available,
            source_artifacts_compatible=source_artifacts_compatible,
            epoch_v2=epoch_v2,
        )
        aoi_ready = bool(
            aoi_mapping is not None
            and str(getattr(aoi_mapping, "status", "") or "").upper() == "VERIFIED"
            and (
                active_source_kind != "synced_external"
                or (
                    aoi_mapping.approved_for_statistics
                    and aoi_mapping.analysis_source_id == active_source_id
                    and aoi_mapping.analysis_source_kind == "synced_external"
                )
            )
        )
        capabilities = self._recording_capabilities(
            project_id,
            recording_id,
            recording,
            event_candidates=event_candidates,
            aoi_mapping=aoi_mapping,
            epoch_v2=epoch_v2,
            default_snapshot=default_snapshot,
            analysis_source=active_analysis_source,
            analysis_source_id=active_source_id,
        )
        return RecordingStatisticsSourceView(
            recording_id=recording_id,
            participant_id=participant_id,
            display_label=display_label,
            event_candidates=tuple(event_candidates),
            aoi_mapping=aoi_mapping,
            video_sha256=video_hash,
            total_frames=total_frames,
            frame_index_base=source_frame_index_base,
            status=status,
            default_snapshot=default_snapshot,
            aoi_definitions=tuple(aoi_definitions),
            capabilities=capabilities,
            analysis_sources=tuple(analysis_sources),
            active_analysis_source_id=active_source_id,
            active_analysis_source_kind=active_source_kind,
            epoch_v2=epoch_v2,
            readiness_code=readiness_code,
            readiness_reason=readiness_reason,
            aoi_ready=aoi_ready,
        )

    @staticmethod
    def _readiness_for_source(
        *,
        event_candidates,
        source_available: bool = True,
        source_artifacts_compatible: bool = True,
        epoch_v2: EpochV2CatalogView | None = None,
    ) -> tuple[str, str]:
        """Return the one primary readiness finding for a recording/source.

        First match wins, so a blocking source problem is never masked by a
        later Epoch hint (and vice versa).  ``("", "")`` means "no finding":
        the caller — not this helper — decides how to render non-blocking
        hints such as an unverified AOI mapping.
        """

        if not event_candidates:
            return "NO_EVENTS", _READINESS_REASONS["NO_EVENTS"]
        if not source_available:
            return "SOURCE_UNAVAILABLE", _READINESS_REASONS["SOURCE_UNAVAILABLE"]
        if not source_artifacts_compatible:
            return "SOURCE_INCOMPATIBLE", _READINESS_REASONS["SOURCE_INCOMPATIBLE"]
        if epoch_v2 is None:
            return "EPOCH_UNKNOWN", _READINESS_REASONS["EPOCH_UNKNOWN"]
        status = str(getattr(epoch_v2, "status", "") or "").strip()
        if status.upper() == "UNAVAILABLE":
            return (
                "EPOCH_UNAVAILABLE",
                str(getattr(epoch_v2, "unavailable_reason", "") or "").strip()
                or _READINESS_REASONS["EPOCH_UNAVAILABLE"],
            )
        reason_code = str(getattr(epoch_v2, "reason_code", "") or "").strip().upper()
        if reason_code == "READ_ERROR":
            return "EPOCH_READ_ERROR", _READINESS_REASONS["EPOCH_READ_ERROR"]
        if reason_code == "SOURCE_MISMATCH":
            return (
                "EPOCH_SOURCE_MISMATCH",
                _READINESS_REASONS["EPOCH_SOURCE_MISMATCH"],
            )
        if reason_code == "NOT_FOUND":
            return "EPOCH_NO_SECTIONS", _READINESS_REASONS["EPOCH_NO_SECTIONS"]
        if not bool(getattr(epoch_v2, "finalized", False)):
            return (
                "EPOCH_NOT_FINALIZED",
                _READINESS_REASONS["EPOCH_NOT_FINALIZED"].format(
                    status=status.upper() or "DRAFT"
                ),
            )
        return "", ""

    @staticmethod
    def _event_source_identity(active_analysis_source) -> str:
        """Resolve the source-local event identity used by a Statistics pin.

        Sync bundles produced from vendor-native events deliberately leave
        ``event_run_id`` empty because no EventService run was minted.  The
        immutable bundle still carries an event projection and a stable
        ``vendor_native`` source identity.  Treating that identity as the
        candidate key keeps the source READY without falling back to an
        unrelated native event run.
        """

        if active_analysis_source is None:
            return ""
        event_run_id = str(
            getattr(active_analysis_source, "event_run_id", "") or ""
        ).strip()
        if event_run_id:
            return event_run_id
        provenance = getattr(active_analysis_source, "provenance", {}) or {}
        if not isinstance(provenance, dict):
            provenance = {}
        value = str(provenance.get("event_source_id") or "").strip()
        if value:
            return value
        lineage = provenance.get("lineage")
        if isinstance(lineage, dict):
            value = str(lineage.get("event_source_id") or "").strip()
            if value:
                return value
        event_source_kind = str(provenance.get("event_source_kind") or "").strip()
        if event_source_kind == "vendor_native_fallback":
            return "vendor_native"
        return ""

    def _epoch_v2_catalog_for_recording(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> EpochV2CatalogView | None:
        """Read project V2 design and, when present, its recording revision."""
        get_design = getattr(self._engine, "get_epoch_design", None)
        get_revision = getattr(self._engine, "get_epoch_section_revision", None)
        if not callable(get_design):
            return None
        try:
            project_design = get_design(GetEpochDesignRequest(project_id=project_id))
        except Exception as error:
            return EpochV2CatalogView(
                recording_id=recording_id,
                analysis_source_id=analysis_source_id,
                status="UNAVAILABLE",
                reason_code="DESIGN_UNAVAILABLE",
                unavailable_reason=str(getattr(error, "message", None) or error),
            )

        revision = None
        revision_reason_code = "NOT_FOUND"
        revision_reason_text: str | None = None
        if callable(get_revision):
            try:
                revision = get_revision(
                    GetEpochSectionRevisionRequest(
                        project_id=project_id,
                        recording_id=recording_id,
                        epoch_revision_id=None,
                        analysis_source_id=analysis_source_id,
                    )
                )
                revision_reason_code = ""
            except Exception as error:
                # A project design is useful for setup even before a recording
                # has a V2 section revision.  It does not make that recording
                # eligible for Epoch-driven statistics — but "no revision",
                # "revision for another source" and "the store is unreadable"
                # must never collapse into the same silent state.
                revision = None
                revision_reason_code, revision_reason_text = self._epoch_v2_reason(
                    error
                )

        design = getattr(revision, "design", None) or project_design
        factors = tuple(
            EpochV2FactorView(
                factor_id=str(getattr(factor, "factor_id", "") or ""),
                display_name=str(getattr(factor, "display_name", "") or ""),
                order=int(getattr(factor, "order", 0) or 0),
                active=bool(getattr(factor, "active", True)),
                levels=tuple(
                    EpochV2LevelView(
                        level_id=str(getattr(level, "level_id", "") or ""),
                        display_name=str(getattr(level, "display_name", "") or ""),
                        order=int(getattr(level, "order", 0) or 0),
                        active=bool(getattr(level, "active", True)),
                    )
                    for level in tuple(getattr(factor, "levels", ()) or ())
                ),
            )
            for factor in tuple(getattr(design, "factors", ()) or ())
        )
        conditions = tuple(
            EpochV2ConditionView(
                condition_id=str(getattr(condition, "condition_id", "") or ""),
                display_name=str(getattr(condition, "display_name", "") or ""),
                color_hex=str(getattr(condition, "color_hex", "") or ""),
                assignments=tuple(
                    (
                        str(getattr(assignment, "factor_id", "") or ""),
                        str(getattr(assignment, "level_id", "") or ""),
                    )
                    for assignment in tuple(getattr(condition, "assignments", ()) or ())
                ),
            )
            for condition in tuple(getattr(revision, "conditions", ()) or ())
        )
        sections = tuple(
            EpochV2SectionView(
                section_id=str(getattr(section, "section_id", "") or ""),
                condition_id=str(getattr(section, "condition_id", "") or ""),
                start_frame_idx=int(getattr(section, "start_frame_idx", 0) or 0),
                end_frame_idx=int(getattr(section, "end_frame_idx", 0) or 0),
                start_time_us=getattr(section, "start_time_us", None),
                end_time_exclusive_us=getattr(section, "end_time_exclusive_us", None),
                time_quality=str(
                    getattr(getattr(section, "time_quality", None), "value", "")
                    or "time_unresolved"
                ),
            )
            for section in tuple(getattr(revision, "sections", ()) or ())
        )
        raw_status = getattr(revision, "status", None)
        status = str(getattr(raw_status, "value", raw_status) or "NO_SECTION_REVISION")
        finalized = status.upper() == "FINALIZED"
        reason_code = revision_reason_code
        unavailable_reason = revision_reason_text
        if reason_code == "" and not finalized:
            # A real revision exists but is not usable yet; keep the store's
            # own status token instead of inventing a second vocabulary.
            reason_code = status.upper() or "DRAFT"
        return EpochV2CatalogView(
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            revision_id=str(getattr(revision, "epoch_revision_id", "") or ""),
            design_revision_id=str(
                getattr(design, "design_revision_id", "")
                or getattr(revision, "design_revision_id", "")
                or ""
            ),
            status=status,
            finalized=finalized,
            reason_code=reason_code,
            factors=factors,
            conditions=conditions,
            sections=sections,
            unavailable_reason=unavailable_reason,
        )

    @staticmethod
    def _epoch_v2_reason(error: object) -> tuple[str, str]:
        """Classify an Epoch V2 read failure into a stable reason token.

        Distinguishing these cases is what lets Page9 say "this recording has
        no intervals for the active source" instead of "the read failed", and
        vice versa.
        """

        raw_code = getattr(error, "code", "")
        # ``ErrorCode`` is a ``str``-mixin Enum, so ``str(member)`` would yield
        # "ErrorCode.X"; always read the value.
        code = str(getattr(raw_code, "value", raw_code) or "").strip().upper()
        message = str(getattr(error, "message", None) or error or "").strip()
        if code == "EPOCH_VIDEO_CHANGED":
            return "SOURCE_MISMATCH", message or "Epoch 区间属于另一个分析源"
        if code == "SOURCE_NOT_READABLE":
            return "READ_ERROR", message or "Epoch 区间不可读取"
        if code == "SOURCE_NOT_FOUND":
            return "NOT_FOUND", message or "当前分析源没有 Epoch 区间"
        if code:
            return code, message or f"Epoch 区间读取失败：{code}"
        return "READ_ERROR", message or "Epoch 区间读取失败"
    def _analysis_sources_for_recording(
        self, project_id: str, recording_id: str
    ) -> tuple[AnalysisSourceView, ...]:
        """Read the shared source catalog through the V01 engine boundary."""
        list_sources = getattr(self._engine, "list_analysis_sources", None)
        if not callable(list_sources):
            return ()
        try:
            from headgaze_v01.api.contracts import ListAnalysisSourcesRequest

            response = list_sources(
                ListAnalysisSourcesRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                )
            )
            from hmet_analyzer.infrastructure.v01.analysis_source_adapter import (
                V01AnalysisSourceAdapter,
            )

            adapter = V01AnalysisSourceAdapter(self._engine)
            return tuple(adapter._view(item) for item in response.sources)
        except Exception:
            return ()

    def _list_aoi_definitions(self, project_id: str) -> tuple[AoiDefinitionView, ...]:
        """Read the project AOI catalog for Page9 display-name projection.

        AOI IDs in ``analysis_long`` remain immutable identity keys.  The
        catalog is optional presentation metadata, so an unavailable or
        malformed AOI library must not make an otherwise usable statistics
        source fail to load.
        """

        service = getattr(self._engine, "aoi_library_service", None)
        list_aois = getattr(service, "list_aois", None)
        if not callable(list_aois):
            return ()
        try:
            items = list_aois(project_id)
        except Exception:
            return ()
        definitions: list[AoiDefinitionView] = []
        for item in tuple(items or ()):
            aoi_id = str(getattr(item, "aoi_id", "") or "").strip()
            name = str(getattr(item, "name", "") or "").strip()
            if not aoi_id or not name:
                continue
            definitions.append(AoiDefinitionView(aoi_id=aoi_id, name=name))
        return tuple(definitions)

    def _recording_capabilities(
        self,
        project_id: str,
        recording_id: str,
        recording,
        *,
        event_candidates,
        aoi_mapping,
        epoch_v2,
        default_snapshot=None,
        analysis_source=None,
        analysis_source_id: str = "original_scene",
    ) -> tuple[str, ...]:
        """Describe the pinned physical capabilities without exposing paths."""

        capabilities: set[str] = set()
        if (
            default_snapshot is not None
            and aoi_mapping is not None
            and str(getattr(aoi_mapping, "status", "") or "").upper() == "VERIFIED"
            and str(getattr(default_snapshot, "mapping_version_id", "") or "").strip()
            and (
                str(analysis_source_id or "original_scene") == "original_scene"
                or (
                    bool(getattr(aoi_mapping, "approved_for_statistics", False))
                    and str(getattr(aoi_mapping, "analysis_source_id", "") or "") == str(analysis_source_id)
                )
            )
        ):
            try:
                effective_assignments = self._load_effective_fixation_aoi_assignments(
                    project_id, default_snapshot
                )
            except Exception:
                effective_assignments = None
            if (
                isinstance(effective_assignments, Mapping)
                and any(str(value or "").strip() for value in effective_assignments.values())
            ):
                capabilities.add("effective_fixation_assignment")
                capabilities.add("fixations")
        store = getattr(self._engine, "store", None) or getattr(
            self._engine,
            "filesystem_store",
            None,
        )
        recording_dir = None
        if store is not None:
            try:
                recording_dir = store.recording_path(project_id, recording_id)
            except Exception:
                recording_dir = None
        gaze_path = recording_dir / "gaze_samples.parquet" if recording_dir is not None else None
        if str(analysis_source_id or "original_scene") != "original_scene":
            # Preserve the exact pinned-Review assignment probe performed
            # above while rebuilding source-specific transfer capabilities.
            if "effective_fixation_assignment" in capabilities:
                effective_assignment_capability = {
                    "effective_fixation_assignment", "fixations"
                }
            else:
                effective_assignment_capability = set()
            capabilities = effective_assignment_capability
            if analysis_source is not None and bool(getattr(analysis_source, "available", False)):
                gaze_capabilities = tuple(
                    getattr(analysis_source, "gaze_capabilities", ()) or ()
                )
                event_capabilities = tuple(
                    getattr(analysis_source, "event_capabilities", ()) or ()
                )
                if "fixation_transfer" in gaze_capabilities:
                    capabilities.add("gaze")
                if "event_time_projection" in event_capabilities:
                    capabilities.add("events")
            if (
                aoi_mapping is not None
                and aoi_mapping.status == "VERIFIED"
                and aoi_mapping.approved_for_statistics
                and aoi_mapping.analysis_source_id == analysis_source_id
            ):
                capabilities.add("aoi_membership")
            if epoch_v2 is not None and epoch_v2.sections_usable():
                capabilities.add("epochs")
            return tuple(sorted(capabilities))
        if gaze_path is not None and gaze_path.exists():
            capabilities.add("gaze")
            try:
                fields = set(pq.read_schema(gaze_path).names)
            except Exception:
                fields = set()
            if {"left_pupil_size_mm", "right_pupil_size_mm"} & fields:
                capabilities.add("pupil")
            if "vendor_event_type" in fields:
                capabilities.add("vendor_events")
        if event_candidates:
            try:
                event_id = str(event_candidates[-1].source_id)
                if self._event_artifacts_available(project_id, recording_id, event_id):
                    capabilities.add("events")
            except Exception:
                pass
        if aoi_mapping is not None and str(getattr(aoi_mapping, "status", "")).upper() == "VERIFIED":
            capabilities.add("aoi_membership")
        if epoch_v2 is not None and epoch_v2.sections_usable():
            capabilities.add("epochs")
        return tuple(sorted(capabilities))

    def _mapping_artifact_hash(self, project_id: str, recording_id: str, version_id: str) -> str:
        masks_path = self._engine.mapping_version_service.artifact_file(
            project_id, recording_id, version_id, "masks.parquet"
        )
        if masks_path.exists():
            return hashlib.sha256(masks_path.read_bytes()).hexdigest()
        track_path = self._engine.mapping_version_service.artifact_file(
            project_id, recording_id, version_id, "track_state.parquet"
        )
        return hashlib.sha256(track_path.read_bytes()).hexdigest() if track_path.exists() else ""

    def _effective_snapshot_for_version(self, project_id: str, recording_id: str, version):
        if self._review_revisions is None:
            return None
        source = self._review_revisions.build_source_snapshot_for_version(
            project_id,
            recording_id,
            version,
        )
        if source is None:
            return None
        return self._review_revisions.get_effective_snapshot(
            source,
            version_id=version.version_id,
        )

    def _load_effective_mapping(self, project_id: str, snapshot):
        """Return frame→AOI assignments from the approved effective snapshot.

        Statistics must consume the same resolved assignment table as Review.
        In particular, an UNASSIGN tombstone keeps its mask but removes the
        AOI from this projection; reading only ``track_state.parquet`` would
        incorrectly resurrect the parent mapping.
        """
        version_id = str(getattr(snapshot, "mapping_version_id", "") or "").strip()
        if not version_id or self._review_revisions is None:
            return None
        version = self._engine.mapping_version_service.get_version(
            project_id,
            snapshot.recording_id,
            version_id,
        )
        effective = self._effective_snapshot_for_version(
            project_id,
            snapshot.recording_id,
            version,
        )
        if effective is None:
            return None
        if snapshot.video_sha256 and effective.source.video_sha256 != snapshot.video_sha256:
            raise HeadGazeError(
                ErrorCode.STATISTICS_VALIDATION_STALE,
                "The effective AOI mapping source video differs from the pinned statistics source.",
            )
        by_frame: dict[int, list[str]] = {}
        for assignment in effective.assignments:
            aoi_id = str(assignment.aoi_id or "").strip()
            assignment_status = getattr(
                assignment.assignment_status,
                "value",
                assignment.assignment_status,
            )
            if str(assignment_status).upper() in {
                "MANUAL_NON_FIXATION",
                "MANUAL_UNASSIGNED",
            }:
                continue
            if not aoi_id or aoi_id == "__fixation__":
                continue
            values = by_frame.setdefault(int(assignment.frame_index), [])
            if aoi_id not in values:
                values.append(aoi_id)
        return by_frame, effective.snapshot_hash

    def _load_effective_fixation_aoi_assignments(self, project_id: str, snapshot):
        """Return one effective AOI per source fixation from pinned Review.

        This is intentionally separate from the frame projection: AOI-grain
        event metrics must not count an event once for every expanded frame.
        ``None`` is retained as an explicit unmapped/non-fixation state.
        """
        version_id = str(getattr(snapshot, "mapping_version_id", "") or "").strip()
        if not version_id or self._review_revisions is None:
            return None
        version = self._engine.mapping_version_service.get_version(
            project_id,
            snapshot.recording_id,
            version_id,
        )
        source = self._review_revisions.build_source_snapshot_for_version(
            project_id,
            snapshot.recording_id,
            version,
        )
        if source is None:
            return None
        if snapshot.video_sha256 and source.video_sha256 != snapshot.video_sha256:
            raise HeadGazeError(
                ErrorCode.STATISTICS_VALIDATION_STALE,
                "The effective fixation AOI source video differs from the pinned statistics source.",
            )
        fixations = self._review_revisions.get_fixations(
            source,
            version_id=version.version_id,
        )
        assignments = {}
        for fixation in fixations:
            fixation_id = str(fixation.fixation_id or "").strip()
            if not fixation_id:
                continue
            aoi_id = str(fixation.effective_aoi_id or "").strip() or None
            assignments[fixation_id] = aoi_id
            # Review identifiers in some imported event tables carry the
            # ``evt:`` namespace while the canonical event artifact stores
            # only the suffix. Retain both exact and source-compatible keys.
            if fixation_id.startswith("evt:"):
                assignments.setdefault(fixation_id[4:], aoi_id)
        return assignments

    def _event_artifacts_available(self, project_id: str, recording_id: str, event_run_id: str) -> bool:
        recording_dir = self._engine.store.recording_path(project_id, recording_id)
        return any(
            (recording_dir / base / event_run_id / "events.parquet").exists()
            for base in (Path("derived/events"), Path("derived/event_runs"))
        )

    def _video_fingerprint(self, project_id: str, recording_id: str, recording) -> str:
        """Resolve a trusted video fingerprint without rehashing relative media.

        Relative-link imports are fingerprinted only by their verified source
        identity. Pending or failed identity stays empty so Statistics keeps
        blocking snapshots that lack a trustworthy video fingerprint.
        """
        recording_dir = self._engine.store.recording_path(project_id, recording_id)
        candidates = (
            recording_dir / "source" / "sceneview.mp4",
            recording_dir / "sceneview.mp4",
            recording_dir / "source" / "scene_video.mp4",
        )
        relative_manifest = load_relative_media_manifest(recording_dir)
        if relative_manifest is not None:
            if relative_source_identity_status(recording_dir, relative_manifest) != "verified":
                return ""
            for path in candidates:
                try:
                    relative_path = path.relative_to(recording_dir).as_posix()
                except ValueError:
                    continue
                entry = next(
                    (
                        item
                        for item in relative_manifest.files
                        if item.project_relative_path == relative_path
                        and item.media_role == "scene"
                    ),
                    None,
                )
                if entry is None:
                    continue
                digest = str(entry.sha256 or "").strip().casefold()
                if (
                    entry.source_identity_status != "verified"
                    or entry.hash_status != "verified"
                    or not _is_sha256_digest(digest)
                    or resolve_declared_media_path(
                        recording_dir, relative_path, media_role="scene"
                    ) is None
                ):
                    return ""
                return digest
            return ""

        # A missing or malformed media_links.json must not turn a relative
        # recording into a legacy copy-all input. The recording manifest is
        # the independent storage-mode authority, and even an orphaned media
        # manifest marker is enough to fail closed.
        media_manifest_path = recording_dir / "media_links.json"
        if media_manifest_path.exists() or media_manifest_path.is_symlink():
            return ""
        try:
            recording_manifest = RecordingManifest.model_validate_json(
                (recording_dir / "manifest.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError, TypeError):
            recording_manifest = None
        if (
            recording_manifest is not None
            and recording_manifest.source_summary.storage_mode == "relative_link"
        ):
            return ""
        # Without a valid relative manifest, never follow an unowned scene
        # symlink into the raw-data tree and hash its full contents.
        if any(path.is_symlink() for path in candidates):
            return ""
        for path in candidates:
            if path.exists():
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                return digest.hexdigest()
        return ""

    def save_dataset_recipe(self, recipe: StatisticsDatasetRecipe) -> StatisticsRecipeView:
        try:
            saved = self._engine.save_analysis_dataset_recipe(SaveAnalysisDatasetRecipeRequest(
                recipe=recipe.model_dump(mode="json"),
            ))
            return StatisticsRecipeView(saved, self.capability)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def validate_dataset_recipe(self, recipe: StatisticsDatasetRecipe, progress: ProgressSink | None = None, cancellation: CancellationPort | None = None) -> RecipeValidationView:
        try:
            if progress:
                progress(ProgressView("statistics_validate", "validate sources", 0, 1, 10.0, "Checking pinned source compatibility"))
            result = self._engine.validate_analysis_dataset_recipe(ValidateAnalysisDatasetRecipeRequest(
                recipe=recipe.model_dump(mode="json"),
            ))
            if progress:
                progress(ProgressView("statistics_validate", "validate sources", 1, 1, 100.0, "Recipe validation complete"))
            return result
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def materialize_dataset(self, recipe: StatisticsDatasetRecipe, validation_id: str, progress: ProgressSink, cancellation: CancellationPort | None = None) -> StatisticsDatasetView:
        try:
            progress(ProgressView("statistics_dataset", "materialize sources", 0, len(recipe.recording_ids), 5.0, "Preparing exact frame joins"))
            result = self._engine.materialize_analysis_dataset(MaterializeAnalysisDatasetRequest(
                recipe=recipe.model_dump(mode="json"),
                validation_id=validation_id,
            ), cancellation=cancellation)
            progress(ProgressView("statistics_dataset", "materialize sources", len(recipe.recording_ids), len(recipe.recording_ids), 100.0, "Dataset committed"))
            return StatisticsDatasetView(self._path_safe_dataset(result), self.capability)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def get_dataset_summary(
        self,
        project_id: str,
        dataset_id: str,
    ) -> StatisticsDatasetSummary:
        try:
            return self._engine.get_analysis_dataset_summary(
                GetAnalysisDatasetSummaryRequest(
                    project_id=project_id,
                    dataset_id=dataset_id,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def get_dataset_readiness(
        self,
        project_id: str,
        dataset_id: str,
    ) -> StatisticsDatasetReadiness:
        try:
            return self._engine.get_analysis_dataset_readiness(
                GetAnalysisDatasetReadinessRequest(
                    project_id=project_id,
                    dataset_id=dataset_id,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def load_dataset_recipe(
        self,
        project_id: str,
        recipe_id: str,
        revision_id: str,
    ) -> StatisticsRecipeView:
        """Reload a saved recipe through the versioned Engine boundary."""

        try:
            recipe = self._engine.get_analysis_dataset_recipe(
                GetAnalysisDatasetRecipeRequest(
                    project_id=project_id,
                    recipe_id=recipe_id,
                    revision_id=revision_id,
                )
            )
            return StatisticsRecipeView(recipe, self.capability)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def list_dataset_recipes(
        self,
        project_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[StatisticsRecipeView, ...]:
        """List saved recipe revisions for a project reopen."""

        try:
            recipes = self._engine.list_analysis_dataset_recipes(
                ListAnalysisDatasetRecipesRequest(
                    project_id=project_id,
                    offset=offset,
                    limit=limit,
                )
            )
            return tuple(StatisticsRecipeView(item, self.capability) for item in recipes)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def list_dataset_summaries(
        self,
        project_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[StatisticsDatasetSummary, ...]:
        try:
            return self._engine.list_analysis_dataset_summaries(
                ListAnalysisDatasetSummariesRequest(
                    project_id=project_id,
                    offset=offset,
                    limit=limit,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def get_dataset_export_receipt(
        self,
        project_id: str,
        export_id: str,
    ) -> AnalysisDatasetExportReceiptView:
        """Load one persisted receipt through the versioned Engine boundary."""

        try:
            receipt = self._engine.get_analysis_dataset_export_receipt(
                GetAnalysisDatasetExportReceiptRequest(
                    project_id=project_id,
                    export_id=export_id,
                )
            )
            return self._export_receipt_view(receipt)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def list_dataset_export_receipts(
        self,
        project_id: str,
        *,
        dataset_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[AnalysisDatasetExportReceiptView, ...]:
        """List persisted receipts newest first for Page9 project reopen."""

        try:
            receipts = self._engine.list_analysis_dataset_export_receipts(
                ListAnalysisDatasetExportReceiptsRequest(
                    project_id=project_id,
                    dataset_id=dataset_id,
                    offset=offset,
                    limit=limit,
                )
            )
            return tuple(self._export_receipt_view(item) for item in receipts)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    @staticmethod
    def _export_receipt_view(receipt) -> AnalysisDatasetExportReceiptView:
        return AnalysisDatasetExportReceiptView(
            export_id=str(getattr(receipt, "export_id", "")),
            dataset_id=str(getattr(receipt, "dataset_id", "")),
            output_directory=str(getattr(receipt, "output_directory", "")),
            manifest_path=str(getattr(receipt, "manifest_path", "")),
            artifact_checksums=dict(getattr(receipt, "artifact_checksums", {}) or {}),
            created_at_utc=str(getattr(receipt, "created_at_utc", "") or ""),
        )

    def get_dataset_preview(
        self,
        project_id: str,
        dataset_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        columns: tuple[str, ...] | None = None,
        representation: str = "",
    ) -> StatisticsDatasetPreviewPage:
        try:
            return self._engine.get_analysis_dataset_preview(
                GetAnalysisDatasetPreviewRequest(
                    project_id=project_id,
                    dataset_id=dataset_id,
                    offset=offset,
                    limit=limit,
                    columns=list(columns) if columns is not None else None,
                    representation=str(representation or ""),
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def export_dataset(
        self,
        project_id: str,
        dataset_id: str,
        options: StatisticsDatasetExportOptions,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> StatisticsDatasetExportReceipt:
        try:
            progress(ProgressView(
                "statistics_export",
                "export dataset",
                0,
                1,
                5.0,
                "Preparing analysis-ready dataset files",
            ))
            result = self._engine.export_analysis_dataset(
                ExportAnalysisDatasetRequest(
                    project_id=project_id,
                    dataset_id=dataset_id,
                    output_directory=options.output_directory,
                    layout=options.layout if "layout" in options.model_fields_set else "fully_long",
                    include_long=options.include_long,
                    include_wide=options.include_wide,
                    include_dictionary=options.include_dictionary,
                    include_exclusions=options.include_exclusions,
                    include_readme=options.include_readme,
                    include_manifest=options.include_manifest,
                    include_rtgct_bundle=options.include_rtgct_bundle,
                    # The normalized request profile is the source of truth;
                    # this preserves a profile-level NA/NaN sentinel across
                    # the adapter even when the compatibility field itself
                    # was omitted by the caller.
                    missing_encoding=options.export_profile.missing_encoding,
                    target_software=options.export_profile.target_software,
                    # ``DatasetExportProfile`` has a normalized
                    # analysis-ready default for newly-authored requests.
                    # Do not serialize that default as an explicit upgrade
                    # when an older caller constructed the compatibility
                    # options object without selecting a representation;
                    # the service then preserves v2's truthful Fully Long
                    # interchange behavior.  Explicit layout/profile choices
                    # still flow through unchanged and are subject to the
                    # v2 rebuild gate.
                    representation=(
                        options.export_profile.representation
                        if {"profile", "representation", "layout"}
                        & options.model_fields_set
                        else None
                    ),
                    file_format=options.export_profile.file_format,
                    statistical_use=options.export_profile.statistical_use,
                    include_optional_script=options.export_profile.include_optional_script,
                    project_name=options.project_name,
                ),
                cancellation=cancellation,
            )
            progress(ProgressView(
                "statistics_export",
                "export dataset",
                1,
                1,
                100.0,
                "Dataset export committed",
            ))
            return result
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def validate_group_membership(self, dataset_ids: Sequence[str]) -> GroupCompatibilityView:
        datasets = []
        for dataset_id in dataset_ids:
            found = []
            for project_dir in self._engine.filesystem_store.projects_dir().iterdir():
                try:
                    found.append(self._engine.statistics_service.store.load_dataset(project_dir.name, dataset_id))
                except HeadGazeError:
                    continue
            if found:
                datasets.append(found[0])
        groups: dict[str, list[str]] = {}
        for dataset in datasets:
            groups.setdefault(dataset.analysis_schema_hash, []).append(dataset.dataset_id)
        if not groups:
            return GroupCompatibilityView(
                dataset_ids=tuple(dataset_ids),
                compatible_dataset_ids=(),
                conflicts={"DATASET_NOT_FOUND": tuple(dataset_ids)},
                schema_hash=None,
                can_compute=False,
                membership_ready=False,
                model_ready=False,
                model_block_reason="Select at least two materialized participant datasets.",
            )
        schema_hash, compatible = max(groups.items(), key=lambda item: len(item[1]))
        conflicts = {"SCHEMA_INCOMPATIBLE": tuple(item for item in dataset_ids if item not in compatible)}
        conflicts = {key: value for key, value in conflicts.items() if value}
        contribution_counts = {dataset_id: 1 for dataset_id in compatible}
        model_ready = len(compatible) >= 2
        return GroupCompatibilityView(
            dataset_ids=tuple(dataset_ids),
            compatible_dataset_ids=tuple(compatible),
            conflicts=conflicts,
            schema_hash=schema_hash,
            can_compute=model_ready,
            membership_ready=bool(compatible),
            model_ready=model_ready,
            model_block_reason=None if model_ready else "At least two compatible participant datasets are required.",
            participant_contribution_counts=contribution_counts,
        )

    def compute_results(self, request: StatisticsComputationSpec, progress: ProgressSink, cancellation: CancellationPort | None = None) -> StatisticsResultBundle:
        descriptor = next((item for item in self.list_metric_catalog() if item.metric_id == request.metric_id), None)
        if descriptor is None:
            raise UserError(
                code="STATISTICS_METRIC_UNAVAILABLE",
                title="统计指标不可用",
                message=f"Unknown metric: {request.metric_id}",
                retryable=False,
            )
        if not descriptor.availability:
            raise UserError(
                code="STATISTICS_METRIC_UNAVAILABLE",
                title="统计指标不可用",
                message=descriptor.unavailable_reason or f"Metric '{request.metric_id}' is unavailable.",
                retryable=False,
            )
        if request.analysis_unit not in descriptor.supported_analysis_units:
            raise UserError(
                code="STATISTICS_RECIPE_INVALID",
                title="分析单位不支持",
                message=f"Metric '{request.metric_id}' does not support {request.analysis_unit}.",
                retryable=False,
            )
        try:
            progress(ProgressView("statistics_compute", "compute result", 0, 1, 10.0, "Reading immutable cell summaries"))
            result = self._engine.compute_statistics_results(request, cancellation)
            progress(ProgressView("statistics_compute", "compute result", 1, 1, 100.0, "Result bundle committed"))
            return result
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def compute_group_results(self, request: GroupStatisticsComputationRequest, progress: ProgressSink, cancellation: CancellationPort | None = None) -> StatisticsResultBundle:
        # Group computation uses the same immutable computation contract; the
        # group adapter is kept explicit so the UI can distinguish readiness.
        try:
            progress(ProgressView("statistics_group", "compute group result", 0, len(request.dataset_ids), 10.0, "Checking compatible participant datasets"))
            result = self._engine.compute_statistics_group_results(request, cancellation)
            progress(ProgressView("statistics_group", "compute group result", len(request.dataset_ids), len(request.dataset_ids), 100.0, "Group result bundle committed"))
            return result
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def export_result_bundle(self, request: StatisticsExportRequestView, progress: ProgressSink, cancellation: CancellationPort | None = None) -> StatisticsExportReceiptView:
        try:
            progress(ProgressView("statistics_export", "export provenance", 0, 1, 10.0, "Copying immutable provenance artifacts"))
            receipt = self._engine.export_statistics_result_bundle(
                request.project_id,
                request.dataset_id,
                request.result_bundle_id,
                request.output_directory,
                cancellation,
            )
            result = StatisticsExportReceiptView(
                export_id=receipt["export_id"],
                output_directory=receipt["output_directory"],
                manifest_path=receipt["manifest_path"],
            )
            progress(ProgressView("statistics_export", "export provenance", 1, 1, 100.0, "Export bundle committed"))
            return result
        except HeadGazeError as error:
            raise map_v01_error(error) from error
