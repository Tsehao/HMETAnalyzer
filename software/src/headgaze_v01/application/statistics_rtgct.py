"""Pure RTGCT graph projection from immutable AOI condition summaries.

This module intentionally contains no event-level formulas. Dwell, fixation,
and directed-transition values come from the existing AOI summary rows; this
module only groups and serializes those values for rendering/export.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping, Sequence
import hashlib
import json
import math
from typing import Any

from .statistics_aggregation import OUTSIDE_AOI
from .statistics_metric_calculations import MetricValue


GRAPH_SCHEMA_VERSION = "aoi-radial-transition-graph/v1"
GRAPH_METRIC_ID = "aoi_radial_transition_graph"

_DEFAULT_COLORS = (
    "#4E79A7", "#F28E2B", "#E15759", "#76B7B2", "#59A14F",
    "#EDC948", "#B07AA1", "#FF9DA7", "#9C755F", "#BAB0AC",
)
# Outside_AOI has no library style; a fixed neutral grey keeps it the same in
# every graph instead of taking a palette slot that shifts with the AOI count.
_OUTSIDE_AOI_COLOR = "#94A3B8"


def _json_value(value: Any) -> Any:
    """Normalize grouping values into stable JSON-compatible values."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [_json_value(item) for item in value]
    return str(value)


def _metric(row: Mapping[str, Any], field: str) -> tuple[Any, str, str | None]:
    """Read a scalar or MetricValue-shaped field without losing its status."""
    raw = row.get(field)
    if isinstance(raw, MetricValue):
        return raw.value, str(raw.status), raw.reason
    if isinstance(raw, Mapping) and "value" in raw:
        return raw.get("value"), str(raw.get("status") or "OBSERVED"), raw.get("reason")
    status = row.get(f"{field}_status")
    reason = row.get(f"{field}_missing_reason") or row.get(f"{field}_reason")
    if status is None:
        status = "MISSING" if raw is None else "OBSERVED"
    return raw, str(status), str(reason) if reason is not None else None


