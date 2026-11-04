"""Pure presentation geometry shared by Golden-aligned Analysis pages."""

from __future__ import annotations

from dataclasses import dataclass

from hmet_analyzer.app.themes.page5_tokens import (
    PAGE5_HEADER_GAP,
    PAGE5_HEIGHT_HEADER,
    PAGE5_MARGIN_PAGE,
    PAGE5_TIMELINE_GAP,
    PAGE5_TIMELINE_HEIGHT_MAX,
    PAGE5_TIMELINE_HEIGHT_MIN,
    PAGE5_VIDEO_CARD_OVERHEAD,
    PAGE5_WORKSPACE_MIN_HEIGHT,
    PAGE5_WORKSPACE_SHADOW_GUTTER,
)


@dataclass(frozen=True, slots=True)
class AnalysisWorkspaceGeometry:
    """Computed sizes for the shared recording/video/timeline surface."""

    workspace_height: int
    shadowed_workspace_height: int
    content_height: int
    top_row_height: int
    header_height: int
    header_gap: int
    video_height: int
    canvas_height: int
    timeline_height: int
    timeline_gap: int


def golden_workspace_geometry(
    viewport_height: int, *, timeline_extra_height: int = 0,
    workspace_min_height: int = PAGE5_WORKSPACE_MIN_HEIGHT,
) -> AnalysisWorkspaceGeometry:
    """Return the current Golden Page geometry for a scroll viewport height.

    The formula matches ``EventDetectionPage._update_page5_viewport_metrics``:
    preserve the viewport inset and shadow gutter, keep the timeline within its
    measured range, then assign the remaining height to the header/video row.
    """

    viewport_height = int(viewport_height)
    workspace_height = max(
        workspace_min_height,
        viewport_height - PAGE5_MARGIN_PAGE - PAGE5_WORKSPACE_SHADOW_GUTTER,
    )
    timeline_height = min(
        PAGE5_TIMELINE_HEIGHT_MAX,
        max(PAGE5_TIMELINE_HEIGHT_MIN, round(workspace_height * 0.22)),
    )
    timeline_height += max(0, int(timeline_extra_height))
    top_row_height = workspace_height - timeline_height - PAGE5_TIMELINE_GAP
    video_height = top_row_height - PAGE5_HEIGHT_HEADER - PAGE5_HEADER_GAP

    return AnalysisWorkspaceGeometry(
        workspace_height=workspace_height,
        shadowed_workspace_height=(
            workspace_height + PAGE5_WORKSPACE_SHADOW_GUTTER
        ),
        content_height=(
            PAGE5_MARGIN_PAGE
            + workspace_height
            + PAGE5_WORKSPACE_SHADOW_GUTTER
        ),
        top_row_height=top_row_height,
        header_height=PAGE5_HEIGHT_HEADER,
        header_gap=PAGE5_HEADER_GAP,
        video_height=video_height,
        canvas_height=max(200, video_height - PAGE5_VIDEO_CARD_OVERHEAD),
        timeline_height=timeline_height,
        timeline_gap=PAGE5_TIMELINE_GAP,
    )
