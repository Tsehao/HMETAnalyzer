# AIS `events.csv` marker mapping

The V01 marker importer recognizes the AIS Controller 2.1 event export only when the candidate is named `events.csv` and its header contains the complete known 26-field signature below. An explicit `MarkerProfile` always takes precedence and continues through the generic CSV parser. Eye-movement event tables remain rejected before marker interpretation.

The file is written by the AIS Android recorder app. The importer never modifies or reinterprets the original file.

## Normalized marker fields

| AIS field | Marker field | Handling |
| --- | --- | --- |
| `event_name` | `marker_code` | Trimmed as the marker code. A missing/blank name produces a row diagnostic. |
| `event_value` | `marker_label` | Preserved as the label string; the source CSV retains its exact original encoding and quoting. |
| `host_monotonic_ns` | `raw_time_value` | Parsed as a base-10 integer without float conversion and retained as its original string. |
| `host_monotonic_ns` plus the validated scene origin | `source_relative_time_us` | `(host_monotonic_ns - origin_ns) // 1000`, using integer floor, including for negative offsets. No clamping is applied. |
| `host_monotonic_ns` | `raw_time_unit`, `raw_clock_domain` | `ns`, `recording_clock`. A missing or malformed timestamp leaves the marker row present with no normalized time and a diagnostic. |

`frame_idx` and `pair_key` remain empty. In particular, `nearest_scene_frame_id` is an SDK frame identity, not `video_frame_index`; `run_id` and external event IDs identify delivery/session records and do not define marker pairs.

## Scene origin and clock policy

AIS event times use the recorder host monotonic clock. They are normalized only onto the `original_scene` recording timeline. The importer resolves frame zero from the target recording source directory, even when a user selected a copy of `events.csv` from elsewhere.

When `video_timestamp.csv` exists, the importer requires exactly one integer `frame_index=0` row and uses its integer `timestamp` in milliseconds multiplied by 1,000,000. It also requires exactly one matching `scene_frames.csv` `video_frame_index=0` row, verifies `written` and `video_available`, checks `record_name`, and cross-checks that the canonical millisecond timestamp equals `scene_timestamp_ns // 1_000_000`.

When `video_timestamp.csv` is absent, the importer uses the same validated `scene_frames.csv` frame-zero row and floors its `scene_timestamp_ns` to milliseconds before converting it back to nanoseconds. A malformed, missing, unavailable, foreign, or conflicting anchor keeps parseable marker rows and their raw timestamps, records an error diagnostic, and leaves `source_relative_time_us` unset. A header-only known AIS file is still a legal `EMPTY` table because it has no event positions to normalize.

The profile snapshot records the anchor source, millisecond/nanosecond values, validation status, target reference, source clock, and floor policy. A changed anchor therefore creates a new marker revision when the same CSV is reloaded. Marker import idempotency compares the full effective profile snapshot, source hash, availability, reference source, and reference video hash.

Negative offsets and markers beyond the scene duration are retained. If an otherwise valid normalized microsecond value exceeds the shared signed 64-bit storage range, its raw row remains and the normalized value is left unset with a diagnostic.

## Raw AIS fields retained by source lineage

The following 26 columns stay byte-for-byte in the stored raw source file. The marker schema needs only `source_file_sha256` plus `source_row_index` to refer back to every original field, including fields without a normalized marker column.

| Raw AIS field | Marker interpretation |
| --- | --- |
| `event_id` | Raw event identity only. |
| `record_name` | Recording identity used to validate the event file against scene frame zero. |
| `event_name` | Normalized as `marker_code`. |
| `event_value` | Normalized as `marker_label`. |
| `nearest_sample_id` | Raw association metadata only. |
| `nearest_eye_frame_id` | Raw association metadata only. |
| `nearest_scene_frame_id` | Raw SDK frame identity only; never converted to `frame_idx`. |
| `host_monotonic_ns` | Authoritative local event clock; normalized only with a validated original-scene origin. |
| `utc_time_ns` | Raw UTC metadata only; never used as the scene-relative clock. |
| `utc_iso8601` | Raw UTC metadata only; never used as the scene-relative clock. |
| `lsl_time_s` | Raw local LSL metadata only; not used for this timeline conversion. |
| `source` | Raw event producer/source label. |
| `run_id` | Raw delivery-run identity only; never converted to `pair_key`. |
| `external_event_id` | Raw external event identity only. |
| `seq` | Raw sequence metadata only. |
| `raw_payload` | Raw payload text, including CSV-escaped commas, quotes, and newlines. |
| `source_stream_name` | Raw stream metadata only. |
| `source_stream_type` | Raw stream metadata only. |
| `source_stream_id` | Raw stream metadata only. |
| `remote_lsl_time_s` | Raw remote LSL time only; never selected as the local timeline. |
| `receive_phone_lsl_time_s` | Raw phone receive-clock metadata only. |
| `time_correction_s` | Raw correction metadata only; no physical LSL synchronization claim is made. |
| `correction_valid` | Raw correction-validity flag only. |
| `correction_updated_host_ns` | Raw correction update time only. |
| `uncertainty_s` | Raw uncertainty metadata only. |
| `latency_ms` | Raw latency metadata only. |

Duplicate event rows are retained as separate markers. No mapping is inferred for unrecognized AIS schemas: an `events.csv` with the AIS core fields but an incomplete known header is `INVALID` with `AIS_EVENTS_SCHEMA_UNRECOGNIZED`. A CSV without the AIS signature continues through the generic profile behavior.