def _finite_number(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    if isinstance(value, int):
        return value
    return number


def _status_value(value: Any, status: str, reason: str | None) -> dict[str, Any]:
    normalized_status = str(status or "MISSING").upper()
    numeric_value = _finite_number(value)
    if normalized_status != "OBSERVED":
        numeric_value = None
    elif numeric_value is None:
        normalized_status = "MISSING"
        reason = reason or "NON_FINITE_VALUE"
    return {"value": numeric_value, "status": normalized_status, "reason": reason}


def _source_lineage_for(
    group: Mapping[str, Any],
    source_lineage_by_recording: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, Any]:
    recording_id = str(group.get("recording_id") or "")
    configured = (source_lineage_by_recording or {}).get(recording_id)
    if configured is not None:
        return _json_value(configured)
    source_id = group.get("analysis_source_id")
    return {"analysis_source_id": source_id} if source_id is not None else {}


def build_rtgct_graph_specs(
    summary_rows: Sequence[Mapping[str, Any]],
    *,
    dataset_id: str,
    recipe_id: str,
    recipe_revision_id: str | None = None,
    group_fields: Sequence[str] | None = None,
    aoi_styles: Mapping[str, Mapping[str, Any]] | None = None,
    source_lineage_by_recording: Mapping[str, Mapping[str, Any]] | None = None,
    metric_version: str = "1.0.0",
    recipe_context: Mapping[str, Any] | None = None,
    factor_display_names: Mapping[str, Mapping[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Project existing AOI summaries into deterministic graph specifications.

    ``summary_rows`` must already be grouped by the existing aggregation
    functions with ``include_aoi=True``. ``group_fields`` should be the full
    analysis grouping (always including recording and condition); factor
    columns are added automatically when present. No AOI statistics or edge
    probabilities are recalculated here.
    """
    rows = [row for row in summary_rows if isinstance(row, Mapping)]
    revision_id = str(recipe_revision_id or recipe_id)
    if group_fields is None:
        fields = [
            name for name in (
                "participant_id", "session_id", "recording_id", "condition_id",
                "epoch_label_id", "analysis_source_id",
            )
            if any(name in row for row in rows)
        ]
    else:
        fields = list(dict.fromkeys(str(name) for name in group_fields))
    for required in ("recording_id",):
        if any(required in row for row in rows) and required not in fields:
            fields.append(required)
    if "condition_id" not in fields:
        condition_field = "epoch_label_id" if any("epoch_label_id" in row for row in rows) else "condition_id"
        if any(condition_field in row for row in rows):
            fields.append(condition_field)
    factor_fields = sorted({str(key) for row in rows for key in row if str(key).startswith("factor_")})
    fields.extend(name for name in factor_fields if name not in fields)

    grouped: OrderedDict[tuple[Any, ...], list[Mapping[str, Any]]] = OrderedDict()
    for row in rows:
        key = tuple(_json_value(row.get(name)) for name in fields)
        grouped.setdefault(key, []).append(row)

    style_map = {str(key): value for key, value in (aoi_styles or {}).items()}
    style_order = {aoi_id: index for index, aoi_id in enumerate(style_map)}
    graphs: list[dict[str, Any]] = []
    for key, group_rows in grouped.items():
        group = {name: _json_value(value) for name, value in zip(fields, key)}
        # Keep first-seen AOI order as the fallback when there is no frozen
        # library order. Unmapped pseudo-cells are not graph nodes.
        node_rows: OrderedDict[str, Mapping[str, Any]] = OrderedDict()
        for row in group_rows:
            aoi_id = row.get("aoi_id")
            if aoi_id in (None, "") or str(aoi_id).upper() in {"UNMAPPED", "N/A", "NA"}:
                continue
            node_rows.setdefault(str(aoi_id), row)
        observed_order = {aoi_id: index for index, aoi_id in enumerate(node_rows)}
        ordered_aoi_ids = sorted(
            node_rows,
            key=lambda aoi_id: (
                0 if aoi_id in style_order else 1,
                style_order.get(aoi_id, observed_order.get(aoi_id, 0)),
                aoi_id if aoi_id not in observed_order else "",
            ),
        )

        raw_nodes: list[dict[str, Any]] = []
        for index, aoi_id in enumerate(ordered_aoi_ids):
            row = node_rows[aoi_id]
            dwell, dwell_status, dwell_reason = _metric(row, "aoi_dwell_time_ms")
            count, count_status, count_reason = _metric(row, "fixation_count")
            style = style_map.get(aoi_id, {})
            dwell_value = _status_value(dwell, dwell_status, dwell_reason)
            count_value = _status_value(count, count_status, count_reason)
            raw_nodes.append({
                "aoi": aoi_id,
                "aoi_id": aoi_id,
                "label": str(style.get("label") or style.get("name") or aoi_id),
                "color": str(
                    style.get("color") or style.get("color_hex")
                    or (_OUTSIDE_AOI_COLOR if aoi_id == OUTSIDE_AOI else _DEFAULT_COLORS[index % len(_DEFAULT_COLORS)])
                ),
                "order": index,
                "dwell_time_ms": dwell_value,
                "fixation_count": count_value,
                "status": dwell_value["status"] if dwell_value["status"] != "OBSERVED" else count_value["status"],
            })
        all_dwell_observed = all(node["dwell_time_ms"]["status"] == "OBSERVED" for node in raw_nodes)
        dwell_total = sum(float(node["dwell_time_ms"]["value"]) for node in raw_nodes) if all_dwell_observed else None
        nodes: list[dict[str, Any]] = []
        for node in raw_nodes:
            dwell_value = node["dwell_time_ms"]["value"]
            if not all_dwell_observed:
                fraction_value = {"value": None, "status": "MISSING", "reason": "AOI_DWELL_UNAVAILABLE"}
            elif dwell_total is None or dwell_total <= 0:
                fraction_value = {"value": None, "status": "NOT_APPLICABLE", "reason": "ZERO_TOTAL_DWELL"}
            else:
                fraction_value = {"value": float(dwell_value) / dwell_total, "status": "OBSERVED", "reason": None}
            nodes.append({**node, "dwell_fraction": fraction_value})

        # Each AOI cell repeats its condition's complete directed edge table.
        # Deduplicate by ordered pair and preserve the first exact source row.
        edges_by_pair: OrderedDict[tuple[str, str], Mapping[str, Any]] = OrderedDict()
        for row in group_rows:
            edge_rows = row.get("aoi_transition_edges") or ()
            if isinstance(edge_rows, Mapping):
                edge_rows = (edge_rows,)
            for edge in edge_rows:
                if not isinstance(edge, Mapping):
                    continue
                source, target = edge.get("from_aoi"), edge.get("to_aoi")
                if source in (None, "") or target in (None, ""):
                    continue
                if str(source).upper() in {"UNMAPPED", "N/A", "NA"} or str(target).upper() in {"UNMAPPED", "N/A", "NA"}:
                    continue
                if str(source) not in node_rows or str(target) not in node_rows:
                    continue
                edges_by_pair.setdefault((str(source), str(target)), edge)
        edges: list[dict[str, Any]] = []
        node_order = {aoi_id: index for index, aoi_id in enumerate(ordered_aoi_ids)}
        for (source, target), edge in sorted(
            edges_by_pair.items(),
            key=lambda item: (node_order.get(item[0][0], 2**31), node_order.get(item[0][1], 2**31)),
        ):
            count, count_status, count_reason = _metric(edge, "transition_count")
            probability, probability_status, probability_reason = _metric(edge, "transition_probability")
            edges.append({
                "from_aoi": source,
                "to_aoi": target,
                "transition_count": _status_value(count, count_status, count_reason),
                "transition_probability": _status_value(probability, probability_status, probability_reason),
                "status": count_status if count_status != "OBSERVED" else probability_status,
            })

        lineage = _source_lineage_for(group, source_lineage_by_recording)
        identity = {
            "dataset_id": str(dataset_id),
            "recipe_id": str(recipe_id),
            "recipe_revision_id": revision_id,
            "grouping": group,
            "source_lineage": lineage,
        }
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()[:24]
        factor_conditions = {name: group.get(name) for name in factor_fields if name in group}
        title_detail = (
            group.get("condition_display_name")
            or next((
                row.get("condition_display_name")
                for row in group_rows
                if row.get("condition_display_name") not in (None, "")
            ), None)
            or group.get("condition_label")
            or group.get("epoch_label")
            or group.get("condition_name")
        )
        if title_detail in (None, "") and factor_conditions:
            title_parts = []
            for name, value in factor_conditions.items():
                if value is None or not str(value).strip():
                    continue
                factor_id = name.removeprefix("factor_")
                factor_label = (factor_display_names or {}).get(factor_id, {}).get("name", factor_id)
                level_label = (factor_display_names or {}).get(factor_id, {}).get(str(value), str(value))
                title_parts.append(f"{factor_label}={level_label}")
            title_detail = " · ".join(title_parts)
        frozen_filter = {
            "grouping": group,
            **_json_value(recipe_context or {}),
        }
        title = "Radial Transition Graph" + (f" — {title_detail}" if title_detail not in (None, "") else "")
        observed_edge_counts = [
            int(edge["transition_count"]["value"])
            for edge in edges
            if edge["transition_count"]["status"] == "OBSERVED"
        ]
        graphs.append({
            "schema_version": GRAPH_SCHEMA_VERSION,
            "metric_id": GRAPH_METRIC_ID,
            "metric_version": str(metric_version),
            "output_kind": "figure",
            "kind": "radial_transition",
            "figure_type": "radial_transition",
            "graph_id": f"rtgct_{digest}",
            "dataset_id": str(dataset_id),
            "recipe_id": str(recipe_id),
            "recipe_revision_id": revision_id,
            "title": title,
            "filter": frozen_filter,
            "grouping": group,
            "factor_conditions": factor_conditions,
            "source_lineage": lineage,
            "nodes": nodes,
            "edges": edges,
            "empty_message": "No valid AOI fixation data" if not any(
                node["fixation_count"]["status"] == "OBSERVED"
                and float(node["fixation_count"]["value"]) > 0
                for node in nodes
            ) else None,
            "render_parameters": {
                "start_angle_degrees": 90,
                "zero_dwell_marker": "zero_tick",
                "edge_width_min": 0.8,
                "edge_width_max": 5.0,
                "edge_width_metric": "transition_count",
                "edge_width_scaling": "linear_min_max",
                "edge_width_observed_min": min(observed_edge_counts) if observed_edge_counts else None,
                "edge_width_observed_max": max(observed_edge_counts) if observed_edge_counts else None,
                "font_family": "Microsoft YaHei",
            },
        })
    return graphs
