from __future__ import annotations

import pyarrow as pa

GAZE_SCHEMA_VERSION = "1.0.0"
AIS_BLINK_POLICY_VERSION = "ais-valid-eye-closed-runs/v1"
AIS_BLINK_MAX_SAMPLE_GAP_NS = 100_000_000


def build_ais_gaze_extension_fields() -> tuple[pa.Field, ...]:
    """Return the optional raw AIS blink lineage suffix.

    These fields are appended only to AIS gaze tables.  The stable shared
    gaze schema remains unchanged, while the raw eye values and the source of
    each converted blink sample stay available for audit.
    """

    fields: list[pa.Field] = []
    for eye in ("left", "right"):
        for value, description in (
            ("valid", f"Raw {eye} eye validity value from blink.csv"),
            ("open_degree", f"Raw {eye} eyelid openness value from blink.csv"),
            ("is_closed", f"Raw {eye} closed-state value from blink.csv"),
            ("blink_event", f"Raw {eye} blink-event flag from blink.csv"),
            ("close_duration_ms", f"Raw {eye} close duration value from blink.csv"),
        ):
            fields.append(
                pa.field(
                    f"ais_blink_{eye}_{value}_raw",
                    pa.string(),
                    nullable=True,
                    metadata={b"source": b"raw", b"description": description.encode("utf-8")},
                )
            )
    fields.extend(
        (
            pa.field(
                "ais_blink_candidate_source",
                pa.string(),
                nullable=True,
                metadata={
                    b"source": b"derived",
                    b"description": b"AIS blink classification provenance: explicit onset or valid eye-closed state",
                },
            ),
            pa.field(
                "ais_movement_type_raw",
                pa.string(),
                nullable=True,
                metadata={
                    b"source": b"raw",
                    b"description": b"Raw movement_type value from eye_movement.csv",
                },
            ),
        )
    )
    return tuple(fields)

