from __future__ import annotations

import csv
import logging
import math
import re
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, Optional, Protocol, TypedDict

from headgaze_v01.adapters.mindlink_mapping import discover_mindlink_segments
from headgaze_v01.domain.gaze_schema import AIS_BLINK_MAX_SAMPLE_GAP_NS

_log = logging.getLogger(__name__)


def parse_float(val: Optional[str]) -> Optional[float]:
    if not val or val.lower() in ("nan", "null", ""):
        return None
    try:
        return float(val)
    except ValueError:
        return None

def parse_int(val: Optional[str]) -> Optional[int]:
    if not val or val.lower() in ("nan", "null", ""):
        return None
    try:
        return int(float(val))
    except ValueError:
        return None

def _parse_exact_int(val: Optional[str]) -> Optional[int]:
    """Parse integer identity fields without float precision loss/truncation."""
    if val is None or not str(val).strip():
        return None
    text = str(val).strip()
    try:
        return int(text)
    except ValueError:
        match = re.fullmatch(r"([+-]?\d+)\.0+", text)
        return int(match.group(1)) if match else None

_parse_int_or_none = parse_int


def _source_value(row: dict[str, str], primary: str, legacy: str) -> Optional[str]:
    """Read a current source name, falling back to its legacy alias."""
    value = row.get(primary)
    if value is not None and value.strip():
        return value
    return row.get(legacy)


def _parse_source_flag(value: Optional[str]) -> bool:
    return str(value or "").strip().lower() in {"1", "1.0", "true", "yes", "y"}


@dataclass
class NormalizedGazeSample:
    """One raw gaze row mapped into the internal gaze_samples field set.

    ``occurrence_key`` is the raw clock value used for duplicate-timestamp
    occurrence counting (and vendor joins when the reader supports them);
    ``source_timestamp_ms`` is the internal millisecond timestamp.
    """

    occurrence_key: int
    source_timestamp_ms: int
    gaze_valid: bool
    gaze_x_px: Optional[float]
    gaze_y_px: Optional[float]
    gaze_in_bounds: bool
    left_pupil_size: Optional[float] = None
    right_pupil_size: Optional[float] = None
    left_blink_count: Optional[int] = None
    right_blink_count: Optional[int] = None
    left_dir_valid: bool = False
    left_dir_x: Optional[float] = None
    left_dir_y: Optional[float] = None
    left_dir_z: Optional[float] = None
    right_dir_valid: bool = False
    right_dir_x: Optional[float] = None
    right_dir_y: Optional[float] = None
    right_dir_z: Optional[float] = None
    combined_valid: bool = False
    combined_pos_x: Optional[float] = None
    combined_pos_y: Optional[float] = None
    combined_pos_z: Optional[float] = None
    # Vendor-native fields.  Readers with ``provides_vendor_fields`` fill
    # these per row; the Sol reader leaves them empty and relies on the
    # rawGazeDataOnScene.csv lookup join instead.
    vendor_event_type: Optional[str] = None
    vendor_event_number_raw: Optional[int] = None
    vendor_timestamp_ms: Optional[int] = None
    vendor_gaze_valid: Optional[bool] = None
    # Vendor-native event kinematics (same semantics as the canonical
    # gaze_samples columns of the same name).  Self-contained readers may
    # fill them per row; they stay None for unlabeled/unknown samples.
    vendor_onset_timestamp_ms: Optional[int] = None
    vendor_offset_timestamp_ms: Optional[int] = None
    vendor_duration_raw: Optional[float] = None
    vendor_amplitude_raw: Optional[float] = None
    vendor_velocity_raw: Optional[float] = None
    # AIS recorder identity used only for scene-frame association.  These
    # fields deliberately do not replace the eye-clock source timestamp or
    # the canonical sequential sample_id written by GazeConverter.
    source_segment_id: Optional[str] = None
    source_sample_id: Optional[int] = None
    scene_frame_id_sdk: Optional[int] = None
    scene_timestamp_ns_sdk: Optional[int] = None
    scene_identity_invalid: bool = False
    # Keep an exact nanosecond clock beside the legacy millisecond value so
    # canonical session time can preserve AIS sub-millisecond precision.
    # Appended to preserve the positional field order of older readers.
    source_timestamp_ns: Optional[int] = None
    # AIS-specific raw source values and conversion provenance. These remain
    # nullable for readers and historical blink.csv headers that omit fields.
    ais_blink_left_valid_raw: Optional[str] = None
    ais_blink_left_open_degree_raw: Optional[str] = None
    ais_blink_left_is_closed_raw: Optional[str] = None
    ais_blink_left_blink_event_raw: Optional[str] = None
    ais_blink_left_close_duration_ms_raw: Optional[str] = None
    ais_blink_right_valid_raw: Optional[str] = None
    ais_blink_right_open_degree_raw: Optional[str] = None
    ais_blink_right_is_closed_raw: Optional[str] = None
    ais_blink_right_blink_event_raw: Optional[str] = None
    ais_blink_right_close_duration_ms_raw: Optional[str] = None
    ais_blink_candidate_source: Optional[str] = None
    ais_movement_type_raw: Optional[str] = None


