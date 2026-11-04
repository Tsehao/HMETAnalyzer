"""Port contract for persisting and querying multi-recording batch summaries."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from hmet_analyzer.application.dto.recording_batch import (
    RecordingBatchJobKind,
    RecordingBatchSummary,
)


@runtime_checkable
class RecordingBatchPort(Protocol):
    """Persistence port for multi-recording batch execution ledgers."""

    def save_batch_summary(self, summary: RecordingBatchSummary) -> None:
        """Persist or update a batch execution summary."""
        ...

    def get_batch_summary(
        self,
        project_id: str,
        batch_run_id: str,
    ) -> RecordingBatchSummary | None:
        """Load a persisted batch execution summary by ID."""
        ...

    def list_batch_summaries(
        self,
        project_id: str,
        job_kind: RecordingBatchJobKind | None = None,
    ) -> tuple[RecordingBatchSummary, ...]:
        """List persisted batch summaries for a project, optionally filtered by job kind."""
        ...

    def retryable_recording_ids(
        self,
        project_id: str,
        batch_run_id: str,
    ) -> tuple[str, ...]:
        """Return recording IDs in a batch that failed or were not run due to cancellation."""
        ...
