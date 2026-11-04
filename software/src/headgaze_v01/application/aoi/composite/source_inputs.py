"""Loading of canonical fixations, gaze samples, and membership without loss of sample identity."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from headgaze_v01.infrastructure.filesystem_store import FilesystemStore


@dataclass(frozen=True)
class FixationInventoryItem:
    fixation_id: str
    event_index: int
    onset_us: int
    offset_us: int
    duration_ms: float
    sample_count: int
    has_valid_gaze: bool = True
    mapped_frames: tuple[int, ...] = ()


@dataclass(frozen=True)
class CanonicalGazeSample:
    sample_id: str
    t_session_us: int
    frame_idx: int
    x_px: float
    y_px: float
    x_norm: float
    y_norm: float
    gaze_valid: bool
    in_bounds: bool
    source_id: str = "original_scene"


@dataclass(frozen=True)
class CompositeSourceInputs:
    recording_id: str
    analysis_source_id: str
    capability: str  # "FULL_SAMPLE" | "FRAME_ONLY"
    fixations: tuple[FixationInventoryItem, ...]
    samples_by_id: Mapping[str, CanonicalGazeSample]
    fixation_to_samples: Mapping[str, tuple[str, ...]]
    frame_to_samples: Mapping[int, tuple[str, ...]]
    # (width, height) of the action-video frames; (0, 0) when unknown.
    image_size: tuple[int, int] = (0, 0)


class CompositeSourceInputLoader:
    """Reads validated event runs, gaze parquet/csv, and preserves sample identities."""

    def __init__(self, store: FilesystemStore) -> None:
        self._store = store

    def load_composite_inputs(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        event_run_id: Optional[str] = None,
        custom_fixations: Optional[Sequence[FixationInventoryItem]] = None,
        custom_samples: Optional[Sequence[CanonicalGazeSample]] = None,
        custom_membership: Optional[Mapping[str, Sequence[str]]] = None,
        image_size: Optional[tuple[int, int]] = None,
    ) -> CompositeSourceInputs:
        """Load or build the complete source inputs for one analysis source."""
        if custom_fixations is not None and custom_samples is not None:
            samples_map = {s.sample_id: s for s in custom_samples}
            membership = {
                k: tuple(v)
                for k, v in (custom_membership or {}).items()
            }
            frame_map: dict[int, list[str]] = {}
            for s in custom_samples:
                frame_map.setdefault(s.frame_idx, []).append(s.sample_id)
            return CompositeSourceInputs(
                recording_id=recording_id,
                analysis_source_id=analysis_source_id,
                capability="FULL_SAMPLE",
                fixations=tuple(custom_fixations),
                samples_by_id=samples_map,
                fixation_to_samples=membership,
                frame_to_samples={k: tuple(v) for k, v in frame_map.items()},
            )

        if str(analysis_source_id or "").startswith("sync:"):
            # A synced source is a self-contained package on the external
            # video: its fixations, gaze and frames are action-camera values.
            # Reading the original scene event run here would yield scene
            # frames/coordinates (or, for vendor-native events, nothing).
            return self._load_synced_inputs(
                project_id, recording_id, str(analysis_source_id), image_size
            )

        # File-based loading from the canonical v01 event-run layout:
        # fixations.csv joins gaze_samples_labeled.parquet through the
        # fixation's ``fixation_index`` == the labeled sample's ``event_index``.
        rec_dir = self._store.project_path(project_id) / "recordings" / recording_id
        events_root = rec_dir / "derived" / "events"
        event_dir: Optional[Path] = None
        if event_run_id:
            candidate_dir = events_root / str(event_run_id)
            if (candidate_dir / "fixations.csv").is_file():
                event_dir = candidate_dir
        else:
            completed: list[Path] = []
            if events_root.is_dir():
                for cand in events_root.iterdir():
                    if not cand.is_dir() or cand.name.startswith("."):
                        continue
                    try:
                        manifest = json.loads(
                            (cand / "run.json").read_text(encoding="utf-8")
                        )
                    except (OSError, ValueError):
                        continue
                    if str(manifest.get("status") or "completed").upper() in {
                        "COMPLETED",
                        "SUCCEEDED",
                        "SUCCESS",
                    }:
                        completed.append(cand)
            completed.sort(
                key=lambda p: (p / "run.json").stat().st_mtime_ns
                if (p / "run.json").is_file()
                else 0,
                reverse=True,
            )
            event_dir = next(
                (
                    cand
                    for cand in completed
                    if (cand / "fixations.csv").is_file()
                    and (cand / "gaze_samples_labeled.parquet").is_file()
                ),
                None,
            )
        if event_dir is None or not (event_dir / "gaze_samples_labeled.parquet").is_file():
            return CompositeSourceInputs(
                recording_id=recording_id,
                analysis_source_id=analysis_source_id,
                capability="FRAME_ONLY",
                fixations=(),
                samples_by_id={},
                fixation_to_samples={},
                frame_to_samples={},
            )

        fixations: list[FixationInventoryItem] = []
        samples_by_id: dict[str, CanonicalGazeSample] = {}
        fixation_to_samples: dict[str, list[str]] = {}
        frame_to_samples: dict[int, list[str]] = {}
        capability = "FULL_SAMPLE"
        width, height = (int(image_size[0]), int(image_size[1])) if image_size else (0, 0)

        try:
            import csv

            with open(event_dir / "fixations.csv", encoding="utf-8", newline="") as fh:
                fixation_rows = list(csv.DictReader(fh))
        except OSError:
            fixation_rows = []

        fix_by_index: dict[int, FixationInventoryItem] = {}
        for idx, row in enumerate(fixation_rows):
            fixation_id = str(
                row.get("event_id") or row.get("fixation_id") or f"FX{idx:04d}"
            ).strip()
            try:
                event_index = int(
                    float(row.get("fixation_index") or row.get("event_index"))
                )
                onset_us = int(float(row.get("onset_us")))
                offset_us = int(float(row.get("offset_us")))
            except (TypeError, ValueError, OverflowError):
                continue
            if not fixation_id or offset_us < onset_us:
                continue
            duration_ms = 0.0
            try:
                duration_ms = float(row.get("duration_ms") or 0.0)
            except (TypeError, ValueError):
                duration_ms = 0.0
            if duration_ms <= 0.0:
                duration_ms = max(0.0, (offset_us - onset_us) / 1000.0)
            fix_by_index[event_index] = FixationInventoryItem(
                fixation_id=fixation_id,
                event_index=event_index,
                onset_us=onset_us,
                offset_us=offset_us,
                duration_ms=duration_ms,
                sample_count=0,
                has_valid_gaze=True,
            )
        fixations = list(fix_by_index.values())

        try:
            import pyarrow.parquet as pq

            table = pq.read_table(
                event_dir / "gaze_samples_labeled.parquet",
                columns=[
                    "sample_id",
                    "t_session_us",
                    "event_type",
                    "event_index",
                    "scene_frame_index",
                    "gaze_x_px",
                    "gaze_y_px",
                    "gaze_valid",
                ],
            ).to_pydict()
            sample_ids = table.get("sample_id", [])
            timestamps = table.get("t_session_us", [])
            event_types = table.get("event_type", [])
            event_indices = table.get("event_index", [])
            frame_indices = table.get("scene_frame_index", [])
            xs = table.get("gaze_x_px", [])
            ys = table.get("gaze_y_px", [])
            valids = table.get("gaze_valid", [])

            sample_ids_by_fixation: dict[int, list[str]] = {}
            count = len(timestamps)
            for i in range(count):
                if str(event_types[i] if i < len(event_types) else "").casefold() != "fixation":
                    continue
                ev_idx = event_indices[i] if i < len(event_indices) else None
                if ev_idx is None:
                    continue
                fix = fix_by_index.get(int(ev_idx))
                if fix is None:
                    continue
                sid = str(sample_ids[i]) if i < len(sample_ids) and sample_ids[i] else f"S{i:06d}"
                t_us = int(timestamps[i])
                f_idx = int(frame_indices[i]) if i < len(frame_indices) and frame_indices[i] is not None else 0
                x = float(xs[i]) if i < len(xs) and xs[i] is not None else 0.0
                y = float(ys[i]) if i < len(ys) and ys[i] is not None else 0.0
                valid = bool(valids[i]) if i < len(valids) and valids[i] is not None else True

                sample = CanonicalGazeSample(
                    sample_id=sid,
                    t_session_us=t_us,
                    frame_idx=f_idx,
                    x_px=x,
                    y_px=y,
                    x_norm=(x / width) if width else float("nan"),
                    y_norm=(y / height) if height else float("nan"),
                    gaze_valid=valid,
                    in_bounds=bool(
                        width <= 0
                        or height <= 0
                        or (0.0 <= x <= float(width) and 0.0 <= y <= float(height))
                    ),
                    source_id=analysis_source_id,
                )
                samples_by_id[sid] = sample
                sample_ids_by_fixation.setdefault(fix.event_index, []).append(sid)
                if f_idx >= 0:
                    frame_to_samples.setdefault(f_idx, []).append(sid)

            updated: list[FixationInventoryItem] = []
            for fix in fixations:
                members = sample_ids_by_fixation.get(fix.event_index, ())
                updated.append(
                    FixationInventoryItem(
                        fixation_id=fix.fixation_id,
                        event_index=fix.event_index,
                        onset_us=fix.onset_us,
                        offset_us=fix.offset_us,
                        duration_ms=fix.duration_ms,
                        sample_count=len(members),
                        has_valid_gaze=bool(members),
                        mapped_frames=tuple(
                            dict.fromkeys(
                                samples_by_id[sid].frame_idx
                                for sid in members
                                if sid in samples_by_id
                            )
                        ),
                    )
                )
                fixation_to_samples[fix.fixation_id] = list(members)
            fixations = updated
        except Exception:
            capability = "FRAME_ONLY"

        return CompositeSourceInputs(
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            capability=capability,
            fixations=tuple(fixations),
            samples_by_id=samples_by_id,
            fixation_to_samples={k: tuple(v) for k, v in fixation_to_samples.items()},
            frame_to_samples={k: tuple(v) for k, v in frame_to_samples.items()},
            image_size=(max(0, int(width)), max(0, int(height))),
        )


    def _synced_package_dir(
        self, project_id: str, recording_id: str, analysis_source_id: str
    ) -> Optional[Path]:
        revision = analysis_source_id.split(":", 1)[1].strip()
        if not revision or "/" in revision or "\\" in revision or revision.startswith("."):
            return None
        package = (
            self._store.project_path(project_id)
            / "recordings"
            / recording_id
            / "derived"
            / "analysis_sources"
            / revision
        )
        manifest_path = package / "manifest.json"
        if not (package / "READY").is_file() or not manifest_path.is_file():
            return None
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if str(manifest.get("source_id") or "") != analysis_source_id:
            return None
        return package

    def _load_synced_inputs(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        image_size: Optional[tuple[int, int]],
    ) -> CompositeSourceInputs:
        empty = CompositeSourceInputs(
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            capability="FRAME_ONLY",
            fixations=(),
            samples_by_id={},
            fixation_to_samples={},
            frame_to_samples={},
        )
        package = self._synced_package_dir(project_id, recording_id, analysis_source_id)
        if package is None:
            return empty
        try:
            manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return empty
        artifacts = manifest.get("artifacts") or {}
        fixations_path = package / str(artifacts.get("fixations_csv") or "fixations.csv")
        labeled_path = package / str(
            artifacts.get("gaze_labeled_parquet") or "gaze_samples_labeled.parquet"
        )
        if not fixations_path.is_file() or not labeled_path.is_file():
            return empty
        width, height = (int(image_size[0]), int(image_size[1])) if image_size else (0, 0)
        if not width or not height:
            video = manifest.get("video") or {}
            width = int(video.get("width_px") or 0)
            height = int(video.get("height_px") or 0)

        import csv

        try:
            with open(fixations_path, encoding="utf-8", newline="") as handle:
                fixation_rows = [
                    row
                    for row in csv.DictReader(handle)
                    if str(row.get("event_type") or "fixation").strip().casefold() == "fixation"
                ]
        except OSError:
            return empty

        def _int_or_none(value: Any) -> Optional[int]:
            try:
                return int(float(value))
            except (TypeError, ValueError, OverflowError):
                return None

        # The labeled parquet numbers fixations 1..n in (scene onset, event_id)
        # order (see the external source builder); reproduce that index.
        ordered = sorted(
            fixation_rows,
            key=lambda row: (_int_or_none(row.get("scene_onset_us")) or 0, str(row.get("event_id") or "")),
        )
        fix_by_index: dict[int, FixationInventoryItem] = {}
        for event_index, row in enumerate(ordered, start=1):
            fixation_id = str(row.get("event_id") or "").strip()
            onset_us = _int_or_none(row.get("onset_us"))
            offset_us = _int_or_none(row.get("offset_us"))
            if not fixation_id or onset_us is None or offset_us is None or offset_us < onset_us:
                continue  # no action-time interval: not mappable on this source
            fix_by_index[event_index] = FixationInventoryItem(
                fixation_id=fixation_id,
                event_index=event_index,
                onset_us=onset_us,
                offset_us=offset_us,
                duration_ms=max(0.0, (offset_us - onset_us) / 1000.0),
                sample_count=0,
                has_valid_gaze=True,
            )

        try:
            import pyarrow.parquet as pq

            available = set(pq.read_schema(labeled_path).names)
            time_column = next(
                (name for name in ("action_time_us", "t_action_us", "action_timestamp_us") if name in available),
                None,
            )
            needed = ["sample_id", "event_type", "event_index", "action_frame_index", "gaze_x_px", "gaze_y_px", "gaze_valid"]
            if time_column is None or any(name not in available for name in needed):
                return empty
            table = pq.read_table(labeled_path, columns=needed + [time_column]).to_pydict()
        except Exception:
            return empty

        # Exact sample -> event membership is preferred over the per-type
        # event index whenever the package carries it.
        fixation_by_event_id = {item.fixation_id: item for item in fix_by_index.values()}
        fixation_by_sample: dict[str, FixationInventoryItem] = {}
        membership_path = package / str(
            artifacts.get("sample_membership_parquet") or "sample_membership.parquet"
        )
        if membership_path.is_file():
            try:
                membership = pq.read_table(membership_path, columns=["sample_id", "event_id"]).to_pydict()
                for member_sample, member_event in zip(membership["sample_id"], membership["event_id"]):
                    fixation = fixation_by_event_id.get(str(member_event or ""))
                    if fixation is not None and member_sample is not None:
                        fixation_by_sample[str(member_sample)] = fixation
            except Exception:
                fixation_by_sample = {}

        samples_by_id: dict[str, CanonicalGazeSample] = {}
        members_by_index: dict[int, list[str]] = {}
        frame_to_samples: dict[int, list[str]] = {}
        sample_ids = table["sample_id"]
        for i in range(len(sample_ids)):
            frame = table["action_frame_index"][i]
            if frame is None:
                continue
            if fixation_by_sample:
                fixation = fixation_by_sample.get(str(sample_ids[i]))
            else:
                if str(table["event_type"][i] or "").casefold() != "fixation":
                    continue
                event_index = table["event_index"][i]
                fixation = fix_by_index.get(int(event_index)) if event_index is not None else None
            if fixation is None:
                continue
            x = table["gaze_x_px"][i]
            y = table["gaze_y_px"][i]
            if x is None or y is None:
                continue  # no action-camera coordinate for this sample
            sid = str(sample_ids[i])
            x, y, frame = float(x), float(y), int(frame)
            sample = CanonicalGazeSample(
                sample_id=sid,
                t_session_us=int(table[time_column][i] or 0),
                frame_idx=frame,
                x_px=x,
                y_px=y,
                x_norm=(x / width) if width else float("nan"),
                y_norm=(y / height) if height else float("nan"),
                gaze_valid=bool(table["gaze_valid"][i]) if table["gaze_valid"][i] is not None else True,
                in_bounds=bool(
                    width <= 0 or height <= 0 or (0.0 <= x <= float(width) and 0.0 <= y <= float(height))
                ),
                source_id=analysis_source_id,
            )
            samples_by_id[sid] = sample
            members_by_index.setdefault(fixation.event_index, []).append(sid)
            if frame >= 0:
                frame_to_samples.setdefault(frame, []).append(sid)

        fixations: list[FixationInventoryItem] = []
        fixation_to_samples: dict[str, tuple[str, ...]] = {}
        for fixation in fix_by_index.values():
            members = members_by_index.get(fixation.event_index, [])
            fixations.append(
                FixationInventoryItem(
                    fixation_id=fixation.fixation_id,
                    event_index=fixation.event_index,
                    onset_us=fixation.onset_us,
                    offset_us=fixation.offset_us,
                    duration_ms=fixation.duration_ms,
                    sample_count=len(members),
                    has_valid_gaze=bool(members),
                    mapped_frames=tuple(dict.fromkeys(samples_by_id[sid].frame_idx for sid in members)),
                )
            )
            fixation_to_samples[fixation.fixation_id] = tuple(members)
        return CompositeSourceInputs(
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            capability="FULL_SAMPLE",
            fixations=tuple(fixations),
            samples_by_id=samples_by_id,
            fixation_to_samples=fixation_to_samples,
            frame_to_samples={k: tuple(v) for k, v in frame_to_samples.items()},
            image_size=(max(0, int(width)), max(0, int(height))),
        )