class _VendorKinematics(NamedTuple):
    """Per-sample vendor event kinematics derived from eye_movement.csv."""

    onset_ms: Optional[int]
    offset_ms: Optional[int]
    duration_ms: Optional[float]
    amplitude_deg: Optional[float]
    velocity_deg_per_s: Optional[float]


class _MovementRecord(TypedDict):
    """Raw kinematic columns parsed from one eye_movement.csv row."""

    sample_id: int
    segment_id: str
    mtype: str
    movement_type_raw: Optional[str]
    ts_ns: Optional[int]
    ts_ms: Optional[int]
    duration_ms: Optional[float]
    amplitude_deg: Optional[float]
    current_az_deg: Optional[float]
    current_el_deg: Optional[float]


class _AisBlinkRecord(TypedDict):
    """One blink.csv row plus its validated event-candidate annotation."""

    sample_id: int
    segment_id: str
    ts_ns: Optional[int]
    timestamp_invalid: bool
    explicit_onset: bool
    closed_either_eye: bool
    valid_eye_closed: bool
    ambiguous_identity: bool
    raw_fields: dict[str, Optional[str]]
    candidate_source: Optional[str]
    event_number: Optional[int]

class GazeFieldReader(Protocol):
    """Per-device extraction of raw CSV rows into internal gaze fields."""

    @property
    def vendor_enabled(self) -> bool:
        """Whether the gaze table's vendor columns are meaningful."""

    @property
    def provides_vendor_fields(self) -> bool:
        """Whether ``read`` fills the vendor fields itself (no lookup join)."""

    def read(self, row: dict[str, str], scene_width: int, scene_height: int) -> NormalizedGazeSample: ...

class SolGlassesFieldReader:
    """Faithful port of the original Sol Glasses row mapping."""

    vendor_enabled = True
    provides_vendor_fields = False

    def read(self, row: dict[str, str], scene_width: int, scene_height: int) -> NormalizedGazeSample:
        ts = int(row["timestamp"])
        is_valid = row.get("gaze_valid", "0") in ("1", "true", "True")

        gx = parse_float(row.get("gaze_pos_x"))
        gy = parse_float(row.get("gaze_pos_y"))
        in_bounds = (
            is_valid
            and gx is not None
            and gy is not None
            and 0.0 <= gx <= float(scene_width)
            and 0.0 <= gy <= float(scene_height)
        )

        left_3d_valid = row.get("left_eye_3d_gaze_valid", "0") in ("1", "true", "True")
        right_3d_valid = row.get("right_eye_3d_gaze_valid", "0") in ("1", "true", "True")
        comb_3d_valid = row.get("combined_3d_gaze_valid", "0") in ("1", "true", "True")

        return NormalizedGazeSample(
            occurrence_key=ts,
            source_timestamp_ms=ts,
            gaze_valid=is_valid,
            gaze_x_px=gx,
            gaze_y_px=gy,
            gaze_in_bounds=in_bounds,
            left_pupil_size=parse_float(row.get("left_pupil_size")),
            right_pupil_size=parse_float(row.get("right_pupil_size")),
            left_blink_count=_parse_int_or_none(row.get("left_blink_count")),
            right_blink_count=_parse_int_or_none(row.get("right_blink_count")),
            left_dir_valid=left_3d_valid,
            left_dir_x=parse_float(row.get("left_eye_3d_gaze_dir_x")),
            left_dir_y=parse_float(row.get("left_eye_3d_gaze_dir_y")),
            left_dir_z=parse_float(row.get("left_eye_3d_gaze_dir_z")),
            right_dir_valid=right_3d_valid,
            right_dir_x=parse_float(row.get("right_eye_3d_gaze_dir_x")),
            right_dir_y=parse_float(row.get("right_eye_3d_gaze_dir_y")),
            right_dir_z=parse_float(row.get("right_eye_3d_gaze_dir_z")),
            combined_valid=comb_3d_valid,
            combined_pos_x=parse_float(row.get("combined_3d_gaze_pos_x")),
            combined_pos_y=parse_float(row.get("combined_3d_gaze_pos_y")),
            combined_pos_z=parse_float(row.get("combined_3d_gaze_pos_z")),
        )