def build_gaze_samples_schema() -> pa.Schema:
    dict_type = pa.dictionary(pa.int8(), pa.string())
    
    def _create_field(
        name: str,
        type_: pa.DataType,
        nullable: bool,
        unit: str | None = None,
        coordinate_space: str | None = None,
        source: str | None = None,
        description: str | None = None,
    ) -> pa.Field:
        meta: dict[bytes, bytes] = {}
        if unit:
            meta[b"unit"] = unit.encode("utf-8")
        if coordinate_space:
            meta[b"coordinate_space"] = coordinate_space.encode("utf-8")
        if source:
            meta[b"source"] = source.encode("utf-8")
        if description:
            meta[b"description"] = description.encode("utf-8")
        return pa.field(name, type_, nullable=nullable, metadata=meta if meta else None)

    fields = [
        _create_field("recording_id", pa.string(), False, source="derived", description="Parent recording ID"),
        _create_field("participant_label", pa.string(), False, source="derived", description="Participant label assigned from import folder name"),
        _create_field("sample_id", pa.int64(), False, source="derived", description="0-based continuous sample sequence index"),
        _create_field("source_row_number", pa.int64(), False, source="derived", description="0-based source row index in gaze_data.csv"),
        _create_field("source_timestamp_ms", pa.int64(), False, unit="ms", source="raw", description="Raw device timestamp in milliseconds"),
        _create_field("t_session_us", pa.int64(), False, unit="us", source="derived", description="Microseconds relative to scene frame 0 timestamp"),
        _create_field("timestamp_occurrence", pa.int32(), False, source="derived", description="0-based occurrence count index for duplicate timestamps"),
        _create_field("gaze_valid", pa.bool_(), False, source="raw", description="Boolean gaze validity status flag"),
        _create_field("gaze_x_px", pa.float64(), True, unit="px", coordinate_space="scene_camera_raw_pixel", source="raw", description="2D combined gaze point x"),
        _create_field("gaze_y_px", pa.float64(), True, unit="px", coordinate_space="scene_camera_raw_pixel", source="raw", description="2D combined gaze point y"),
        _create_field("gaze_in_bounds", pa.bool_(), False, source="derived", description="Boolean flag indicating whether 2D gaze is within scene bounds"),
        _create_field("coordinate_space", dict_type, False, source="derived", description="Coordinate space descriptor"),
        _create_field("scene_frame_index", pa.int64(), True, source="derived", description="Mapped 0-based scene video frame index"),
        _create_field("scene_frame_timestamp_ms", pa.int64(), True, unit="ms", source="derived", description="Timestamp of mapped scene video frame in ms"),
        _create_field("scene_frame_time_us", pa.int64(), True, unit="us", source="derived", description="Session relative time of mapped scene video frame in us"),
        _create_field("frame_mapping_method", dict_type, False, source="derived", description="Method used for frame mapping"),
        _create_field("frame_mapping_residual_us", pa.int64(), True, unit="us", source="derived", description="Microseconds time difference in the frame_mapping_method clock domain"),
        _create_field("left_pupil_size_mm", pa.float64(), True, unit="mm", source="raw", description="Left pupil size in mm"),
        _create_field("right_pupil_size_mm", pa.float64(), True, unit="mm", source="raw", description="Right pupil size in mm"),
        _create_field("left_blink_counter_raw", pa.int64(), True, source="raw", description="Left eye monotonic cumulative blink counter"),
        _create_field("right_blink_counter_raw", pa.int64(), True, source="raw", description="Right eye monotonic cumulative blink counter"),
        _create_field("left_gaze_direction_valid", pa.bool_(), False, source="raw", description="Left eye 3D gaze direction validity"),
        _create_field("left_gaze_direction_x", pa.float64(), True, coordinate_space="scene_camera_3d", source="raw", description="Left eye 3D gaze direction vector x"),
        _create_field("left_gaze_direction_y", pa.float64(), True, coordinate_space="scene_camera_3d", source="raw", description="Left eye 3D gaze direction vector y"),
        _create_field("left_gaze_direction_z", pa.float64(), True, coordinate_space="scene_camera_3d", source="raw", description="Left eye 3D gaze direction vector z"),
        _create_field("right_gaze_direction_valid", pa.bool_(), False, source="raw", description="Right eye 3D gaze direction validity"),
        _create_field("right_gaze_direction_x", pa.float64(), True, coordinate_space="scene_camera_3d", source="raw", description="Right eye 3D gaze direction vector x"),
        _create_field("right_gaze_direction_y", pa.float64(), True, coordinate_space="scene_camera_3d", source="raw", description="Right eye 3D gaze direction vector y"),
        _create_field("right_gaze_direction_z", pa.float64(), True, coordinate_space="scene_camera_3d", source="raw", description="Right eye 3D gaze direction vector z"),
        _create_field("combined_gaze_valid", pa.bool_(), False, source="raw", description="Combined 3D gaze validity"),
        _create_field("combined_gaze_point_x_mm", pa.float64(), True, unit="mm", coordinate_space="scene_camera_3d", source="raw", description="Combined 3D gaze point x in mm"),
        _create_field("combined_gaze_point_y_mm", pa.float64(), True, unit="mm", coordinate_space="scene_camera_3d", source="raw", description="Combined 3D gaze point y in mm"),
        _create_field("combined_gaze_point_z_mm", pa.float64(), True, unit="mm", coordinate_space="scene_camera_3d", source="raw", description="Combined 3D gaze point z in mm"),
        _create_field("vendor_event_type", dict_type, True, source="vendor_derived", description="Vendor sample-level classification"),
        _create_field("vendor_event_number_raw", pa.int64(), True, source="vendor_derived", description="Raw vendor event sequence count number"),
        _create_field("vendor_timestamp_ms", pa.int64(), True, unit="ms", source="vendor_derived", description="Matched raw vendor timestamp in milliseconds"),
        _create_field("vendor_gaze_valid", pa.bool_(), True, source="vendor_derived", description="Vendor sample gaze validity status"),
        _create_field("vendor_gaze_x_px", pa.float64(), True, unit="px", coordinate_space="scene_camera_raw_pixel", source="vendor_derived", description="Vendor sample gaze position x"),
        _create_field("vendor_gaze_y_px", pa.float64(), True, unit="px", coordinate_space="scene_camera_raw_pixel", source="vendor_derived", description="Vendor sample gaze position y"),
        _create_field("vendor_onset_timestamp_ms", pa.int64(), True, unit="ms", source="vendor_derived", description="Raw vendor event onset timestamp"),
        _create_field("vendor_offset_timestamp_ms", pa.int64(), True, unit="ms", source="vendor_derived", description="Raw vendor event offset timestamp"),
        _create_field("vendor_duration_raw", pa.float64(), True, source="vendor_derived", description="Raw vendor event duration"),
        _create_field("vendor_onset_position_x_px", pa.float64(), True, unit="px", coordinate_space="scene_camera_raw_pixel", source="vendor_derived", description="Vendor event onset position x"),
        _create_field("vendor_onset_position_y_px", pa.float64(), True, unit="px", coordinate_space="scene_camera_raw_pixel", source="vendor_derived", description="Vendor event onset position y"),
        _create_field("vendor_offset_position_x_px", pa.float64(), True, unit="px", coordinate_space="scene_camera_raw_pixel", source="vendor_derived", description="Vendor event offset position x"),
        _create_field("vendor_offset_position_y_px", pa.float64(), True, unit="px", coordinate_space="scene_camera_raw_pixel", source="vendor_derived", description="Vendor event offset position y"),
        _create_field("vendor_amplitude_raw", pa.float64(), True, source="vendor_derived", description="Raw vendor event amplitude"),
        _create_field("vendor_velocity_raw", pa.float64(), True, source="vendor_derived", description="Raw vendor event velocity"),
        _create_field("vendor_flow_velocity_x_raw", pa.float64(), True, source="vendor_derived", description="Raw vendor flow velocity x"),
        _create_field("vendor_flow_velocity_y_raw", pa.float64(), True, source="vendor_derived", description="Raw vendor flow velocity y"),
    ]
    metadata: dict[bytes, bytes] = {
        b"schema_name": b"gaze_samples",
        b"schema_version": GAZE_SCHEMA_VERSION.encode("utf-8"),
        b"time_unit": b"us",
        b"source_time_unit": b"ms",
        b"coordinate_origin": b"top_left",
        b"x_direction": b"right",
        b"y_direction": b"down",
    }
    return pa.schema(fields, metadata=metadata)

