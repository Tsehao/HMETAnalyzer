import threading
from typing import Any, Callable, Optional
from headgaze_v01.api.contracts import ProgressEvent
from headgaze_v01.domain.enums import Severity

class CancellationToken:
    def __init__(self) -> None:
        self._flag = threading.Event()

    def cancel(self) -> None:
        self._flag.set()

    def is_cancelled(self) -> bool:
        return self._flag.is_set()

class ProgressSink:
    def __init__(
        self,
        job_id: str,
        callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> None:
        self.job_id = job_id
        self._callback = callback
        self._lock = threading.Lock()

    def emit(
        self,
        stage: str,
        completed_units: int,
        total_units: Optional[int],
        unit: str,
        percent: float,
        message_code: str,
        message_params: Optional[dict[str, Any]] = None,
        severity: Severity = Severity.INFO,
    ) -> None:
        if not self._callback:
            return
        
        event = ProgressEvent(
            job_id=self.job_id,
            stage=stage,
            completed_units=completed_units,
            total_units=total_units,
            unit=unit,
            percent=max(0.0, min(100.0, percent)),
            message_code=message_code,
            message_params=message_params or {},
            severity=severity,
        )
        with self._lock:
            try:
                self._callback(event)
            except Exception:
                # Callback exception should not crash execution job
                pass
