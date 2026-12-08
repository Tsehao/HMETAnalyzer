"""Device adapter generated from one saved custom import rule.

The rule supplies file patterns and column names. This adapter locates the
files, checks the named columns, and stages the two canonical CSV files that
the shared converter reads. It is never registered on import: the custom
import store syncs saved rules into the global registry.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from headgaze_v01.adapters.base import (
    AdapterDescriptor,
    AdapterFileInspection,
    AdapterInspection,
    AdapterIssue,
    AdapterMatch,
    AdapterQuickInspection,
    CanonicalFileProjection,
    ColumnMappingSpec,
    ConversionPlan,
    DeviceAdapter,
    AdapterError,
)
from headgaze_v01.adapters.sol_glasses_mapping import GAZE_COLUMN_SPECS
from headgaze_v01.application.custom_import.errors import CustomImportError
from headgaze_v01.application.custom_import.readers import iter_records
from headgaze_v01.application.custom_import.rule import CustomImportRule, FilePattern
from headgaze_v01.application.custom_import.staging import (
    CANONICAL_FRAMES_FILE,
    CANONICAL_GAZE_FILE,
    GAZE_HEADER,
)
from headgaze_v01.application.custom_import.staging import (
    stage_canonical_files as _stage_rule_files,
)
from headgaze_v01.infrastructure.csv_reader import count_csv_rows
from headgaze_v01.infrastructure.media_probe import FrameCountPolicy, probe_media_file

CUSTOM_ADAPTER_PREFIX = "custom_"
CUSTOM_CONFIDENCE = 0.4
CANONICAL_SCENE_FILE = "sceneview.mp4"
UNOFFICIAL_CODE = "CUSTOM_IMPORT_UNOFFICIAL"

_GENERATED_NAMES = frozenset({CANONICAL_GAZE_FILE, CANONICAL_FRAMES_FILE})
_ROLES = ("gaze", "scene_video", "frames")


@dataclass(frozen=True)
class _Located:
    """Result of matching the rule's required patterns against one folder."""

    files: dict[str, str]  # role -> relative posix path of the single match
    missing: tuple[str, ...]  # patterns with no match
    ambiguous: tuple[tuple[str, tuple[str, ...]], ...]  # (pattern, first matches)

    @property
    def complete(self) -> bool:
        return not self.missing and not self.ambiguous


def _glob_inside(folder: Path, pattern: str) -> list[str]:
    """Relative posix paths of files matching ``pattern``, generated files excluded."""
    names: list[str] = []
    for path in folder.glob(pattern):
        if not path.is_file() or path.name in _GENERATED_NAMES:
            continue
        names.append(path.relative_to(folder).as_posix())
    return sorted(names)


