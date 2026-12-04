"""Structured multi-factor Epoch design and section service.

This is the active Epoch service. The former V1 label/span persistence flow
and its callers have been removed; annotation designs, conditions, and
sections use the V2 contracts and namespaced store.  Marker-driven batch
segmentation shares the same design/condition/section contracts: one preview
becomes exactly one DRAFT revision, and marker provenance rides along in
per-revision sidecars that survive every later manual revision.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Optional

from headgaze_v01.api.contracts import (
    CommitEpochSegmentationRequest,
    DeleteEpochSectionRequest,
    EditEpochDesignRequest,
    EditEpochDesignResponse,
    EpochDesignUsageDTO,
    GetEpochDesignUsageRequest,
    EpochConditionDTO,
    EpochFactorAssignmentDTO,
    EpochFactorDTO,
    EpochSegmentationCandidateDTO,
    EpochSegmentationPreviewDTO,
    EpochSegmentationReceiptDTO,
    EpochSectionDTO,
    EpochSectionRevisionDTO,
    FinalizeEpochSectionsRequest,
    GetEpochDesignRequest,
    GetEpochSectionRevisionRequest,
    GetEpochSegmentationPreviewRequest,
    ProjectEpochDesignDTO,
    PublishEpochReviewRequest,
    ReopenEpochSectionsRequest,
    ResolveEpochConditionRequest,
    RestoreGpsEpochSectionRequest,
    SaveEpochDesignRequest,
    SaveEpochSectionRequest,
    SetEpochSectionReviewStatusRequest,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.epoch_models import (
    EpochCondition,
    EpochFactor,
    EpochFactorAssignment,
    EpochLevel,
    EpochSection,
    EpochSectionRevision,
    EpochTimeQuality,
    EpochV2RevisionStatus,
    ProjectEpochDesign,
    condition_factor_ids,
    find_overlapping_pair,
    find_section_conflict,
    utc_now_iso,
)
from headgaze_v01.application.epoch_naming import format_condition_display_name
from headgaze_v01.application.epoch_time_boundaries import EpochTimeBoundaryResolver
from headgaze_v01.application.marker_models import (
    MarkerAvailability,
    MarkerSegmentationMode,
)
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.infrastructure.epoch_store import EpochStore
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText


class EpochV2Service:
    """Validate multi-factor design/condition/section operations."""

    _condition_palette = ("#2563EB", "#7C3AED", "#0891B2", "#059669", "#DC2626", "#D97706")

    def __init__(self, filesystem_store: FilesystemStore) -> None:
        self._store = EpochStore(filesystem_store)
        self._segmentation_service = None

    def set_segmentation_service(self, service) -> None:
        """Install the marker segmentation engine (engine wiring)."""

        self._segmentation_service = service

    def get_design(self, request: GetEpochDesignRequest) -> ProjectEpochDesignDTO:
        design = self._store.load_design(request.project_id, request.design_revision_id)
        if design is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "No structured Epoch design has been saved for this project.")
        return self._design_dto(design)

    def save_design(self, request: SaveEpochDesignRequest) -> ProjectEpochDesignDTO:
        factors = self._factors_from_dto(request.factors)
        if not factors:
            raise HeadGazeError(ErrorCode.EPOCH_DESIGN_INVALID, "At least one factor with one level is required.")
        if any(not factor.levels for factor in factors if factor.active):
            raise HeadGazeError(ErrorCode.EPOCH_DESIGN_INVALID, "Every active factor must contain at least one level.")
        current = self._store.load_design(request.project_id)
        if current is not None:
            referenced_by_factor: dict[str, set[str]] = {}
            for condition in self._store.load_conditions(request.project_id, current.design_revision_id):
                for assignment in condition.assignments:
                    referenced_by_factor.setdefault(assignment.factor_id, set()).add(assignment.level_id)
            incoming_by_id = {factor.factor_id: factor for factor in factors}
            preserved: list[EpochFactor] = []
            for old_factor in current.factors:
                incoming = incoming_by_id.get(old_factor.factor_id)
                referenced_levels = referenced_by_factor.get(old_factor.factor_id, set())
                if incoming is None:
                    preserved.append(old_factor.model_copy(update={"active": False, "levels": tuple(level.model_copy(update={"active": False}) if level.level_id in referenced_levels else level for level in old_factor.levels)}))
                    continue
                incoming_levels = {level.level_id for level in incoming.levels}
                missing_levels = tuple(level for level in old_factor.levels if level.level_id in referenced_levels and level.level_id not in incoming_levels)
                if missing_levels:
                    incoming = incoming.model_copy(update={"levels": (*incoming.levels, *(level.model_copy(update={"active": False}) for level in missing_levels))})
                    incoming_by_id[incoming.factor_id] = incoming
            factors = list(incoming_by_id.values())
            factors.extend(item for item in preserved if item.factor_id not in incoming_by_id)
        try:
            design = self._store.commit_design(
                request.project_id,
                tuple(factors),
                request.expected_design_revision_id,
            )
        except ValueError as error:
            raise HeadGazeError(ErrorCode.EPOCH_DESIGN_INVALID, str(error)) from error
        return self._design_dto(design)

    def edit_design(self, request: EditEpochDesignRequest) -> EditEpochDesignResponse:
        """Add or remove one factor or level without creating a new design revision.

        Removing only hides an item, and only when nothing uses it. With
        ``cascade`` the saved epochs, zone bindings and marker rules that use it
        are released first (see ``_release_design_item``). Adding the same name
        again brings the hidden item back with its old ID.
        """
        changed = {"factor_id": request.factor_id, "level_id": request.level_id}
        if request.cascade and request.action in ("remove_factor", "remove_level"):
            current = self._store.load_design(request.project_id)
            expected = request.expected_design_revision_id
            if current is not None and (not expected or current.design_revision_id == expected):
                level_id = request.level_id if request.action == "remove_level" else None
                self._release_design_item(request.project_id, current, request.factor_id, level_id)

        def update(current: ProjectEpochDesign | None) -> tuple[EpochFactor, ...]:
            expected = request.expected_design_revision_id
            if expected and (current is None or current.design_revision_id != expected):
                raise HeadGazeError(
                    ErrorCode.EPOCH_DESIGN_REVISION_CONFLICT,
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This recording uses an older design that does not match the project's current factors and levels, so they cannot be changed from here. Open a recording that uses the current design.")),
                )
            factors = list(current.factors) if current is not None else []
            if request.action == "add_factor":
                changed["factor_id"] = self._add_design_item(
                    factors, request.name, "factor_id", lambda **item: EpochFactor(**item)
                )
                return tuple(factors)

            index = next(
                (i for i, item in enumerate(factors) if item.factor_id == request.factor_id and item.active),
                None,
            )
            if index is None:
                raise HeadGazeError(
                    ErrorCode.EPOCH_DESIGN_INVALID,
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This factor no longer exists.")),
                )
            factor = factors[index]
            levels = list(factor.levels)
            if request.action == "add_level":
                changed["level_id"] = self._add_design_item(
                    levels, request.name, "level_id", lambda **item: EpochLevel(**item)
                )
                factors[index] = factor.model_copy(update={"levels": tuple(levels)})
                return tuple(factors)

            level_id = request.level_id if request.action == "remove_level" else None
            if level_id is not None and not any(
                item.level_id == level_id and item.active for item in levels
            ):
                raise HeadGazeError(
                    ErrorCode.EPOCH_DESIGN_INVALID,
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This level no longer exists.")),
                )
            assert current is not None  # a factor was found above
            self._require_unused(request.project_id, current, factor.factor_id, level_id)
            factors[index] = factor.model_copy(
                update={
                    "active": level_id is not None,
                    "levels": tuple(
                        item.model_copy(update={"active": False})
                        if level_id is None or item.level_id == level_id
                        else item
                        for item in levels
                    ),
                }
            )
            return tuple(factors)

        design = self._store.update_design(request.project_id, update)
        return EditEpochDesignResponse(design=self._design_dto(design), **changed)

    @staticmethod
    def _add_design_item(items: list[Any], name: str, id_field: str, create: Any) -> str:
        """Append a factor or level, or bring back the hidden one with this name."""
        clean = name.strip()
        if not clean:
            raise HeadGazeError(
                ErrorCode.EPOCH_DESIGN_INVALID,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Enter a name first.")),
            )
        # Always last, so the codes (A1, B2, ...) of the other items stay the same.
        order = max((item.order for item in items), default=-1) + 1
        for index, item in enumerate(items):
            if item.display_name.strip().casefold() != clean.casefold():
                continue
            if item.active:
                raise HeadGazeError(
                    ErrorCode.EPOCH_DESIGN_INVALID,
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "\"{name}\" already exists."), name=clean),
                )
            items[index] = item.model_copy(
                update={"active": True, "display_name": clean, "order": order}
            )
            return str(getattr(item, id_field))
        new_id = f"{id_field.removesuffix('_id')}_{new_ulid()[:10]}"
        items.append(create(**{id_field: new_id, "display_name": clean, "order": order}))
        return new_id

    def get_design_usage(self, request: GetEpochDesignUsageRequest) -> EpochDesignUsageDTO:
        """What a removal of this factor or level would have to release."""
        design = self._store.load_design(request.project_id)
        if design is None:
            return EpochDesignUsageDTO()
        usage = self._scan_design_usage(
            request.project_id, design, request.factor_id, request.level_id or None
        )
        finalized = {
            revision.recording_id
            for revision, _ids in usage["revisions"]
            if revision.status == EpochV2RevisionStatus.FINALIZED
        }
        return EpochDesignUsageDTO(
            sections=sum(len(ids) for _revision, ids in usage["revisions"]),
            recordings=len({revision.recording_id for revision, _ids in usage["revisions"]}),
            finalized_recordings=len(finalized),
            zones=len(usage["zones"]),
            rules=len(usage["rules"]),
        )

    def _scan_design_usage(
        self, project_id: str, design: ProjectEpochDesign, factor_id: str, level_id: str | None
    ) -> dict[str, Any]:
        """Saved epochs, zones and marker rules that use the item.

        ``revisions`` pairs each active section revision with the IDs of its
        sections that use it. An unreadable revision raises: "not used" must
        never be a guess.
        """

        def uses(item: Any) -> bool:
            return item.factor_id == factor_id and (level_id is None or item.level_id == level_id)

        revisions: list[tuple[EpochSectionRevision, set[str]]] = []
        for revision in self._store.load_active_section_revisions(project_id):
            used = {
                condition.condition_id
                for condition in revision.conditions
                if any(uses(item) for item in condition.assignments)
            }
            ids = {section.section_id for section in revision.sections if section.condition_id in used}
            if ids:
                revisions.append((revision, ids))
        geofences = self._store.load_geofence_set(project_id)
        zones = [zone for zone in (geofences.zones if geofences else ()) if uses(zone)]
        marker_store = getattr(self._segmentation_service, "marker_store", None)
        rule_set = (
            marker_store.load_active_rule_revision(project_id, design.design_revision_id)
            if marker_store is not None
            else None
        )
        rules = [rule for rule in (rule_set.rules if rule_set else ()) if uses(rule)]
        return {
            "uses": uses,
            "revisions": revisions,
            "geofences": geofences,
            "zones": zones,
            "marker_store": marker_store,
            "rule_set": rule_set,
            "rules": rules,
        }

    def _release_design_item(
        self, project_id: str, design: ProjectEpochDesign, factor_id: str, level_id: str | None
    ) -> None:
        """Free a factor or level before it is removed.

        - Saved epochs that use it are deleted, each recording in one new draft
          revision (a recording marked complete is reopened by this).
        - GPS zones bound to it keep their shape and lose the binding: the level
          for a removed level, factor and level for a removed factor.
        - Marker rules that use it are dropped in a new rule revision.
        """
        usage = self._scan_design_usage(project_id, design, factor_id, level_id)
        for parent, ids in usage["revisions"]:
            retained = tuple(item for item in parent.sections if item.section_id not in ids)
            revision = parent.model_copy(
                update={
                    "epoch_revision_id": "",
                    "parent_revision_id": parent.epoch_revision_id,
                    "status": EpochV2RevisionStatus.DRAFT,
                    "finalized_at_utc": None,
                    "sections": retained,
                    "created_at_utc": utc_now_iso(),
                }
            )
            sidecars = self._sidecars_for_deleted_sections(
                project_id, parent.recording_id, parent.epoch_revision_id, ids
            )
            self._store.commit_section_revision(revision, sidecars or None)
        geofences = usage["geofences"]
        if usage["zones"] and geofences is not None:
            uses = usage["uses"]
            zones = tuple(
                zone.model_copy(
                    update={"level_id": ""} if level_id is not None else {"factor_id": "", "level_id": ""}
                )
                if uses(zone)
                else zone
                for zone in geofences.zones
            )
            self._store.save_geofence_set(
                geofences.model_copy(
                    update={
                        "zones": zones,
                        "geofence_revision_id": f"gf_{new_ulid()[:12]}",
                        "updated_at_utc": utc_now_iso(),
                    }
                )
            )
        rule_set = usage["rule_set"]
        if usage["rules"] and rule_set is not None:
            uses = usage["uses"]
            usage["marker_store"].commit_rule_revision(
                rule_set.model_copy(
                    update={
                        "rule_revision_id": "",
                        "parent_revision_id": rule_set.rule_revision_id,
                        "rules": tuple(rule for rule in rule_set.rules if not uses(rule)),
                        "created_at_utc": utc_now_iso(),
                    }
                )
            )

    def _sidecars_for_deleted_sections(
        self, project_id: str, recording_id: str, parent_revision_id: str, ids: set[str]
    ) -> dict[str, str]:
        """Inherit the provenance sidecars and mark every deleted section in them."""
        sidecars = self._store.load_generation_sidecars(project_id, recording_id, parent_revision_id)
        origins_text = sidecars.get("section_origins.json")
        if not origins_text:
            return sidecars
        try:
            entries = [item for item in json.loads(origins_text) if isinstance(item, dict)]
        except (ValueError, TypeError):
            return sidecars
        for entry in entries:
            if entry.get("section_id") in ids:
                entry["deleted"] = True
        sidecars["section_origins.json"] = json.dumps(entries, ensure_ascii=False, indent=2)
        return sidecars

    def _require_unused(
        self, project_id: str, design: ProjectEpochDesign, factor_id: str, level_id: str | None
    ) -> None:
        """Refuse to remove a factor or level that saved work still points to."""
        usage = self._scan_design_usage(project_id, design, factor_id, level_id)
        sections = sum(len(ids) for _revision, ids in usage["revisions"])
        recordings = {revision.recording_id for revision, _ids in usage["revisions"]}
        if sections:
            raise HeadGazeError(
                ErrorCode.EPOCH_DESIGN_INVALID,
                CoreText(
                    QT_TRANSLATE_NOOP("HeadGazeCore", "Cannot remove it: {sections} saved epoch(s) in {recordings} recording(s) use it. Change or delete those epochs first."),
                    sections=sections,
                    recordings=len(recordings),
                ),
            )
        zones = len(usage["zones"])
        if zones:
            raise HeadGazeError(
                ErrorCode.EPOCH_DESIGN_INVALID,
                CoreText(
                    QT_TRANSLATE_NOOP("HeadGazeCore", "Cannot remove it: {zones} geofence zone(s) use it. Change or delete those zones first."),
                    zones=zones,
                ),
            )
        if usage["rules"]:
            raise HeadGazeError(
                ErrorCode.EPOCH_DESIGN_INVALID,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Cannot remove it: the saved marker rules use it. Change those rules first.")),
            )

    @staticmethod
    def _can_use_design(revision: EpochSectionRevision, design: ProjectEpochDesign) -> bool:
        """Whether every saved interval means the same thing in ``design``.

        IDs alone are not enough: older versions could reuse a removed level's ID
        for another level, so the names must match too.
        """
        if revision.design_revision_id == design.design_revision_id:
            return True

        def names(source: ProjectEpochDesign, *, active_only: bool) -> dict[tuple[str, str], tuple[str, str]]:
            return {
                (factor.factor_id, level.level_id): (
                    factor.display_name.strip().casefold(),
                    level.display_name.strip().casefold(),
                )
                for factor in source.factors
                for level in factor.levels
                if not active_only or (factor.active and level.active)
            }

        old, new = names(revision.design, active_only=False), names(design, active_only=True)
        used = {section.condition_id for section in revision.sections}
        for condition in revision.conditions:
            if condition.condition_id not in used:
                continue
            if len(condition.assignments) != 1:
                return False
            key = (condition.assignments[0].factor_id, condition.assignments[0].level_id)
            if key not in new or old.get(key) != new[key]:
                return False
        return True

    def move_to_design(
        self, revision: EpochSectionRevision, design: ProjectEpochDesign
    ) -> EpochSectionRevision | None:
        """Return ``revision`` with its intervals on ``design``; ``None`` if they do not fit.

        Nothing is committed here: the caller saves the result with its own change.
        """
        if not self._can_use_design(revision, design):
            return None
        if revision.design_revision_id == design.design_revision_id:
            return revision.model_copy(update={"design": design})
        used = {section.condition_id for section in revision.sections}
        moved = {
            condition.condition_id: self._condition_model(
                self.resolve_condition(
                    ResolveEpochConditionRequest(
                        project_id=revision.project_id,
                        design_revision_id=design.design_revision_id,
                        assignments=[
                            EpochFactorAssignmentDTO(factor_id=item.factor_id, level_id=item.level_id)
                            for item in condition.assignments
                        ],
                        color_hex=condition.color_hex,
                    )
                )
            )
            for condition in revision.conditions
            if condition.condition_id in used
        }
        return revision.model_copy(
            update={
                "design": design,
                "design_revision_id": design.design_revision_id,
                "conditions": tuple({item.condition_id: item for item in moved.values()}.values()),
                "sections": tuple(
                    section.model_copy(
                        update={
                            "condition_id": moved[section.condition_id].condition_id,
                            "design_revision_id": design.design_revision_id,
                        }
                    )
                    for section in revision.sections
                ),
            }
        )

    def _labelling_design(self, revision: EpochSectionRevision) -> ProjectEpochDesign | None:
        current = self._store.load_design(revision.project_id)
        return current if current is not None and self._can_use_design(revision, current) else None

    def resolve_condition(self, request: ResolveEpochConditionRequest) -> EpochConditionDTO:
        design = self._require_design(request.project_id, request.design_revision_id)
        assignments = self._validate_assignments(design, request.assignments)
        display_name = self._condition_name(design, assignments)
        existing = tuple(self._store.load_conditions(request.project_id, design.design_revision_id))
        key = (design.design_revision_id, tuple(sorted((item.factor_id, item.level_id) for item in assignments)))
        for condition in existing:
            if condition.normalized_key() == key:
                return self._condition_dto(condition)
        color = request.color_hex or self._condition_palette[len(existing) % len(self._condition_palette)]
        condition = self._store.resolve_or_create_condition(
            EpochCondition(
                condition_id=f"ec_{new_ulid()[:12]}",
                project_id=request.project_id,
                design_revision_id=design.design_revision_id,
                assignments=tuple(assignments),
                display_name=display_name,
                color_hex=color,
            )
        )
        return self._condition_dto(condition)

    def get_section_revision(self, request: GetEpochSectionRevisionRequest) -> EpochSectionRevisionDTO:
        revision = self._store.load_section_revision(
            request.project_id,
            request.recording_id,
            request.epoch_revision_id,
            request.analysis_source_id,
        )
        if revision.analysis_source_id != request.analysis_source_id:
            raise HeadGazeError(ErrorCode.EPOCH_VIDEO_CHANGED, "The requested Epoch V2 revision belongs to another source.")
        return self._revision_dto(revision)

    def save_section(self, request: SaveEpochSectionRequest) -> EpochSectionRevisionDTO:
        if request.total_frames > 0 and request.end_frame_idx >= request.total_frames:
            raise HeadGazeError(ErrorCode.EPOCH_FRAME_RANGE_INVALID, "The end frame is outside the recording.")
        design = self._require_design(request.project_id, request.design_revision_id)
        assignments = self._validate_assignments(design, request.assignments)
        active_id = self._store._load_v2_active_revision_id(request.project_id, request.recording_id, request.analysis_source_id)
        if request.based_on_revision_id is not None and request.based_on_revision_id != active_id:
            raise HeadGazeError(ErrorCode.EPOCH_REVISION_CONFLICT, "A newer Epoch V2 revision exists. Reload before saving.", recoverable=True)
        parent = None
        if active_id:
            parent = self._store.load_section_revision(request.project_id, request.recording_id, active_id, request.analysis_source_id)
            if parent.video_sha256 != request.video_sha256 or parent.total_frames != request.total_frames:
                raise HeadGazeError(ErrorCode.EPOCH_VIDEO_CHANGED, "The current video/source does not match the Epoch V2 revision.")
            if not self._can_use_design(parent, design):
                raise HeadGazeError(ErrorCode.EPOCH_DESIGN_REVISION_CONFLICT, "The selected design is not the design used by this revision.")
            if parent.status == EpochV2RevisionStatus.FINALIZED:
                raise HeadGazeError(
                    ErrorCode.EPOCH_REVISION_CONFLICT,
                    "This Epoch revision is finalized. Reopen it before editing sections.",
                    recoverable=True,
                )
            parent = self.move_to_design(parent, design)
        time_bounds = EpochTimeBoundaryResolver.resolve_section_bounds(
            request.start_frame_idx,
            request.end_frame_idx,
            frame_rate=request.frame_rate,
            start_time_us=request.start_time_us,
            end_time_exclusive_us=request.end_time_exclusive_us,
            quality=request.time_quality,
            timestamp_index_path=self._timestamp_index_path(
                request.project_id,
                request.recording_id,
                request.analysis_source_id,
            ),
        )
        retained = list(parent.sections if parent else ())
        supersedes = None
        if request.edited_section_id:
            prior = next((item for item in retained if item.section_id == request.edited_section_id), None)
            if prior is None:
                raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "The Epoch section selected for editing no longer exists.")
            retained = [item for item in retained if item.section_id != request.edited_section_id]
            supersedes = prior.section_id
        # Intervals of other factors may overlap this one; the same factor may not.
        conflict = find_section_conflict(
            retained,
            condition_factor_ids(parent.conditions if parent else ()),
            request.start_frame_idx,
            request.end_frame_idx,
            frozenset(item.factor_id for item in assignments),
        )
        if conflict is not None:
            item = conflict
            hint = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Start an adjacent interval at frame {value}."), value=item.end_frame_idx + 1) if request.start_frame_idx == item.end_frame_idx else ""
            raise HeadGazeError(
                ErrorCode.EPOCH_SECTION_OVERLAP,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The selected interval [{start_frame_idx}, {end_frame_idx}] overlaps the existing interval [{start_frame_idx2}, {end_frame_idx2}] of the same factor. {hint}"), start_frame_idx=request.start_frame_idx, end_frame_idx=request.end_frame_idx, start_frame_idx2=item.start_frame_idx, end_frame_idx2=item.end_frame_idx, hint=hint),
                message_params={"conflicting_section_id": item.section_id},
            )
        # Resolve/create the condition only after all conflict checks pass so
        # a rejected overlap cannot leave an unused condition catalog entry.
        condition = self.resolve_condition(
            ResolveEpochConditionRequest(
                project_id=request.project_id,
                design_revision_id=design.design_revision_id,
                assignments=[item.model_copy() for item in request.assignments],
            )
        )
        conditions = tuple(parent.conditions if parent else ())
        if not any(item.condition_id == condition.condition_id for item in conditions):
            conditions = (*conditions, self._condition_model(condition))
        section = EpochSection(
            project_id=request.project_id,
            recording_id=request.recording_id,
            section_id=f"es_{new_ulid()[:12]}",
            condition_id=condition.condition_id,
            design_revision_id=design.design_revision_id,
            analysis_source_id=request.analysis_source_id,
            analysis_source_kind=request.analysis_source_kind,
            video_sha256=request.video_sha256,
            event_projection_id=request.event_projection_id,
            start_frame_idx=request.start_frame_idx,
            end_frame_idx=request.end_frame_idx,
            start_time_us=time_bounds.start_time_us,
            end_time_exclusive_us=time_bounds.end_time_exclusive_us,
            time_quality=time_bounds.quality,
            time_index_id=(
                request.time_index_id
                or (
                    "video_timestamp.csv"
                    if time_bounds.quality == EpochTimeQuality.INDEXED
                    else None
                )
            ),
            supersedes_section_id=supersedes,
            note=request.note,
        )
        revision = EpochSectionRevision(
            epoch_revision_id="",
            project_id=request.project_id,
            recording_id=request.recording_id,
            parent_revision_id=active_id,
            status=EpochV2RevisionStatus.DRAFT,
            design_revision_id=design.design_revision_id,
            analysis_source_id=request.analysis_source_id,
            analysis_source_kind=request.analysis_source_kind,
            video_sha256=request.video_sha256,
            total_frames=request.total_frames,
            sections=tuple(sorted((*retained, section), key=lambda item: (item.start_frame_idx, item.section_id))),
            conditions=conditions,
            design=design,
        )
        sidecars = self._sidecars_for_manual_mutation(
            request.project_id,
            request.recording_id,
            active_id,
            edited_old_id=supersedes,
            new_section=section,
        )
        return self._revision_dto(self._store.commit_section_revision(revision, sidecars or None))

    def _timestamp_index_path(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> Path | None:
        """Return the existing source frame index without creating a rival cache.

        Original recordings already persist ``source/video_timestamp.csv``.
        Synced external sources may not have a scene-frame index; those sources
        intentionally fall back to the caller's explicit times or confirmed
        CFR metadata instead of scanning or decoding video during a save.
        """

        if str(analysis_source_id or "original_scene") != "original_scene":
            return None
        try:
            path = self._store._filesystem_store.recording_path(
                project_id, recording_id
            ) / "source" / "video_timestamp.csv"
        except (HeadGazeError, OSError):
            return None
        return path if path.is_file() else None

    def delete_section(self, request: DeleteEpochSectionRequest) -> EpochSectionRevisionDTO:
        active_id = self._store._load_v2_active_revision_id(request.project_id, request.recording_id, request.analysis_source_id)
        if active_id != request.based_on_revision_id:
            raise HeadGazeError(ErrorCode.EPOCH_REVISION_CONFLICT, "A newer Epoch V2 revision exists. Reload before deleting.", recoverable=True)
        parent = self._store.load_section_revision(request.project_id, request.recording_id, active_id, request.analysis_source_id)
        if parent.video_sha256 != request.video_sha256 or parent.total_frames != request.total_frames:
            raise HeadGazeError(ErrorCode.EPOCH_VIDEO_CHANGED, "The current video/source does not match the Epoch V2 revision.")
        if parent.status == EpochV2RevisionStatus.FINALIZED:
            raise HeadGazeError(
                ErrorCode.EPOCH_REVISION_CONFLICT,
                "This Epoch revision is finalized. Reopen it before deleting sections.",
                recoverable=True,
            )
        retained = tuple(item for item in parent.sections if item.section_id != request.section_id)
        if len(retained) == len(parent.sections):
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "The Epoch section selected for deletion no longer exists.")
        revision = parent.model_copy(update={"epoch_revision_id": "", "parent_revision_id": parent.epoch_revision_id, "status": EpochV2RevisionStatus.DRAFT, "sections": retained, "created_at_utc": utc_now_iso()})
        sidecars = self._sidecars_for_manual_mutation(
            request.project_id,
            request.recording_id,
            parent.epoch_revision_id,
            deleted_old_id=request.section_id,
        )
        return self._revision_dto(self._store.commit_section_revision(revision, sidecars or None))

    def finalize_sections(self, request: FinalizeEpochSectionsRequest) -> EpochSectionRevisionDTO:
        revision = self._store.load_section_revision(request.project_id, request.recording_id, request.epoch_revision_id, request.analysis_source_id)
        if revision.status == EpochV2RevisionStatus.FINALIZED:
            return self._revision_dto(revision)
        if not revision.sections:
            raise HeadGazeError(ErrorCode.EPOCH_NOT_FINALIZABLE, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This recording has no applicable Epoch intervals saved yet. Add intervals first, or record explicitly why none apply in a later version.")))
        if any(section.time_quality == EpochTimeQuality.UNRESOLVED or section.start_time_us is None or section.end_time_exclusive_us is None for section in revision.sections):
            raise HeadGazeError(ErrorCode.EPOCH_NOT_FINALIZABLE, "Every Epoch section needs resolved source-relative time boundaries before confirmation.")
        finalized = revision.model_copy(update={"epoch_revision_id": "", "parent_revision_id": revision.epoch_revision_id, "status": EpochV2RevisionStatus.FINALIZED, "finalized_at_utc": utc_now_iso()})
        sidecars = self._store.load_generation_sidecars(request.project_id, request.recording_id, revision.epoch_revision_id)
        return self._revision_dto(self._store.commit_section_revision(finalized, sidecars or None))

    def reopen_sections(self, request: ReopenEpochSectionsRequest) -> EpochSectionRevisionDTO:
        revision = self._store.load_section_revision(request.project_id, request.recording_id, request.epoch_revision_id, request.analysis_source_id)
        reopened = revision.model_copy(update={"epoch_revision_id": "", "parent_revision_id": revision.epoch_revision_id, "status": EpochV2RevisionStatus.DRAFT, "finalized_at_utc": None})
        sidecars = self._store.load_generation_sidecars(request.project_id, request.recording_id, revision.epoch_revision_id)
        return self._revision_dto(self._store.commit_section_revision(reopened, sidecars or None))

    def set_section_review_status(self, request: SetEpochSectionReviewStatusRequest) -> EpochSectionRevisionDTO:
        revision = self._store.load_section_revision(
            request.project_id,
            request.recording_id,
            request.epoch_revision_id,
            request.analysis_source_id,
        )
        if not any(s.section_id == request.section_id for s in revision.sections):
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "The selected Epoch section does not exist.")
        state = self._store.load_review_state(request.project_id, request.recording_id)
        rev_key = f"{request.analysis_source_id}::{revision.epoch_revision_id}"
        rev_entry = self._review_entry(state, request.analysis_source_id, revision.epoch_revision_id)
        sec_map = dict(rev_entry.get("sections") or {})
        sec_map[request.section_id] = str(request.review_status)
        rev_entry["sections"] = sec_map
        state[rev_key] = rev_entry
        self._store.save_review_state(request.project_id, request.recording_id, state)
        return self._revision_dto(revision)

    @staticmethod
    def _review_entry(state: dict[str, Any], source_id: str, revision_id: str) -> dict[str, Any]:
        """Review marks of one revision; a shared revision keeps its original key."""

        suffix = f"::{revision_id}"
        entry = state.get(f"{source_id}{suffix}")
        if entry is None:
            entry = next((value for key, value in state.items() if key.endswith(suffix)), None)
        return dict(entry or {})

    def restore_gps_section(self, request: RestoreGpsEpochSectionRequest) -> EpochSectionRevisionDTO:
        active_id = self._store._load_v2_active_revision_id(
            request.project_id, request.recording_id, request.analysis_source_id
        )
        if active_id != request.based_on_revision_id:
            raise HeadGazeError(
                ErrorCode.EPOCH_REVISION_CONFLICT,
                "A newer Epoch V2 revision exists. Reload before restoring.",
                recoverable=True,
            )
        parent = self._store.load_section_revision(
            request.project_id, request.recording_id, active_id, request.analysis_source_id
        )
        if parent.status == EpochV2RevisionStatus.FINALIZED:
            raise HeadGazeError(
                ErrorCode.EPOCH_REVISION_CONFLICT,
                "This Epoch revision is finalized. Reopen it before restoring sections.",
                recoverable=True,
            )
        if parent.video_sha256 != request.video_sha256 or parent.total_frames != request.total_frames:
            raise HeadGazeError(ErrorCode.EPOCH_VIDEO_CHANGED, "The current video/source does not match the Epoch V2 revision.")
        target_sec = next((s for s in parent.sections if s.section_id == request.section_id), None)
        if target_sec is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "The Epoch section selected for restore no longer exists.")

        origins = self._load_section_origins(request.project_id, request.recording_id, parent.epoch_revision_id)
        origin_entry = next((dict(e) for e in origins if str(e.get("section_id") or "") == request.section_id), None)
        if origin_entry is None or origin_entry.get("original_start_frame_idx") is None:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "No original GPS geofence boundary snapshot is stored for this section.",
            )
        orig_sf = int(origin_entry["original_start_frame_idx"])
        orig_ef = int(origin_entry["original_end_frame_idx"])
        orig_fid = str(origin_entry.get("original_factor_id") or "")
        orig_lid = str(origin_entry.get("original_level_id") or "")
        if request.total_frames > 0 and orig_ef >= request.total_frames:
            raise HeadGazeError(ErrorCode.EPOCH_FRAME_RANGE_INVALID, "Restored GPS end frame is outside the recording.")
        others = [s for s in parent.sections if s.section_id != request.section_id]
        if find_section_conflict(
            others, condition_factor_ids(parent.conditions), orig_sf, orig_ef, frozenset({orig_fid})
        ) is not None:
            raise HeadGazeError(
                ErrorCode.EPOCH_SECTION_OVERLAP,
                "Restored GPS boundaries overlap another saved Epoch section of the same factor.",
                recoverable=True,
            )

        design = parent.design
        assignments = self._validate_assignments(
            design, [EpochFactorAssignmentDTO(factor_id=orig_fid, level_id=orig_lid)]
        )
        condition_dto = self.resolve_condition(
            ResolveEpochConditionRequest(
                project_id=request.project_id,
                design_revision_id=design.design_revision_id,
                assignments=[EpochFactorAssignmentDTO(factor_id=orig_fid, level_id=orig_lid)],
            )
        )
        condition = self._condition_model(condition_dto)
        conditions = (
            parent.conditions
            if any(item.condition_id == condition.condition_id for item in parent.conditions)
            else (*parent.conditions, condition)
        )
        bounds = EpochTimeBoundaryResolver.resolve_section_bounds(
            orig_sf,
            orig_ef,
            frame_rate=request.frame_rate,
            timestamp_index_path=self._timestamp_index_path(
                request.project_id, request.recording_id, request.analysis_source_id
            ),
        )
        restored = EpochSection(
            project_id=request.project_id,
            recording_id=request.recording_id,
            section_id=f"es_{new_ulid()[:12]}",
            condition_id=condition.condition_id,
            design_revision_id=design.design_revision_id,
            analysis_source_id=request.analysis_source_id,
            analysis_source_kind=target_sec.analysis_source_kind,
            video_sha256=request.video_sha256,
            start_frame_idx=orig_sf,
            end_frame_idx=orig_ef,
            start_time_us=bounds.start_time_us,
            end_time_exclusive_us=bounds.end_time_exclusive_us,
            time_quality=bounds.quality,
            time_index_id=("video_timestamp.csv" if bounds.quality == EpochTimeQuality.INDEXED else None),
            supersedes_section_id=target_sec.section_id,
            note=f"GPS Geofence: {origin_entry.get('zone_name') or 'Restored'}",
        )
        sidecars = self._store.load_generation_sidecars(
            request.project_id, request.recording_id, parent.epoch_revision_id
        )
        new_origins = [dict(e) for e in origins if str(e.get("section_id") or "") != target_sec.section_id]
        restored_entry = dict(origin_entry)
        restored_entry["section_id"] = restored.section_id
        restored_entry["origin"] = "gps_geofence"
        restored_entry["override"] = False
        restored_entry["deleted"] = False
        new_origins.append(restored_entry)
        sidecars["section_origins.json"] = json.dumps(new_origins, ensure_ascii=False, indent=2)
        sections = tuple(sorted((*others, restored), key=lambda item: (item.start_frame_idx, item.section_id)))
        new_rev = parent.model_copy(
            update={
                "epoch_revision_id": "",
                "parent_revision_id": parent.epoch_revision_id,
                "status": EpochV2RevisionStatus.DRAFT,
                "conditions": conditions,
                "sections": sections,
                "created_at_utc": utc_now_iso(),
            }
        )
        return self._revision_dto(self._store.commit_section_revision(new_rev, sidecars or None))

    def publish_epoch_review(self, request: PublishEpochReviewRequest) -> EpochSectionRevisionDTO:
        finalized = self.finalize_sections(
            FinalizeEpochSectionsRequest(
                project_id=request.project_id,
                recording_id=request.recording_id,
                epoch_revision_id=request.epoch_revision_id,
                analysis_source_id=request.analysis_source_id,
            )
        )
        state = self._store.load_review_state(request.project_id, request.recording_id)
        rev_key = f"{request.analysis_source_id}::{finalized.epoch_revision_id}"
        sec_map = {sec.section_id: "confirmed" for sec in finalized.sections}
        state[rev_key] = {"sections": sec_map, "published_at_utc": finalized.finalized_at_utc}
        self._store.save_review_state(request.project_id, request.recording_id, state)
        return finalized

    # ------------------------------------------------------------------
    # Marker-generation provenance sidecars
    # ------------------------------------------------------------------
    def _sidecars_for_manual_mutation(
        self,
        project_id: str,
        recording_id: str,
        parent_revision_id: Optional[str],
        *,
        edited_old_id: Optional[str] = None,
        deleted_old_id: Optional[str] = None,
        new_section: Optional[EpochSection] = None,
    ) -> dict[str, str]:
        """Inherit generation sidecars across manual revisions (plan 8.3).

        A manual edit of a generated section marks the old entry as
        overridden and links the replacement; deletions are recorded so the
        provenance trail stays complete.  Revisions without sidecars keep
        working exactly as before.
        """

        sidecars = self._store.load_generation_sidecars(project_id, recording_id, parent_revision_id) if parent_revision_id else {}
        origins_text = sidecars.get("section_origins.json")
        if not origins_text or (edited_old_id is None and deleted_old_id is None):
            return sidecars
        try:
            entries = json.loads(origins_text)
        except ValueError:
            entries = []
        entries = [item for item in entries if isinstance(item, dict)]
        if edited_old_id is not None:
            prior = next((dict(item) for item in entries if item.get("section_id") == edited_old_id), None)
            for entry in entries:
                if entry.get("section_id") == edited_old_id:
                    entry["override"] = True
            if new_section is not None:
                replacement: dict[str, Any] = {
                    "section_id": new_section.section_id,
                    "origin": "manual_edit_of_generated",
                    "supersedes_section_id": edited_old_id,
                    "override": True,
                }
                if prior is not None:
                    for key in (
                        "zone_id",
                        "zone_name",
                        "overlap_trimmed",
                        "original_start_frame_idx",
                        "original_end_frame_idx",
                        "original_factor_id",
                        "original_level_id",
                    ):
                        if key in prior:
                            replacement[key] = prior[key]
                entries.append(replacement)
        if deleted_old_id is not None:
            for entry in entries:
                if entry.get("section_id") == deleted_old_id:
                    entry["deleted"] = True
        sidecars["section_origins.json"] = json.dumps(entries, ensure_ascii=False, indent=2)
        return sidecars

    # ------------------------------------------------------------------
    # Marker-driven batch segmentation (preview + one atomic commit)
    # ------------------------------------------------------------------
    def _marker_generation_context(self):
        if self._segmentation_service is None:
            raise HeadGazeError(
                ErrorCode.MARKER_SEGMENTATION_BLOCKED,
                "Marker-driven segmentation is not wired into this engine.",
            )
        return self._segmentation_service

    def _compute_marker_segmentation(self, request) -> Any:
        service = self._marker_generation_context()
        marker_store = service.marker_store
        marker_revision = None
        if request.marker_revision_id:
            marker_revision = marker_store.load_revision(
                request.project_id, request.recording_id,
                request.marker_revision_id, request.analysis_source_id,
            )
        else:
            marker_revision = marker_store.load_active_revision(
                request.project_id, request.recording_id, request.analysis_source_id,
            )
        rule_set = None
        if request.rule_revision_id:
            rule_set = marker_store.load_rule_revision(request.project_id, request.rule_revision_id)
        else:
            rule_set = marker_store.load_active_rule_revision(request.project_id, request.design_revision_id)
        active_id = self._store._load_v2_active_revision_id(
            request.project_id, request.recording_id, request.analysis_source_id,
        )
        parent = None
        if active_id:
            parent = self._store.load_section_revision(
                request.project_id, request.recording_id, active_id, request.analysis_source_id,
            )
        try:
            segmentation_mode = MarkerSegmentationMode(str(request.segmentation_mode))
        except ValueError as error:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, f"Unsupported segmentation mode: {request.segmentation_mode}") from error
        return service.compute_segmentation(
            project_id=request.project_id,
            recording_id=request.recording_id,
            analysis_source_id=request.analysis_source_id,
            analysis_source_kind=request.analysis_source_kind,
            video_sha256=request.video_sha256,
            total_frames=request.total_frames,
            frame_index_base=request.frame_index_base,
            artifact_paths=dict(request.artifact_paths or {}),
            marker_revision=marker_revision,
            rule_set=rule_set,
            design_revision_id=request.design_revision_id,
            segmentation_mode=segmentation_mode,
            existing_sections=parent.sections if parent else (),
            existing_conditions=parent.conditions if parent else (),
            excluded_marker_ids=tuple(request.excluded_marker_ids or ()),
            base_epoch_revision_id=active_id,
        )

    @staticmethod
    def _marker_diag_dtos(diagnostics):
        from headgaze_v01.api.contracts import MarkerDiagnosticDTO

        return [
            MarkerDiagnosticDTO.model_validate(item.model_dump(mode="json"))
            for item in diagnostics
        ]

    def preview_epoch_sections_from_markers(self, request: GetEpochSegmentationPreviewRequest) -> EpochSegmentationPreviewDTO:
        from headgaze_v01.api.contracts import EpochSegmentationCandidateDTO, MarkerProjectionDTO

        computation = self._compute_marker_segmentation(request)
        return EpochSegmentationPreviewDTO(
            preview_id=computation.preview_id,
            project_id=computation.project_id,
            recording_id=computation.recording_id,
            analysis_source_id=computation.analysis_source_id,
            signature_sha256=computation.signature_sha256,
            projection=MarkerProjectionDTO.model_validate(computation.projection.model_dump(mode="json")),
            candidates=[
                EpochSegmentationCandidateDTO.model_validate(item.model_dump(mode="json"))
                for item in computation.pairing.candidates
            ],
            warnings=self._marker_diag_dtos(
                item for item in computation.pairing.diagnostics if item.severity != "error"
            ),
            errors=self._marker_diag_dtos(
                item for item in computation.pairing.diagnostics if item.severity == "error"
            ),
            submittable=computation.submittable,
            existing_section_count=computation.existing_section_count,
            overlapping_existing_count=computation.overlapping_existing_count,
            created_at_utc=utc_now_iso(),
        )

    def commit_epoch_sections_from_markers(self, request: CommitEpochSegmentationRequest) -> EpochSegmentationReceiptDTO:
        """Turn one preview into exactly one DRAFT revision (plan section 8).

        Everything is recomputed from the fixed store snapshots; the UI's
        preview token only proves the inputs have not moved.  Re-submitting
        the same generation signature returns the existing revision without
        duplicating sections.
        """

        computation = self._compute_marker_segmentation(request)
        if str(request.expected_signature_sha256) != computation.signature_sha256:
            raise HeadGazeError(
                ErrorCode.MARKER_SIGNATURE_STALE,
                "Marker/rule/source inputs changed since the preview; regenerate the preview before saving.",
                recoverable=True,
            )
        active_id = computation.base_epoch_revision_id
        if active_id:
            active = self._store.load_section_revision(
                request.project_id, request.recording_id, active_id, request.analysis_source_id,
            )
            # Idempotency compares the embedded generation signature, not the
            # sidecar file checksum (which also covers the timestamp).
            active_generation = self._store.load_generation_sidecars(
                request.project_id, request.recording_id, active_id,
            ).get("generation.json", "{}")
            try:
                embedded_signature = json.loads(active_generation).get("signature_sha256")
            except ValueError:
                embedded_signature = None
            if embedded_signature == computation.signature_sha256:
                return self._segmentation_receipt(active, computation.signature_sha256, created_revision=False, kept=len(active.sections), replaced=0, added=0)
            if active.status == EpochV2RevisionStatus.FINALIZED:
                raise HeadGazeError(
                    ErrorCode.EPOCH_REVISION_CONFLICT,
                    "This Epoch revision is finalized. Reopen it before generating sections from markers.",
                    recoverable=True,
                )
            if active.video_sha256 != request.video_sha256 or active.total_frames != request.total_frames:
                raise HeadGazeError(
                    ErrorCode.EPOCH_VIDEO_CHANGED,
                    "The current video/source does not match the Epoch V2 revision.",
                )
        if not computation.submittable:
            errors = "; ".join(item.message for item in computation.pairing.diagnostics if item.severity == "error")
            raise HeadGazeError(
                ErrorCode.MARKER_SEGMENTATION_BLOCKED,
                errors or "The segmentation preview is not submittable.",
            )

        design = self._require_design(request.project_id, request.design_revision_id)
        parent = None
        if active_id:
            parent = self._store.load_section_revision(
                request.project_id, request.recording_id, active_id, request.analysis_source_id,
            )
            parent = self.move_to_design(parent, design) or parent
        origins = self._load_section_origins(request.project_id, request.recording_id, active_id)
        retained = list(parent.sections if parent else ())
        replaced_count = 0
        replace_signature = getattr(request, "replace_batch_signature", None)
        if (
            MarkerSegmentationMode(str(request.segmentation_mode)) == MarkerSegmentationMode.REPLACE_GENERATED_BATCH
            and replace_signature
        ):
            generated_ids = {
                entry.get("section_id")
                for entry in origins
                if entry.get("generation_signature_sha256") == replace_signature
                and not entry.get("override")
                and not entry.get("deleted")
            }
            kept_sections = tuple(
                section for section in retained if section.section_id not in generated_ids
            )
            replaced_count = len(retained) - len(kept_sections)
            retained = list(kept_sections)

        conditions = tuple(parent.conditions if parent else ())
        condition_ids = {item.condition_id for item in conditions}
        new_sections: list[EpochSection] = []
        new_origins: list[dict[str, Any]] = []
        seen_condition_keys: dict[tuple[str, str], str] = {}
        for candidate in computation.pairing.candidates:
            key = (candidate.factor_id, candidate.level_id)
            condition_id = seen_condition_keys.get(key)
            if condition_id is None:
                condition = self.resolve_condition(ResolveEpochConditionRequest(
                    project_id=request.project_id,
                    design_revision_id=design.design_revision_id,
                    assignments=[EpochFactorAssignmentDTO(factor_id=candidate.factor_id, level_id=candidate.level_id)],
                ))
                condition_id = condition.condition_id
                seen_condition_keys[key] = condition_id
                if condition_id not in condition_ids:
                    conditions = (*conditions, self._condition_model(condition))
                    condition_ids.add(condition_id)
            section = EpochSection(
                project_id=request.project_id,
                recording_id=request.recording_id,
                section_id=f"es_{new_ulid()[:12]}",
                condition_id=condition_id,
                design_revision_id=design.design_revision_id,
                analysis_source_id=request.analysis_source_id,
                analysis_source_kind=request.analysis_source_kind,
                video_sha256=request.video_sha256,
                event_projection_id=None,
                start_frame_idx=int(candidate.start_frame_idx),
                end_frame_idx=int(candidate.end_frame_idx),
                start_time_us=candidate.start_time_us,
                end_time_exclusive_us=candidate.end_time_exclusive_us,
                time_quality=(
                    EpochTimeQuality(candidate.time_quality)
                    if candidate.time_quality in {"indexed", "cfr_derived"}
                    else EpochTimeQuality.UNRESOLVED
                ),
                time_index_id=computation.projection.time_index_id,
                note=None,
            )
            new_sections.append(section)
            new_origins.append({
                "section_id": section.section_id,
                "origin": "marker_generated",
                "candidate_id": candidate.candidate_id,
                "rule_id": candidate.rule_id,
                "start_marker_id": candidate.start_marker_id,
                "end_marker_id": candidate.end_marker_id,
                "condition_id": condition_id,
                "generation_signature_sha256": computation.signature_sha256,
                "override": False,
                "deleted": False,
            })
        # Overlap validation across retained + generated sections before any
        # catalog write below would be wasted — but conditions were already
        # resolved above; keep the strict check right before building the
        # revision so a rejected batch publishes nothing.
        all_sections = sorted((*retained, *new_sections), key=lambda item: (item.start_frame_idx, item.end_frame_idx, item.section_id))
        # Only intervals of the same factor may not overlap.
        pair = find_overlapping_pair(all_sections, condition_factor_ids(conditions))
        if pair is not None:
            earlier, later = pair
            raise HeadGazeError(
                ErrorCode.EPOCH_SECTION_OVERLAP,
                f"Generated range {later.start_frame_idx}–{later.end_frame_idx} overlaps {earlier.start_frame_idx}–{earlier.end_frame_idx}.",
                message_params={"conflicting_section_id": later.section_id},
            )
        sidecars = self._build_generation_sidecars(
            request, computation, new_origins,
            existing_origins=origins,
            replaced_signature=replace_signature if replaced_count else None,
            kept_count=len(retained),
            replaced_count=replaced_count,
        )
        revision = EpochSectionRevision(
            epoch_revision_id="",
            project_id=request.project_id,
            recording_id=request.recording_id,
            parent_revision_id=active_id,
            status=EpochV2RevisionStatus.DRAFT,
            design_revision_id=design.design_revision_id,
            analysis_source_id=request.analysis_source_id,
            analysis_source_kind=request.analysis_source_kind,
            video_sha256=request.video_sha256,
            total_frames=request.total_frames,
            sections=tuple(all_sections),
            conditions=conditions,
            design=design,
        )
        committed = self._store.commit_section_revision(revision, sidecars)
        return self._segmentation_receipt(
            committed,
            computation.signature_sha256,
            created_revision=True,
            kept=len(retained),
            replaced=replaced_count,
            added=len(new_sections),
        )

    def _load_section_origins(
        self, project_id: str, recording_id: str, revision_id: Optional[str],
    ) -> list[dict[str, Any]]:
        if not revision_id:
            return []
        sidecars = self._store.load_generation_sidecars(project_id, recording_id, revision_id)
        text = sidecars.get("section_origins.json")
        if not text:
            return []
        try:
            entries = json.loads(text)
        except ValueError:
            return []
        return [item for item in entries if isinstance(item, dict)]

    def _build_generation_sidecars(
        self,
        request,
        computation,
        new_origins: list[dict[str, Any]],
        *,
        existing_origins: list[dict[str, Any]],
        replaced_signature: Optional[str] = None,
        kept_count: int = 0,
        replaced_count: int = 0,
    ) -> dict[str, str]:
        generation = {
            "schema_version": 1,
            "generated_at_utc": utc_now_iso(),
            "algorithm_version": computation.signature.algorithm_version,
            "boundary_policy": computation.signature.boundary_policy,
            "segmentation_mode": computation.signature.segmentation_mode,
            "signature": computation.signature.model_dump(mode="json"),
            "signature_sha256": computation.signature_sha256,
            "marker_revision_id": computation.signature.marker_revision_id,
            "rule_revision_id": computation.signature.rule_revision_id,
            "design_revision_id": computation.signature.design_revision_id,
            "analysis_source_id": computation.analysis_source_id,
            "video_sha256": computation.signature.video_sha256,
            "total_frames": computation.signature.total_frames,
            "projection": computation.projection.model_dump(mode="json"),
            "excluded_marker_ids": list(computation.excluded_marker_ids),
            "replaced_batch_signature": replaced_signature,
            "counts": {
                "kept": kept_count,
                "replaced": replaced_count,
                "added": len(new_origins),
            },
        }
        origins = [dict(item) for item in existing_origins]
        if replaced_signature:
            for entry in origins:
                if (
                    entry.get("generation_signature_sha256") == replaced_signature
                    and not entry.get("override")
                ):
                    entry["replaced_by_signature"] = computation.signature_sha256
        origins.extend(dict(item) for item in new_origins)
        return {
            "generation.json": json.dumps(generation, ensure_ascii=False, indent=2),
            "section_origins.json": json.dumps(origins, ensure_ascii=False, indent=2),
        }

    @staticmethod
    def _segmentation_receipt(
        revision: EpochSectionRevision,
        signature_sha256: str,
        *,
        created_revision: bool,
        kept: int,
        replaced: int,
        added: int,
    ) -> EpochSegmentationReceiptDTO:
        service_dto = EpochSectionRevisionDTO(
            epoch_revision_id=revision.epoch_revision_id,
            project_id=revision.project_id,
            recording_id=revision.recording_id,
            parent_revision_id=revision.parent_revision_id,
            status=revision.status.value,
            design_revision_id=revision.design_revision_id,
            analysis_source_id=revision.analysis_source_id,
            analysis_source_kind=revision.analysis_source_kind,
            video_sha256=revision.video_sha256,
            total_frames=revision.total_frames,
            created_at_utc=revision.created_at_utc,
            sections=[EpochV2Service._section_dto(item) for item in revision.sections],
            conditions=[EpochV2Service._condition_dto(item) for item in revision.conditions],
            design=EpochV2Service._design_dto(revision.design),
            finalized_at_utc=revision.finalized_at_utc,
        )
        return EpochSegmentationReceiptDTO(
            epoch_revision_id=revision.epoch_revision_id,
            signature_sha256=signature_sha256,
            created_revision=created_revision,
            kept_section_count=kept,
            replaced_section_count=replaced,
            added_section_count=added,
            revision=service_dto,
        )

    @staticmethod
    def _factors_from_dto(factors: Iterable[EpochFactorDTO]) -> list[EpochFactor]:
        result: list[EpochFactor] = []
        for factor_index, factor in enumerate(factors):
            factor_id = factor.factor_id.strip() or f"factor_{new_ulid()[:10]}"
            levels: list[EpochLevel] = []
            for level_index, level in enumerate(factor.levels):
                level_id = level.level_id.strip() or f"level_{new_ulid()[:10]}"
                levels.append(EpochLevel(level_id=level_id, display_name=level.display_name.strip(), order=level.order if level.order >= 0 else level_index, active=level.active))
            result.append(EpochFactor(factor_id=factor_id, display_name=factor.display_name.strip(), order=factor.order if factor.order >= 0 else factor_index, active=factor.active, levels=tuple(levels)))
        return result

    def _require_design(self, project_id: str, design_revision_id: str) -> ProjectEpochDesign:
        design = self._store.load_design(project_id, design_revision_id)
        if design is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "The selected Epoch design does not exist.")
        return design

    @staticmethod
    def _validate_assignments(design: ProjectEpochDesign, assignments: Iterable[EpochFactorAssignmentDTO | EpochFactorAssignment]) -> tuple[EpochFactorAssignment, ...]:
        values = tuple(item if isinstance(item, EpochFactorAssignment) else EpochFactorAssignment(factor_id=item.factor_id, level_id=item.level_id) for item in assignments)
        active_factors = {factor.factor_id: factor for factor in design.active_factors}
        if len(values) != 1:
            raise HeadGazeError(
                ErrorCode.EPOCH_CONDITION_INVALID,
                "Each Epoch section must select exactly one Factor and one Level.",
            )
        item = values[0]
        factor = active_factors.get(item.factor_id)
        if factor is None or not any(level.level_id == item.level_id and level.active for level in factor.levels):
            raise HeadGazeError(ErrorCode.EPOCH_CONDITION_INVALID, "The selected level is not active for its factor.")
        return values

    @staticmethod
    def _condition_name(design: ProjectEpochDesign, assignments: Iterable[EpochFactorAssignment]) -> str:
        levels = {
            (factor.factor_id, level.level_id): (factor.display_name, level.display_name)
            for factor in design.active_factors
            for level in factor.levels
        }
        pairs = tuple(assignments)
        if len(pairs) != 1:
            return CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Reselect factor and level"))
        factor_name, level_name = levels.get(
            (pairs[0].factor_id, pairs[0].level_id),
            (pairs[0].factor_id, pairs[0].level_id),
        )
        return format_condition_display_name(factor_name, level_name)

    @staticmethod
    def _ranges_overlap(start_a: int, end_a: int, start_b: int, end_b: int) -> bool:
        return start_a <= end_b and start_b <= end_a

    @staticmethod
    def _condition_model(item: EpochConditionDTO) -> EpochCondition:
        return EpochCondition(condition_id=item.condition_id, project_id=item.project_id, design_revision_id=item.design_revision_id, assignments=tuple(EpochFactorAssignment(factor_id=a.factor_id, level_id=a.level_id) for a in item.assignments), display_name=item.display_name, color_hex=item.color_hex, created_at_utc=item.created_at_utc)

    @staticmethod
    def _design_dto(design: ProjectEpochDesign) -> ProjectEpochDesignDTO:
        return ProjectEpochDesignDTO.model_validate(design.model_dump(mode="json"))

    @staticmethod
    def _condition_dto(condition: EpochCondition) -> EpochConditionDTO:
        return EpochConditionDTO.model_validate(condition.model_dump(mode="json"))

    @staticmethod
    def _section_dto(
        section: EpochSection,
        *,
        origin: str = "manual",
        review_status: str = "unreviewed",
        source_zone_id: Optional[str] = None,
        source_zone_name: Optional[str] = None,
        overlap_trimmed: bool = False,
        can_restore_gps: bool = False,
    ) -> EpochSectionDTO:
        return EpochSectionDTO.model_validate(
            {
                **section.model_dump(mode="json"),
                "origin": origin,
                "review_status": review_status,
                "source_zone_id": source_zone_id,
                "source_zone_name": source_zone_name,
                "overlap_trimmed": overlap_trimmed,
                "can_restore_gps": can_restore_gps,
            }
        )

    def _revision_dto(self, revision: EpochSectionRevision) -> EpochSectionRevisionDTO:
        labelling_design = self._labelling_design(revision)
        origins_by_section: dict[str, dict[str, Any]] = {}
        if revision.epoch_revision_id:
            for entry in self._load_section_origins(
                revision.project_id,
                revision.recording_id,
                revision.epoch_revision_id,
            ):
                sid = str(entry.get("section_id") or "")
                origin = str(entry.get("origin") or "")
                if sid and origin and not entry.get("deleted"):
                    origins_by_section[sid] = entry
        review_state = (
            self._store.load_review_state(revision.project_id, revision.recording_id)
            if revision.epoch_revision_id
            else {}
        )
        rev_sec_map = dict(
            self._review_entry(
                review_state, revision.analysis_source_id, revision.epoch_revision_id
            ).get("sections")
            or {}
        )
        is_finalized = revision.status == EpochV2RevisionStatus.FINALIZED

        section_dtos: list[EpochSectionDTO] = []
        for item in revision.sections:
            entry = origins_by_section.get(item.section_id) or {}
            origin = str(entry.get("origin") or "manual")
            if is_finalized:
                rev_status = "confirmed"
            elif item.section_id in rev_sec_map:
                rev_status = str(rev_sec_map[item.section_id])
            elif origin == "manual_edit_of_generated":
                rev_status = "edited"
            else:
                rev_status = "unreviewed"
            can_restore = (
                origin == "manual_edit_of_generated"
                and entry.get("original_start_frame_idx") is not None
                and entry.get("original_end_frame_idx") is not None
            )
            section_dtos.append(
                self._section_dto(
                    item,
                    origin=origin,
                    review_status=rev_status,
                    source_zone_id=(str(entry["zone_id"]) if entry.get("zone_id") else None),
                    source_zone_name=(str(entry["zone_name"]) if entry.get("zone_name") else None),
                    overlap_trimmed=bool(entry.get("overlap_trimmed", False)),
                    can_restore_gps=bool(can_restore),
                )
            )
        return EpochSectionRevisionDTO(
            epoch_revision_id=revision.epoch_revision_id,
            project_id=revision.project_id,
            recording_id=revision.recording_id,
            parent_revision_id=revision.parent_revision_id,
            status=revision.status.value,
            design_revision_id=revision.design_revision_id,
            analysis_source_id=revision.analysis_source_id,
            analysis_source_kind=revision.analysis_source_kind,
            video_sha256=revision.video_sha256,
            total_frames=revision.total_frames,
            created_at_utc=revision.created_at_utc,
            sections=section_dtos,
            conditions=[self._condition_dto(item) for item in revision.conditions],
            design=self._design_dto(revision.design),
            finalized_at_utc=revision.finalized_at_utc,
            labelling_design=self._design_dto(labelling_design) if labelling_design else None,
        )
