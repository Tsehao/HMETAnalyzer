"""Shared headless renderer for immutable RTGCT graph specifications.

The renderer accepts only JSON-native FigureSpecs. It does not read project
artifacts, recompute statistics, or change Matplotlib's process-wide backend.
GUI preview and export call the same drawing function.
"""

from __future__ import annotations

from io import BytesIO
import math
from typing import Any, Mapping

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Circle, FancyArrowPatch, Wedge
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText


def _number(metric: Any) -> float | None:
    if not isinstance(metric, Mapping) or str(metric.get("status") or "").upper() != "OBSERVED":
        return None
    try:
        value = float(metric.get("value"))
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _font_family(spec: Mapping[str, Any]) -> str:
    parameters = spec.get("render_parameters")
    if isinstance(parameters, Mapping):
        value = str(parameters.get("font_family") or "Microsoft YaHei").strip()
        if value:
            return value
    return "Microsoft YaHei"


def draw_rtgct_figure(figure: Figure, graph_spec: Mapping[str, Any]) -> None:
    """Draw one directed, radial AOI graph into an existing Figure."""

    figure.clear()
    figure.set_facecolor("white")
    axis = figure.add_subplot(111)
    axis.set_facecolor("white")
    axis.set_aspect("equal", adjustable="box")
    axis.set_xlim(-1.72, 1.72)
    axis.set_ylim(-1.68, 1.72)
    axis.axis("off")

    family = _font_family(graph_spec)
    title = str(graph_spec.get("title") or "Radial Transition Graph")
    figure.text(0.5, 0.96, title, ha="center", va="top", fontsize=12,
                fontweight="semibold", color="#1F2937", family=family)
    nodes = [
        item for item in tuple(graph_spec.get("nodes") or ())
        if isinstance(item, Mapping)
    ]
    empty_message = str(graph_spec.get("empty_message") or "").strip()
    if empty_message:
        axis.text(0, 0, empty_message, ha="center", va="center", fontsize=12,
                  color="#64748B", family=family, wrap=True)
        return
    if not nodes:
        axis.text(0, 0, "No valid AOI fixation data", ha="center", va="center",
                  fontsize=12, color="#64748B", family=family, wrap=True)
        return

    parameters = graph_spec.get("render_parameters")
    parameters = parameters if isinstance(parameters, Mapping) else {}
    start_angle = float(parameters.get("start_angle_degrees", 90.0))
    edge_width_min = max(0.1, float(parameters.get("edge_width_min", 0.8)))
    edge_width_max = max(edge_width_min, float(parameters.get("edge_width_max", 5.0)))
    observed_min = _number({
        "value": parameters.get("edge_width_observed_min"),
        "status": "OBSERVED" if parameters.get("edge_width_observed_min") is not None else "MISSING",
    })
    observed_max = _number({
        "value": parameters.get("edge_width_observed_max"),
        "status": "OBSERVED" if parameters.get("edge_width_observed_max") is not None else "MISSING",
    })

    ordered_nodes = sorted(nodes, key=lambda item: int(item.get("order", 0) or 0))
    node_ids = [str(node.get("aoi_id") or node.get("aoi") or "") for node in ordered_nodes]
    count = len(ordered_nodes)
    # The label and every edge endpoint use the center of that AOI's own
    # dwell sector. When fractions are unavailable, use stable equal-angle
    # anchors but keep the ring unfilled to avoid implying measured dwell.
    all_fractions_available = all(
        _number(node.get("dwell_fraction")) is not None for node in ordered_nodes
    )
    angle_by_id: dict[str, float] = {}
    span_by_id: dict[str, float] = {}
    cursor = start_angle
    for index, node in enumerate(ordered_nodes):
        aoi_id = node_ids[index]
        fraction = _number(node.get("dwell_fraction"))
        span = max(0.0, fraction * 360.0) if all_fractions_available and fraction is not None else 0.0
        if span > 0:
            center_angle = cursor - span / 2.0
            cursor -= span
        elif all_fractions_available:
            # Multiple zero-dwell nodes share a boundary; tiny deterministic
            # offsets make their markers independently visible without
            # assigning them a fictitious sector.
            center_angle = cursor - index * 1.25
        else:
            center_angle = start_angle - index * 360.0 / count
        angle_by_id[aoi_id] = math.radians(center_angle)
        span_by_id[aoi_id] = span
    positions = {
        aoi_id: (0.76 * math.cos(angle), 0.76 * math.sin(angle))
        for aoi_id, angle in angle_by_id.items()
    }

    # Weighted dwell sectors form the outer ring. Missing dwell stays a
    # neutral hatched marker; zero dwell gets a hairline tick, never an
    # invented equal-width sector.
    cursor = start_angle
    for node in ordered_nodes:
        aoi_id = str(node.get("aoi_id") or node.get("aoi") or "")
        fraction = _number(node.get("dwell_fraction"))
        color = str(node.get("color") or "#64748B")
        span = span_by_id.get(aoi_id, 0.0)
        if span > 0:
            axis.add_patch(Wedge(
                (0, 0), 1.0, cursor - span, cursor, width=0.16,
                facecolor=color, edgecolor="white", linewidth=1.1, alpha=0.92,
                zorder=2,
            ))
            cursor -= span
        elif fraction == 0.0 or (
            _number(node.get("dwell_time_ms")) == 0.0
            and isinstance(node.get("dwell_time_ms"), Mapping)
            and str(node.get("dwell_time_ms", {}).get("status", "")).upper() == "OBSERVED"
        ):
            angle = angle_by_id.get(aoi_id, 0.0)
            axis.plot(
                [0.82 * math.cos(angle), 1.02 * math.cos(angle)],
                [0.82 * math.sin(angle), 1.02 * math.sin(angle)],
                color=color, linewidth=1.5, linestyle=(0, (1, 2)), zorder=4,
            )
        else:
            angle = angle_by_id.get(aoi_id, 0.0)
            axis.plot(
                [0.84 * math.cos(angle), 0.99 * math.cos(angle)],
                [0.84 * math.sin(angle), 0.99 * math.sin(angle)],
                color="#94A3B8", linewidth=2.0, linestyle=(0, (1, 2)), zorder=3,
            )

    axis.add_patch(Circle((0, 0), radius=0.73, facecolor="white",
                          edgecolor="#E2E8F0", linewidth=0.8, zorder=0))

    edges = [
        item for item in tuple(graph_spec.get("edges") or ())
        if isinstance(item, Mapping)
    ]
    id_index = {aoi_id: index for index, aoi_id in enumerate(node_ids)}
    for edge in edges:
        source = str(edge.get("from_aoi") or "")
        target = str(edge.get("to_aoi") or "")
        if source not in positions or target not in positions:
            continue
        transition_count = _number(edge.get("transition_count"))
        if transition_count is None or transition_count <= 0:
            continue
        if observed_min is None or observed_max is None or observed_max <= observed_min:
            line_width = (edge_width_min + edge_width_max) / 2.0
        else:
            ratio = min(1.0, max(0.0, (transition_count - observed_min) / (observed_max - observed_min)))
            line_width = edge_width_min + ratio * (edge_width_max - edge_width_min)
        start = positions[source]
        end = positions[target]
        # A fixed signed curvature makes reverse edges separate physically:
        # Arc3's perpendicular flips when the start/end points are reversed.
        curvature = 0.68 if source == target else 0.24
        color = str(ordered_nodes[id_index[source]].get("color") or "#64748B")
        arrow = FancyArrowPatch(
            start, end,
            arrowstyle="-|>",
            connectionstyle=f"arc3,rad={curvature}",
            mutation_scale=11,
            linewidth=line_width,
            color=color,
            alpha=0.76,
            shrinkA=9,
            shrinkB=9,
            zorder=1,
        )
        axis.add_patch(arrow)

    # Place labels outside the dwell ring. Their secondary line carries the
    # exact node count and dwell, while the immutable FigureSpec retains full
    # precision for the CSV and machine-readable sidecar.
    for node in ordered_nodes:
        aoi_id = str(node.get("aoi_id") or node.get("aoi") or "")
        angle = angle_by_id.get(aoi_id, 0.0)
        label_x, anchor_y = 1.28 * math.cos(angle), 1.28 * math.sin(angle)
        horizontal = "left" if math.cos(angle) >= 0.12 else "right" if math.cos(angle) <= -0.12 else "center"
        label = str(node.get("label") or aoi_id)
        fixation_count = _number(node.get("fixation_count"))
        dwell = _number(node.get("dwell_time_ms"))
        details = []
        if fixation_count is not None:
            details.append(f"n={fixation_count:g}")
        if dwell is not None:
            details.append(f"{dwell:g} ms")
        # Keep the label/detail pair on a fixed two-line baseline. Previously
        # the offset changed sign by hemisphere, and the 0.09-unit gap was too
        # small at the preview size; both caused node text to collide. The
        # symmetric 0.17-unit offsets align details below labels for positive
        # and negative-sine sectors while staying inside the graph bounds.
        label_y = anchor_y + 0.17 if details else anchor_y
        detail_y = anchor_y - 0.17
        axis.text(label_x, label_y, label, ha=horizontal, va="center", fontsize=9,
                  fontweight="semibold", color="#1F2937", family=family)
        if details:
            axis.text(label_x, detail_y, " · ".join(details), ha=horizontal, va="center",
                      fontsize=7, color="#64748B", family=family)

    figure.text(
        0.5, 0.035,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Sector = dwell fraction   ·   Colour = AOI   ·   Arrow = transition direction   ·   Line width = transition count")),
        ha="center", va="bottom", fontsize=8, color="#64748B", family=family,
    )


def render_rtgct_bytes(graph_spec: Mapping[str, Any], image_format: str) -> bytes:
    """Render a graph to PNG, SVG, or PDF bytes without pyplot state."""

    normalized = str(image_format or "").casefold().lstrip(".")
    if normalized not in {"png", "svg", "pdf"}:
        raise ValueError(f"Unsupported RTGCT image format: {image_format}")
    figure = Figure(figsize=(7.0, 7.0), dpi=150, facecolor="white")
    FigureCanvasAgg(figure)
    draw_rtgct_figure(figure, graph_spec)
    output = BytesIO()
    figure.savefig(output, format=normalized, dpi=150, facecolor="white", bbox_inches="tight")
    return output.getvalue()


__all__ = ["draw_rtgct_figure", "render_rtgct_bytes"]
