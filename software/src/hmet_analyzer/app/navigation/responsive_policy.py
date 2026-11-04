"""Responsive layout policy based on window width thresholds."""

from enum import StrEnum


class LayoutMode(StrEnum):
    """Layout modes matching GUI_PAGE_STRUCTURE.md adaptive specifications.

    - EXPANDED (>= 1440 px): Text labels on top menu; full tab rail with icons + text.
    - COMPACT (1200 - 1439 px): Top menu text preserved; tab rail collapsed to icon-only.
    - DRAWER (< 1200 px): Top menu collapsed to Drawer button; side drawers for primary & secondary.
    """

    EXPANDED = "expanded"
    COMPACT = "compact"
    DRAWER = "drawer"


class ResponsivePolicy:
    """Evaluates window width to determine the responsive LayoutMode."""

    EXPANDED_THRESHOLD: int = 1440
    COMPACT_THRESHOLD: int = 1200

    @classmethod
    def for_width(cls, width: int) -> LayoutMode:
        if width >= cls.EXPANDED_THRESHOLD:
            return LayoutMode.EXPANDED
        elif width >= cls.COMPACT_THRESHOLD:
            return LayoutMode.COMPACT
        else:
            return LayoutMode.DRAWER

    @classmethod
    def mode_for_width(cls, width: int) -> LayoutMode:
        return cls.for_width(width)
