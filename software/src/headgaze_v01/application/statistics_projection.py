"""Shared recording-wide projection for the Statistics page (P4).

Preview and CSV export must describe the *same* table: one row per recording
(participant + recording identity), one column per condition × metric, and the
same stable variable codes.  Keeping that transformation in one place is what
prevents the preview from showing a shape the export will never produce.

The column set is built from the *request* (selected metrics, pinned design,
explicit AOI scope), never from which observations happened to be present, so
adding a recording or losing a section changes values, not the schema.

Nothing here reads files, Qt or global state; callers pass already-normalised
canonical cell rows.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict

from headgaze_v01.application.dataset_compiler import DatasetCompiler
from headgaze_v01.api.errors import ErrorCode, HeadGazeError

REPRESENTATION_RECORDING_WIDE = "recording_wide"
_MISSING_AOI_TOKENS = {"", "UNMAPPED", "N/A", "NA"}


class ProjectionColumn(BaseModel):
    """One canonical output column with the identity behind its code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    label: str = ""
    kind: str = "metric"  # "identity" | "metric"
    metric_id: str = ""
    unit: str = ""
    condition_id: str = ""
    factor_levels: tuple[tuple[str, str], ...] = ()
    aoi_id: str = ""


class RecordingWideProjection(BaseModel):
    """A paginated recording-wide table plus its column contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    representation: str = REPRESENTATION_RECORDING_WIDE
    identity_fields: tuple[str, ...] = ()
    columns: tuple[ProjectionColumn, ...] = ()
    rows: tuple[dict[str, Any], ...] = ()
    total_rows: int = 0
    offset: int = 0
    limit: int = 0
    has_more: bool = False
    fingerprint: str = ""
    truncated: bool = False
    reason: str = ""

    def fieldnames(self) -> list[str]:
        return [column.code for column in self.columns]

def safe_variable_token(value: Any) -> str:
    token = re.sub(r"[^A-Za-z0-9_]+", "_", str(value or "")).strip("_")
    return token or "level"


def safe_variable_name(value: Any) -> str:
    name = safe_variable_token(value)
    if name[0].isdigit():
        name = f"v_{name}"
    # Keep a conservative SPSS-compatible maximum while retaining a
    # deterministic suffix for long condition names.
    return name[:64]


def factor_level_variable_token(column: str, value: Any, factor: Any) -> str:
    """Collision-safe wide token for one factor level.

    Display names are not identifiers: non-ASCII labels collapse to the same
    ASCII fallback.  Resolve the displayed value back to the immutable level ID
    and prefix it with the stable factor ID; the digest is only a last resort
    for hand-built rows carrying an unknown value.
    """

    factor_id = str(getattr(factor, "factor_id", "") or column).strip()
    factor_token = safe_variable_token(factor_id)
    value_text = str(value or "").strip()
    level_id = ""
    for level in tuple(getattr(factor, "levels", ()) or ()):
        level_id_text = str(getattr(level, "level_id", "") or "").strip()
        display_text = str(getattr(level, "display_name", "") or "").strip()
        prefixed_text = (
            str(DatasetCompiler._factor_level_value(factor, level_id_text) or "").strip()
            if factor is not None and level_id_text
            else ""
        )
        if value_text and value_text in {level_id_text, display_text, prefixed_text}:
            level_id = level_id_text
            break
    if not level_id:
        digest = hashlib.sha1(value_text.encode("utf-8")).hexdigest()[:8]
        level_id = f"value_{digest}" if value_text else "level_unknown"
    return f"{factor_token}_{safe_variable_token(level_id)}"


def allocate_variable_codes(requests: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Allocate stable, SPSS-safe variable codes for ordered requests.

    ``requests`` is an ordered sequence of ``(key, desired_name)`` pairs.  Codes
    are ASCII-letter-initial, at most 64 bytes, and deterministic: the first key
    keeps the sanitised name and later collisions get a numeric suffix in
    first-seen order.
    """

    codes: dict[str, str] = {}
    used: set[str] = set()
    for key, desired_name in requests:
        base = safe_variable_name(desired_name)
        candidate = base
        suffix = 2
        while candidate in used:
            tail = f"_{suffix}"
            candidate = f"{base[:64 - len(tail)]}{tail}"
            suffix += 1
        used.add(candidate)
        codes[key] = candidate
    return codes


