"""Strict AOI Library document decoding and explicit v1/v2 → v3 migration."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from pydantic import ValidationError

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.models import (
    AoiDefinition,
    AoiLibraryEnvelope,
    AoiLibraryMigrationRecord,
)


AOI_LIBRARY_SCHEMA_VERSION = 3
SUPPORTED_ENVELOPE_SCHEMA_VERSIONS = (2, 3)


@dataclass(frozen=True)
class AoiLibraryRead:
    """Decoded library plus source-format facts needed for explicit writes.

    The legacy list is converted to AOI models in memory, applying model
    defaults, but ``schema_version`` remains 1 until a caller explicitly
    writes an envelope. Reading an old library never changes its file.
    """

    aois: tuple[AoiDefinition, ...]
    schema_version: int
    migration_history: tuple[AoiLibraryMigrationRecord, ...] = ()
    exists: bool = True

    @property
    def is_legacy_list(self) -> bool:
        return self.exists and self.schema_version == 1


def empty_library_read() -> AoiLibraryRead:
    return AoiLibraryRead(aois=(), schema_version=AOI_LIBRARY_SCHEMA_VERSION, exists=False)


def decode_aoi_library_payload(payload: Any) -> AoiLibraryRead:
    """Decode supported legacy list or versioned envelope; reject all else."""

    if isinstance(payload, list):
        try:
            aois = tuple(AoiDefinition.model_validate(item) for item in payload)
            _validate_unique_aoi_ids(aois)
        except (ValidationError, TypeError, ValueError) as exc:
            raise HeadGazeError(
                ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                f"AOI library legacy list is invalid: {exc}",
            ) from exc
        return AoiLibraryRead(aois=aois, schema_version=1)

    if not isinstance(payload, dict):
        raise HeadGazeError(
            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
            "AOI library must be a legacy list or a versioned envelope.",
        )
    version = payload.get("schema_version")
    if version not in SUPPORTED_ENVELOPE_SCHEMA_VERSIONS:
        raise HeadGazeError(
            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
            f"Unsupported AOI library schema version: {version!r}.",
        )
    try:
        envelope = AoiLibraryEnvelope.model_validate(payload)
    except (ValidationError, TypeError, ValueError) as exc:
        raise HeadGazeError(
            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
            f"AOI library envelope is invalid: {exc}",
        ) from exc
    return AoiLibraryRead(
        aois=tuple(envelope.aois),
        schema_version=version,
        migration_history=tuple(envelope.migration_history),
    )


def read_aoi_library_file(path: Path) -> AoiLibraryRead:
    """Read a library without creating its directory or rewriting legacy data."""

    if not path.exists():
        return empty_library_read()
    try:
        if path.is_symlink() or not path.is_file():
            raise OSError("AOI library path is not a regular file")
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError) as exc:
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_READABLE,
            f"AOI library cannot be read: {exc}",
        ) from exc
    return decode_aoi_library_payload(payload)


def encode_aoi_library_envelope(
    aois: Iterable[AoiDefinition], previous: AoiLibraryRead
) -> dict[str, Any]:
    """Build the only writable format and record a legacy migration once."""

    materialized = tuple(aois)
    _validate_unique_aoi_ids(materialized)
    history = list(previous.migration_history)
    if previous.is_legacy_list:
        history.append(
            AoiLibraryMigrationRecord(
                from_schema_version=1,
                to_schema_version=AOI_LIBRARY_SCHEMA_VERSION,
                migration_id="legacy-list-to-envelope-v3",
                migrated_at_utc=datetime.now(timezone.utc).isoformat(),
            )
        )
    elif previous.schema_version == 2:
        history.append(
            AoiLibraryMigrationRecord(
                from_schema_version=2,
                to_schema_version=AOI_LIBRARY_SCHEMA_VERSION,
                migration_id="envelope-v2-to-envelope-v3",
                migrated_at_utc=datetime.now(timezone.utc).isoformat(),
            )
        )
    envelope = AoiLibraryEnvelope(
        schema_version=AOI_LIBRARY_SCHEMA_VERSION,
        migration_history=history,
        aois=list(materialized),
    )
    return envelope.model_dump(mode="json")


def encode_aoi_library_dicts(
    aois: Iterable[dict[str, Any]], previous: AoiLibraryRead
) -> dict[str, Any]:
    """Validate and encode dictionaries after a source-scoped metadata edit."""

    try:
        validated = tuple(AoiDefinition.model_validate(item) for item in aois)
    except (ValidationError, TypeError, ValueError) as exc:
        raise HeadGazeError(
            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
            f"AOI library update is invalid: {exc}",
        ) from exc
    return encode_aoi_library_envelope(validated, previous)


def _validate_unique_aoi_ids(aois: Iterable[AoiDefinition]) -> None:
    identifiers = [item.aoi_id for item in aois]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("AOI library contains duplicate AOI ids")
