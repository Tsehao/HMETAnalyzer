from __future__ import annotations

import json
import hashlib
from pathlib import Path
import shutil
from typing import Any, Optional

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.domain.ids import ProjectId, RecordingId
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore

class DerivedRunStore:
    """Manages storage, staging, and retrieval for derived processing and event runs."""

    def __init__(self, filesystem_store: FilesystemStore) -> None:
        self.fs_store = filesystem_store

    def derived_base_dir(self, project_id: ProjectId | str, recording_id: RecordingId | str) -> Path:
        rec_dir = self.fs_store.recording_path(project_id, recording_id)
        d = rec_dir / "derived"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def preprocessing_base_dir(self, project_id: ProjectId | str, recording_id: RecordingId | str) -> Path:
        p = self.derived_base_dir(project_id, recording_id) / "preprocessing"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def preprocessing_run_dir(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        preprocess_run_id: str,
    ) -> Path:
        return self.preprocessing_base_dir(project_id, recording_id) / preprocess_run_id

    def preprocessing_staging_dir(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        preprocess_run_id: str,
    ) -> Path:
        base = self.preprocessing_base_dir(project_id, recording_id)
        compact = base / f".stg_{hashlib.sha256(preprocess_run_id.encode('utf-8')).hexdigest()[:16]}"
        legacy = base / f".staging_{preprocess_run_id}"
        return compact if compact.exists() or not legacy.exists() else legacy

    def create_preprocessing_staging(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        preprocess_run_id: str,
    ) -> Path:
        base = self.preprocessing_base_dir(project_id, recording_id)
        staging_dir = base / f".stg_{hashlib.sha256(preprocess_run_id.encode('utf-8')).hexdigest()[:16]}"
        legacy = base / f".staging_{preprocess_run_id}"
        for previous in (staging_dir, legacy):
            if previous.exists():
                shutil.rmtree(previous, ignore_errors=True)
        staging_dir.mkdir(parents=True, exist_ok=True)
        return staging_dir

    def commit_preprocessing_run(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        preprocess_run_id: str,
    ) -> Path:
        staging_dir = self.preprocessing_staging_dir(project_id, recording_id, preprocess_run_id)
        target_dir = self.preprocessing_run_dir(project_id, recording_id, preprocess_run_id)

        if not staging_dir.exists():
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                f"Staging directory '{staging_dir}' does not exist for commit",
            )
        if target_dir.exists():
            raise HeadGazeError(
                ErrorCode.PACKAGE_CONFLICT,
                f"Preprocessing run target directory '{target_dir}' already exists",
            )

        run_json_path = staging_dir / "run.json"
        if not run_json_path.exists():
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                "Cannot commit preprocessing run: run.json is missing in staging directory",
            )

        try:
            staging_dir.rename(target_dir)
            return target_dir
        except Exception as e:
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                f"Failed to commit atomic preprocessing run to '{target_dir}': {e}",
            ) from e

    def cleanup_preprocessing_staging(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        preprocess_run_id: str,
    ) -> None:
        staging_dir = self.preprocessing_staging_dir(project_id, recording_id, preprocess_run_id)
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    def fail_preprocessing_staging(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        preprocess_run_id: str,
        reason: Optional[str] = None,
    ) -> None:
        staging_dir = self.preprocessing_staging_dir(project_id, recording_id, preprocess_run_id)
        if staging_dir.exists():
            failed_dir = self.preprocessing_base_dir(project_id, recording_id) / f".fail_{hashlib.sha256(preprocess_run_id.encode('utf-8')).hexdigest()[:16]}"
            try:
                if reason:
                    with open(staging_dir / "failed.json", "w", encoding="utf-8") as f:
                        json.dump({"preprocess_run_id": preprocess_run_id, "error": reason}, f, indent=2)
                if failed_dir.exists():
                    shutil.rmtree(failed_dir, ignore_errors=True)
                staging_dir.rename(failed_dir)
            except Exception:
                shutil.rmtree(staging_dir, ignore_errors=True)

    def find_matching_preprocessing_run(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        input_data_sha256: str,
        config_sha256: str,
        algorithm_versions: dict[str, str],
    ) -> Optional[str]:
        """Find a finished run with the same input, settings and algorithm versions."""
        base_dir = self.preprocessing_base_dir(project_id, recording_id)
        if not base_dir.exists():
            return None

        for child in sorted(base_dir.iterdir(), reverse=True):
            if child.is_dir() and not child.name.startswith("."):
                run_json_path = child / "run.json"
                if run_json_path.exists():
                    try:
                        with open(run_json_path, "r", encoding="utf-8") as f:
                            data = json.load(f)
                        if (
                            data.get("status") == "succeeded"
                            and data.get("input_data_sha256") == input_data_sha256
                            and data.get("config_sha256") == config_sha256
                            # Runs saved before versions were recorded never match.
                            and data.get("algorithm_versions") == algorithm_versions
                        ):
                            return child.name
                    except Exception:
                        continue
        return None

    def list_preprocessing_runs(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
    ) -> list[dict[str, Any]]:
        base_dir = self.preprocessing_base_dir(project_id, recording_id)
        if not base_dir.exists():
            return []

        runs = []
        for child in sorted(base_dir.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                run_json = child / "run.json"
                if run_json.exists():
                    try:
                        with open(run_json, "r", encoding="utf-8") as f:
                            runs.append(json.load(f))
                    except Exception:
                        continue
        return runs

    def events_base_dir(self, project_id: ProjectId | str, recording_id: RecordingId | str) -> Path:
        p = self.derived_base_dir(project_id, recording_id) / "events"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def event_run_dir(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        event_run_id: str,
    ) -> Path:
        return self.events_base_dir(project_id, recording_id) / event_run_id

    def event_staging_dir(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        event_run_id: str,
    ) -> Path:
        base = self.events_base_dir(project_id, recording_id)
        compact = base / f".stg_{hashlib.sha256(event_run_id.encode('utf-8')).hexdigest()[:16]}"
        legacy = base / f".staging_{event_run_id}"
        return compact if compact.exists() or not legacy.exists() else legacy

    def create_event_staging(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        event_run_id: str,
    ) -> Path:
        base = self.events_base_dir(project_id, recording_id)
        staging_dir = base / f".stg_{hashlib.sha256(event_run_id.encode('utf-8')).hexdigest()[:16]}"
        legacy = base / f".staging_{event_run_id}"
        for previous in (staging_dir, legacy):
            if previous.exists():
                shutil.rmtree(previous, ignore_errors=True)
        staging_dir.mkdir(parents=True, exist_ok=True)
        return staging_dir

    def commit_event_run(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        event_run_id: str,
    ) -> Path:
        staging_dir = self.event_staging_dir(project_id, recording_id, event_run_id)
        target_dir = self.event_run_dir(project_id, recording_id, event_run_id)

        if not staging_dir.exists():
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                f"Event staging directory '{staging_dir}' does not exist for commit",
            )
        if target_dir.exists():
            raise HeadGazeError(
                ErrorCode.PACKAGE_CONFLICT,
                f"Event run target directory '{target_dir}' already exists",
            )

        run_json_path = staging_dir / "run.json"
        if not run_json_path.exists():
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                "Cannot commit event run: run.json is missing in staging directory",
            )

        try:
            staging_dir.rename(target_dir)
            return target_dir
        except Exception as e:
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                f"Failed to commit atomic event run to '{target_dir}': {e}",
            ) from e

    def cleanup_event_staging(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        event_run_id: str,
    ) -> None:
        staging_dir = self.event_staging_dir(project_id, recording_id, event_run_id)
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    def fail_event_staging(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        event_run_id: str,
        reason: Optional[str] = None,
    ) -> None:
        staging_dir = self.event_staging_dir(project_id, recording_id, event_run_id)
        if staging_dir.exists():
            failed_dir = self.events_base_dir(project_id, recording_id) / f".fail_{hashlib.sha256(event_run_id.encode('utf-8')).hexdigest()[:16]}"
            try:
                if reason:
                    with open(staging_dir / "failed.json", "w", encoding="utf-8") as f:
                        json.dump({"event_run_id": event_run_id, "error": reason}, f, indent=2)
                if failed_dir.exists():
                    shutil.rmtree(failed_dir, ignore_errors=True)
                staging_dir.rename(failed_dir)
            except Exception:
                shutil.rmtree(staging_dir, ignore_errors=True)


    def batch_runs_base_dir(self, project_id: ProjectId | str) -> Path:
        p = self.fs_store.project_path(project_id) / "derived" / "batch_runs"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def batch_run_file(self, project_id: ProjectId | str, batch_run_id: str) -> Path:
        return self.batch_runs_base_dir(project_id) / f"{batch_run_id}.json"
