"""Workspace path and location lookups for projects, recordings and derived runs."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from headgaze_v01.application.sync_artifact_queries import canonical_derived_runs_root


class PathsFacade:
    """Mixin for ``HeadGazeEngine``: path and location lookups. Methods delegate to the engine's ``store`` and ``derived_run_store`` without reading artifact contents."""

    def project_path(self, project_id: str) -> Path:
        """Return the project root directory (no existence check)."""
        return self.store.project_path(project_id)

    def projects_dir(self) -> Path:
        """Return the directory that contains every project folder."""
        return self.store.projects_dir()

    def recordings_dir(self, project_id: str) -> Optional[Path]:
        """Return the recordings folder of a project, or None when the store has no such lookup."""
        store = self.store
        if store and hasattr(store, "recordings_dir"):
            return store.recordings_dir(project_id)
        return None

    def canonical_derived_runs_root(self, project_id: str) -> Optional[Path]:
        """Return the canonical derived-runs root of a project (may prepare the folder)."""
        return canonical_derived_runs_root(self.store, project_id)

    def recording_path(self, project_id: str, recording_id: str) -> Path:
        """Return the recording folder (no existence check)."""
        return self.store.recording_path(project_id, recording_id)

    def recording_manifest_path(self, project_id: str, recording_id: str) -> Path:
        """Return the recording manifest path (no existence check)."""
        return self.store.recording_manifest_path(project_id, recording_id)

    def event_run_dir(self, project_id: str, recording_id: str, event_run_id: str) -> Path:
        """Return the derived directory of one event run."""
        return self.derived_run_store.event_run_dir(project_id, recording_id, event_run_id)

    def preprocessing_run_dir(
        self, project_id: str, recording_id: str, preprocess_run_id: str
    ) -> Path:
        """Return the derived directory of one preprocessing run."""
        return self.derived_run_store.preprocessing_run_dir(
            project_id, recording_id, preprocess_run_id
        )

    def list_preprocessing_runs(self, project_id: str, recording_id: str) -> list[dict[str, Any]]:
        """List the preprocessing runs stored for a recording."""
        return self.derived_run_store.list_preprocessing_runs(project_id, recording_id)

    def batch_run_file(self, project_id: str, batch_run_id: str) -> Path:
        """Return the JSON summary path of an event batch run."""
        return self.derived_run_store.batch_run_file(project_id, batch_run_id)