class AisClass4FieldReader:
    """AIS Class 4 gaze.csv row mapping.

    ``gaze_timestamp_ns`` is the primary clock in current AIS exports;
    ``eye_timestamp_ns`` is accepted as the historical alias. The nearest-eye
    timestamp is deliberately never used as gaze time. The exact source clock
    is retained for canonical microsecond session time, while its floor-scaled
    milliseconds support the legacy frame mapper. Gaze position is taken from
    the raw scene-normalized fields (or their historical binocular aliases) and
    scaled by the probed scene dimensions. Pupil pixel measurements are kept in
    the verbatim source files because they cannot be converted to millimeters
    without a verified calibration.

    Vendor-native events come from the device's own ``eye_movement.csv``
    (one row per gaze sample, aligned by ``sample_id``) and ``blink.csv``
    (explicit blink onset flags or valid either-eye closed runs). Every gaze sample receives
    a canonical label — ``fixation``/``saccade`` from the movement type,
    ``blink`` for explicit blink spans or valid closed-state candidates, and
    ``unknown`` for the device's PENDING class — so the vendor
    native converter sees a fully populated table like Sol Glasses.

    The reader is stateful (per-type event numbering while rows stream in
    recording order); one instance serves exactly one conversion.

    Saccade kinematics are derived from the device's own angular columns:
    ``saccade_amplitude_deg`` becomes ``vendor_amplitude_raw`` (unit deg)
    and the per-row instantaneous angular velocity
    ``sqrt((d_az * cos(el_mid))^2 + d_el^2) / dt`` over consecutive
    SACCADE rows becomes ``vendor_velocity_raw`` (unit deg/s).  Unit
    declarations are exposed via ``VENDOR_AMPLITUDE_UNIT`` /
    ``VENDOR_VELOCITY_UNIT`` so the canonical table can annotate them in
    its schema metadata.
    """

    vendor_enabled = True
    provides_vendor_fields = True

    _MOVEMENT_TYPE_MAP = {"FIXATION": "fixation", "SACCADE": "saccade"}

    # Units of the native kinematics this reader derives from
    # eye_movement.csv (the amplitude column is already angular degrees
    # and velocities are differentiated angular displacements).
    VENDOR_AMPLITUDE_UNIT = "deg"
    VENDOR_VELOCITY_UNIT = "deg/s"
    BLINK_RAW_COLUMNS = {
        "ais_blink_left_valid_raw": "left_valid",
        "ais_blink_left_open_degree_raw": "left_open_degree",
        "ais_blink_left_is_closed_raw": "left_is_closed",
        "ais_blink_left_blink_event_raw": "left_blink_event",
        "ais_blink_left_close_duration_ms_raw": "left_close_duration_ms",
        "ais_blink_right_valid_raw": "right_valid",
        "ais_blink_right_open_degree_raw": "right_open_degree",
        "ais_blink_right_is_closed_raw": "right_is_closed",
        "ais_blink_right_blink_event_raw": "right_blink_event",
        "ais_blink_right_close_duration_ms_raw": "right_close_duration_ms",
    }

    def __init__(self, source_dir: Optional[Path] = None) -> None:
        self._movement_by_identity: dict[tuple[str, int], _MovementRecord] = {}
        self._movement_records_by_sample: dict[int, list[_MovementRecord]] = {}
        self._kinematics_by_identity: dict[tuple[str, int], _VendorKinematics] = {}
        self._blink_records_by_sample: dict[int, list[_AisBlinkRecord]] = {}
        self._blink_source_present = False
        self._vendor_ready = False
        self._last_type: Optional[str] = None
        self._type_counters: dict[str, int] = {}
        if source_dir is not None:
            self._load_vendor_sources(Path(source_dir))

    def _load_vendor_sources(self, source_dir: Path) -> None:
        movement_records: list[_MovementRecord] = []
        movement_path = source_dir / "eye_movement.csv"
        if movement_path.exists():
            try:
                with movement_path.open("r", encoding="utf-8", newline="") as fh:
                    for row in csv.DictReader(fh):
                        sample_id = _parse_exact_int(row.get("sample_id"))
                        movement_type = (row.get("movement_type") or "").strip()
                        if sample_id is not None and movement_type:
                            record = self._parse_movement_row(
                                row, sample_id, movement_type
                            )
                            identity = (record["segment_id"], sample_id)
                            self._movement_by_identity[identity] = record
                            self._movement_records_by_sample.setdefault(
                                sample_id, []
                            ).append(record)
                            movement_records.append(record)
            except OSError as e:
                _log.warning(
                    "AIS vendor mapping: could not read '%s': %s", movement_path, e
                )

        blink_path = source_dir / "blink.csv"
        if blink_path.exists():
            self._blink_source_present = True
            try:
                blink_records: list[_AisBlinkRecord] = []
                with blink_path.open("r", encoding="utf-8", newline="") as fh:
                    for row in csv.DictReader(fh):
                        sample_id = _parse_exact_int(row.get("sample_id"))
                        if sample_id is None:
                            continue
                        segment_id = (row.get("segment_id") or "").strip()
                        timestamp_raw = row.get("blink_timestamp_ns")
                        timestamp_ns = _parse_exact_int(timestamp_raw)
                        timestamp_invalid = bool(
                            timestamp_raw is not None
                            and timestamp_raw.strip()
                            and timestamp_ns is None
                        )
                        onset = any(
                            _parse_source_flag(row.get(name))
                            for name in ("left_blink_event", "right_blink_event")
                        )
                        left_closed = _parse_source_flag(row.get("left_is_closed"))
                        right_closed = _parse_source_flag(row.get("right_is_closed"))
                        left_valid = _parse_source_flag(row.get("left_valid"))
                        right_valid = _parse_source_flag(row.get("right_valid"))
                        valid_eye_closed = (
                            (left_closed and left_valid)
                            or (right_closed and right_valid)
                        )
                        blink_records.append(
                            {
                                "sample_id": sample_id,
                                "segment_id": segment_id,
                                "ts_ns": timestamp_ns,
                                "timestamp_invalid": timestamp_invalid,
                                "explicit_onset": onset,
                                "closed_either_eye": left_closed or right_closed,
                                "valid_eye_closed": valid_eye_closed,
                                "ambiguous_identity": False,
                                "raw_fields": {
                                    output_name: row.get(source_name)
                                    for output_name, source_name in self.BLINK_RAW_COLUMNS.items()
                                },
                                "candidate_source": None,
                                "event_number": None,
                            }
                        )

                identity_counts = Counter(
                    (
                        record["segment_id"],
                        record["sample_id"],
                        record["ts_ns"],
                        record["timestamp_invalid"],
                    )
                    for record in blink_records
                )
                for record in blink_records:
                    identity_key = (
                        record["segment_id"],
                        record["sample_id"],
                        record["ts_ns"],
                        record["timestamp_invalid"],
                    )
                    record["ambiguous_identity"] = identity_counts[identity_key] > 1
                    self._blink_records_by_sample.setdefault(
                        record["sample_id"], []
                    ).append(record)

                self._annotate_blink_candidates(blink_records)
            except OSError as e:
                _log.warning(
                    "AIS vendor mapping: could not read '%s': %s", blink_path, e
                )

        self._vendor_ready = (
            bool(self._movement_by_identity)
            or self._blink_source_present
        )
        self._build_movement_kinematics(movement_records)

    def _annotate_blink_candidates(
        self, records: list[_AisBlinkRecord]
    ) -> None:
        """Mark explicit onset spans and valid closed-only candidate runs.

        Closed-state inference requires a valid eye, an exact source timestamp,
        sequential source sample IDs, one segment, and no timestamp gap above
        ``AIS_BLINK_MAX_SAMPLE_GAP_NS``. This is a source continuity bound, not
        a physiological blink-duration threshold. Explicit onset markers remain
        eligible when legacy headers omit the eye-validity fields.
        """

        def is_contiguous(
            previous: _AisBlinkRecord,
            current_record: _AisBlinkRecord,
            *,
            allow_missing_timestamp: bool,
        ) -> bool:
            if previous["segment_id"] != current_record["segment_id"]:
                return False
            if current_record["sample_id"] != previous["sample_id"] + 1:
                return False
            if previous["timestamp_invalid"] or current_record["timestamp_invalid"]:
                return False
            previous_ts = previous["ts_ns"]
            current_ts = current_record["ts_ns"]
            if previous_ts is None or current_ts is None:
                return allow_missing_timestamp
            delta_ns = current_ts - previous_ts
            return 0 < delta_ns <= AIS_BLINK_MAX_SAMPLE_GAP_NS

        event_number = 0
        raw_runs: list[list[_AisBlinkRecord]] = []
        current_raw_run: list[_AisBlinkRecord] = []

        def finish_raw_run() -> None:
            if current_raw_run:
                raw_runs.append(list(current_raw_run))
                current_raw_run.clear()

        for record in records:
            active = (
                not record["ambiguous_identity"]
                and not record["timestamp_invalid"]
                and (record["closed_either_eye"] or record["explicit_onset"])
            )
            if not active:
                finish_raw_run()
                continue
            if current_raw_run and not is_contiguous(
                current_raw_run[-1], record, allow_missing_timestamp=True
            ):
                finish_raw_run()
            current_raw_run.append(record)
        finish_raw_run()

        for raw_run in raw_runs:
            if any(record["explicit_onset"] for record in raw_run):
                event_number += 1
                self._annotate_blink_run(
                    raw_run, event_number, "explicit_onset_span"
                )
                continue

            # Closed rows without a marker need positive eye validity. Any
            # invalid/missing validity row, missing timestamp, or time gap
            # breaks the inferred span. Raw closed values remain available
            # whether or not the row qualifies for inference.
            derived_run: list[_AisBlinkRecord] = []

            def finish_derived_run() -> None:
                nonlocal event_number
                if derived_run:
                    event_number += 1
                    self._annotate_blink_run(
                        derived_run, event_number, "valid_closed_state"
                    )
                    derived_run.clear()

            for record in raw_run:
                eligible = (
                    record["valid_eye_closed"]
                    and record["ts_ns"] is not None
                    and not record["timestamp_invalid"]
                )
                if not eligible:
                    finish_derived_run()
                    continue
                if derived_run and not is_contiguous(
                    derived_run[-1], record, allow_missing_timestamp=False
                ):
                    finish_derived_run()
                derived_run.append(record)
            finish_derived_run()

    def _annotate_blink_run(
        self,
        run: list[_AisBlinkRecord],
        event_number: int,
        source: str,
    ) -> None:
        for record in run:
            record["candidate_source"] = source
            record["event_number"] = event_number

    def _blink_record_for(
        self,
        segment_id: str,
        sample_id: int,
        timestamp_ns: Optional[int],
    ) -> Optional[_AisBlinkRecord]:
        """Resolve one blink row only when identity and clock are unambiguous."""

        candidates = self._blink_records_by_sample.get(sample_id, [])
        matches = [
            record
            for record in candidates
            if not record["timestamp_invalid"]
            and (not segment_id or not record["segment_id"] or record["segment_id"] == segment_id)
            and (record["ts_ns"] is None or timestamp_ns is None or record["ts_ns"] == timestamp_ns)
        ]
        return matches[0] if len(matches) == 1 else None

    def _blink_candidate_for(
        self,
        segment_id: str,
        sample_id: int,
        timestamp_ns: Optional[int],
    ) -> Optional[_AisBlinkRecord]:
        record = self._blink_record_for(segment_id, sample_id, timestamp_ns)
        if record is None or record["candidate_source"] is None:
            return None
        return record

    @staticmethod
    def _parse_movement_row(
        row: dict[str, str], sample_id: int, movement_type: str
    ) -> _MovementRecord:
        """Extract the raw kinematic columns of one eye_movement.csv row.

        Blink-unaware on purpose: blink span exclusion happens in
        ``_build_movement_kinematics`` once blink.csv has been read.
        """

        mtype = movement_type.upper()
        ts_ns = _parse_exact_int(row.get("eye_timestamp_ns"))
        duration_ms: Optional[float] = None
        amplitude_deg: Optional[float] = None
        current_az_deg: Optional[float] = None
        current_el_deg: Optional[float] = None
        if mtype == "FIXATION":
            duration_ms = parse_float(row.get("fixation_duration_ms"))
        elif mtype == "SACCADE":
            duration_ms = parse_float(row.get("saccade_duration_ms"))
            amplitude_deg = parse_float(row.get("saccade_amplitude_deg"))
            current_az_deg = parse_float(row.get("saccade_current_azimuth_deg"))
            current_el_deg = parse_float(row.get("saccade_current_elevation_deg"))
        return {
            "sample_id": sample_id,
            "segment_id": (row.get("segment_id") or "").strip(),
            "mtype": mtype,
            "movement_type_raw": row.get("movement_type"),
            "ts_ns": ts_ns,
            "ts_ms": ts_ns // 1_000_000 if ts_ns is not None else None,
            "duration_ms": duration_ms,
            "amplitude_deg": amplitude_deg,
            "current_az_deg": current_az_deg,
            "current_el_deg": current_el_deg,
        }

    def _build_movement_kinematics(
        self, records: list[_MovementRecord]
    ) -> None:
        """Derive per-sample onset/offset/duration/amplitude/velocity.

        Rows are grouped into maximal consecutive same-movement-type runs
        (the same run boundaries the vendor event numbering uses).  For
        every FIXATION/SACCADE run each row receives the run's onset (first
        row timestamp), an offset (onset + the device-reported duration,
        falling back to the run's last row timestamp) and the reported
        duration itself.  SACCADE rows additionally carry the device
        amplitude and an instantaneous angular velocity; the run's first
        row falls back to the whole-run average velocity (amplitude over
        duration).  PENDING rows and blink-covered samples keep every
        kinematic field empty.
        """

        runs: list[list[_MovementRecord]] = []
        current: list[_MovementRecord] = []
        current_type: Optional[str] = None
        current_segment: Optional[str] = None
        for record in records:
            mtype = record["mtype"]
            segment_id = record["segment_id"]
            if mtype != current_type or segment_id != current_segment:
                if current:
                    runs.append(current)
                current, current_type, current_segment = [], mtype, segment_id
            current.append(record)
        if current:
            runs.append(current)

        for run in runs:
            mtype = run[0]["mtype"]
            if mtype not in self._MOVEMENT_TYPE_MAP:
                continue
            is_saccade = mtype == "SACCADE"
            onset_ms = run[0]["ts_ms"]
            run_end_ms = run[-1]["ts_ms"]
            previous: Optional[_MovementRecord] = None
            for record in run:
                duration_ms = record["duration_ms"]
                if onset_ms is None:
                    offset_ms: Optional[int] = None
                elif duration_ms is not None:
                    offset_ms = onset_ms + round(duration_ms)
                else:
                    offset_ms = run_end_ms
                velocity: Optional[float] = None
                amplitude: Optional[float] = None
                if is_saccade:
                    amplitude = record["amplitude_deg"]
                    velocity = self._instantaneous_velocity(previous, record)
                    if velocity is None:
                        velocity = self._run_average_velocity(run)
                sample_id = record["sample_id"]
                identity = (record["segment_id"], sample_id)
                if self._blink_candidate_for(
                    identity[0], identity[1], record["ts_ns"]
                ) is None:
                    self._kinematics_by_identity[identity] = _VendorKinematics(
                        onset_ms=onset_ms,
                        offset_ms=offset_ms,
                        duration_ms=duration_ms,
                        amplitude_deg=amplitude,
                        velocity_deg_per_s=velocity,
                    )
                previous = record

    @staticmethod
    def _instantaneous_velocity(
        previous: Optional[_MovementRecord], record: _MovementRecord
    ) -> Optional[float]:
        """Angular speed between two consecutive SACCADE samples, deg/s.

        Angular displacement combines the azimuth difference (projected by
        the cosine of the mid elevation) and the elevation difference.
        """

        if previous is None:
            return None
        az0 = previous["current_az_deg"]
        el0 = previous["current_el_deg"]
        az1 = record["current_az_deg"]
        el1 = record["current_el_deg"]
        ts0 = previous["ts_ns"]
        ts1 = record["ts_ns"]
        if any(value is None for value in (az0, el0, az1, el1, ts0, ts1)):
            return None
        assert ts0 is not None and ts1 is not None
        dt_s = (ts1 - ts0) / 1e9
        if dt_s <= 0.0:
            return None
        el_mid_rad = math.radians((float(el0) + float(el1)) / 2.0)
        d_az = float(az1) - float(az0)  # type: ignore[arg-type]
        d_el = float(el1) - float(el0)  # type: ignore[arg-type]
        displacement_deg = math.sqrt((d_az * math.cos(el_mid_rad)) ** 2 + d_el**2)
        velocity = displacement_deg / dt_s
        return velocity if math.isfinite(velocity) else None

    def _run_average_velocity(
        self, run: list[_MovementRecord]
    ) -> Optional[float]:
        """Whole-run average saccade speed (amplitude / duration), deg/s."""

        amplitude = next(
            (
                record["amplitude_deg"]
                for record in run
                if record["amplitude_deg"] is not None
            ),
            None,
        )
        if amplitude is None:
            return None
        duration_ms = next(
            (
                record["duration_ms"]
                for record in run
                if record["duration_ms"] is not None
            ),
            None,
        )
        if duration_ms is None:
            ts_first = run[0]["ts_ns"]
            ts_last = run[-1]["ts_ns"]
            if ts_first is None or ts_last is None or ts_last <= ts_first:
                return None
            duration_ms = (ts_last - ts_first) / 1e6
        if duration_ms <= 0.0:
            return None
        velocity = float(amplitude) / (float(duration_ms) / 1000.0)
        return velocity if math.isfinite(velocity) and velocity > 0.0 else None

    def read(self, row: dict[str, str], scene_width: int, scene_height: int) -> NormalizedGazeSample:
        ts_raw = _source_value(
            row, "gaze_timestamp_ns", "eye_timestamp_ns"
        )
        ts_ns = _parse_exact_int(ts_raw)
        if ts_ns is None:
            raise ValueError(
                "AIS gaze row requires an integer gaze_timestamp_ns "
                "(legacy alias: eye_timestamp_ns)."
            )
        is_valid = _parse_source_flag(row.get("binocular_valid"))

        xn = parse_float(
            _source_value(row, "scene_x_normalized", "binocular_x_norm")
        )
        yn = parse_float(
            _source_value(row, "scene_y_normalized", "binocular_y_norm")
        )
        gx = xn * float(scene_width) if xn is not None else None
        gy = yn * float(scene_height) if yn is not None else None
        in_bounds = (
            is_valid
            and gx is not None
            and gy is not None
            and 0.0 <= gx <= float(scene_width)
            and 0.0 <= gy <= float(scene_height)
        )

        sample_id = _parse_exact_int(row.get("sample_id"))
        segment_id = (row.get("segment_id") or "").strip()
        scene_frame_id_sdk = _parse_exact_int(row.get("scene_frame_id_sdk"))
        scene_timestamp_ns_sdk = _parse_exact_int(row.get("scene_timestamp_ns_sdk"))
        scene_identity_invalid = any(
            value is not None and value.strip() and parsed is None
            for value, parsed in (
                (row.get("scene_frame_id_sdk"), scene_frame_id_sdk),
                (row.get("scene_timestamp_ns_sdk"), scene_timestamp_ns_sdk),
            )
        )
        v_type: Optional[str] = None
        v_num: Optional[int] = None
        kinematics: Optional[_VendorKinematics] = None
        movement_record: Optional[_MovementRecord] = None
        blink_record: Optional[_AisBlinkRecord] = None
        if self._vendor_ready:
            blink_record = (
                self._blink_candidate_for(segment_id, sample_id, ts_ns)
                if sample_id is not None else None
            )
            movement_record = (
                self._movement_record_for(segment_id, sample_id, ts_ns)
                if sample_id is not None else None
            )
            if blink_record is not None:
                label = "blink"
            else:
                movement_type = movement_record["mtype"] if movement_record else None
                label = self._MOVEMENT_TYPE_MAP.get(
                    (movement_type or "").upper(), "unknown"
                )
            if label != self._last_type:
                self._type_counters[label] = self._type_counters.get(label, 0) + 1
                self._last_type = label
            v_type = label
            v_num = (
                blink_record["event_number"]
                if blink_record is not None
                else self._type_counters[label]
            )
            if movement_record is not None and blink_record is None:
                kinematics = self._kinematics_by_identity.get(
                    (movement_record["segment_id"], movement_record["sample_id"])
                )

        return NormalizedGazeSample(
            occurrence_key=ts_ns,
            source_timestamp_ms=ts_ns // 1_000_000,
            source_timestamp_ns=ts_ns,
            gaze_valid=is_valid,
            gaze_x_px=gx,
            gaze_y_px=gy,
            gaze_in_bounds=in_bounds,
            vendor_event_type=v_type,
            vendor_event_number_raw=v_num,
            vendor_timestamp_ms=ts_ns // 1_000_000 if v_type is not None else None,
            vendor_gaze_valid=is_valid if v_type is not None else None,
            vendor_onset_timestamp_ms=kinematics.onset_ms if kinematics else None,
            vendor_offset_timestamp_ms=kinematics.offset_ms if kinematics else None,
            vendor_duration_raw=kinematics.duration_ms if kinematics else None,
            vendor_amplitude_raw=kinematics.amplitude_deg if kinematics else None,
            vendor_velocity_raw=kinematics.velocity_deg_per_s if kinematics else None,
            source_segment_id=segment_id or None,
            source_sample_id=sample_id,
            scene_frame_id_sdk=scene_frame_id_sdk,
            scene_timestamp_ns_sdk=scene_timestamp_ns_sdk,
            scene_identity_invalid=scene_identity_invalid,
            **(
                blink_record["raw_fields"]
                if blink_record is not None
                else self._blink_raw_values_for(segment_id, sample_id, ts_ns)
            ),
            ais_blink_candidate_source=(
                blink_record["candidate_source"] if blink_record is not None else None
            ),
            ais_movement_type_raw=(
                movement_record["movement_type_raw"] if movement_record is not None else None
            ),
        )

    def _movement_record_for(
        self, segment_id: str, sample_id: int, timestamp_ns: int
    ) -> Optional[_MovementRecord]:
        """Join a movement row only when its source identity and clock agree."""
        candidates = self._movement_records_by_sample.get(sample_id, [])
        matches = [
            record
            for record in candidates
            if (not segment_id or not record["segment_id"] or record["segment_id"] == segment_id)
            and (record["ts_ns"] is None or record["ts_ns"] == timestamp_ns)
        ]
        return matches[0] if len(matches) == 1 else None

    def _blink_raw_values_for(
        self,
        segment_id: str,
        sample_id: Optional[int],
        timestamp_ns: Optional[int],
    ) -> dict[str, Optional[str]]:
        if sample_id is None:
            return {name: None for name in self.BLINK_RAW_COLUMNS}
        record = self._blink_record_for(segment_id, sample_id, timestamp_ns)
        return (
            dict(record["raw_fields"])
            if record is not None
            else {name: None for name in self.BLINK_RAW_COLUMNS}
        )

