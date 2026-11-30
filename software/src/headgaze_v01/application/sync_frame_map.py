"""Validated, exact scene-frame to action-frame synchronization maps."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping


FRAME_SYNC_MAP_COLUMNS = (
    "scene_frame",
    "scene_time_sec",
    "action_frame",
    "action_time_sec",
    "is_anchor",
)


class FrameSyncMapError(ValueError):
    """The selected frame-sync table cannot safely map frames."""


@dataclass(frozen=True)
class FrameSyncRow:
    scene_frame: int
    scene_time_sec: float
    action_frame: int
    action_time_sec: float
    is_anchor: bool
    mapping_status: str = "MAPPED"
    time_map_status: str = "LEGACY_UNSPECIFIED"
    review_required: bool = False
    scene_pts_us: int | None = None
    action_pts_us: int | None = None
    action_projected_time_sec: float | None = None
    time_basis: str = "legacy_unspecified"
    dtw_support_status: str = "LEGACY_UNSPECIFIED"


@dataclass(frozen=True)
class FrameSyncMap:
    source_path: Path
    rows: Mapping[int, FrameSyncRow]
    sha256: str
    _source_bytes: bytes = field(repr=False, compare=False)
    relation_source_path: Path | None = None
    relation_rows: tuple[Mapping[str, str], ...] = ()
    relation_sha256: str | None = None
    _relation_source_bytes: bytes | None = field(default=None, repr=False, compare=False)
    metadata_source_path: Path | None = None
    metadata_sha256: str | None = None
    _metadata_source_bytes: bytes | None = field(default=None, repr=False, compare=False)

    def lookup(self, scene_frame: int) -> FrameSyncRow | None:
        return self.rows.get(int(scene_frame))

    def as_lookup(self) -> Mapping[int, tuple[int, float]]:
        """Return the compact immutable shape used by the presentation DTO."""
        return MappingProxyType(
            {
                scene_frame: (row.action_frame, row.action_time_sec)
                for scene_frame, row in self.rows.items()
            }
        )


def _integer(value: Any, *, field_name: str, line: int) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise FrameSyncMapError(
            f"frame_sync_map.csv row {line} has an invalid {field_name}: {value!r}."
        ) from exc
    if not math.isfinite(number) or not number.is_integer():
        raise FrameSyncMapError(
            f"frame_sync_map.csv row {line} has a non-integer {field_name}: {value!r}."
        )
    return int(number)


def _finite(value: Any, *, field_name: str, line: int) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise FrameSyncMapError(
            f"frame_sync_map.csv row {line} has an invalid {field_name}: {value!r}."
        ) from exc
    if not math.isfinite(number):
        raise FrameSyncMapError(
            f"frame_sync_map.csv row {line} has a non-finite {field_name}: {value!r}."
        )
    return number


def _boolean(value: Any, *, line: int) -> bool:
    normalized = str(value or "").strip().casefold()
    if normalized in {"1", "true", "yes", "y", "t"}:
        return True
    if normalized in {"0", "false", "no", "n", "f", ""}:
        return False
    raise FrameSyncMapError(
        f"frame_sync_map.csv row {line} has an invalid is_anchor value: {value!r}."
    )


def load_frame_sync_map(
    path: Path | str,
    *,
    relation_path: Path | str | None = None,
    metadata_path: Path | str | None = None,
) -> FrameSyncMap:
    """Load only the explicitly selected CSV and validate its exact lookup keys."""
    source_path = Path(path).expanduser().resolve()
    try:
        content = source_path.read_bytes()
    except OSError as exc:
        raise FrameSyncMapError(
            f"Declared frame_sync_map is unavailable at {source_path}: {exc}"
        ) from exc
    try:
        text = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text, newline=""))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise FrameSyncMapError(
            f"Declared frame_sync_map is unreadable at {source_path}: {exc}"
        ) from exc
    columns = tuple(reader.fieldnames or ())
    missing_columns = [name for name in FRAME_SYNC_MAP_COLUMNS if name not in columns]
    if missing_columns:
        raise FrameSyncMapError(
            "Declared frame_sync_map is missing required columns: "
            + ", ".join(missing_columns)
        )

    rows: dict[int, FrameSyncRow] = {}
    for line, raw in enumerate(reader, start=2):
        scene_frame = _integer(raw.get("scene_frame"), field_name="scene_frame", line=line)
        if scene_frame in rows:
            raise FrameSyncMapError(
                f"Declared frame_sync_map contains duplicate scene_frame {scene_frame}."
            )
        mapping_status = str(raw.get("mapping_status") or "MAPPED").strip().upper()
        time_map_status = str(raw.get("time_map_status") or "LEGACY_UNSPECIFIED").strip().upper()
        dtw_support_status = str(raw.get("dtw_support_status") or "LEGACY_UNSPECIFIED").strip().upper()
        action_frame = _integer(raw.get("action_frame"), field_name="action_frame", line=line)
        if mapping_status not in {"MAPPED", "OUT_OF_RANGE", "UNMAPPED"}:
            raise FrameSyncMapError(
                f"frame_sync_map.csv row {line} has an unsupported mapping_status {mapping_status!r}."
            )
        if time_map_status not in {"INTERPOLATED", "EXTRAPOLATED", "LEGACY_UNSPECIFIED", "UNAVAILABLE"}:
            raise FrameSyncMapError(
                f"frame_sync_map.csv row {line} has an unsupported time_map_status {time_map_status!r}."
            )
        if dtw_support_status not in {"SUPPORTED", "EXTRAPOLATED", "LEGACY_UNSPECIFIED", "UNVERIFIED", "UNAVAILABLE"}:
            raise FrameSyncMapError(
                f"frame_sync_map.csv row {line} has an unsupported dtw_support_status {dtw_support_status!r}."
            )
        if mapping_status == "MAPPED" and action_frame < 0:
            raise FrameSyncMapError(
                f"frame_sync_map.csv row {line} is MAPPED but has a negative action_frame."
            )
        if mapping_status == "OUT_OF_RANGE" and action_frame != -1:
            raise FrameSyncMapError(
                f"frame_sync_map.csv row {line} is OUT_OF_RANGE but action_frame is not -1."
            )
        rows[scene_frame] = FrameSyncRow(
            scene_frame=scene_frame,
            scene_time_sec=_finite(raw.get("scene_time_sec"), field_name="scene_time_sec", line=line),
            action_frame=action_frame,
            action_time_sec=_finite(raw.get("action_time_sec"), field_name="action_time_sec", line=line),
            is_anchor=_boolean(raw.get("is_anchor"), line=line),
            mapping_status=mapping_status,
            time_map_status=time_map_status,
            review_required=_boolean(raw.get("review_required", "false"), line=line),
            scene_pts_us=(
                _integer(raw.get("scene_pts_us"), field_name="scene_pts_us", line=line)
                if raw.get("scene_pts_us") not in (None, "") else None
            ),
            action_pts_us=(
                _integer(raw.get("action_pts_us"), field_name="action_pts_us", line=line)
                if raw.get("action_pts_us") not in (None, "") else None
            ),
            action_projected_time_sec=(
                _finite(raw.get("action_projected_time_sec"), field_name="action_projected_time_sec", line=line)
                if raw.get("action_projected_time_sec") not in (None, "") else None
            ),
            time_basis=str(raw.get("time_basis") or "legacy_unspecified").strip(),
            dtw_support_status=dtw_support_status,
        )
    if not rows:
        raise FrameSyncMapError("Declared frame_sync_map contains no frame rows.")
    relation_bytes: bytes | None = None
    resolved_relation_path: Path | None = None
    relation_rows: tuple[Mapping[str, str], ...] = ()
    relation_sha256: str | None = None
    if relation_path is not None:
        resolved_relation_path = Path(relation_path).expanduser().resolve()
        try:
            relation_bytes = resolved_relation_path.read_bytes()
            relation_reader = csv.DictReader(
                io.StringIO(relation_bytes.decode("utf-8-sig"), newline="")
            )
            required_relation_columns = {
                "scene_frame", "action_frame", "mapping_status", "time_basis",
                "projected_action_start_us", "projected_action_end_us", "overlap_duration_us",
            }
            relation_missing = required_relation_columns - set(relation_reader.fieldnames or ())
            if relation_missing:
                raise FrameSyncMapError(
                    "Declared frame_sync_relations is missing required columns: "
                    + ", ".join(sorted(relation_missing))
                )
            parsed_relations: list[Mapping[str, str]] = []
            relation_keys: set[tuple[int, int | None]] = set()
            for line, raw in enumerate(relation_reader, start=2):
                scene_frame = _integer(raw.get("scene_frame"), field_name="relation scene_frame", line=line)
                if scene_frame not in rows:
                    raise FrameSyncMapError(
                        f"Declared frame_sync_relations row {line} references scene_frame {scene_frame} absent from the primary map."
                    )
                status = str(raw.get("mapping_status") or "").strip().upper()
                if status not in {"INTERVAL_OVERLAP", "OUT_OF_RANGE"}:
                    raise FrameSyncMapError(
                        f"Declared frame_sync_relations row {line} has unsupported mapping_status {status!r}."
                    )
                relation_time_status = str(raw.get("time_map_status") or "").strip().upper()
                if relation_time_status not in {"INTERPOLATED", "EXTRAPOLATED", "LEGACY_UNSPECIFIED"}:
                    raise FrameSyncMapError(
                        f"Declared frame_sync_relations row {line} has unsupported time_map_status {relation_time_status!r}."
                    )
                if not str(raw.get("time_basis") or "").strip():
                    raise FrameSyncMapError(
                        f"Declared frame_sync_relations row {line} is missing time_basis."
                    )
                relation_dtw_status = str(raw.get("dtw_support_status") or "LEGACY_UNSPECIFIED").strip().upper()
                if relation_dtw_status not in {"SUPPORTED", "EXTRAPOLATED", "LEGACY_UNSPECIFIED", "UNVERIFIED"}:
                    raise FrameSyncMapError(
                        f"Declared frame_sync_relations row {line} has unsupported dtw_support_status {relation_dtw_status!r}."
                    )
                raw_action = raw.get("action_frame")
                raw_overlap = raw.get("overlap_duration_us")
                if status == "INTERVAL_OVERLAP":
                    if raw_action in (None, ""):
                        raise FrameSyncMapError(
                            f"Declared frame_sync_relations row {line} has an overlap without an action_frame."
                        )
                    action_frame = _integer(raw_action, field_name="relation action_frame", line=line)
                    if action_frame < 0:
                        raise FrameSyncMapError(
                            f"Declared frame_sync_relations row {line} has a negative action_frame for an overlap."
                        )
                    overlap_us = _integer(raw_overlap, field_name="overlap_duration_us", line=line)
                    if overlap_us <= 0:
                        raise FrameSyncMapError(
                            f"Declared frame_sync_relations row {line} has a non-positive overlap duration."
                        )
                else:
                    if raw_action not in (None, ""):
                        raise FrameSyncMapError(
                            f"Declared frame_sync_relations row {line} has an action_frame despite OUT_OF_RANGE status."
                        )
                    overlap_us = _integer(raw_overlap, field_name="overlap_duration_us", line=line)
                    if overlap_us != 0:
                        raise FrameSyncMapError(
                            f"Declared frame_sync_relations row {line} has nonzero overlap duration for OUT_OF_RANGE status."
                        )
                relation_key = (scene_frame, action_frame if status == "INTERVAL_OVERLAP" else None)
                if relation_key in relation_keys:
                    raise FrameSyncMapError(
                        f"Declared frame_sync_relations contains duplicate scene/action relation {relation_key}."
                    )
                relation_keys.add(relation_key)
                parsed_relations.append(MappingProxyType(dict(raw)))
            if not parsed_relations:
                raise FrameSyncMapError("Declared frame_sync_relations contains no relation rows.")
            relation_rows = tuple(parsed_relations)
            relation_sha256 = hashlib.sha256(relation_bytes).hexdigest()
        except FrameSyncMapError:
            raise
        except (OSError, UnicodeDecodeError, csv.Error) as exc:
            raise FrameSyncMapError(
                f"Declared frame_sync_relations is unavailable or unreadable at {resolved_relation_path}: {exc}"
            ) from exc

    metadata_bytes: bytes | None = None
    resolved_metadata_path: Path | None = None
    metadata_sha256: str | None = None
    if metadata_path is not None:
        resolved_metadata_path = Path(metadata_path).expanduser().resolve()
        try:
            metadata_bytes = resolved_metadata_path.read_bytes()
            metadata_document = json.loads(metadata_bytes.decode("utf-8-sig"))
            if not isinstance(metadata_document, dict):
                raise ValueError("metadata root must be an object")
            metadata_sha256 = hashlib.sha256(metadata_bytes).hexdigest()
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise FrameSyncMapError(
                f"Declared frame_sync_map_metadata is unavailable or unreadable at {resolved_metadata_path}: {exc}"
            ) from exc

    return FrameSyncMap(
        source_path=source_path,
        rows=MappingProxyType(rows),
        sha256=hashlib.sha256(content).hexdigest(),
        _source_bytes=content,
        relation_source_path=resolved_relation_path,
        relation_rows=relation_rows,
        relation_sha256=relation_sha256,
        _relation_source_bytes=relation_bytes,
        metadata_source_path=resolved_metadata_path,
        metadata_sha256=metadata_sha256,
        _metadata_source_bytes=metadata_bytes,
    )


def validate_required_scene_frames(frame_map: FrameSyncMap, scene_frames: Any) -> None:
    missing: list[int] = []
    for raw_frame in scene_frames:
        try:
            number = float(raw_frame)
        except (TypeError, ValueError) as exc:
            raise FrameSyncMapError(
                f"A required gaze scene_frame is invalid: {raw_frame!r}."
            ) from exc
        if not math.isfinite(number) or not number.is_integer():
            raise FrameSyncMapError(
                f"A required gaze scene_frame is not an integer: {raw_frame!r}."
            )
        scene_frame = int(number)
        if frame_map.lookup(scene_frame) is None:
            missing.append(scene_frame)
    if missing:
        unique_missing = list(dict.fromkeys(missing))
        raise FrameSyncMapError(
            "Declared frame_sync_map has no exact scene_frame rows for required gaze samples: "
            + ", ".join(str(frame) for frame in unique_missing[:10])
        )


def resolve_declared_frame_sync_map_path(diagnostic_files: Any, output_dir: Any) -> Path | None:
    """Resolve the declared diagnostic file from plain diagnostic/output values."""
    diagnostics = diagnostic_files or {}
    if not isinstance(diagnostics, Mapping) or "frame_sync_map" not in diagnostics:
        return None
    raw_path = diagnostics.get("frame_sync_map")
    if not isinstance(raw_path, (str, Path)) or not str(raw_path).strip():
        raise FrameSyncMapError(
            "The selected alignment declares frame_sync_map but has no usable path."
        )
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = (Path(output_dir).expanduser() / path) if output_dir else path
    return path.resolve()


def selected_frame_sync_map_path(alignment: Any) -> Path | None:
    """Resolve the declared diagnostic file without searching nearby folders."""
    return resolve_declared_frame_sync_map_path(
        getattr(alignment, "diagnostic_files", None),
        getattr(alignment, "output_dir", None),
    )


def _supported_scene_intervals(diagnostics: Any, output_dir: Any) -> tuple[tuple[float, float], ...]:
    """Read the scene spans backed by motion matching from the declared metadata."""
    raw_path = diagnostics.get("frame_sync_map_metadata") if isinstance(diagnostics, Mapping) else None
    if not isinstance(raw_path, (str, Path)) or not str(raw_path).strip():
        return ()
    path = Path(raw_path).expanduser()
    if not path.is_absolute() and output_dir:
        path = Path(output_dir).expanduser() / path
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError):
        return ()
    items = document.get("dtw_supported_scene_intervals_sec") if isinstance(document, dict) else None
    intervals: list[tuple[float, float]] = []
    for item in items if isinstance(items, list) else ():
        try:
            start, end = float(item["start_sec"]), float(item["end_sec"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(start) and math.isfinite(end) and end > start:
            intervals.append((start, end))
    return tuple(sorted(intervals))


def describe_frame_sync_map(diagnostic_files: Any, output_dir: Any) -> dict[str, Any]:
    """Return the frame-map view fields for an alignment's declared CSV.

    Loads only the explicitly declared ``frame_sync_map`` file.  Load failures
    are reported in the returned fields instead of raised.
    """
    diagnostics = diagnostic_files or {}
    declared = isinstance(diagnostics, dict) and "frame_sync_map" in diagnostics
    if not declared:
        return {
            "frame_sync_map": None,
            "frame_sync_map_declared": False,
            "frame_sync_map_error": None,
            "frame_sync_supported_intervals": (),
        }
    try:
        path = resolve_declared_frame_sync_map_path(diagnostics, output_dir)
        if path is None:
            raise FrameSyncMapError(
                "Selected alignment declares frame_sync_map without a path."
            )
        frame_map = load_frame_sync_map(path)
        return {
            "frame_sync_map": frame_map.as_lookup(),
            "frame_sync_map_declared": True,
            "frame_sync_map_error": None,
            "frame_sync_supported_intervals": _supported_scene_intervals(diagnostics, output_dir),
        }
    except (FrameSyncMapError, OSError, ValueError) as exc:
        return {
            "frame_sync_map": None,
            "frame_sync_map_declared": True,
            "frame_sync_map_error": str(exc),
            "frame_sync_supported_intervals": (),
        }


def selected_frame_sync_relations_path(alignment: Any) -> Path | None:
    """Resolve the explicitly declared interval-relation artifact, if present."""
    diagnostics = getattr(alignment, "diagnostic_files", None) or {}
    if not isinstance(diagnostics, Mapping) or "frame_sync_relations" not in diagnostics:
        return None
    raw_path = diagnostics.get("frame_sync_relations")
    if not isinstance(raw_path, (str, Path)) or not str(raw_path).strip():
        raise FrameSyncMapError(
            "The selected alignment declares frame_sync_relations but has no usable path."
        )
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        alignment_dir = getattr(alignment, "output_dir", None)
        path = (Path(alignment_dir).expanduser() / path) if alignment_dir else path
    return path.resolve()


def selected_frame_sync_metadata_path(alignment: Any) -> Path | None:
    """Resolve the explicitly declared frame-map metadata artifact, if present."""
    diagnostics = getattr(alignment, "diagnostic_files", None) or {}
    if not isinstance(diagnostics, Mapping) or "frame_sync_map_metadata" not in diagnostics:
        return None
    raw_path = diagnostics.get("frame_sync_map_metadata")
    if not isinstance(raw_path, (str, Path)) or not str(raw_path).strip():
        raise FrameSyncMapError(
            "The selected alignment declares frame_sync_map_metadata but has no usable path."
        )
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        alignment_dir = getattr(alignment, "output_dir", None)
        path = (Path(alignment_dir).expanduser() / path) if alignment_dir else path
    return path.resolve()


def snapshot_frame_sync_map(
    frame_map: FrameSyncMap,
    output_dir: Path,
    *,
    project_id: str,
    recording_id: str,
    alignment: Any,
) -> tuple[Path, Path]:
    """Pin source bytes and observed selection context inside one transfer run."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = output_dir / "frame_sync_map.csv"
    snapshot_path.write_bytes(frame_map._source_bytes)
    lineage_path = output_dir / "frame_sync_map_lineage.json"
    lineage = {
        "schema_version": "frame-sync-map-lineage/v1",
        "project_id": project_id,
        "recording_id": recording_id,
        "selected_alignment_output_dir": str(getattr(alignment, "output_dir", "") or ""),
        "selected_source_path": str(frame_map.source_path),
        "sha256": frame_map.sha256,
        "row_count": len(frame_map.rows),
        "required_columns": list(FRAME_SYNC_MAP_COLUMNS),
        # These fields describe the alignment selected by the caller. The
        # legacy CSV does not attest that it was generated from these inputs.
        "selection_context_only": {
            "scene_video": getattr(alignment, "scene_video", None),
            "action_video": getattr(alignment, "action_video", None),
            "scene_fps": getattr(alignment, "scene_fps", None),
            "action_fps": getattr(alignment, "action_fps", None),
            "scene_frame_count": getattr(alignment, "scene_frame_count", None),
            "action_frame_count": getattr(alignment, "action_frame_count", None),
            "frame_index_base": getattr(alignment, "frame_index_base", None),
        },
        "producer_media_hashes": None,
        "time_basis": next((row.time_basis for row in frame_map.rows.values() if row.time_basis != "legacy_unspecified"), "legacy_unspecified"),
        "primary_map_schema_version": "frame-sync-map/v2" if any(row.scene_pts_us is not None for row in frame_map.rows.values()) else "frame-sync-map/v1-legacy",
        "relation_artifact": None,
        "metadata_artifact": None,
    }
    if frame_map._relation_source_bytes is not None:
        relation_path = output_dir / "frame_sync_relations.csv"
        relation_path.write_bytes(frame_map._relation_source_bytes)
        relation_lineage_path = output_dir / "frame_sync_relations_lineage.json"
        relation_lineage = {
            "schema_version": "frame-sync-relations-lineage/v1",
            "project_id": project_id,
            "recording_id": recording_id,
            "selected_alignment_output_dir": str(getattr(alignment, "output_dir", "") or ""),
            "selected_source_path": str(frame_map.relation_source_path or ""),
            "sha256": frame_map.relation_sha256,
            "row_count": len(frame_map.relation_rows),
            "time_basis": lineage["time_basis"],
            "primary_frame_sync_map_sha256": frame_map.sha256,
        }
        relation_lineage_path.write_text(
            json.dumps(relation_lineage, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        lineage["relation_artifact"] = {
            "artifact": relation_path.name,
            "lineage_artifact": relation_lineage_path.name,
            "sha256": frame_map.relation_sha256,
            "row_count": len(frame_map.relation_rows),
        }
    if frame_map._metadata_source_bytes is not None:
        metadata_snapshot_path = output_dir / "frame_sync_map_metadata.json"
        metadata_snapshot_path.write_bytes(frame_map._metadata_source_bytes)
        lineage["metadata_artifact"] = {
            "artifact": metadata_snapshot_path.name,
            "selected_source_path": str(frame_map.metadata_source_path or ""),
            "sha256": frame_map.metadata_sha256,
        }
    lineage_path.write_text(json.dumps(lineage, ensure_ascii=False, indent=2), encoding="utf-8")
    return snapshot_path, lineage_path


def validate_alignment_media_metadata(
    frame_map: FrameSyncMap,
    *,
    scene_fps: float,
    action_fps: float,
    scene_frame_count: int,
    action_frame_count: int,
    expected_scene_fps: float,
    expected_action_fps: float,
    expected_scene_frame_count: int,
    expected_action_frame_count: int,
    frame_index_base: int,
) -> None:
    """Reject a selected table when its alignment describes different media."""
    expected_values = (
        ("scene FPS", expected_scene_fps, scene_fps),
        ("action FPS", expected_action_fps, action_fps),
    )
    for label, expected, actual in expected_values:
        if not math.isfinite(float(expected)) or float(expected) <= 0:
            raise FrameSyncMapError(
                f"Selected alignment has no valid {label}; rerun motion-DTW before using its frame map."
            )
        if not math.isfinite(float(actual)) or float(actual) <= 0:
            raise FrameSyncMapError(
                f"Current video has no valid {label}; rerun motion-DTW after repairing the video metadata."
            )
        if not math.isclose(float(expected), float(actual), rel_tol=1e-3, abs_tol=0.05):
            raise FrameSyncMapError(
                f"Current video {label} {actual:g} does not match selected alignment {expected:g}; "
                "rerun motion-DTW."
            )

    count_values = (
        ("scene", expected_scene_frame_count, scene_frame_count),
        ("action", expected_action_frame_count, action_frame_count),
    )
    for label, expected, actual in count_values:
        if int(expected) <= 0 or int(actual) <= 0:
            raise FrameSyncMapError(
                f"Selected alignment or current {label} video has no valid frame count; "
                "rerun motion-DTW."
            )
        if int(expected) != int(actual):
            raise FrameSyncMapError(
                f"Current {label} video frame count {actual} does not match selected alignment "
                f"{expected}; rerun motion-DTW."
            )

    lower = int(frame_index_base)
    upper = lower + int(scene_frame_count)
    invalid_scene_frames = [frame for frame in frame_map.rows if frame < lower or frame >= upper]
    if invalid_scene_frames:
        raise FrameSyncMapError(
            "Declared frame_sync_map has scene_frame values outside the selected scene video: "
            + ", ".join(str(frame) for frame in invalid_scene_frames[:5])
        )

