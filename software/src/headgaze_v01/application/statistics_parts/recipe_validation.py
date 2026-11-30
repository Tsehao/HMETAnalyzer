"""Dataset recipe validation: recipe-level findings, snapshot checks and external mapping findings.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any
import pyarrow.parquet as pq
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.application.statistics_models import RecipeValidationStatus, RecipeValidationView, RecordingSourceSnapshot, StatisticsDatasetRecipe, ValidationFinding, ValidationSeverity
from headgaze_v01.application.statistics_parts._shared import (
    METRIC_REGISTRY,
)


class RecipeValidationMixin:
    def validate_dataset_recipe(self, recipe: StatisticsDatasetRecipe) -> RecipeValidationView:
        findings: list[ValidationFinding] = []
        selected = set(recipe.recording_ids)
        snapshots = {snapshot.recording_id: snapshot for snapshot in recipe.source_snapshots}

        # V2 recipes use metric IDs in ``feature_ids``.  A small set of
        # capability names is accepted for legacy recipes so existing saved
        # projects remain readable while new unknown identifiers are blocked
        # before materialization.
        legacy_features = {
            "gaze",
            "events",
            "fixation",
            "fixations",
            "saccade",
            "aoi_membership",
            "epochs",
            "pupil",
            "vendor_events",
        }
        for feature_id in recipe.feature_ids:
            descriptor = METRIC_REGISTRY.get(feature_id)
            if descriptor is None:
                if feature_id in legacy_features:
                    continue
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="STATISTICS_METRIC_UNAVAILABLE",
                        feature_id=str(feature_id),
                        message=f"Unknown analysis metric or capability '{feature_id}'.",
                        resolution_action="Choose a metric from the backend metric catalog.",
                    )
                )
            elif not descriptor.is_available():
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="STATISTICS_METRIC_UNAVAILABLE",
                        feature_id=descriptor.metric_id,
                        message=descriptor.unavailable_reason or f"Metric '{descriptor.metric_id}' is unavailable.",
                        resolution_action="Choose an available metric or complete its required source feature pass.",
                    )
                )

        # Dataset identity dimensions and aggregation belong to the immutable
        # recipe.  Export target/representation/format are request-time
        # choices and are deliberately *not* validated from the compatibility
        # fields that may still exist on an old recipe JSON.  This prevents a
        # stale saved export preference from changing whether a new dataset
        # can be materialised.
        if recipe.dimensions:
            identity_dimensions = {
                str(item).split(":", 1)[0] for item in recipe.dimensions
            }
            if not identity_dimensions.intersection({"subject", "recording", "session"}):
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="DATASET_DIMENSIONS_INVALID",
                        message="Dataset dimensions must include subject, recording or session identity.",
                        resolution_action="Choose an identity dimension in the dataset builder.",
                    )
                )
        unknown_aggregations = set(recipe.aggregation) - set(recipe.feature_ids)
        if unknown_aggregations:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.WARNING,
                    code="DATASET_AGGREGATION_INVALID",
                    message="Aggregation contains metrics that are not selected: " + ", ".join(sorted(unknown_aggregations)),
                    resolution_action="Choose an aggregation only for selected metrics.",
                )
            )
        if "min_valid_gaze_ratio" in recipe.filters:
            try:
                threshold = float(recipe.filters["min_valid_gaze_ratio"])
            except (TypeError, ValueError):
                threshold = -1.0
            if not 0.0 <= threshold <= 1.0:
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="VALIDITY_POLICY_INVALID",
                        message="min_valid_gaze_ratio must be between 0 and 1.",
                        resolution_action="Choose a valid gaze coverage threshold or disable the filter.",
                    )
                )
        # Page9 is an inspection/selection surface for factors saved on the
        # Epoch page.  Custom factor definitions are not a supported R1 data
        # source; keep the model readable for legacy files but block their
        # materialization with an actionable finding.
        for factor in recipe.factor_definitions:
            if str(factor.source_kind).upper() != "EPOCH":
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="FACTOR_SOURCE_NOT_EPOCH",
                        factor_id=factor.factor_id,
                        message="Statistics factors must come from saved Epoch labels.",
                        resolution_action="Create or edit the factor on the Epoch labeling page, then reload Page9.",
                        navigation_target="analysis.epoch_labeling",
                    )
                )
            if not factor.levels:
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="FACTOR_LEVELS_REQUIRED",
                        factor_id=factor.factor_id,
                        message="Each Epoch factor must contain at least one saved level.",
                        resolution_action="Create levels on the Epoch labeling page, then reload Page9.",
                        navigation_target="analysis.epoch_labeling",
                    )
                )

        epoch_factor_ids = tuple(
            str(factor.factor_id)
            for factor in recipe.factor_definitions
            if str(factor.source_kind).upper() == "EPOCH" and factor.levels
        )
        if selected != set(snapshots):
            missing = sorted(selected - set(snapshots))
            extra = sorted(set(snapshots) - selected)
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="SOURCE_SNAPSHOT_PER_RECORDING_REQUIRED",
                    message=f"Each selected recording needs one source snapshot (missing={missing}, extra={extra}).",
                    resolution_action="Open the source table and pin each selected recording independently.",
                )
            )

        for recording_id in recipe.recording_ids:
            snapshot = snapshots.get(recording_id)
            if snapshot is None:
                continue
            if recipe.participant_id and snapshot.participant_id != recipe.participant_id:
                # Multi-recording recipes may span several participants; the
                # snapshot keeps the authoritative per-recording identity.  A
                # mismatch is only an error for legacy recipes that still pin
                # one participant at recipe level.
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="PARTICIPANT_SOURCE_MISMATCH",
                        recording_id=recording_id,
                        message="The pinned source snapshot belongs to a different participant.",
                        resolution_action="Re-select the recording from the current participant source table.",
                    )
                )
            findings.extend(
                self._validate_snapshot(
                    snapshot,
                    recipe.project_id,
                    require_aoi_review=(
                        self._recipe_has_aoi_scope(recipe)
                        or self._recipe_selects_rtgct(recipe)
                    ),
                )
            )
            if snapshot.epoch_revision_id is not None:
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="EPOCH_V1_RECIPE_UNSUPPORTED",
                        recording_id=recording_id,
                        message=(
                            "This recipe pins a V1 single-label Epoch revision, which is no longer supported."
                        ),
                        resolution_action=(
                            "Open Label Epoch, choose exactly one Factor and one Level for each section, then save and finalize a new recipe."
                        ),
                        navigation_target="analysis.epoch_labeling",
                    )
                )
            v2_revision_id = str(getattr(snapshot, "epoch_v2_revision_id", "") or "")
            v2_status = str(getattr(snapshot, "epoch_v2_revision_status", "") or "").upper()
            if v2_revision_id and v2_status != "FINALIZED":
                # Draft or reopened V2 sections must never enter a dataset
                # silently; the plan requires an explicit FINALIZED gate.
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="EPOCH_V2_REVISION_NOT_FINALIZED",
                        recording_id=recording_id,
                        message=(
                            "The pinned Epoch V2 section revision is "
                            f"{v2_status or 'DRAFT'}; only FINALIZED revisions can be materialized."
                        ),
                        resolution_action=(
                            "Finalize the Epoch sections for this recording, then reload Page9 and revalidate."
                        ),
                        navigation_target="analysis.epoch_labeling",
                    )
                )
            if v2_revision_id:
                # Keep old immutable revisions intact, but do not reinterpret
                # their multi-factor conditions as one analysis row.
                try:
                    pinned_v2_revision = self._load_v2_section_revision(
                        recipe.project_id, snapshot
                    )
                except HeadGazeError:
                    pinned_v2_revision = None
                if pinned_v2_revision is not None:
                    conditions = {
                        str(condition.condition_id): condition
                        for condition in pinned_v2_revision.conditions
                    }
                    legacy_condition_ids = tuple(dict.fromkeys(
                        str(section.condition_id)
                        for section in pinned_v2_revision.sections
                        if len(tuple(
                            getattr(conditions.get(str(section.condition_id)), "assignments", ()) or ()
                        )) != 1
                    ))
                    if legacy_condition_ids:
                        findings.append(
                            ValidationFinding(
                                severity=ValidationSeverity.ERROR,
                                code="EPOCH_RESELECTION_REQUIRED",
                                recording_id=recording_id,
                                message=(
                                    "The pinned Epoch revision contains historical sections with multiple or missing Factor-Level assignments: "
                                    + ", ".join(legacy_condition_ids)
                                    + ". The original revision is preserved and cannot be used as single-pair statistical input."
                                ),
                                resolution_action=(
                                    "Open Label Epoch and edit each marked interval, explicitly select one Factor and one Level, save the new revision, finalize it, then repin and revalidate the recipe."
                                ),
                                navigation_target="analysis.epoch_labeling",
                            )
                        )
            if epoch_factor_ids and not v2_revision_id:
                for factor_id in epoch_factor_ids:
                    findings.append(
                        ValidationFinding(
                            severity=ValidationSeverity.ERROR,
                            code="EPOCH_V2_REVISION_REQUIRED",
                            recording_id=recording_id,
                            factor_id=factor_id,
                            message="A saved V2 section revision is required for Epoch-driven condition analysis.",
                            resolution_action=(
                                "Explicitly assign every Factor and Level, save V2 sections, finalize the revision, then reload Page9."
                            ),
                            navigation_target="analysis.epoch_labeling",
                        )
                    )
            findings.extend(
                self._validate_pinned_artifacts(
                    recipe.project_id,
                    snapshot,
                    recipe,
                )
            )
            findings.extend(
                self._validate_metric_capabilities(
                    recipe,
                    snapshot,
                )
            )
            if self._recipe_selects_rtgct(recipe) and not self._has_pinned_effective_fixation_assignment(
                recipe.project_id, snapshot
            ):
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="EFFECTIVE_FIXATION_ASSIGNMENT_REQUIRED",
                        recording_id=recording_id,
                        feature_id="aoi_radial_transition_graph",
                        message="Radial Transition Graph requires a verified pinned effective fixation-to-AOI assignment for this source.",
                        resolution_action="Approve and verify the source-pinned fixation AOI assignment, then reload the Statistics source catalog.",
                        navigation_target="analysis.aoi_tracking",
                    )
                )
            if (
                str(recipe.row_identity or "").upper() == "RECORDING_AOI_FACTOR"
                and not str(snapshot.mapping_effective_snapshot_hash or "").strip()
            ):
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.WARNING,
                        code="EFFECTIVE_FIXATION_AOI_ASSIGNMENT_REQUIRED",
                        recording_id=recording_id,
                        message="AOI-grain rows require the source-pinned effective fixation AOI assignment snapshot.",
                        resolution_action="AOI metrics will be exported as MISSING until a source-pinned effective fixation AOI assignment is available.",
                        navigation_target="analysis.aoi_tracking",
                    )
                )

        factor_ids = {factor.factor_id for factor in recipe.factor_definitions}
        for binding in recipe.label_bindings:
            if binding.factor_id not in factor_ids:
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="FACTOR_NOT_FOUND",
                        factor_id=binding.factor_id,
                        message=f"Binding references unknown factor '{binding.factor_id}'.",
                        resolution_action="Create the factor before binding labels.",
                    )
                )
            if str(binding.source_kind).upper() != "EPOCH":
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="FACTOR_BINDING_SOURCE_NOT_EPOCH",
                        factor_id=binding.factor_id,
                        message="Factor level bindings must reference saved Epoch labels.",
                        resolution_action="Bind levels to Epoch labels on the Epoch page and reload Page9.",
                        navigation_target="analysis.epoch_labeling",
                    )
                )

        # V2 section conditions carry one Factor-Level assignment. Factor
        # catalog rows remain project-wide; a section is never a cross-product.

        # An AOI-dependent measure cannot be answered by the overall condition
        # mode: that mode deliberately has no AOI identity, so the request is
        # contradictory and must be rejected instead of silently grouping.
        if (
            str(getattr(recipe, "aoi_scope", "") or "").strip().upper()
            == "WHOLE_CONDITION"
            and self._recipe_requires_aoi_metrics(recipe)
        ):
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.WARNING,
                    code="AOI_METRIC_REQUIRES_AOI_SCOPE",
                    message=(
                        "An AOI-dependent measure needs the AOI output scope; "
                        "the overall condition mode carries no AOI identity."
                    ),
                    resolution_action=(
                        "Select the AOI output scope and the AOIs to report, or "
                        "remove the AOI-dependent measure."
                    ),
                    navigation_target="analysis.aoi_tracking",
                )
            )

        # Cross-recording design compatibility.  The condition columns come
        # from one design identity, so recordings pinned to different design
        # revisions must be blocked explicitly instead of being concatenated by
        # display name (identical names may be different factors/levels).
        design_revisions = {
            str(getattr(snapshot, "epoch_design_revision_id", "") or "").strip()
            for snapshot in recipe.source_snapshots
            if str(getattr(snapshot, "epoch_design_revision_id", "") or "").strip()
        }
        pinned_design = str(
            getattr(recipe, "epoch_design_revision_id", "") or ""
        ).strip()
        if len(design_revisions) > 1:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EPOCH_DESIGN_REVISION_MISMATCH",
                    message=(
                        "Selected recordings use different Epoch design revisions: "
                        + ", ".join(sorted(design_revisions))
                        + "."
                    ),
                    resolution_action=(
                        "Re-select recordings that share one confirmed design revision, "
                        "or generate a separate dataset per design."
                    ),
                    navigation_target="analysis.epoch_labeling",
                )
            )
        elif pinned_design and design_revisions and pinned_design not in design_revisions:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EPOCH_DESIGN_REVISION_MISMATCH",
                    message=(
                        f"The recipe pins Epoch design {pinned_design}, but the selected "
                        "recordings are annotated against "
                        + ", ".join(sorted(design_revisions))
                        + "."
                    ),
                    resolution_action=(
                        "Reload Page9 for the pinned design revision, or update the recipe's "
                        "condition selection to the recordings' design."
                    ),
                    navigation_target="analysis.epoch_labeling",
                )
            )

        valid_policies = {"EXPAND", "ALL_HITS", "PRIORITY", "EXCLUDE_AMBIGUOUS"}
        if recipe.epoch_assignment_policy not in valid_policies:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EPOCH_POLICY_UNSUPPORTED",
                    message=f"Unsupported Epoch assignment policy: {recipe.epoch_assignment_policy}",
                    resolution_action="Choose EXPAND, PRIORITY, or EXCLUDE_AMBIGUOUS.",
                )
            )
        if recipe.aoi_assignment_policy not in valid_policies:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="AOI_POLICY_UNSUPPORTED",
                    message=f"Unsupported AOI assignment policy: {recipe.aoi_assignment_policy}",
                    resolution_action="Choose ALL_HITS, PRIORITY, or EXCLUDE_AMBIGUOUS.",
                )
            )
        epoch_binding_ids = {
            binding.source_id
            for binding in recipe.label_bindings
            if str(binding.source_kind).upper() == "EPOCH"
        }
        if recipe.epoch_assignment_policy == "PRIORITY" and not recipe.epoch_priority_order:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EPOCH_PRIORITY_ORDER_REQUIRED",
                    message="Epoch PRIORITY requires an explicit order for all overlapping labels.",
                    resolution_action="Set the Epoch priority order in Factor Mapping.",
                )
            )
        elif recipe.epoch_assignment_policy == "PRIORITY" and set(recipe.epoch_priority_order) != epoch_binding_ids:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EPOCH_PRIORITY_ORDER_INCOMPLETE",
                    message="Epoch PRIORITY order must contain each bound Epoch label exactly once.",
                    resolution_action="Update the Epoch priority order to match the saved labels.",
                    navigation_target="analysis.epoch_labeling",
                )
            )
        if recipe.aoi_assignment_policy == "PRIORITY" and not recipe.aoi_priority_order:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="AOI_PRIORITY_ORDER_REQUIRED",
                    message="AOI PRIORITY requires an explicit order for all overlapping AOIs.",
                    resolution_action="Set the AOI priority order in Factor Mapping.",
                )
            )
        elif recipe.aoi_assignment_policy == "PRIORITY" and len(set(recipe.aoi_priority_order)) != len(recipe.aoi_priority_order):
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="AOI_PRIORITY_ORDER_DUPLICATE",
                    message="AOI PRIORITY order must not contain duplicate AOI IDs.",
                    resolution_action="Update the AOI priority order in Factor Mapping.",
                    navigation_target="analysis.aoi_tracking",
                )
            )

        error_count = sum(item.severity == ValidationSeverity.ERROR for item in findings)
        warning_count = sum(item.severity == ValidationSeverity.WARNING for item in findings)
        info_count = sum(item.severity == ValidationSeverity.INFO for item in findings)
        validation = RecipeValidationView(
            validation_id=f"STATVAL_{new_ulid()}",
            recipe_id=recipe.recipe_id,
            recipe_revision_id=recipe.revision_id,
            validated_recipe_sha256=recipe.recipe_sha256,
            status=RecipeValidationStatus.INVALID if error_count else RecipeValidationStatus.VALID,
            findings=tuple(findings),
            error_count=error_count,
            warning_count=warning_count,
            info_count=info_count,
            can_materialize=error_count == 0,
        )
        return self.store.save_validation(recipe.project_id, validation)

    def _validate_snapshot(
        self,
        snapshot: RecordingSourceSnapshot,
        project_id: str = "",
        *,
        require_aoi_review: bool = True,
    ) -> list[ValidationFinding]:
        """Validate one pinned source.

        ``require_aoi_review`` follows the *request*: overall event/condition
        measures legitimately carry no AOI column, so an unfinished AOI review
        must not block them.  Any AOI scope or AOI-dependent measure keeps the
        strict requirement (callers pass ``_recipe_has_aoi_scope(recipe)``).
        """
        findings: list[ValidationFinding] = []
        source_id = str(snapshot.analysis_source_id or "original_scene")
        source_kind = str(snapshot.analysis_source_kind or "original_scene")
        external = source_id != "original_scene"
        resolved_source = None
        if external:
            if source_kind != "synced_external":
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="ANALYSIS_SOURCE_KIND_INVALID",
                        recording_id=snapshot.recording_id,
                        message="An external Statistics snapshot must pin a synced_external source.",
                        resolution_action="Select the READY Sync source for this recording and pin it again.",
                        navigation_target="analysis.sync",
                    )
                )
            if self._analysis_source_service is None:
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="ANALYSIS_SOURCE_RESOLVER_REQUIRED",
                        recording_id=snapshot.recording_id,
                        message="The selected external source cannot be verified because the AnalysisSource catalog is unavailable.",
                        resolution_action="Reload the project through the V01 engine before validating Statistics.",
                        navigation_target="analysis.sync",
                    )
                )
            else:
                try:
                    resolved_source = self._analysis_source_service.resolve_source(
                        ResolveAnalysisSourceRequest(
                            project_id=str(project_id or ""),
                            recording_id=snapshot.recording_id,
                            source_id=source_id,
                        )
                    )
                except Exception:
                    # A service implementation may require the project ID;
                    # the caller below supplies it through the pinned-artifact
                    # validation path.  Keep this finding deterministic and
                    # avoid any implicit original-source fallback.
                    resolved_source = None
                if resolved_source is None:
                    findings.append(
                        ValidationFinding(
                            severity=ValidationSeverity.ERROR,
                            code="ANALYSIS_SOURCE_NOT_READY",
                            recording_id=snapshot.recording_id,
                            message=f"Analysis source '{source_id}' is unavailable or no longer READY.",
                            resolution_action="Return to Sync, publish a QA-passing source, and pin it again.",
                            navigation_target="analysis.sync",
                        )
                    )
                else:
                    resolved_kind = str(getattr(resolved_source, "kind", "") or "")
                    if (
                        not bool(getattr(resolved_source, "available", False))
                        or resolved_kind != "synced_external"
                    ):
                        findings.append(
                            ValidationFinding(
                                severity=ValidationSeverity.ERROR,
                                code="ANALYSIS_SOURCE_NOT_READY",
                                recording_id=snapshot.recording_id,
                                message=f"Analysis source '{source_id}' is not a READY synced external source.",
                                resolution_action="Return to Sync, publish a QA-passing source, and pin it again.",
                                navigation_target="analysis.sync",
                            )
                        )
                    source_hash = str(getattr(resolved_source, "video_sha256", "") or "")
                    if source_hash and snapshot.video_sha256 != source_hash:
                        findings.append(
                            ValidationFinding(
                                severity=ValidationSeverity.ERROR,
                                code="ANALYSIS_SOURCE_PROVENANCE_MISMATCH",
                                recording_id=snapshot.recording_id,
                                message="External source video fingerprint differs from the pinned Statistics snapshot.",
                                resolution_action="Reload the source table and pin the current immutable Sync source.",
                                navigation_target="analysis.sync",
                            )
                        )
                    manifest_sha = str(getattr(resolved_source, "manifest_sha256", "") or "")
                    if not snapshot.analysis_source_manifest_sha256 or (
                        manifest_sha
                        and snapshot.analysis_source_manifest_sha256 != manifest_sha
                    ):
                        findings.append(
                            ValidationFinding(
                                severity=ValidationSeverity.ERROR,
                                code="ANALYSIS_SOURCE_PROVENANCE_MISMATCH",
                                recording_id=snapshot.recording_id,
                                message="External source manifest fingerprint is missing or differs from the pinned snapshot.",
                                resolution_action="Pin the current READY source again so its manifest is immutable.",
                                navigation_target="analysis.sync",
                            )
                        )
                    for field, label in (
                        ("transfer_run_id", "transfer run"),
                        ("alignment_id", "alignment"),
                        ("event_projection_id", "event projection"),
                    ):
                        expected = str(getattr(resolved_source, field, "") or "")
                        pinned = str(getattr(snapshot, f"sync_{field}", "") or "")
                        if not pinned or (expected and pinned != expected):
                            findings.append(
                                ValidationFinding(
                                    severity=ValidationSeverity.ERROR,
                                    code="ANALYSIS_SOURCE_PROVENANCE_MISMATCH",
                                    recording_id=snapshot.recording_id,
                                    message=f"External source {label} ID is missing or differs from the source catalog.",
                                    resolution_action="Pin the complete Sync source bundle again before Statistics.",
                                    navigation_target="analysis.sync",
                                )
                            )

        if (not external and (
            snapshot.event_run_state != "COMPLETED" or not snapshot.event_artifacts_available
        )):
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EVENT_RUN_REQUIRED",
                    recording_id=snapshot.recording_id,
                    message=f"Event run '{snapshot.event_run_id}' is not a completed artifact-bearing run.",
                    resolution_action="Select a completed Event run for this recording.",
                    navigation_target="analysis.event_detection",
                )
            )
        elif external and not snapshot.event_run_id:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EVENT_RUN_REQUIRED",
                    recording_id=snapshot.recording_id,
                    message="An external Statistics snapshot must retain the source Event run identity.",
                    resolution_action="Select a completed Event run before pinning the Sync source.",
                    navigation_target="analysis.event_detection",
                )
            )
        if require_aoi_review and snapshot.mapping_review_enabled and (
            not snapshot.mapping_version_id
            or snapshot.mapping_version_status != "APPROVED"
            or not snapshot.mapping_approved_for_statistics
        ):
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="MAPPING_VERSION_APPROVAL_REQUIRED",
                    recording_id=snapshot.recording_id,
                    message="The selected mapping version is not approved for statistics.",
                    resolution_action="Complete AOI Mapping Review and approve one mapping version for statistics.",
                    navigation_target="analysis.aoi_tracking",
                )
            )
        if require_aoi_review and (
            snapshot.mapping_status != "VERIFIED"
            or not snapshot.mapping_verification_id
            or not snapshot.mapping_review_data_hash
        ):
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="AOI_REVIEW_REQUIRED",
                    recording_id=snapshot.recording_id,
                    message="AOI mapping must be VERIFIED with a verification ID and review-data hash.",
                    resolution_action="Complete AOI mapping review and pin the verified lineage.",
                    navigation_target="analysis.aoi_tracking",
                )
            )
        if not snapshot.video_sha256 or snapshot.total_frames < 0:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="FRAME_PROVENANCE_MISMATCH",
                    recording_id=snapshot.recording_id,
                    message="Video fingerprint and non-negative frame count are required.",
                    resolution_action="Repair recording metadata before analysis.",
                )
            )
        return findings

    def _append_external_mapping_findings(
        self,
        findings: list[ValidationFinding],
        snapshot: RecordingSourceSnapshot,
        mapping_path: Path | None,
        project_id: str,
        finding,
    ) -> None:
        """Validate that an AOI artifact belongs to the selected Sync source.

        A source ID on the recipe alone is insufficient: old flat
        ``derived/aoi/track_state.parquet`` files can still be present after a
        source switch.  External Statistics therefore requires a version
        artifact directory with its own manifest and per-row source pin.
        """
        if mapping_path is None:
            return
        artifact_root = mapping_path.parent
        manifest_path = artifact_root / "manifest.json"
        if not manifest_path.is_file():
            finding(
                "AOI_ARTIFACT_SOURCE_MANIFEST_MISSING",
                "The external AOI mapping artifact has no source manifest.",
                "Re-run AOI Mapping/Review for the selected external source and publish the version again.",
            )
            return
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            payload = None
        if not isinstance(payload, dict):
            finding(
                "AOI_ARTIFACT_SOURCE_MANIFEST_INVALID",
                "The external AOI mapping source manifest is unreadable.",
                "Repair or recreate the source-specific AOI mapping version.",
            )
            return

        expected = {
            "analysis_source_id": str(snapshot.analysis_source_id or ""),
            "analysis_source_kind": "synced_external",
            "source_video_sha256": str(snapshot.video_sha256 or ""),
            "transfer_run_id": str(snapshot.sync_transfer_run_id or ""),
            "alignment_id": str(snapshot.sync_alignment_id or ""),
            "event_projection_id": str(snapshot.sync_event_projection_id or ""),
        }
        for field, value in expected.items():
            actual = str(payload.get(field) or "")
            if not value or actual != value:
                finding(
                    "AOI_ARTIFACT_SOURCE_PROVENANCE_MISMATCH",
                    f"External AOI mapping manifest field '{field}' is missing or does not match the pinned source.",
                    "Re-run AOI Mapping/Review against the selected external source and pin the resulting version.",
                )

        # Both files are required for a complete source-specific mapping
        # snapshot even when the selected metric only reads track_state.
        for filename in ("track_state.parquet", "masks.parquet"):
            candidate = artifact_root / filename
            if not candidate.is_file():
                finding(
                    "AOI_ARTIFACT_MISSING",
                    f"External AOI mapping artifact is missing {filename}.",
                    "Re-run AOI Mapping/Review and publish a complete mapping version.",
                )
                continue
            try:
                fields = set(pq.read_schema(candidate).names)
            except Exception as error:
                finding(
                    "SOURCE_SCHEMA_INVALID",
                    f"The external AOI artifact {filename} cannot be read: {error}",
                    "Repair the source-specific AOI mapping artifact.",
                )
                continue
            required_source_fields = set(expected)
            missing_source_fields = required_source_fields - fields
            if missing_source_fields:
                finding(
                    "AOI_ARTIFACT_SOURCE_PROVENANCE_MISSING",
                    (
                        f"External AOI artifact {filename} is missing source provenance columns: "
                        + ", ".join(sorted(missing_source_fields))
                    ),
                    "Re-run AOI Mapping/Review with the source-aware backend.",
                )
                continue
            try:
                source_rows = pq.read_table(
                    candidate,
                    columns=sorted(required_source_fields),
                ).to_pylist()
            except Exception as error:
                finding(
                    "SOURCE_SCHEMA_INVALID",
                    f"The external AOI artifact {filename} source provenance cannot be read: {error}",
                    "Repair the source-specific AOI mapping artifact.",
                )
                continue
            for field, expected_value in expected.items():
                values = {
                    str(row.get(field) or "")
                    for row in source_rows
                    if str(row.get(field) or "")
                }
                if values and values != {expected_value}:
                    finding(
                        "AOI_ARTIFACT_SOURCE_PROVENANCE_MISMATCH",
                        f"External AOI artifact {filename} contains a mismatched '{field}' value.",
                        "Recreate the AOI mapping version for the selected external source.",
                    )
