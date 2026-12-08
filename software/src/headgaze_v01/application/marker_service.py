"""Application service for experiment marker revisions and pairing rules.

Reads are side-effect free: a recording without ``derived/mk`` reports a
virtual ABSENT revision and never creates directories.  Writes always
produce a new immutable child revision through :class:`MarkerStore`; raw
source files are never modified.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.marker_models import (
    ExperimentMarker,
    MarkerAvailability,
    MarkerDiagnostic,
    MarkerOrigin,
    MarkerPairRule,
    MarkerRevision,
    MarkerRuleSetRevision,
)
from headgaze_v01.conversion.marker_converter import (
    MarkerProfile,
    discover_marker_candidates,
    parse_marker_file,
)
from headgaze_v01.application.stream_bindings import (
    STREAM_MARKERS,
    load_stream_bindings,
    resolve_stream,
)
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.hashing import sha256_file
from headgaze_v01.infrastructure.marker_store import MarkerStore
from datetime import datetime, timezone


RULE_SCHEMA_VERSION = 1


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MarkerService:
    def __init__(self, filesystem_store: FilesystemStore) -> None:
        self._filesystem_store = filesystem_store
        self._store = MarkerStore(filesystem_store)

    @property
    def store(self) -> MarkerStore:
        return self._store

    # ------------------------------------------------------------------
    # Discovery / read
    # ------------------------------------------------------------------
    def list_candidates(self, project_id: str, recording_id: str) -> tuple[dict[str, Any], ...]:
        """Report candidate marker files copied into the recording source dir.

        The scan is bounded to ``<recording>/source``; a matching file name is
        only a candidate until its schema validates.
        """

        recording_dir = self._filesystem_store.recording_path(project_id, recording_id)
        source_dir = recording_dir / "source"
        candidates: list[dict[str, Any]] = []
        # A bound file is the only candidate; an unbound or broken stream has none.
        bindings = load_stream_bindings(recording_dir)
        if STREAM_MARKERS in bindings.bindings:
            stream = resolve_stream(recording_dir, STREAM_MARKERS, bindings=bindings)
            paths: tuple[Path, ...] = (stream.path,) if stream.usable and stream.path else ()
            relative = bindings.bindings[STREAM_MARKERS].relative_path or ""
        else:
            paths = discover_marker_candidates(source_dir)
            relative = ""
        for path in paths:
            try:
                size = int(path.stat().st_size)
                digest = sha256_file(path)
            except OSError:
                continue
            candidates.append({
                "file_name": path.name,
                "relative_path": relative or f"source/{path.name}",
                "size_bytes": size,
                "sha256": digest,
            })
        return tuple(candidates)

    def virtual_absent_revision(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> MarkerRevision:
        return MarkerRevision(
            marker_revision_id="",
            project_id=project_id,
            recording_id=recording_id,
            reference_analysis_source_id=analysis_source_id,
            availability=MarkerAvailability.ABSENT,
        )

    def get_markers(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> MarkerRevision:
        revision = self._store.load_active_revision(project_id, recording_id, analysis_source_id)
        return revision if revision is not None else self.virtual_absent_revision(
            project_id, recording_id, analysis_source_id,
        )

    # ------------------------------------------------------------------
    # Import / backfill
    # ------------------------------------------------------------------
    def import_from_file(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
        file_path: str | Path,
        profile: MarkerProfile | None = None,
        *,
        allow_missing_source_file: bool = True,
    ) -> MarkerRevision:
        """Parse one marker file and publish it as the new active revision.

        Re-importing the identical file with the same effective profile,
        reference source, and reference video returns the active revision
        unchanged.  Anchor data is part of the effective profile snapshot.
        An unparseable file still becomes an INVALID revision with its raw
        bytes preserved under ``raw/`` so the user can inspect and fix it;
        the recording itself is never blocked.
        """

        source = Path(file_path)
        if not source.is_file():
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Marker file '{source}' does not exist")
        recording_source_dir = (
            self._filesystem_store.recording_path(project_id, recording_id) / "source"
        )
        parsed = parse_marker_file(
            source,
            profile,
            context_dir=recording_source_dir,
            reference_analysis_source_id=analysis_source_id,
        )
        active = self._store.load_active_revision(project_id, recording_id, analysis_source_id)
        if (
            active is not None
            and any(item.get("sha256") == parsed.file_sha256 for item in active.source_files)
            and active.profile_snapshot == parsed.profile_snapshot
            and active.availability == parsed.availability
            and active.reference_analysis_source_id == analysis_source_id
            and active.reference_video_sha256 == video_sha256
        ):
            return active
        markers = tuple(
            ExperimentMarker.model_validate(marker).model_copy(update={
                "project_id": project_id,
                "recording_id": recording_id,
                "reference_analysis_source_id": analysis_source_id,
            })
            for marker in parsed.rows
        )
        revision = MarkerRevision(
            marker_revision_id=f"mk_{new_ulid()[:12]}",
            project_id=project_id,
            recording_id=recording_id,
            parent_revision_id=active.marker_revision_id if active else None,
            reference_analysis_source_id=analysis_source_id,
            reference_video_sha256=video_sha256,
            availability=parsed.availability,
            row_count=len(markers),
            valid_row_count=sum(1 for marker in markers if not marker.tombstone),
            profile_snapshot=parsed.profile_snapshot,
            source_files=({"file_name": source.name, "sha256": parsed.file_sha256},),
            diagnostics=parsed.diagnostics,
            markers=markers,
            created_at_utc=_utc_now(),
        )
        return self._store.commit_revision(
            revision,
            raw_file=(source.name, source.read_bytes()),
        )

    # ------------------------------------------------------------------
    # Manual marker lifecycle (each operation = one child revision)
    # ------------------------------------------------------------------
    def clear_markers(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> MarkerRevision:
        """Publish an ABSENT child revision, e.g. when a marker file is unbound.

        Earlier revisions stay in the chain; nothing is deleted.
        """

        active = self._store.load_active_revision(project_id, recording_id, analysis_source_id)
        if active is None:
            return self.virtual_absent_revision(project_id, recording_id, analysis_source_id)
        if active.availability == MarkerAvailability.ABSENT and not active.markers:
            return active
        return self._store.commit_revision(MarkerRevision(
            marker_revision_id=f"mk_{new_ulid()[:12]}",
            project_id=project_id,
            recording_id=recording_id,
            parent_revision_id=active.marker_revision_id,
            reference_analysis_source_id=analysis_source_id,
            reference_video_sha256=active.reference_video_sha256,
            availability=MarkerAvailability.ABSENT,
            created_at_utc=_utc_now(),
        ))

    def initialize_markers(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
    ) -> MarkerRevision:
        """Start an empty revision chain; an existing active revision is kept."""

        active = self._store.load_active_revision(project_id, recording_id, analysis_source_id)
        if active is not None:
            return active
        return self._store.commit_revision(MarkerRevision(
            marker_revision_id=f"mk_{new_ulid()[:12]}",
            project_id=project_id,
            recording_id=recording_id,
            reference_analysis_source_id=analysis_source_id,
            reference_video_sha256=video_sha256,
            availability=MarkerAvailability.EMPTY,
            created_at_utc=_utc_now(),
        ))

    def add_manual_marker(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
        *,
        marker_code: str,
        frame_idx: int,
        marker_label: str = "",
        note: str = "",
        pair_key: str = "",
        based_on_revision_id: Optional[str] = None,
    ) -> MarkerRevision:
        active = self._require_active(project_id, recording_id, analysis_source_id, based_on_revision_id)
        marker = {
            "marker_id": f"em_{new_ulid()[:12]}",
            "marker_code": str(marker_code).strip(),
            "marker_label": str(marker_label or ""),
            "project_id": project_id,
            "recording_id": recording_id,
            "origin": MarkerOrigin.MANUAL.value,
            "source_file_sha256": "",
            "source_row_index": None,
            "raw_time_value": None,
            "raw_time_unit": None,
            "raw_clock_domain": None,
            "reference_analysis_source_id": analysis_source_id,
            "frame_idx": int(frame_idx),
            "source_relative_time_us": None,
            "pair_key": str(pair_key or ""),
            "note": str(note or ""),
            "supersedes_marker_id": None,
            "tombstone": False,
            "created_at_utc": _utc_now(),
        }
        if not marker["marker_code"]:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "A manual marker needs a non-empty marker_code.")
        if int(frame_idx) < 0:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "A manual marker frame index must be non-negative.")
        return self._commit_child(active, video_sha256, appended=(marker,))

    def update_manual_marker(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
        *,
        marker_id: str,
        marker_code: Optional[str] = None,
        frame_idx: Optional[int] = None,
        note: Optional[str] = None,
        pair_key: Optional[str] = None,
        based_on_revision_id: Optional[str] = None,
    ) -> MarkerRevision:
        active = self._require_active(project_id, recording_id, analysis_source_id, based_on_revision_id)
        target = next((item for item in active.markers if item.marker_id == marker_id), None)
        if target is None or target.tombstone:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Marker {marker_id} does not exist.")
        replacement = target.model_copy(update={
            "marker_id": f"em_{new_ulid()[:12]}",
            "marker_code": str(marker_code).strip() if marker_code is not None else target.marker_code,
            "frame_idx": int(frame_idx) if frame_idx is not None else target.frame_idx,
            "note": str(note) if note is not None else target.note,
            "pair_key": str(pair_key) if pair_key is not None else target.pair_key,
            "supersedes_marker_id": target.marker_id,
            "created_at_utc": _utc_now(),
        })
        if not replacement.marker_code:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "A manual marker needs a non-empty marker_code.")
        if replacement.frame_idx is None or replacement.frame_idx < 0:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "A manual marker frame index must be non-negative.")
        tombstoned = target.model_copy(update={"tombstone": True})
        markers = tuple(
            tombstoned if item.marker_id == marker_id else item
            for item in active.markers
        )
        return self._commit_child(active, video_sha256, appended=(replacement,), base_markers=markers)

    def delete_manual_marker(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
        *,
        marker_id: str,
        based_on_revision_id: Optional[str] = None,
    ) -> MarkerRevision:
        active = self._require_active(project_id, recording_id, analysis_source_id, based_on_revision_id)
        target = next((item for item in active.markers if item.marker_id == marker_id), None)
        if target is None or target.tombstone:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Marker {marker_id} does not exist.")
        tombstoned = target.model_copy(update={"tombstone": True})
        markers = tuple(
            tombstoned if item.marker_id == marker_id else item
            for item in active.markers
        )
        return self._commit_child(active, video_sha256, base_markers=markers)

    def _require_active(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        based_on_revision_id: Optional[str],
    ) -> MarkerRevision:
        active = self._store.load_active_revision(project_id, recording_id, analysis_source_id)
        if active is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                "No marker revision exists yet; import or initialize markers first.",
            )
        if based_on_revision_id is not None and based_on_revision_id != active.marker_revision_id:
            raise HeadGazeError(
                ErrorCode.MARKER_REVISION_CONFLICT,
                "A newer marker revision exists. Reload before saving.",
                recoverable=True,
            )
        return active

    def _commit_child(
        self,
        active: MarkerRevision,
        video_sha256: str,
        *,
        appended: tuple[dict[str, Any], ...] = (),
        base_markers: tuple[Any, ...] | None = None,
    ) -> MarkerRevision:
        base = tuple(base_markers if base_markers is not None else active.markers)
        markers = base + tuple(ExperimentMarker.model_validate(item) for item in appended)
        live = [item for item in markers if not item.tombstone]
        availability = (
            MarkerAvailability.READY if live else MarkerAvailability.EMPTY
        )
        revision = MarkerRevision(
            marker_revision_id=f"mk_{new_ulid()[:12]}",
            project_id=active.project_id,
            recording_id=active.recording_id,
            parent_revision_id=active.marker_revision_id,
            reference_analysis_source_id=active.reference_analysis_source_id,
            reference_video_sha256=video_sha256 or active.reference_video_sha256,
            availability=availability,
            row_count=len(live),
            valid_row_count=len(live),
            profile_snapshot=active.profile_snapshot,
            source_files=active.source_files,
            diagnostics=(),
            markers=markers,
            created_at_utc=_utc_now(),
        )
        return self._store.commit_revision(revision)

    # ------------------------------------------------------------------
    # Import-time revision construction (recording staging)
    # ------------------------------------------------------------------
    def build_import_revision(
        self,
        project_id: str,
        recording_id: str,
        source_dir: str | Path,
    ) -> tuple[MarkerRevision, tuple[str, bytes] | None]:
        """Build the marker revision for one recording staging package.

        Missing candidates produce a legal ABSENT revision; exactly one
        candidate is parsed (INVALID keeps its raw bytes for inspection);
        several candidates stay unresolved with a diagnostic instead of
        silently picking the first file.  The caller decides whether a
        marker problem blocks anything — it never blocks the recording
        itself.
        """

        candidates = discover_marker_candidates(Path(source_dir))
        revision_id = f"mk_{new_ulid()[:12]}"

        def base_revision(**updates: Any) -> MarkerRevision:
            payload = {
                "marker_revision_id": revision_id,
                "project_id": project_id,
                "recording_id": recording_id,
                "reference_analysis_source_id": "original_scene",
                "created_at_utc": _utc_now(),
            }
            payload.update(updates)
            return MarkerRevision.model_validate(payload)

        if not candidates:
            return base_revision(availability=MarkerAvailability.ABSENT), None
        if len(candidates) > 1:
            names = ", ".join(item.name for item in candidates)
            return (
                base_revision(
                    availability=MarkerAvailability.INVALID,
                    diagnostics=(
                        MarkerDiagnostic(
                            severity="error",
                            code="MARKER_CANDIDATES_AMBIGUOUS",
                            message=(
                                "Several marker candidate files were found "
                                f"({names}); load the intended file explicitly."
                            ),
                        ),
                    ),
                ),
                None,
            )
        single = candidates[0]
        parsed = parse_marker_file(
            single,
            context_dir=Path(source_dir),
            reference_analysis_source_id="original_scene",
        )
        markers = tuple(
            ExperimentMarker.model_validate(marker).model_copy(update={
                "project_id": project_id,
                "recording_id": recording_id,
            })
            for marker in parsed.rows
        )
        revision = base_revision(
            availability=parsed.availability,
            row_count=len(markers),
            valid_row_count=sum(1 for marker in markers if not marker.tombstone),
            profile_snapshot=parsed.profile_snapshot,
            source_files=({"file_name": single.name, "sha256": parsed.file_sha256},),
            diagnostics=parsed.diagnostics,
            markers=markers,
        )
        return revision, (single.name, single.read_bytes())

    # ------------------------------------------------------------------
    # Rule revisions
    # ------------------------------------------------------------------
    def get_rules(self, project_id: str, design_revision_id: str) -> MarkerRuleSetRevision | None:
        return self._store.load_active_rule_revision(project_id, design_revision_id)

    def save_rules(
        self,
        project_id: str,
        design_revision_id: str,
        *,
        rules: tuple[dict[str, Any], ...],
        ignore_codes: tuple[str, ...] = (),
        based_on_rule_revision_id: Optional[str] = None,
    ) -> MarkerRuleSetRevision:
        validated: list[MarkerPairRule] = []
        for index, item in enumerate(rules):
            rule = MarkerPairRule.model_validate(item)
            if not rule.start_code.strip() or not rule.end_code.strip():
                raise HeadGazeError(
                    ErrorCode.MARKER_RULES_INVALID,
                    f"Rule {index + 1} needs non-empty START and END codes.",
                )
            if rule.start_code.strip().casefold() == rule.end_code.strip().casefold():
                raise HeadGazeError(
                    ErrorCode.MARKER_RULES_INVALID,
                    f"Rule {index + 1} START and END codes must differ.",
                )
            if not rule.factor_id.strip() or not rule.level_id.strip():
                raise HeadGazeError(
                    ErrorCode.MARKER_RULES_INCOMPLETE,
                    f"Rule {index + 1} must select one Factor–Level condition.",
                )
            validated.append(rule)
        if not validated:
            raise HeadGazeError(ErrorCode.MARKER_RULES_EMPTY, "Save at least one START/END rule.")
        active = self._store.load_active_rule_revision(project_id, design_revision_id)
        # ``based_on_rule_revision_id`` is an expected-state check mirroring
        # the Epoch design CAS: None means the caller believes no rules exist
        # yet, so an existing active revision is a concurrent-write conflict.
        if based_on_rule_revision_id is None:
            if active is not None:
                raise HeadGazeError(
                    ErrorCode.MARKER_REVISION_CONFLICT,
                    "A marker rule revision already exists. Reload before saving.",
                    recoverable=True,
                )
        elif active is None or based_on_rule_revision_id != active.rule_revision_id:
            raise HeadGazeError(
                ErrorCode.MARKER_REVISION_CONFLICT,
                "A newer marker rule revision exists. Reload before saving.",
                recoverable=True,
            )
        revision = MarkerRuleSetRevision(
            rule_revision_id=f"mr_{new_ulid()[:12]}",
            project_id=project_id,
            design_revision_id=design_revision_id,
            rules=tuple(validated),
            ignore_codes=tuple(dict.fromkeys(code.strip().casefold() for code in ignore_codes if code.strip())),
            parent_revision_id=active.rule_revision_id if active else None,
            created_at_utc=_utc_now(),
        )
        return self._store.commit_rule_revision(revision)
