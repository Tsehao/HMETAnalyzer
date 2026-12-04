"""Deterministic recording-group and AOI-reference resolution."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel

from headgaze_v01.application.aoi.models import (
    AoiDefinition,
    AoiModelReadiness,
    AoiPhotoBackend,
    AoiReferenceRole,
    AoiScopeMode,
    AoiVariant,
)


class AoiVariantConflictError(ValueError):
    """Raised when active recording-group membership is ambiguous."""


class AoiReferenceResolutionError(ValueError):
    """Raised when an AOI reference cannot be resolved safely."""


class ResolvedAoiReference(BaseModel):
    aoi_id: str
    variant_id: str
    reference_type: AoiReferenceRole | str
    source_recording_id: str | None
    reference_id: str
    anchor_id: str | None = None
    frame_idx: int | None = None
    revision_id: str | None = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: str | None = None
    transfer_run_id: str | None = None
    alignment_id: str | None = None
    event_projection_id: str | None = None
    video_identity_key: str | None = None
    reference_origin_source_id: str | None = None
    derived_from_reference_id: str | None = None
    photo_backend: AoiPhotoBackend | None = None
    photo_model_status: AoiModelReadiness | None = None
    photo_model_revision_id: str | None = None
    photo_model_sha256: str | None = None


def normalize_legacy_aoi(aoi: AoiDefinition) -> AoiDefinition:
    """Return an AOI with one default ALL group when variants are absent."""
    # A semantic-only AOI intentionally has neither visual references nor a
    # recording group.  Do not turn it into a legacy visual AOI while loading
    # the library; the semantic taxonomy is project-scoped.
    if aoi.variants or aoi.semantic_label or not getattr(aoi, "references", None):
        return aoi

    canonical_reference = next(
        (reference for reference in aoi.references if reference.source_type.value == "VIDEO_FRAME"),
        None,
    )
    metadata = canonical_reference.metadata if canonical_reference else {}
    canonical_recording_id = metadata.get("recording_id")
    return aoi.model_copy(
        update={
            "variants": [
                AoiVariant(
                    variant_id=f"{aoi.aoi_id}_DEFAULT",
                    scope_mode=AoiScopeMode.ALL,
                    canonical_recording_id=canonical_recording_id,
                    canonical_reference_id=(
                        canonical_reference.reference_id
                        if canonical_reference is not None
                        else None
                    ),
                    analysis_source_id=(
                        str(getattr(canonical_reference, "analysis_source_id", "original_scene") or "original_scene")
                    ),
                    analysis_source_kind=(
                        str(getattr(canonical_reference, "analysis_source_kind", "original_scene") or "original_scene")
                    ),
                )
            ]
        }
    )


def validate_variant_scopes(aoi: AoiDefinition) -> None:
    """Validate the MVP rule that a recording maps to one active group."""
    active = [variant for variant in aoi.variants if variant.active]
    # Source-specific variants are independent namespaces.  An ALL variant
    # for original_scene must not conflict with an ALL variant for a Sync
    # external source.
    source_groups: dict[str, list[AoiVariant]] = {}
    for variant in active:
        source_groups.setdefault(
            str(getattr(variant, "analysis_source_id", "original_scene") or "original_scene"),
            [],
        ).append(variant)
    for source_active in source_groups.values():
        _validate_variant_scope_group(source_active, aoi.aoi_id)


def _validate_variant_scope_group(active: list[AoiVariant], aoi_id: str) -> None:
    """Validate one source namespace of active recording groups."""
    all_variants = [variant for variant in active if variant.scope_mode is AoiScopeMode.ALL]
    if len(all_variants) > 1 or (all_variants and len(active) > 1):
        raise AoiVariantConflictError(
            f"AOI '{aoi_id}' cannot have an active ALL group with another active group."
        )

    seen: dict[str, str] = {}
    for variant in active:
        if variant.scope_mode is AoiScopeMode.ALL:
            continue
        for recording_id in variant.recording_ids:
            previous = seen.get(recording_id)
            if previous is not None and previous != variant.variant_id:
                raise AoiVariantConflictError(
                    f"Recording '{recording_id}' belongs to active groups "
                    f"'{previous}' and '{variant.variant_id}'."
                )
            seen[recording_id] = variant.variant_id

        if (
            variant.canonical_recording_id is not None
            and variant.canonical_recording_id not in variant.recording_ids
        ):
            raise AoiVariantConflictError(
                f"Canonical recording '{variant.canonical_recording_id}' is not in "
                f"variant '{variant.variant_id}'."
            )

        override_recordings: set[str] = set()
        for override in variant.overrides:
            if not override.active:
                continue
            if override.recording_id not in variant.recording_ids:
                raise AoiVariantConflictError(
                    f"Override recording '{override.recording_id}' is not in "
                    f"variant '{variant.variant_id}'."
                )
            if override.recording_id in override_recordings:
                raise AoiVariantConflictError(
                    f"Variant '{variant.variant_id}' has multiple active overrides for "
                    f"recording '{override.recording_id}'."
                )
            override_recordings.add(override.recording_id)


def _variant_source_id(variant: AoiVariant) -> str:
    return str(getattr(variant, "analysis_source_id", "original_scene") or "original_scene")


def _is_source_agnostic(variant: AoiVariant) -> bool:
    """Photo and semantic variants are viewpoint-independent; frame variants are not."""
    return variant.semantic_binding is not None or variant.photo_reference_set is not None


def _variant_video_sha256(aoi: AoiDefinition, variant: AoiVariant) -> str:
    """Video identity of the frame a frame variant was drawn on ('' if unknown)."""
    references = tuple(getattr(aoi, "references", ()) or ())
    wanted = [getattr(variant, "canonical_reference_id", None)]
    wanted.extend(getattr(override, "reference_id", None) for override in getattr(variant, "overrides", ()) or ())
    for reference_id in wanted:
        if not reference_id:
            continue
        reference = next((item for item in references if item.reference_id == reference_id), None)
        sha = str(getattr(reference, "source_video_sha256", "") or "").strip().lower()
        if sha:
            return sha
    return ""


def _variant_created_key(aoi: AoiDefinition, variant: AoiVariant) -> str:
    references = tuple(getattr(aoi, "references", ()) or ())
    reference = next(
        (item for item in references if item.reference_id == getattr(variant, "canonical_reference_id", None)),
        None,
    )
    return str(getattr(reference, "created_at_utc", "") or "")


def _same_video_frame_variants(
    aoi: AoiDefinition,
    variants: list[AoiVariant],
    recording_id: str,
    source_id: str,
    source_video_sha256: str | None,
) -> list[AoiVariant]:
    """Frame variants drawn on another source that shows the very same video.

    A frame AOI is a mask on a video frame. Rebuilding a synced source (new
    transfer run, same external video) does not change that frame, so the AOI
    stays valid for every source over an identical video file.
    """
    target = str(source_video_sha256 or "").strip().lower()
    if not target:
        return []
    return [
        variant
        for variant in variants
        if _variant_applies_to_recording(variant, recording_id)
        and _variant_source_id(variant) != source_id
        and not _is_source_agnostic(variant)
        and _variant_video_sha256(aoi, variant) == target
    ]


def _variant_applies_to_recording(variant: AoiVariant, recording_id: str) -> bool:
    return variant.active and (
        variant.scope_mode is AoiScopeMode.ALL
        or recording_id in variant.recording_ids
    )


def resolve_variant(
    aoi: AoiDefinition,
    recording_id: str,
    analysis_source_id: str = "original_scene",
    *,
    cross_source: bool = False,
    source_video_sha256: str | None = None,
) -> Optional[AoiVariant]:
    """Resolve the unique active group for *recording_id*.

    With ``cross_source=True`` a variant defined on another analysis source is
    considered only when no variant exists for *analysis_source_id* and only if
    it is source-agnostic (semantic or photo).  Frame variants stay pinned to the
    source they were drawn on.
    """
    normalized = normalize_legacy_aoi(aoi)
    validate_variant_scopes(normalized)
    source_id = str(analysis_source_id or "original_scene")
    matches = [
        variant
        for variant in normalized.variants
        if _variant_applies_to_recording(variant, recording_id)
        and _variant_source_id(variant) == source_id
    ]
    if len(matches) > 1:
        raise AoiVariantConflictError(
            f"Recording '{recording_id}' resolves to multiple active groups."
        )
    if matches:
        return matches[0]
    same_video = _same_video_frame_variants(
        normalized, list(normalized.variants), recording_id, source_id, source_video_sha256
    )
    if same_video:
        # Several rebuilt sources over the same video: the newest drawing wins.
        return max(same_video, key=lambda variant: _variant_created_key(normalized, variant))
    if not cross_source:
        return None

    candidates = [
        variant
        for variant in normalized.variants
        if _variant_applies_to_recording(variant, recording_id)
        and _variant_source_id(variant) != source_id
        and _is_source_agnostic(variant)
    ]
    if len(candidates) > 1:
        raise AoiVariantConflictError(
            f"Recording '{recording_id}' resolves to multiple source-agnostic active groups "
            f"from other analysis sources: {sorted(_variant_source_id(v) for v in candidates)}."
        )
    return candidates[0] if candidates else None


def frame_defined_source_ids(
    aoi: AoiDefinition,
    recording_id: str,
    analysis_source_id: str = "original_scene",
    *,
    source_video_sha256: str | None = None,
) -> tuple[str, ...]:
    """Other sources on which a frame-only (VIDEO_FRAME) group applies to *recording_id*.

    Used to explain why a frame AOI has no reference for the requested source.
    """
    normalized = normalize_legacy_aoi(aoi)
    source_id = str(analysis_source_id or "original_scene")
    sources = {
        _variant_source_id(variant)
        for variant in normalized.variants
        if _variant_applies_to_recording(variant, recording_id)
        and _variant_source_id(variant) != source_id
        and not _is_source_agnostic(variant)
        and not (
            source_video_sha256
            and _variant_video_sha256(normalized, variant) == str(source_video_sha256).strip().lower()
        )
    }
    return tuple(sorted(sources))


def resolve_reference(
    aoi: AoiDefinition,
    recording_id: str,
    analysis_source_id: str = "original_scene",
    *,
    cross_source: bool = False,
    source_video_sha256: str | None = None,
    model_photo_as_none: bool = False,
) -> Optional[ResolvedAoiReference]:
    """Resolve override first, then the group canonical reference.

    The returned ``analysis_source_id`` is the source the reference was defined
    on, which equals *analysis_source_id* unless a cross-source photo or semantic
    group was resolved.

    A custom-YOLO photo variant has no frame reference: its runtime reference
    is the trained project model.  Runtime callers get an error while the
    variant record is not marked runnable; display callers pass
    ``model_photo_as_none`` and get ``None`` ("no frame reference") instead.
    """
    source_id = str(analysis_source_id or "original_scene")
    variant = resolve_variant(
        aoi, recording_id, source_id, cross_source=cross_source, source_video_sha256=source_video_sha256
    )
    if variant is None or variant.semantic_binding is not None:
        return None
    reference_source_id = _variant_source_id(variant)

    photo_set = variant.photo_reference_set
    if (
        model_photo_as_none
        and photo_set is not None
        and photo_set.backend is AoiPhotoBackend.CUSTOM_YOLO_SEG
    ):
        return None
    if photo_set is not None and photo_set.backend is AoiPhotoBackend.CUSTOM_YOLO_SEG:
        # Photo training references are not an inference fallback. Until a
        # custom YOLO runtime is installed and a model is explicitly READY or NEEDS_VALIDATION,
        # this source-scoped variant must fail closed rather than resolving
        # its representative/canonical photo as a runtime template.
        if (
            photo_set.model_status not in (AoiModelReadiness.READY, AoiModelReadiness.NEEDS_VALIDATION)
            or not photo_set.model_revision_id
        ):
            raise AoiReferenceResolutionError(
                f"Photo AOI variant '{variant.variant_id}' cannot run in this build: "
                f"custom backend={photo_set.backend.value}, status={photo_set.model_status.value}. "
                "Stored training photos are not runtime reference fallbacks."
            )
    elif photo_set is not None and photo_set.model_status is not AoiModelReadiness.READY:
        raise AoiReferenceResolutionError(
            f"Photo AOI variant '{variant.variant_id}' is not runnable yet: "
            f"backend={photo_set.backend.value}, status={photo_set.model_status.value}. "
            "The selected backend must be explicitly marked READY before use."
        )

    active_overrides = [
        override
        for override in variant.overrides
        if override.active and override.recording_id == recording_id
    ]
    if len(active_overrides) > 1:
        raise AoiReferenceResolutionError(
            f"Recording '{recording_id}' has multiple active overrides."
        )
    if active_overrides:
        override = active_overrides[0]
        reference = next(
            (
                item
                for item in tuple(getattr(aoi, "references", ()))
                if item.reference_id == override.reference_id
            ),
            None,
        )
        return ResolvedAoiReference(
            aoi_id=aoi.aoi_id,
            variant_id=variant.variant_id,
            reference_type=AoiReferenceRole.OVERRIDE,
            source_recording_id=recording_id,
            reference_id=override.reference_id,
            anchor_id=override.anchor_id,
            frame_idx=override.frame_idx,
            revision_id=(
                str(override.parent_revision)
                if override.parent_revision is not None
                else None
            ),
            analysis_source_id=reference_source_id,
            analysis_source_kind=str(getattr(variant, "analysis_source_kind", "original_scene") or "original_scene"),
            source_video_sha256=(
                getattr(reference, "source_video_sha256", None)
                if reference is not None
                else None
            ),
            transfer_run_id=(getattr(reference, "transfer_run_id", None) if reference is not None else None),
            alignment_id=(getattr(reference, "alignment_id", None) if reference is not None else None),
            event_projection_id=(
                getattr(reference, "event_projection_id", None)
                if reference is not None
                else None
            ),
            video_identity_key=(
                getattr(reference, "video_identity_key", None)
                if reference is not None
                else None
            ),
            reference_origin_source_id=(
                getattr(reference, "reference_origin_source_id", None)
                if reference is not None
                else None
            ),
            derived_from_reference_id=(
                getattr(reference, "derived_from_reference_id", None)
                if reference is not None
                else None
            ),
            photo_backend=photo_set.backend if photo_set is not None else None,
            photo_model_status=photo_set.model_status if photo_set is not None else None,
            photo_model_revision_id=photo_set.model_revision_id if photo_set is not None else None,
            photo_model_sha256=photo_set.model_sha256 if photo_set is not None else None,
        )

    if variant.canonical_reference_id is None:
        return None
    reference = next(
        (
            item
            for item in tuple(getattr(aoi, "references", ()))
            if item.reference_id == variant.canonical_reference_id
        ),
        None,
    )
    return ResolvedAoiReference(
        aoi_id=aoi.aoi_id,
        variant_id=variant.variant_id,
        reference_type=AoiReferenceRole.CANONICAL,
        source_recording_id=variant.canonical_recording_id,
        reference_id=variant.canonical_reference_id,
        analysis_source_id=reference_source_id,
        analysis_source_kind=str(getattr(variant, "analysis_source_kind", "original_scene") or "original_scene"),
        source_video_sha256=(
            getattr(reference, "source_video_sha256", None)
            if reference is not None
            else None
        ),
        transfer_run_id=(getattr(reference, "transfer_run_id", None) if reference is not None else None),
        alignment_id=(getattr(reference, "alignment_id", None) if reference is not None else None),
        event_projection_id=(
            getattr(reference, "event_projection_id", None)
            if reference is not None
            else None
        ),
        video_identity_key=(
            getattr(reference, "video_identity_key", None)
            if reference is not None
            else None
        ),
        reference_origin_source_id=(
            getattr(reference, "reference_origin_source_id", None)
            if reference is not None
            else None
        ),
        derived_from_reference_id=(
            getattr(reference, "derived_from_reference_id", None)
            if reference is not None
            else None
        ),
        photo_backend=photo_set.backend if photo_set is not None else None,
        photo_model_status=photo_set.model_status if photo_set is not None else None,
        photo_model_revision_id=photo_set.model_revision_id if photo_set is not None else None,
        photo_model_sha256=photo_set.model_sha256 if photo_set is not None else None,
    )


def resolve_execution_binding(
    aoi: AoiDefinition,
    recording_id: str,
    analysis_source_id: str = "original_scene",
    *,
    cross_source: bool = False,
    source_video_sha256: str | None = None,
):
    """Resolve unified execution binding (Reference, Custom, or Pretrained) for this AOI."""
    from headgaze_v01.application.aoi.composite.contracts import (
        AoiStrategyKind,
        ResolvedAoiBinding,
        strategy_priority,
    )

    source_id = str(analysis_source_id or "original_scene")
    variant = resolve_variant(
        aoi, recording_id, source_id, cross_source=cross_source, source_video_sha256=source_video_sha256
    )
    if variant is None:
        # Check if legacy semantic definition without variants
        if aoi.semantic_label is not None and not getattr(aoi, "variants", None):
            return ResolvedAoiBinding(
                aoi_id=aoi.aoi_id,
                aoi_name=aoi.name,
                variant_id=None,
                strategy_kind=AoiStrategyKind.PRETRAINED_YOLO,
                priority_tier=strategy_priority(AoiStrategyKind.PRETRAINED_YOLO),
                analysis_source_id=source_id,
                analysis_source_kind=source_id,
                recording_id=recording_id,
                resolved_reference=None,
                semantic_binding=None,
                status="LEGACY_SEMANTIC_NEEDS_BINDING",
                parent_aoi_id=aoi.parent_aoi_id,
                enabled=aoi.enabled,
                is_executable=False,
            )
        return None

    if variant.semantic_binding is not None:
        binding = variant.semantic_binding
        status = binding.status
        is_executable = (status == "READY" and aoi.enabled)
        return ResolvedAoiBinding(
            aoi_id=aoi.aoi_id,
            aoi_name=aoi.name,
            variant_id=variant.variant_id,
            strategy_kind=AoiStrategyKind.PRETRAINED_YOLO,
            priority_tier=strategy_priority(AoiStrategyKind.PRETRAINED_YOLO),
            analysis_source_id=source_id,
            analysis_source_kind=variant.analysis_source_kind,
            recording_id=recording_id,
            resolved_reference=None,
            semantic_binding=binding,
            status=status,
            parent_aoi_id=aoi.parent_aoi_id,
            enabled=aoi.enabled,
            is_executable=is_executable,
        )

    photo_set = variant.photo_reference_set
    if photo_set is not None and photo_set.backend is AoiPhotoBackend.CUSTOM_YOLO_SEG:
        strategy_kind = AoiStrategyKind.CUSTOM_YOLO_SEG
        tier = strategy_priority(strategy_kind)
        is_ready = (
            photo_set.model_status in (AoiModelReadiness.READY, AoiModelReadiness.NEEDS_VALIDATION)
            and bool(photo_set.model_revision_id)
        )
        status = "READY" if is_ready else str(photo_set.model_status.value)
        ref = None
        if is_ready:
            try:
                ref = resolve_reference(
                    aoi, recording_id, source_id, cross_source=cross_source,
                    source_video_sha256=source_video_sha256,
                )
            except Exception:
                ref = None
        return ResolvedAoiBinding(
            aoi_id=aoi.aoi_id,
            aoi_name=aoi.name,
            variant_id=variant.variant_id,
            strategy_kind=strategy_kind,
            priority_tier=tier,
            analysis_source_id=source_id,
            analysis_source_kind=variant.analysis_source_kind,
            recording_id=recording_id,
            resolved_reference=ref,
            semantic_binding=None,
            status=status,
            parent_aoi_id=aoi.parent_aoi_id,
            enabled=aoi.enabled,
            is_executable=(is_ready and aoi.enabled),
        )

    # Frame or legacy Photo reference
    strategy_kind = AoiStrategyKind.REFERENCE_V3
    tier = strategy_priority(strategy_kind)
    ref = None
    try:
        ref = resolve_reference(
                    aoi, recording_id, source_id, cross_source=cross_source,
                    source_video_sha256=source_video_sha256,
                )
    except Exception:
        ref = None
    is_ready = ref is not None
    status = "READY" if is_ready else "NO_REFERENCE"
    return ResolvedAoiBinding(
        aoi_id=aoi.aoi_id,
        aoi_name=aoi.name,
        variant_id=variant.variant_id,
        strategy_kind=strategy_kind,
        priority_tier=tier,
        analysis_source_id=source_id,
        analysis_source_kind=variant.analysis_source_kind,
        recording_id=recording_id,
        resolved_reference=ref,
        semantic_binding=None,
        status=status,
        parent_aoi_id=aoi.parent_aoi_id,
        enabled=aoi.enabled,
        is_executable=(is_ready and aoi.enabled),
    )
