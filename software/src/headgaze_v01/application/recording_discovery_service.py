"""Bounded, read-only discovery of importable recording directories."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from headgaze_v01.adapters.base import AdapterError, DeviceAdapter
from headgaze_v01.adapters.registry import AdapterRegistry, get_global_registry
from headgaze_v01.api.contracts import (
    DiscoverImportRecordingsRequest,
    DiscoverImportRecordingsResponse,
    ImportRecordingCandidateDTO,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError


@dataclass(frozen=True)
class _Inspection:
    path: Path
    adapter: DeviceAdapter
    required_found: tuple[str, ...]
    required_missing: tuple[str, ...]
    optional_found: tuple[str, ...]
    optional_missing: tuple[str, ...]
    unreadable_files: tuple[str, ...]
    import_eligible: bool
    warnings: tuple[str, ...]
    fingerprint: str


class RecordingDiscoveryService:
    """Find deepest eligible leaves under a user-selected root.

    The scanner never follows directory or file symlinks, never writes to the
    selected tree, and stops at explicit depth/directory/candidate limits.
    """

    def __init__(
        self,
        registry: AdapterRegistry | None = None,
    ) -> None:
        self._registry = registry or get_global_registry()

    def discover(
        self,
        request: DiscoverImportRecordingsRequest,
    ) -> DiscoverImportRecordingsResponse:
        root = self._validate_root(request.selection_root)
        warnings: list[str] = []
        inspections: dict[Path, _Inspection] = {}
        visited_directories = 0
        queue: list[tuple[Path, int]] = [(root, 0)]

        while queue:
            directory, depth = queue.pop(0)
            visited_directories += 1
            if visited_directories > request.max_directories:
                warnings.append(
                    f"Discovery stopped after {request.max_directories} directories."
                )
                break

            if directory.is_symlink():
                warnings.append(f"Skipped symbolic-link directory: {directory.name}")
                continue

            inspection = self._inspect_directory(directory, request.adapter_id)
            if inspection is not None:
                inspections[directory] = inspection

            if depth >= request.max_depth:
                continue
            try:
                children = sorted(directory.iterdir(), key=lambda path: path.name.casefold())
            except OSError as error:
                warnings.append(f"Could not inspect '{directory}': {error}")
                continue
            for child in children:
                if child.name.startswith("."):
                    continue
                if child.is_symlink():
                    warnings.append(f"Skipped symbolic-link entry: {child}")
                    continue
                try:
                    is_directory = child.is_dir()
                except OSError:
                    is_directory = False
                if is_directory:
                    queue.append((child, depth + 1))

        eligible_paths = {
            path for path, inspection in inspections.items() if inspection.import_eligible
        }
        # A parent is not a candidate when a deeper eligible recording exists.
        # This gives sol_data/sub97 precedence over sol_data while retaining a
        # source root when it is the only eligible directory.
        leaf_paths = tuple(
            sorted(
                (
                    path
                    for path in eligible_paths
                    if not any(path != other and path in other.parents for other in eligible_paths)
                ),
                key=lambda path: path.relative_to(root).as_posix(),
            )
        )
        if len(leaf_paths) > request.max_candidates:
            warnings.append(
                f"Discovery found {len(leaf_paths)} candidates; returning the first "
                f"{request.max_candidates} in stable path order."
            )
            leaf_paths = leaf_paths[: request.max_candidates]

        candidates = [self._candidate_dto(inspections[path]) for path in leaf_paths]
        return DiscoverImportRecordingsResponse(
            selection_root=str(root),
            candidates=candidates,
            warnings=warnings,
        )

    @staticmethod
    def _validate_root(selection_root: str) -> Path:
        raw = Path(str(selection_root or "")).expanduser()
        if not raw.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Discovery root does not exist: '{raw}'.",
            )
        if raw.is_symlink():
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Discovery root must not be a symbolic link.",
            )
        try:
            root = raw.resolve(strict=True)
        except OSError as error:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"Discovery root is not readable: '{raw}': {error}",
            ) from error
        if not root.is_dir():
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Discovery root is not a directory: '{root}'.",
            )
        return root

    def _inspect_directory(
        self,
        directory: Path,
        adapter_id: str | None,
    ) -> _Inspection | None:
        adapter: DeviceAdapter | None = None
        try:
            if adapter_id:
                adapter = self._registry.get(adapter_id)
            else:
                adapter, _match = self._registry.detect(directory)
        except AdapterError as error:
            # A directory that does not match a known adapter is ordinary
            # discovery noise, not an error.  An explicit unknown adapter is
            # surfaced as a structured error instead.
            if adapter_id:
                raise HeadGazeError(
                    ErrorCode.ADAPTER_NOT_RECOGNIZED,
                    f"Unsupported adapter_id: '{adapter_id}'.",
                ) from error
            return None
        except Exception:
            return None

        try:
            result = adapter.quick_inspect_files(directory)
        except OSError:
            return None
        except Exception:
            return None

        warnings: list[str] = []
        if result.optional_missing:
            warnings.append(
                "Optional files missing: " + ", ".join(sorted(result.optional_missing))
            )
        if result.unreadable_files:
            warnings.append(
                "Unreadable files: " + ", ".join(sorted(result.unreadable_files))
            )
        try:
            direct_symlinks = sorted(
                child.name for child in directory.iterdir() if child.is_symlink()
            )
        except OSError:
            direct_symlinks = []
        if direct_symlinks:
            warnings.append("Symbolic-link entries skipped: " + ", ".join(direct_symlinks))

        fingerprint = self._fingerprint(directory, result.required_found, result.optional_found)
        return _Inspection(
            path=directory,
            adapter=adapter,
            required_found=tuple(result.required_found),
            required_missing=tuple(result.required_missing),
            optional_found=tuple(result.optional_found),
            optional_missing=tuple(result.optional_missing),
            unreadable_files=tuple(result.unreadable_files),
            import_eligible=bool(result.import_eligible),
            warnings=tuple(warnings),
            fingerprint=fingerprint,
        )

    @staticmethod
    def _fingerprint(
        directory: Path,
        required_found: tuple[str, ...] | list[str],
        optional_found: tuple[str, ...] | list[str],
    ) -> str:
        parts: list[str] = []
        for name in sorted((*required_found, *optional_found)):
            path = directory / name
            try:
                stat = path.lstat()
            except OSError:
                continue
            if not path.is_file() or path.is_symlink():
                continue
            parts.append(f"{name}:{stat.st_size}:{stat.st_mtime_ns}")
        return hashlib.sha256(";".join(parts).encode("utf-8")).hexdigest()

    @staticmethod
    def _candidate_dto(inspection: _Inspection) -> ImportRecordingCandidateDTO:
        adapter = inspection.adapter
        return ImportRecordingCandidateDTO(
            candidate_id=f"candidate_{inspection.fingerprint[:24]}",
            source_dir=str(inspection.path),
            display_name=inspection.path.name,
            adapter_id=adapter.descriptor.adapter_id,
            adapter_version=adapter.descriptor.adapter_version,
            required_found=list(inspection.required_found),
            required_missing=list(inspection.required_missing),
            optional_found=list(inspection.optional_found),
            optional_missing=list(inspection.optional_missing),
            unreadable_files=list(inspection.unreadable_files),
            warnings=list(inspection.warnings),
            import_eligible=inspection.import_eligible,
            fingerprint=inspection.fingerprint,
        )
