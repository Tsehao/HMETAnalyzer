# HMET Analyzer logging design

HMET Analyzer uses one process-wide logging service. The service is initialized
before the Qt application is created, so failures during startup are retained
even when no project has been opened. The existing `loguru.logger` calls remain
valid, while standard-library `logging` records from the bundled V01 engine are
forwarded to the same sinks.

## Log files

The default directory is per-user and can be overridden with
`HMET_LOG_DIR` (the alias `HMET_ANALYZER_LOG_DIR` is also accepted).

| File | Purpose |
| --- | --- |
| `app.log` | Human-readable UI, navigation, project and application lifecycle events. |
| `pipeline.log` | Backend, import, event detection, AOI mapping and model pipeline details. |
| `error.log` | `ERROR` and `CRITICAL` records from either channel, including tracebacks. |
| `events.jsonl` | Structured records for filtering, support bundles and automated diagnosis. |

All file sinks rotate at 10 MB, retain ten days, and compress rotated files.
The file path can be supplied explicitly by calling `setup_logging(log_file=...)`;
the other three files are then placed beside it.

## Runtime context and lifecycle

The JSONL record keeps stable diagnostic metadata in `record.extra`:

- `session_id`: one application launch;
- `operation_id`: one user or system operation;
- `parent_operation_id`: the operation that scheduled a background task;
- `task_id`: one `TaskRunner` task;
- `project_id` and `recording_id`: the active data context when available;
- `event` and `log_channel`: event name and `app`/`pipeline` destination;
- `details`: bounded operation-specific values;
- `exception`: type, message and known domain error identifiers when present.

The shared task boundary records submission, start, sampled progress, success,
cancel request, cancellation, failure and registry cleanup. The application
also records route changes, project context changes, UI button/combo actions,
controller/workspace signal emissions, Qt warnings, standard-library warnings,
and uncaught exceptions. Frame and progress signals are sampled to avoid
turning a long video into an unbounded log stream.

If a configured log location is unavailable, the logger falls back to
the system temporary directory so diagnostics do not prevent application
startup.

## Privacy and volume boundary

Log details are recursively bounded before writing. Sensitive key names such as
`token`, `password`, `secret`, `api_key` and `authorization` are replaced with
`[REDACTED]`. Raw gaze rows, image bytes, masks, model prompts and full user
text fields are not logged. A log entry should contain identifiers, counts,
paths, stages, durations and error codes; large artifacts belong in the run
artifact directory, not in a log file.

## Adding a future operation log

Use structured events at an application or adapter boundary:

```python
from hmet_analyzer.infrastructure.logging import log_event, logged_operation

with logged_operation("aoi.mapping", project_id=project_id, recording_id=recording_id):
    log_event("aoi.mapping.stage", "Preparing fixation inputs", stage="prepare")
```

For a background task, `TaskRunner.submit()` automatically supplies the task
and operation context. Controllers should continue to emit their existing Qt
signals; the bootstrap signal audit records those emissions without changing
the signal contract.

## Support workflow

When a user reports a failure, first collect the current session's
`events.jsonl`, `error.log`, and the relevant `pipeline.log` window. Search by
`session_id`, `task_id`, `operation_id`, `project_id`, or `recording_id`. The
structured stream is the primary source for correlation; the text files are
intended for quick human inspection.
