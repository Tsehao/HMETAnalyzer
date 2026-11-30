"""Derived-artifact queries behind the sync preview surface (headless Core).

Functions here were moved verbatim from the app bridge's sync preview adapter
(``hmet_analyzer.infrastructure.v01.sync_preview_adapter``). They read
``derived/`` artifacts through the workspace store and return plain data
(paths, booleans, dicts, lists, tuples). DTO shaping, log emission and
adapter-level DTO caches stay in the bridge.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Callable, Optional


def canonical_derived_runs_root(store: Any, project_id: str) -> Optional[Path]:
    """Return the canonical derived-runs root of a project (may create it)."""
    prepare = getattr(store, "prepare_project_derived_runs", None)
    if callable(prepare):
        return prepare(project_id)
    getter = getattr(store, "project_derived_runs_root", None)
    if callable(getter):
        return getter(project_id)
    workspace_root = getattr(store, "workspace_root", None)
    return (
        Path(workspace_root) / "projects" / project_id / "derived_runs"
        if workspace_root is not None
        else None
    )


def legacy_derived_runs_roots(store: Any, project_id: str) -> Any:
    """Return the legacy derived-runs roots of a project.

    Callers check ``store.workspace_root`` first; this function assumes a
    workspace root is present.
    """
    workspace_root = getattr(store, "workspace_root", None)
    legacy_roots = getattr(store, "legacy_project_derived_runs_roots", None)
    try:
        return (
            legacy_roots(project_id)
            if callable(legacy_roots)
            else (
                Path(workspace_root) / "derived_runs" / project_id,
                Path(workspace_root) / "projects" / "derived_runs" / project_id,
            )
        )
    except Exception:
        return (
            Path(workspace_root) / "derived_runs" / project_id,
            Path(workspace_root) / "projects" / "derived_runs" / project_id,
        )


def _has_confirmed_sync(root_dir: Path) -> bool:
    if not root_dir.is_dir():
        return False
    try:
        return any(
            child.name.startswith("confirmed_")
            and (child / "alignment_result.json").is_file()
            for child in root_dir.iterdir()
            if child.is_dir()
        )
    except OSError:
        return False


def has_project_sync_mapping(
    store: Any,
    project_id: str,
    recording_id: str,
    canonical_root: Optional[Path],
) -> bool:
    """Return True when a saved sync mapping marker exists for the recording."""
    roots: list[Path] = []
    if canonical_root is not None:
        roots.append(canonical_root / recording_id / "sync")
    if getattr(store, "workspace_root", None) is not None:
        roots.extend(
            root / recording_id / "sync"
            for root in legacy_derived_runs_roots(store, project_id)
        )
    return any(
        (root / "motion_dtw" / "alignment_result.json").is_file()
        or (root / "motion_dtw" / "gaze_transfer").is_dir()
        or (root / "gaze_transfer").is_dir()
        or _has_confirmed_sync(root)
        for root in roots
    )


def recordings_signature(
    recs_dir: Path,
    on_error: Optional[Callable[[OSError], None]] = None,
) -> tuple[object, ...]:
    """Return a cache signature of the recordings directory (empty on scan failure).

    ``on_error`` receives the ``OSError`` that turned the scan into an empty
    signature, so the caller can emit its own diagnostic.
    """
    if not recs_dir.exists():
        return ()
    try:
        stat = recs_dir.stat()
        parts: list[object] = [int(stat.st_mtime_ns)]
        for r in sorted(recs_dir.iterdir()):
            if r.is_dir() and not r.name.startswith("."):
                m_stat = (r / "manifest.json").stat() if (r / "manifest.json").exists() else None
                parts.append((r.name, int(m_stat.st_mtime_ns) if m_stat else 0))
        return tuple(parts)
    except OSError as error:
        if on_error is not None:
            on_error(error)
        return ()


def has_event_directory_marker(rec_path: Path) -> bool:
    """Return True when ``derived/events`` or ``derived/event_runs`` holds a run folder."""
    for event_sub in ("derived/events", "derived/event_runs"):
        event_dir = rec_path / event_sub
        if event_dir.is_dir():
            try:
                if any(child.is_dir() and not child.name.startswith(".") for child in event_dir.iterdir()):
                    return True
            except Exception:
                pass
    return False


def aoi_mapping_marker(rec_dir: Path, *, include_masks: bool) -> bool:
    """Return True when AOI mapping artifacts exist under ``derived/aoi``."""
    aoi_dir = rec_dir / "derived" / "aoi"
    if aoi_dir.exists():
        fix_dir = aoi_dir / "fixation_attribution"
        if fix_dir.exists() and any(fix_dir.iterdir()):
            return True
        elif (aoi_dir / "review" / "mapping_graph.json").exists():
            return True
        elif include_masks and (aoi_dir / "masks.parquet").exists():
            return True
    return False


def sync_mapping_marker(rec_dir: Path) -> bool:
    """Return True when a motion-DTW alignment or gaze transfer exists under ``derived/sync``."""
    sync_dir = rec_dir / "derived" / "sync"
    if (sync_dir / "motion_dtw" / "alignment_result.json").exists():
        return True
    return (sync_dir / "gaze_transfer").exists()


def has_ready_analysis_source(rec_dir: Path) -> bool:
    """Return True when a READY analysis source folder exists for the recording."""
    analysis_sources_dir = rec_dir / "derived" / "analysis_sources"
    if analysis_sources_dir.is_dir():
        for entry in analysis_sources_dir.iterdir():
            if entry.is_dir() and (entry / "READY").is_file():
                return True
    return False


def legacy_recording_directories(recs_dir: Path) -> list[Path]:
    """List candidate recording folders of a project, sorted by name."""
    return [
        r
        for r in sorted(recs_dir.iterdir())
        if not (
            not r.is_dir()
            or r.name.startswith(".")
            or r.name.casefold() in {"projects", "recordings"}
            or (r / "project.json").is_file()
            or (r / "recordings").is_dir()
        )
    ]


def manifest_display_label(rec_dir: Path, rec_id: str) -> str:
    """Return the participant or display label from ``manifest.json`` (or the id)."""
    display_label = rec_id
    manifest_path = rec_dir / "manifest.json"
    if manifest_path.exists():
        try:
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            display_label = m.get("participant_id") or m.get("display_label") or rec_id
        except Exception:
            pass
    return display_label


def has_scene_video_file(rec_dir: Path) -> bool:
    """Return True when a scene video file exists under ``source/``."""
    source_dir = rec_dir / "source"
    if source_dir.exists():
        return any(
            (source_dir / name).exists()
            for name in ("sceneview.mp4", "scene.mp4", "world.mp4")
        )
    return False


def canonical_gaze_table_path(recording_path: Path) -> Optional[Path]:
    """Return the first canonical ``gaze_samples.parquet`` location that exists."""
    return next(
        (
            candidate
            for candidate in (
                recording_path / "gaze_samples.parquet",
                recording_path / "canonical" / "gaze_samples.parquet",
                recording_path / "source" / "gaze_samples.parquet",
            )
            if candidate.is_file()
        ),
        None,
    )


def find_saved_alignment(
    store: Any,
    project_id: str,
    recording_id: str,
    rec_dir: Path,
    canonical_root: Optional[Path],
) -> Optional[tuple[Path, dict[str, Any]]]:
    """Locate the saved alignment artifact and return ``(path, parsed JSON)``.

    Confirmed alignments win over the motion-DTW result; a malformed artifact
    raises to the caller.
    """
    sync_parent_dirs: list[Path] = []
    if canonical_root is not None:
        sync_parent_dirs.append(canonical_root / recording_id / "sync")
    sync_parent_dirs.append(rec_dir / "derived" / "sync")
    ws_root = getattr(store, "workspace_root", None)
    if ws_root is not None:
        sync_parent_dirs.extend(
            root / recording_id / "sync"
            for root in legacy_derived_runs_roots(store, project_id)
        )

    candidates: list[Path] = []
    confirmed_candidates: list[Path] = []
    for s_dir in sync_parent_dirs:
        if s_dir.is_dir():
            try:
                matches = [
                    c / "alignment_result.json"
                    for c in s_dir.iterdir()
                    if c.is_dir() and c.name.startswith("confirmed_") and (c / "alignment_result.json").is_file()
                ]
                matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                confirmed_candidates.extend(matches)
            except OSError:
                pass

    candidates.extend(confirmed_candidates)
    for s_dir in sync_parent_dirs:
        candidates.append(s_dir / "motion_dtw" / "alignment_result.json")

    alignment_path = None
    for p in candidates:
        if p.is_file():
            alignment_path = p
            break
    if alignment_path is None:
        return None

    data = json.loads(alignment_path.read_text(encoding="utf-8"))
    return alignment_path, data


def _transfer_row_counts(
    csv_path: Path,
    status_data: dict[str, Any],
    manifest: dict[str, Any],
) -> tuple[int, int]:
    """Recover valid/total counts across old and current checkpoint schemas."""
    counts = manifest.get("counts") if isinstance(manifest.get("counts"), dict) else {}

    def as_int(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    valid = as_int(
        status_data.get("valid_sample_count")
        or status_data.get("valid_transfers")
        or counts.get("mapped_result_rows")
    )
    total = as_int(
        status_data.get("total_sample_count")
        or status_data.get("result_rows")
        or counts.get("transfer_result_rows")
    )
    if valid > 0 and total > 0:
        return valid, total
    try:
        with csv_path.open("r", encoding="utf-8", newline="") as stream:
            rows = csv.DictReader(stream)
            parsed_total = 0
            parsed_valid = 0
            saw_valid_column = False
            for row in rows:
                parsed_total += 1
                raw_valid = row.get("valid") or row.get("gaze_valid") or row.get("is_valid")
                saw_valid_column = saw_valid_column or any(
                    key in row for key in ("valid", "gaze_valid", "is_valid")
                )
                if str(raw_valid or "").strip().casefold() in {"1", "true", "yes", "y", "t"}:
                    parsed_valid += 1
            total = total or parsed_total
            valid = valid or parsed_valid
            if total > 0 and valid == 0 and not saw_valid_column:
                # Older transfer CSVs did not carry a validity column;
                # their presence was the completion gate used by the
                # previous adapter implementation.
                valid = total
    except (OSError, UnicodeError):
        pass
    return valid, total


def _sync_transfer_candidate_roots(
    store: Any,
    project_id: str,
    recording_id: str,
    rec_dir: Path,
    canonical_root: Optional[Path],
) -> list[Path]:
    """Return candidate directories that may contain sync gaze-transfer runs."""
    candidate_roots: list[Path] = []
    if canonical_root is not None:
        canonical_sync_dir = canonical_root / recording_id / "sync"
        candidate_roots.extend([
            canonical_sync_dir / "motion_dtw" / "gaze_transfer",
            canonical_sync_dir / "manual_or_dtw" / "gaze_transfer",
            canonical_sync_dir / "gaze_transfer",
        ])
        if canonical_sync_dir.is_dir():
            try:
                for method_dir in sorted(canonical_sync_dir.iterdir()):
                    if method_dir.is_dir():
                        gt_dir = method_dir / "gaze_transfer"
                        if gt_dir.is_dir():
                            candidate_roots.append(gt_dir)
            except OSError:
                pass
    candidate_roots.extend([
        rec_dir / "derived" / "sync" / "gaze_transfer",
        rec_dir / "derived" / "sync" / "motion_dtw" / "gaze_transfer",
        rec_dir / "derived" / "sync" / "manual_or_dtw" / "gaze_transfer",
    ])
    ws_root = getattr(store, "workspace_root", None)
    if ws_root is not None:
        for root in legacy_derived_runs_roots(store, project_id):
            candidate_roots.extend([
                root / recording_id / "sync" / "motion_dtw" / "gaze_transfer",
                root / recording_id / "sync" / "manual_or_dtw" / "gaze_transfer",
                root / recording_id / "sync" / "gaze_transfer",
            ])
    return candidate_roots


def _is_completed_sync_transfer_dir(target_dir: Path) -> bool:
    """Return True when ``target_dir`` holds a completed sync gaze transfer.

    Only inspects small JSON checkpoints and file presence; never reads the CSV.
    """
    status_path = target_dir / "checkpoints" / "run_status.json"
    csv_path = target_dir / "gaze_transfer_results.csv"
    if not status_path.is_file() or not csv_path.is_file():
        return False
    try:
        status_data = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return False
    if not isinstance(status_data, dict) or str(status_data.get("status", "")).casefold() != "completed":
        return False
    lineage_path = target_dir / "post_fixation_mapping_lineage.json"
    if lineage_path.is_file():
        try:
            lineage_data = json.loads(lineage_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            lineage_data = None
        if (
            isinstance(lineage_data, dict)
            and lineage_data.get("required_for_selected_mapping_mode")
            and str(lineage_data.get("status") or "").casefold() != "completed"
        ):
            return False
    return True


def has_completed_sync_gaze_transfer(
    store: Any,
    project_id: str,
    recording_id: str,
    rec_dir: Path,
    canonical_root: Optional[Path],
) -> bool:
    """Return True when a completed sync gaze transfer or READY source exists."""
    if has_ready_analysis_source(rec_dir):
        return True
    seen: set[str] = set()
    for root in _sync_transfer_candidate_roots(
        store, project_id, recording_id, rec_dir, canonical_root
    ):
        if not root.is_dir():
            continue
        try:
            dirs_to_check = [root] + [sub for sub in root.iterdir() if sub.is_dir()]
        except OSError:
            continue
        for target_dir in dirs_to_check:
            key = str(target_dir.resolve())
            if key in seen:
                continue
            seen.add(key)
            if _is_completed_sync_transfer_dir(target_dir):
                return True
    return False


def load_saved_gaze_transfer(
    store: Any,
    project_id: str,
    recording_id: str,
    rec_dir: Path,
    canonical_root: Optional[Path],
) -> Optional[dict[str, Any]]:
    """Return the newest completed saved gaze transfer as plain field values.

    The mapping keys match the bridge's ``GazeTransferResultView`` fields. A
    malformed manifest or status file is skipped, not raised.
    """
    candidate_roots = _sync_transfer_candidate_roots(
        store, project_id, recording_id, rec_dir, canonical_root
    )

    # A directory name is a UUID-like transfer artifact and is not a
    # chronological key.  Sort completed runs by the checkpoint mtime
    # so a reload always restores the newest finished transfer rather
    # than whichever directory happens to sort last.
    candidates: list[Path] = []
    seen: set[str] = set()
    for root in candidate_roots:
        if not root.is_dir():
            continue
        try:
            dirs_to_check = [root] + [sub for sub in root.iterdir() if sub.is_dir()]
        except OSError:
            continue
        for target_dir in dirs_to_check:
            key = str(target_dir.resolve())
            if key in seen:
                continue
            status_path = target_dir / "checkpoints" / "run_status.json"
            csv_path = target_dir / "gaze_transfer_results.csv"
            if status_path.is_file() and csv_path.is_file():
                seen.add(key)
                candidates.append(target_dir)

    def checkpoint_mtime(path: Path) -> float:
        try:
            return (path / "checkpoints" / "run_status.json").stat().st_mtime
        except OSError:
            return 0.0

    for target_dir in sorted(candidates, key=checkpoint_mtime, reverse=True):
        status_path = target_dir / "checkpoints" / "run_status.json"
        csv_path = target_dir / "gaze_transfer_results.csv"
        try:
            status_data = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            continue
        if not isinstance(status_data, dict) or str(status_data.get("status", "")).casefold() != "completed":
            continue

        manifest_path = target_dir / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
        except (OSError, TypeError, ValueError):
            manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}

        valid_count, total_count = _transfer_row_counts(
            csv_path,
            status_data,
            manifest,
        )
        qa = manifest.get("qa") if isinstance(manifest.get("qa"), dict) else {}
        provenance = manifest.get("provenance")
        if isinstance(provenance, dict):
            provenance_text = json.dumps(
                provenance,
                ensure_ascii=False,
                sort_keys=True,
            )
        elif provenance:
            provenance_text = str(provenance)
        else:
            provenance_text = None
        ready_marker = target_dir / "READY"
        manifest_status = str(manifest.get("status") or "").casefold()
        source_ready = (
            not manifest
            or (manifest_status == "ready" and ready_marker.is_file())
        )
        transfer_run_id = str(
            manifest.get("transfer_run_id")
            or status_data.get("transfer_run_id")
            or target_dir.name
        ).strip() or target_dir.name
        source_id = str(
            manifest.get("source_id")
            or status_data.get("source_id")
            or "sceneaction"
        ).strip() or "sceneaction"
        event_run_id = str(
            manifest.get("event_run_id")
            or status_data.get("event_run_id")
            or ""
        ).strip() or None
        event_source_kind = str(
            manifest.get("event_source")
            or manifest.get("event_source_kind")
            or ""
        ).strip() or None
        event_source_id = str(
            manifest.get("event_source_id")
            or status_data.get("event_source_id")
            or ""
        ).strip() or None
        if event_source_kind is None and event_run_id:
            event_source_kind = "event_run"
        if event_source_kind == "vendor_native_fallback" and event_source_id is None:
            event_source_id = "vendor_native"
        event_projection_id = str(
            manifest.get("event_projection_id")
            or status_data.get("event_projection_id")
            or ""
        ).strip() or None
        alignment_id = str(
            manifest.get("alignment_id")
            or status_data.get("alignment_id")
            or ""
        ).strip() or None
        raw_alignment_accepted = qa.get(
            "alignment_accepted",
            status_data.get("alignment_accepted", True),
        )
        alignment_accepted = raw_alignment_accepted is True or str(
            raw_alignment_accepted or ""
        ).strip().casefold() in {"1", "true", "yes", "y", "t"}
        return {
            "project_id": project_id,
            "recording_id": recording_id,
            "status": "completed",
            "alignment_accepted": alignment_accepted,
            # The completed CSV/checkpoint is the structural
            # availability signal.  ``valid_sample_count`` remains a
            # diagnostic and must not hide an all-unmapped source.
            "external_gaze_available": csv_path.is_file(),
            "method": str(
                status_data.get("method")
                or manifest.get("method")
                or "local-affine-knn"
            ),
            "model_version": (
                str(status_data.get("model_version") or "")
                or None
            ),
            "valid_sample_count": valid_count,
            "total_sample_count": total_count,
            "output_dir": str(target_dir),
            "result_csv": str(csv_path),
            "transfer_run_id": transfer_run_id,
            "source_id": source_id,
            "source_ready": source_ready,
            "manifest_path": str(manifest_path) if manifest_path.is_file() else None,
            "fixation_transfer_csv": (
                str(target_dir / "fixation_transfer.csv")
                if (target_dir / "fixation_transfer.csv").is_file()
                else None
            ),
            "event_time_projection_csv": (
                str(target_dir / "event_time_projection.csv")
                if (target_dir / "event_time_projection.csv").is_file()
                else None
            ),
            "event_run_id": event_run_id,
            "event_source_kind": event_source_kind,
            "event_source_id": event_source_id,
            "event_projection_id": event_projection_id,
            "alignment_id": alignment_id,
            "unavailable_reason": str(
                qa.get("reason") or status_data.get("reason") or ""
            ).strip() or None,
            "provenance": provenance_text,
            "notes": (str(qa.get("reason") or "").strip(),) if qa.get("reason") else (),
        }
    return None