def assert_gaze_schema_compatible(schema: pa.Schema) -> None:
    expected = build_gaze_samples_schema()
    if len(schema.names) < len(expected.names):
        raise ValueError(
            f"Schema field count mismatch: expected at least {len(expected.names)}, got {len(schema.names)}"
        )
    for i in range(len(expected.names)):
        name = schema.names[i]
        field = schema.field(i)
        expected_field = expected.field(i)
        if name != expected_field.name:
            raise ValueError(f"Field order mismatch at index {i}: expected '{expected_field.name}', got '{name}'")
        if field.type != expected_field.type:
            raise ValueError(f"Field type mismatch for '{name}': expected {expected_field.type}, got {field.type}")
        if field.nullable != expected_field.nullable:
            raise ValueError(f"Field nullability mismatch for '{name}': expected {expected_field.nullable}, got {field.nullable}")
        
        # Verify field metadata
        if expected_field.metadata:
            if not field.metadata:
                raise ValueError(f"Field metadata missing for '{name}'")
            for meta_key, meta_val in expected_field.metadata.items():
                if meta_key not in field.metadata:
                    raise ValueError(f"Field '{name}' missing metadata key '{meta_key.decode('utf-8')}'")
                if field.metadata[meta_key] != meta_val:
                    raise ValueError(
                        f"Field '{name}' metadata '{meta_key.decode('utf-8')}' mismatch: "
                        f"expected '{meta_val.decode('utf-8')}', got '{field.metadata[meta_key].decode('utf-8')}'"
                    )

    extension_fields = tuple(list(schema)[len(expected.names):])
    if extension_fields:
        metadata = schema.metadata or {}
        if metadata.get(b"adapter_id") != b"ais_class4":
            raise ValueError("Only AIS Class 4 gaze tables may append optional fields")
        if metadata.get(b"ais_blink_policy_version") != AIS_BLINK_POLICY_VERSION.encode("utf-8"):
            raise ValueError("AIS gaze extension is missing its supported blink policy metadata")
        if metadata.get(b"ais_blink_max_sample_gap_ns") != str(AIS_BLINK_MAX_SAMPLE_GAP_NS).encode("ascii"):
            raise ValueError("AIS gaze extension has unsupported blink continuity metadata")
        allowed_extension = build_ais_gaze_extension_fields()
        if len(extension_fields) != len(allowed_extension):
            raise ValueError(
                f"AIS extension field count mismatch: expected {len(allowed_extension)}, got {len(extension_fields)}"
            )
        for actual, allowed in zip(extension_fields, allowed_extension):
            if actual.name != allowed.name:
                raise ValueError(
                    f"Unexpected AIS extension field '{actual.name}'; expected '{allowed.name}'"
                )
            if actual.type != allowed.type or actual.nullable != allowed.nullable:
                raise ValueError(f"AIS extension field '{actual.name}' has an incompatible type or nullability")
            if actual.metadata != allowed.metadata:
                raise ValueError(f"AIS extension field '{actual.name}' has incompatible metadata")

    if not schema.metadata:
        raise ValueError("Missing required schema metadata")
    
    required_metadata = {
        b"schema_name": b"gaze_samples",
        b"schema_version": GAZE_SCHEMA_VERSION.encode("utf-8"),
        b"time_unit": b"us",
        b"source_time_unit": b"ms",
        b"coordinate_origin": b"top_left",
        b"x_direction": b"right",
        b"y_direction": b"down",
    }
    
    for key, expected_val in required_metadata.items():
        if key not in schema.metadata:
            raise ValueError(f"Missing required schema metadata key '{key.decode('utf-8')}'")
        actual_val = schema.metadata[key]
        if actual_val != expected_val:
            raise ValueError(
                f"Schema metadata '{key.decode('utf-8')}' mismatch: expected '{expected_val.decode('utf-8')}', got '{actual_val.decode('utf-8')}'"
            )
