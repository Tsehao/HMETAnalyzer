"""Integrity-checked readers for immutable V3 Review artifacts.

Weighted V3 records its artifact index using the concrete filenames as keys
(for example ``fixation_attributions.csv``).  Older test workspaces used
logical aliases without extensions, so this module accepts both forms while
keeping path containment and SHA-256 validation at one boundary.
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Mapping


class V3ReviewArtifactError(ValueError):
    """Raised when a V3 Review artifact is missing or fails integrity checks."""


_ARTIFACT_ALIASES: dict[str, frozenset[str]] = {
    "fixation_attributions.csv": frozenset(
        {"fixation_attributions.csv", "fixation_attributions", "attributions.csv", "attributions"}
    ),
    "fixation_aoi_matches.csv": frozenset(
        {"fixation_aoi_matches.csv", "fixation_aoi_matches", "matches_csv", "matches.csv", "matches"}
    ),
}


def read_v3_artifact_index(
    run_dir: Path,
    *,
    expected_run_id: str | None = None,
) -> tuple[dict[str, object], str]:
    """Load a run-local V3 index and return its payload and content digest."""

    run_root = Path(run_dir).resolve()
    index_path = run_root / "artifact_index.json"
    if index_path.is_symlink() or not index_path.is_file():
        raise V3ReviewArtifactError("V3 artifact index is missing or is a symlink")
    try:
        raw = index_path.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise V3ReviewArtifactError("V3 artifact index is unreadable") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("artifacts"), dict):
        raise V3ReviewArtifactError("V3 artifact index has an invalid schema")
    if expected_run_id:
        indexed_run_id = str(payload.get("run_id") or "").strip()
        if indexed_run_id != str(expected_run_id).strip():
            raise V3ReviewArtifactError("V3 artifact index belongs to a different run")
    return payload, hashlib.sha256(raw).hexdigest()


def resolve_v3_indexed_artifact(
    run_dir: Path,
    artifact_name: str,
    *,
    index_payload: Mapping[str, object] | None = None,
    expected_run_id: str | None = None,
) -> Path:
    """Resolve and hash-check a named V3 artifact beneath its run directory."""

    resolved, expected_sha256 = locate_v3_indexed_artifact(
        run_dir,
        artifact_name,
        index_payload=index_payload,
        expected_run_id=expected_run_id,
    )
    verify_v3_artifact_digest(resolved, expected_sha256)
    return resolved


def locate_v3_indexed_artifact(
    run_dir: Path,
    artifact_name: str,
    *,
    index_payload: Mapping[str, object] | None = None,
    expected_run_id: str | None = None,
) -> tuple[Path, str]:
    """Resolve a named V3 artifact and its indexed SHA-256 without hashing the file.

    Performs every structural check (index schema, run identity, alias match,
    path shape, symlinks, containment).  Callers that cache by file identity
    use this to find the file, then ``verify_v3_artifact_digest`` before
    trusting its bytes.
    """

    run_root = Path(run_dir).resolve()
    if index_payload is None:
        index_payload, _ = read_v3_artifact_index(
            run_root,
            expected_run_id=expected_run_id,
        )
    elif expected_run_id:
        indexed_run_id = str(index_payload.get("run_id") or "").strip()
        if indexed_run_id != str(expected_run_id).strip():
            raise V3ReviewArtifactError("V3 artifact index belongs to a different run")

    artifacts = index_payload.get("artifacts")
    if not isinstance(artifacts, Mapping):
        raise V3ReviewArtifactError("V3 artifact index has an invalid artifacts table")
    expected_names = _ARTIFACT_ALIASES.get(
        Path(artifact_name).name,
        frozenset({Path(artifact_name).name, Path(artifact_name).stem}),
    )
    matches = [
        (str(key), value)
        for key, value in artifacts.items()
        if str(key).replace("\\", "/").rsplit("/", 1)[-1].casefold()
        in {name.casefold() for name in expected_names}
    ]
    if len(matches) != 1:
        raise V3ReviewArtifactError(
            f"V3 artifact index does not identify exactly one {Path(artifact_name).name}"
        )
    _key, entry = matches[0]
    if not isinstance(entry, Mapping):
        raise V3ReviewArtifactError("V3 artifact index entry is invalid")

    relative = Path(str(entry.get("path") or ""))
    expected_sha256 = str(entry.get("sha256") or "").strip().casefold()
    if (
        not relative.parts
        or relative.is_absolute()
        or any(part in {".", ".."} for part in relative.parts)
        or len(expected_sha256) != 64
        or any(character not in "0123456789abcdef" for character in expected_sha256)
    ):
        raise V3ReviewArtifactError("V3 artifact index path or SHA-256 is invalid")
    candidate = run_root
    for part in relative.parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise V3ReviewArtifactError("V3 artifact path contains a symlink")
    if not candidate.is_file():
        raise V3ReviewArtifactError("V3 indexed artifact is missing")
    try:
        resolved = candidate.resolve()
        resolved.relative_to(run_root)
    except (OSError, ValueError) as error:
        raise V3ReviewArtifactError("V3 indexed artifact is outside its run directory") from error
    return resolved, expected_sha256


def verify_v3_artifact_digest(resolved: Path, expected_sha256: str) -> None:
    """Hash a located V3 artifact and require it to match the index digest."""

    try:
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
    except (OSError, ValueError) as error:
        raise V3ReviewArtifactError("V3 indexed artifact is outside its run directory") from error
    if digest != expected_sha256:
        raise V3ReviewArtifactError("V3 indexed artifact SHA-256 does not match")


def read_v3_indexed_csv(
    run_dir: Path,
    artifact_name: str,
    *,
    index_payload: Mapping[str, object] | None = None,
    expected_run_id: str | None = None,
) -> list[dict[str, str]]:
    """Read a CSV only after the V3 artifact index and file digest validate."""

    path = resolve_v3_indexed_artifact(
        run_dir,
        artifact_name,
        index_payload=index_payload,
        expected_run_id=expected_run_id,
    )
    return read_v3_csv_file(path)


def read_v3_csv_file(path: Path) -> list[dict[str, str]]:
    """Parse a located V3 CSV (no integrity checks; callers verify first)."""

    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle)]
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise V3ReviewArtifactError("V3 indexed CSV is unreadable") from error


def read_v3_verified_csv(resolved: Path, expected_sha256: str) -> list[dict[str, str]]:
    """Digest-check a located V3 CSV and parse it."""

    verify_v3_artifact_digest(resolved, expected_sha256)
    return read_v3_csv_file(resolved)
