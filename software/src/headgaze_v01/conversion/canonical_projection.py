from __future__ import annotations

import csv
import os
import shutil
from pathlib import Path
from typing import Callable

from headgaze_v01.adapters.base import CanonicalFileProjection, ConversionPlan
from headgaze_v01.application.relative_media import create_relative_symlink, is_video_media
from headgaze_v01.conversion.mindlink_staging import stage_mindlink_canonical_files

_TIME_UNIT_TO_MS: dict[str, int] = {
    "ns": 1_000_000,
    "us": 1_000,
    "ms": 1,
}


def _stage_verbatim_alias(source: Path, target: Path) -> None:
    """Hardlink when possible, copy otherwise; never touch the original."""
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def _stage_column_mapped_csv(
    source: Path,
    target: Path,
    projection: CanonicalFileProjection,
) -> None:
    with open(source, "r", encoding="utf-8", newline="") as src_file:
        reader = csv.DictReader(src_file)
        if reader.fieldnames is None:
            raise ValueError(f"Projection source '{source}' has no header row")
        header_set = set(reader.fieldnames)
        for col_map in projection.column_maps:
            if col_map.source_column not in header_set:
                raise ValueError(
                    f"Projection source '{source}' is missing column "
                    f"'{col_map.source_column}'"
                )

        tmp_target = target.with_name(target.name + ".tmp")
        with open(tmp_target, "w", encoding="utf-8", newline="") as dst_file:
            writer = csv.writer(dst_file)
            writer.writerow([cm.canonical_column for cm in projection.column_maps])
            for row in reader:
                out_row: list[str] = []
                for col_map in projection.column_maps:
                    raw = row.get(col_map.source_column)
                    if raw is None or raw == "":
                        out_row.append("")
                        continue
                    scale = _TIME_UNIT_TO_MS.get(col_map.time_unit or "ms")
                    if scale == 1:
                        out_row.append(raw)
                    else:
                        out_row.append(str(int(float(raw)) // scale))
                writer.writerow(out_row)
        tmp_target.replace(target)


def apply_canonical_projections(
    plan: ConversionPlan,
    source_dir: Path,
    *,
    relative_media: bool = False,
    media_alias_callback: Callable[[Path, Path], None] | None = None,
) -> list[str]:
    """Stage canonical project files declared by the adapter's plan.

    Runs inside the import staging package after the verbatim source copy,
    so original device exports are never modified.  Returns human-readable
    warnings; a failed required projection raises.
    """
    warnings: list[str] = []
    if plan.adapter_id == "mindlink":
        warnings.extend(stage_mindlink_canonical_files(source_dir))
    for projection in plan.canonical_projections:
        source = source_dir / projection.source_file
        target = source_dir / projection.canonical_name
        if target.exists():
            warnings.append(
                f"CANONICAL_PROJECTION_SKIPPED: '{projection.canonical_name}' "
                "already exists in the source directory."
            )
            continue
        if not source.exists():
            if relative_media and is_video_media(source):
                raise FileNotFoundError(
                    f"Required media source '{projection.source_file}' is missing."
                )
            warnings.append(
                f"CANONICAL_PROJECTION_MISSING_SOURCE: projection source "
                f"'{projection.source_file}' for '{projection.canonical_name}' "
                "was not found."
            )
            continue
        try:
            if projection.column_maps:
                _stage_column_mapped_csv(source, target, projection)
            elif relative_media and is_video_media(source):
                create_relative_symlink(source.resolve(strict=True), target)
                if media_alias_callback is not None:
                    media_alias_callback(source, target)
            else:
                _stage_verbatim_alias(source, target)
        except Exception as e:
            if relative_media and is_video_media(source):
                raise RuntimeError(
                    f"Required relative media alias '{projection.canonical_name}' "
                    f"could not be linked from '{projection.source_file}': {e}"
                ) from e
            warnings.append(
                f"CANONICAL_PROJECTION_FAILED: '{projection.canonical_name}' "
                f"could not be staged from '{projection.source_file}': {e}"
            )
    return warnings