def _parse_seconds_to_us(value: Optional[str]) -> Optional[int]:
    flt = parse_float(value)
    if flt is None or not math.isfinite(flt):
        return None
    return int(round(flt * 1_000_000.0))


def _finite_positive_float(value: Optional[str]) -> Optional[float]:
    flt = parse_float(value)
    if flt is None or not math.isfinite(flt) or flt <= 0.0:
        return None
    return flt


def _finite_float(value: Optional[str]) -> Optional[float]:
    flt = parse_float(value)
    if flt is None or not math.isfinite(flt):
        return None
    return flt


class MindLinkFieldReader:
    """AdHawk MindLink gaze_data-*.csv row mapping.

    Maps MindLink seconds timestamps to integer microseconds, scales normalized
    ``Image_X`` / ``Image_Y`` coordinates into scene pixels, converts meters
    3D combined gaze point to millimeters, joins millimeter pupil diameters from
    ``pupil_diameter_data-*.csv``, and labels vendor blink intervals from
    ``blink_data-*.csv``.
    """

    vendor_enabled = True
    provides_vendor_fields = True

    def __init__(self, source_dir: Optional[Path] = None) -> None:
        self._pupil_by_ts_us: dict[int, tuple[Optional[float], Optional[float]]] = {}
        self._blink_onsets_us: list[int] = []
        self._blink_offsets_us: list[int] = []
        self._blink_numbers: list[int] = []
        self._blink_durations_ms: list[float] = []
        if source_dir is not None:
            inv = discover_mindlink_segments(source_dir, allow_symlinks=True)
            self._load_pupil_tables(source_dir, inv.pupil_diameter_files)
            self._load_blink_tables(source_dir, inv.blink_files)

    def _load_pupil_tables(
        self, source_dir: Path, pupil_files: tuple[str, ...]
    ) -> None:
        for name in pupil_files:
            path = source_dir / name
            if not path.is_file():
                continue
            with path.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    ts_us = _parse_seconds_to_us(row.get("Timestamp"))
                    if ts_us is None:
                        continue
                    left_mm = _finite_positive_float(row.get("Pupil_Size_Left"))
                    right_mm = _finite_positive_float(row.get("Pupil_Size_Right"))
                    if left_mm is None and right_mm is None:
                        continue
                    self._pupil_by_ts_us[ts_us] = (left_mm, right_mm)

    def _load_blink_tables(
        self, source_dir: Path, blink_files: tuple[str, ...]
    ) -> None:
        intervals: list[tuple[int, int, float]] = []
        for name in blink_files:
            path = source_dir / name
            if not path.is_file():
                continue
            with path.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    onset_us = _parse_seconds_to_us(row.get("Timestamp"))
                    dur_s = _finite_float(row.get("Duration"))
                    if onset_us is None or dur_s is None or dur_s < 0.0:
                        continue
                    dur_us = int(round(dur_s * 1_000_000.0))
                    intervals.append((onset_us, onset_us + dur_us, dur_s * 1000.0))
        intervals.sort(key=lambda item: (item[0], item[1]))
        for idx, (onset_us, offset_us, dur_ms) in enumerate(intervals, start=1):
            self._blink_onsets_us.append(onset_us)
            self._blink_offsets_us.append(offset_us)
            self._blink_numbers.append(idx)
            self._blink_durations_ms.append(dur_ms)

    def _lookup_blink(self, ts_us: int) -> Optional[tuple[int, int, int, float]]:
        if not self._blink_onsets_us:
            return None
        idx = bisect_right(self._blink_onsets_us, ts_us) - 1
        if idx >= 0 and ts_us <= self._blink_offsets_us[idx]:
            return (
                self._blink_numbers[idx],
                self._blink_onsets_us[idx],
                self._blink_offsets_us[idx],
                self._blink_durations_ms[idx],
            )
        return None

    def read(
        self, row: dict[str, str], scene_width: int, scene_height: int
    ) -> NormalizedGazeSample:
        ts_us = _parse_seconds_to_us(row.get("Timestamp"))
        if ts_us is None:
            raise ValueError(f"Invalid MindLink Timestamp: {row.get('Timestamp')!r}")
        ts_ms = ts_us // 1000
        ts_ns = ts_us * 1000

        ix = _finite_float(row.get("Image_X"))
        iy = _finite_float(row.get("Image_Y"))
        is_valid = ix is not None and iy is not None
        gx = ix * float(scene_width) if ix is not None and is_valid else None
        gy = iy * float(scene_height) if iy is not None and is_valid else None
        in_bounds = (
            is_valid
            and gx is not None
            and gy is not None
            and 0.0 <= gx <= float(scene_width)
            and 0.0 <= gy <= float(scene_height)
        )

        lx = _finite_float(row.get("Gaze_X_Left"))
        ly = _finite_float(row.get("Gaze_Y_Left"))
        lz = _finite_float(row.get("Gaze_Z_Left"))
        left_dir_valid = lx is not None and ly is not None and lz is not None

        rx = _finite_float(row.get("Gaze_X_Right"))
        ry = _finite_float(row.get("Gaze_Y_Right"))
        rz = _finite_float(row.get("Gaze_Z_Right"))
        right_dir_valid = rx is not None and ry is not None and rz is not None

        cx = _finite_float(row.get("Gaze_X"))
        cy = _finite_float(row.get("Gaze_Y"))
        cz = _finite_float(row.get("Gaze_Z"))
        combined_valid = cx is not None and cy is not None and cz is not None

        left_pupil, right_pupil = self._pupil_by_ts_us.get(ts_us, (None, None))
        blink = self._lookup_blink(ts_us)

        return NormalizedGazeSample(
            occurrence_key=ts_us,
            source_timestamp_ms=ts_ms,
            source_timestamp_ns=ts_ns,
            gaze_valid=is_valid,
            gaze_x_px=gx,
            gaze_y_px=gy,
            gaze_in_bounds=in_bounds,
            left_pupil_size=left_pupil,
            right_pupil_size=right_pupil,
            left_dir_valid=left_dir_valid,
            left_dir_x=lx if left_dir_valid else None,
            left_dir_y=ly if left_dir_valid else None,
            left_dir_z=lz if left_dir_valid else None,
            right_dir_valid=right_dir_valid,
            right_dir_x=rx if right_dir_valid else None,
            right_dir_y=ry if right_dir_valid else None,
            right_dir_z=rz if right_dir_valid else None,
            combined_valid=combined_valid,
            combined_pos_x=cx * 1000.0 if combined_valid and cx is not None else None,
            combined_pos_y=cy * 1000.0 if combined_valid and cy is not None else None,
            combined_pos_z=cz * 1000.0 if combined_valid and cz is not None else None,
            vendor_event_type="blink" if blink is not None else None,
            vendor_event_number_raw=blink[0] if blink is not None else None,
            vendor_timestamp_ms=ts_ms if blink is not None else None,
            vendor_gaze_valid=is_valid if blink is not None else None,
            vendor_onset_timestamp_ms=blink[1] // 1000 if blink is not None else None,
            vendor_offset_timestamp_ms=blink[2] // 1000 if blink is not None else None,
            vendor_duration_raw=blink[3] if blink is not None else None,
        )


class CustomCanonicalFieldReader(SolGlassesFieldReader):
    """Reader for custom-rule imports.

    The staged canonical gaze file already carries only the Sol-style core
    columns, so there is no vendor join and no vendor fields to fill.
    """

    vendor_enabled = False
    provides_vendor_fields = False


def get_field_reader(adapter_id: str, source_dir: Optional[Path] = None) -> GazeFieldReader:
    """Return the field reader for an adapter id; Sol Glasses is the default."""
    if adapter_id == "ais_class4":
        return AisClass4FieldReader(source_dir)
    if adapter_id == "mindlink":
        return MindLinkFieldReader(source_dir)
    if adapter_id.startswith("custom_"):
        return CustomCanonicalFieldReader()
    return SolGlassesFieldReader()
