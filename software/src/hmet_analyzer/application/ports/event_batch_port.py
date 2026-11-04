from abc import ABC, abstractmethod
from typing import Optional

from hmet_analyzer.application.dto.analysis import BatchEventRunView


class EventBatchPort(ABC):
    """Port for persisting and retrieving batch execution metadata and per-recording outcomes."""

    @abstractmethod
    def create_batch_run(self, batch_view: BatchEventRunView) -> None:
        """Create a new batch run record."""
        pass

    @abstractmethod
    def record_item_result(
        self,
        project_id: str,
        batch_run_id: str,
        recording_id: str,
        status: str,
        event_run_id: Optional[str] = None,
        error_code: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> None:
        """Record or update the result of a single recording within a batch."""
        pass

    @abstractmethod
    def finish_batch_run(self, project_id: str, batch_run_id: str, final_status: str) -> None:
        """Mark the batch run as finished (completed, failed, cancelled)."""
        pass

    @abstractmethod
    def get_batch_run(self, project_id: str, batch_run_id: str) -> Optional[BatchEventRunView]:
        """Retrieve a batch run record."""
        pass

    @abstractmethod
    def retryable_failed_recording_ids(self, project_id: str, batch_run_id: str) -> list[str]:
        """Get a list of recording IDs that failed or were cancelled in the batch, for retry."""
        pass