class CustomSpecAdapter(DeviceAdapter):
    """DeviceAdapter for one custom rule (``custom_xxxxxxxx``)."""

    def __init__(self, rule: CustomImportRule) -> None:
        self._rule = rule
        self._descriptor = AdapterDescriptor(
            adapter_id=rule.adapter_id,
            adapter_version=f"custom-{rule.rule_version}",
            display_name=rule.display_name,
            vendor_name=rule.vendor_name,
        )

    @property
    def descriptor(self) -> AdapterDescriptor:
        return self._descriptor

    @property
    def rule(self) -> CustomImportRule:
        return self._rule

    # ----- file location and column checks -------------------------------

    def _required_patterns(self) -> list[tuple[str, FilePattern]]:
        rule = self._rule
        patterns: list[tuple[str, FilePattern]] = [
            ("gaze", rule.gaze_file),
            ("scene_video", rule.scene_video),
        ]
        if rule.frame_times.kind == "file" and rule.frame_times.file is not None:
            patterns.append(("frames", rule.frame_times.file))
        return patterns

    def _locate(self, folder: Path) -> _Located:
        files: dict[str, str] = {}
        missing: list[str] = []
        ambiguous: list[tuple[str, tuple[str, ...]]] = []
        for role, file_pattern in self._required_patterns():
            matches = _glob_inside(folder, file_pattern.pattern)
            if not matches:
                missing.append(file_pattern.pattern)
            elif len(matches) > 1:
                ambiguous.append((file_pattern.pattern, tuple(matches[:10])))
            else:
                files[role] = matches[0]
        return _Located(files=files, missing=tuple(missing), ambiguous=tuple(ambiguous))

    def _column_requirements(self) -> list[tuple[str, FilePattern, tuple[str, ...]]]:
        rule = self._rule
        mapping = rule.mappings
        gaze_columns = {mapping.timestamp.source, mapping.gaze.x, mapping.gaze.y}
        if mapping.validity.source is not None:
            gaze_columns.add(mapping.validity.source)
        if mapping.left_pupil is not None:
            gaze_columns.add(mapping.left_pupil.source)
        if mapping.right_pupil is not None:
            gaze_columns.add(mapping.right_pupil.source)
        requirements = [("gaze", rule.gaze_file, tuple(sorted(gaze_columns)))]
        if rule.frame_times.kind == "file" and rule.frame_times.file is not None:
            assert rule.frame_times.timestamp is not None
            requirements.append(
                (
                    "frames",
                    rule.frame_times.file,
                    (rule.frame_times.timestamp.source,),
                )
            )
        return requirements

    def _check_columns(self, folder: Path, located: _Located) -> list[AdapterIssue]:
        issues: list[AdapterIssue] = []
        for role, file_pattern, columns in self._column_requirements():
            rel = located.files.get(role)
            if rel is None or file_pattern.reader is None:
                continue
            try:
                first = next(iter_records(folder / rel, file_pattern.reader, max_records=1), None)
            except CustomImportError as error:
                issues.append(
                    AdapterIssue(
                        code="CUSTOM_FILE_UNREADABLE",
                        severity="error",
                        message=error.message,
                        params={"file": rel},
                    )
                )
                continue
            if first is None:
                continue  # empty file: staging reports the zero-row case
            for column in columns:
                if column not in first:
                    issues.append(
                        AdapterIssue(
                            code="CUSTOM_COLUMN_MISSING",
                            severity="error",
                            message=f"'{rel}' has no column '{column}' named by the rule",
                            params={"file": rel, "column": column},
                        )
                    )
        return issues

    def _evaluate(self, folder: Path) -> tuple[_Located, list[AdapterIssue]]:
        located = self._locate(folder)
        issues: list[AdapterIssue] = []
        for pattern in located.missing:
            issues.append(
                AdapterIssue(
                    code="CUSTOM_FILE_MISSING",
                    severity="error",
                    message=f"No file matches '{pattern}'",
                    params={"pattern": pattern},
                )
            )
        for pattern, matches in located.ambiguous:
            issues.append(
                AdapterIssue(
                    code="CUSTOM_FILE_AMBIGUOUS",
                    severity="error",
                    message=f"'{pattern}' matches {len(matches)} files",
                    params={"pattern": pattern},
                )
            )
        if not issues:
            issues.extend(self._check_columns(folder, located))
        return located, issues

    def _unofficial_warning(self) -> AdapterIssue:
        return AdapterIssue(
            code=UNOFFICIAL_CODE,
            severity="warning",
            message=(
                f"'{self._rule.display_name}' is a custom import rule, not an officially "
                "supported device. Check the converted gaze and frame times before analysis."
            ),
            params={"vendor": self._rule.vendor_name},
        )

    # ----- DeviceAdapter protocol ----------------------------------------

    def detect(self, source_dir: Path) -> AdapterMatch:
        located, issues = self._evaluate(source_dir)
        matched_files = tuple(sorted(located.files.values()))
        if issues:
            first = issues[0]
            return AdapterMatch(
                matched=False,
                confidence=0.0,
                reason=f"{first.code}: {first.message}",
                matched_files=matched_files,
            )
        return AdapterMatch(
            matched=True,
            confidence=CUSTOM_CONFIDENCE,
            reason=f"Matched custom rule {self._rule.adapter_id} ({self._rule.display_name})",
            matched_files=matched_files,
        )

    def inspect(self, source_dir: Path) -> AdapterInspection:
        located, issues = self._evaluate(source_dir)
        blocking = tuple(issue for issue in issues if issue.severity == "error")

        file_inspections: list[AdapterFileInspection] = []
        for role in _ROLES:
            rel = located.files.get(role)
            if rel is not None:
                path = source_dir / rel
                file_inspections.append(
                    AdapterFileInspection(
                        relative_path=rel,
                        size_bytes=path.stat().st_size,
                        exists=True,
                        file_kind="required",
                    )
                )
        for pattern in located.missing:
            file_inspections.append(
                AdapterFileInspection(
                    relative_path=pattern, size_bytes=0, exists=False, file_kind="required"
                )
            )

        gaze_rows: int | None = None
        gaze_rel = located.files.get("gaze")
        if gaze_rel is not None and not blocking and self._rule.gaze_file.reader is not None:
            if self._rule.gaze_file.reader.format == "csv":
                try:
                    gaze_rows = count_csv_rows(source_dir / gaze_rel)
                except Exception:  # noqa: BLE001 - row count is advisory only
                    gaze_rows = None

        scene_duration: float | None = None
        scene_width: int | None = None
        scene_height: int | None = None
        scene_rel = located.files.get("scene_video")
        if scene_rel is not None:
            media = probe_media_file(
                source_dir / scene_rel,
                frame_count_policy=FrameCountPolicy.METADATA_ONLY,
            )
            scene_duration = media.duration_s
            scene_width = media.width
            scene_height = media.height

        return AdapterInspection(
            adapter_id=self._rule.adapter_id,
            adapter_version=self._descriptor.adapter_version,
            matched=not issues,
            confidence=CUSTOM_CONFIDENCE if not issues else 0.0,
            files=tuple(file_inspections),
            gaze_rows_estimated=gaze_rows,
            scene_duration_s=scene_duration,
            scene_width=scene_width,
            scene_height=scene_height,
            blocking_issues=blocking,
            warnings=(self._unofficial_warning(),),
            ignored_pii_fields=(),
        )

    def quick_inspect_files(self, source_dir: Path) -> AdapterQuickInspection:
        """Side-effect-free inventory: names are matched, no file is opened."""
        source = source_dir.resolve()
        located = self._locate(source)
        required_found = tuple(located.files[role] for role in _ROLES if role in located.files)
        required_missing = tuple(located.missing) + tuple(p for p, _ in located.ambiguous)

        optional_found: list[str] = []
        optional_missing: list[str] = []
        for pattern in self._rule.optional_files:
            matches = _glob_inside(source, pattern)
            if matches:
                optional_found.extend(m for m in matches if m not in optional_found)
            else:
                optional_missing.append(pattern)

        unreadable = tuple(
            name
            for name in (*required_found, *optional_found)
            if not os.access(source / name, os.R_OK)
        )
        blocked = bool(required_missing) or any(name in required_found for name in unreadable)
        return AdapterQuickInspection(
            adapter_id=self._rule.adapter_id,
            required_found=required_found,
            required_missing=required_missing,
            optional_found=tuple(optional_found),
            optional_missing=tuple(optional_missing),
            unreadable_files=unreadable,
            import_eligible=not blocked,
            has_warnings=True,  # custom imports always carry the unofficial notice
        )

    def build_conversion_plan(self, package_source_dir: Path) -> ConversionPlan:
        located = self._locate(package_source_dir)
        if located.missing:
            raise AdapterError(
                "CUSTOM_FILE_MISSING",
                f"No file matches '{located.missing[0]}'",
            )
        if located.ambiguous:
            raise AdapterError(
                "CUSTOM_FILE_AMBIGUOUS",
                f"'{located.ambiguous[0][0]}' matches several files",
            )

        canonical_columns = set(GAZE_HEADER)
        column_specs = tuple(
            ColumnMappingSpec(
                source_column=spec.source_name,
                internal_name=spec.internal_name,
                target_type="dictionary" if spec.internal_name == "coordinate_space" else "float64",
                required=spec.required,
            )
            for spec in GAZE_COLUMN_SPECS
            if spec.source_name in canonical_columns
        )

        scene_rel = located.files["scene_video"]
        projections: tuple[CanonicalFileProjection, ...] = ()
        if scene_rel != CANONICAL_SCENE_FILE:
            # The import reads the scene size and the viewer plays
            # sceneview.mp4, so the custom video is aliased under that name.
            projections = (
                CanonicalFileProjection(canonical_name=CANONICAL_SCENE_FILE, source_file=scene_rel),
            )

        return ConversionPlan(
            adapter_id=self._rule.adapter_id,
            adapter_version=self._descriptor.adapter_version,
            gaze_source_file=CANONICAL_GAZE_FILE,
            video_timestamp_file=CANONICAL_FRAMES_FILE,
            column_mappings=column_specs,
            scene_width=None,
            scene_height=None,
            scene_video_file=scene_rel,
            record_info_file=None,
            canonical_projections=projections,
        )

    def stage_canonical_files(self, staging_source_dir: Path) -> list[str]:
        """Write the canonical gaze and frame CSVs into the staging folder.

        Returns human-readable import warnings. Failures raise AdapterError
        with a ``CUSTOM_*`` code.
        """
        located = self._locate(staging_source_dir)
        if not located.complete:
            raise AdapterError("CUSTOM_FILE_MISSING", "Required custom import files are not complete")

        scene_path = staging_source_dir / located.files["scene_video"]
        media = probe_media_file(scene_path, frame_count_policy=FrameCountPolicy.METADATA_ONLY)
        if media.width is None or media.height is None:
            raise AdapterError(
                "CUSTOM_SCENE_UNREADABLE",
                f"Scene video dimensions of '{located.files['scene_video']}' could not be probed",
            )

        try:
            result = _stage_rule_files(
                self._rule,
                staging_source_dir,
                scene_width=int(media.width),
                scene_height=int(media.height),
                out_dir=staging_source_dir,
            )
        except CustomImportError as error:
            raise AdapterError(f"CUSTOM_{error.code.upper()}", error.message) from error

        warnings = [
            f"{UNOFFICIAL_CODE}: '{self._rule.display_name}' is a custom import rule; "
            "check the converted gaze and frame times."
        ]
        if result.gaze_rows_skipped:
            warnings.append(
                f"CUSTOM_GAZE_ROWS_SKIPPED: {result.gaze_rows_skipped} gaze row(s) had no "
                "usable timestamp and were not imported."
            )
        return warnings