def projection_fingerprint(
    *,
    representation: str,
    identity_fields: Sequence[str],
    columns: Sequence[ProjectionColumn],
    recipe_sha256: str = "",
) -> str:
    """Stable fingerprint of the table a caller asked for.

    Consumers compare this to decide whether a preview still describes the
    current request; it deliberately covers the representation, the identity
    fields, every column identity and the recipe revision.
    """

    payload = {
        "representation": representation,
        "identity_fields": list(identity_fields),
        "columns": [
            {
                "code": column.code,
                "kind": column.kind,
                "metric_id": column.metric_id,
                "condition_id": column.condition_id,
                "factor_levels": [list(pair) for pair in column.factor_levels],
                "aoi_id": column.aoi_id,
            }
            for column in columns
        ],
        "recipe_sha256": str(recipe_sha256 or ""),
    }
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_recording_wide_projection(
    rows: Sequence[Mapping[str, Any]],
    *,
    factor_definitions: Sequence[Any] = (),
    metric_ids: Sequence[str] = (),
    metric_units: Mapping[str, str] | None = None,
    include_recording: bool = True,
    include_session: bool = False,
    include_aoi: bool = False,
    selected_aoi_ids: Sequence[str] = (),
    aoi_display_names: Mapping[str, str] | None = None,
    offset: int = 0,
    limit: int = 0,
    recipe_sha256: str = "",
) -> RecordingWideProjection:
    """Pivot canonical cell rows into one row per recording.

    ``include_aoi=False`` is the overall-condition request: no AOI token is ever
    appended, so a missing AOI mapping cannot split (or drop) overall columns.
    ``include_aoi=True`` adds one column set per observed AOI, plus a column set
    for every explicitly selected AOI even when no row observed it yet.
    """

    rows = [dict(row) for row in tuple(rows or ())]
    units = {str(key): str(value) for key, value in dict(metric_units or {}).items()}
    # The requested metrics define the column set.  Availability was already
    # validated for this recipe, so the projection never re-filters them (a
    # silently dropped metric would shrink the schema).
    metric_fields = tuple(str(item) for item in metric_ids if str(item))

    factor_columns: list[str] = []
    factor_by_column: dict[str, Any] = {}
    used_names: set[str] = set()
    for factor in tuple(factor_definitions or ()):
        display_column = DatasetCompiler.factor_column_name(factor, used_names)
        factor_columns.append(display_column)
        factor_by_column[display_column] = factor
        # Canonical cell rows carry ``factor_<factor_id>`` while the legacy
        # wide path looked for a display-name-derived column.  Accept both so a
        # non-ASCII factor name can never lose its factor/level identity.
        stable_column = f"factor_{str(getattr(factor, 'factor_id', '') or '')}"
        if stable_column and stable_column not in factor_by_column:
            factor_columns.append(stable_column)
            factor_by_column[stable_column] = factor

    identity_fields = ["participant_id"]
    if include_session and any("session_id" in row for row in rows):
        identity_fields.append("session_id")
    if include_recording and any("recording_id" in row for row in rows):
        identity_fields.append("recording_id")

    aoi_names = {str(key): str(value) for key, value in dict(aoi_display_names or {}).items()}
    selected_aois = tuple(
        dict.fromkeys(str(item) for item in selected_aoi_ids if str(item).strip())
    )

    # ---- plan the column set from the request, not from the observations ----
    plan: list[tuple[str, str]] = []          # (source key, desired long name)
    planned: set[str] = set()
    metadata: dict[str, dict[str, Any]] = {}

    def add_columns(
        row: Mapping[str, Any] | None,
        aoi_id: str,
        tokens: Sequence[str],
        *,
        condition_id: str = "",
        factor_levels: Sequence[tuple[str, str]] = (),
    ) -> None:
        suffix = "__".join(token for token in tokens if token) or "overall"
        for metric_id in metric_fields:
            source = f"{metric_id}__{suffix}"
            if source in planned:
                continue
            planned.add(source)
            # The canonical long name stays ``metric__condition__aoi`` so
            # existing exports and their dictionaries keep the same variables;
            # the structured identity lives in the column metadata instead.
            plan.append((source, source))
            metadata[source] = {
                "metric_id": metric_id,
                "aoi_id": aoi_id,
                "condition_id": condition_id,
                "factor_levels": tuple(factor_levels),
            }

    def base_tokens(row: Mapping[str, Any]) -> list[str]:
        tokens: list[str] = []
        for field in factor_columns:
            value = row.get(field)
            if value in (None, ""):
                continue
            factor = factor_by_column.get(field)
            if factor is None:
                tokens.append(safe_variable_token(value))
            else:
                tokens.append(factor_level_variable_token(field, value, factor))
        if not tokens:
            # No factor value on this row: keep conditions distinct by their
            # own stable identity instead of collapsing them into "overall".
            condition = str(row.get("condition_id") or row.get("epoch_label_id") or "").strip()
            if condition and condition.upper() not in {"UNMAPPED", "N/A", "NA"}:
                tokens.append(f"epoch_{safe_variable_token(condition)}")
        return tokens

    def factor_levels(row: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
        pairs: list[tuple[str, str]] = []
        for field in factor_columns:
            value = row.get(field)
            if value in (None, ""):
                continue
            factor = factor_by_column.get(field)
            factor_id = str(getattr(factor, "factor_id", "") or field)
            level_id = str(value)
            if factor is not None:
                for level in tuple(getattr(factor, "levels", ()) or ()):
                    level_id_text = str(getattr(level, "level_id", "") or "")
                    prefixed_text = (
                        str(DatasetCompiler._factor_level_value(factor, level_id_text) or "")
                        if level_id_text
                        else ""
                    )
                    if str(value) in {
                        level_id_text,
                        str(getattr(level, "display_name", "") or ""),
                        prefixed_text,
                    }:
                        level_id = level_id_text or str(value)
                        break
            pairs.append((factor_id, level_id))
        return tuple(pairs)

    for row in rows:
        tokens = base_tokens(row)
        levels = factor_levels(row)
        aoi = str(row.get("aoi_id") or "").strip()
        condition_id = str(row.get("condition_id") or row.get("epoch_label_id") or "")
        if not include_aoi:
            add_columns(row, "", tokens, condition_id=condition_id, factor_levels=levels)
            continue
        # Overall columns stay available next to the AOI split.
        add_columns(row, "", tokens, condition_id=condition_id, factor_levels=levels)
        observed = aoi if aoi not in _MISSING_AOI_TOKENS else ""
        if observed:
            add_columns(
                row,
                observed,
                (*tokens, f"aoi_{safe_variable_token(aoi_names.get(observed, observed))}"),
                condition_id=condition_id,
                factor_levels=levels,
            )
    # Selected AOIs keep their columns even without an observation.
    if include_aoi and selected_aois:
        for aoi_id in selected_aois:
            add_columns(
                None,
                aoi_id,
                (f"aoi_{safe_variable_token(aoi_names.get(aoi_id, aoi_id))}",),
            )

    codes = allocate_variable_codes(plan)
    columns = [
        ProjectionColumn(
            code=codes[source],
            label=desired,
            kind="metric",
            metric_id=str(metadata[source].get("metric_id") or ""),
            unit=units.get(str(metadata[source].get("metric_id") or ""), ""),
            condition_id=str(metadata[source].get("condition_id") or ""),
            factor_levels=tuple(metadata[source].get("factor_levels") or ()),
            aoi_id=str(metadata[source].get("aoi_id") or ""),
        )
        for source, desired in plan
    ]
    identity_columns = [
        ProjectionColumn(code=field, label=field, kind="identity")
        for field in identity_fields
    ]

    # ---- fill rows; a duplicate identity must fail loudly ----
    output: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        identity = tuple(row.get(field) for field in identity_fields)
        target = output.setdefault(
            identity,
            {field: value for field, value in zip(identity_fields, identity)},
        )
        tokens = base_tokens(row)
        levels = factor_levels(row)
        condition_id = str(row.get("condition_id") or row.get("epoch_label_id") or "")
        aoi = str(row.get("aoi_id") or "").strip()
        variants: list[tuple[str, Sequence[str]]] = []
        if not include_aoi:
            variants.append(("", tokens))
        else:
            variants.append(("", tokens))
            observed = aoi if aoi not in _MISSING_AOI_TOKENS else ""
            if observed:
                variants.append(
                    (
                        observed,
                        (*tokens, f"aoi_{safe_variable_token(aoi_names.get(observed, observed))}"),
                    )
                )
        for aoi_id, variant_tokens in variants:
            suffix = "__".join(token for token in variant_tokens if token) or "overall"
            for metric_id in metric_fields:
                source = f"{metric_id}__{suffix}"
                code = codes.get(source)
                if code is None:
                    continue
                if code in target:
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_EXPORT_FAILED,
                        f"Wide projection has duplicate canonical identity/metric key: {code}",
                    )
                status = str(row.get(f"{metric_id}_status") or "MISSING")
                target[code] = row.get(metric_id) if status == "OBSERVED" else None
    all_rows = list(output.values())

    total_rows = len(all_rows)
    start = max(0, int(offset))
    window_limit = max(0, int(limit))
    window = all_rows[start : start + window_limit] if window_limit else all_rows[start:]
    column_contract = (*identity_columns, *columns)
    return RecordingWideProjection(
        identity_fields=tuple(identity_fields),
        columns=column_contract,
        rows=tuple(window),
        total_rows=total_rows,
        offset=start,
        limit=window_limit,
        has_more=start + len(window) < total_rows,
        fingerprint=projection_fingerprint(
            representation=REPRESENTATION_RECORDING_WIDE,
            identity_fields=identity_fields,
            columns=column_contract,
            recipe_sha256=recipe_sha256,
        ),
    )
