"""Design tokens and theme metrics for HMET Analyzer UI.

Defines typography, color palette, dimensions, spacing, radii, and semantic roles.
"""

from __future__ import annotations

from enum import IntEnum, StrEnum


# Color Palette (Minimal monochrome / Research workspace)
COLOR_BG_DARK = "#F7F7F5"          # Warm-white application background
COLOR_PANEL_BG = "#FFFFFF"         # Primary surface
COLOR_PANEL_BORDER = "#D4D4D4"     # Neutral divider
COLOR_PRIMARY_BLUE = "#111111"     # Primary monochrome accent
COLOR_ACCENT_PURPLE = "#4A4A4A"    # Secondary monochrome accent
COLOR_SUCCESS = "#10B981"          # Emerald green
COLOR_WARNING = "#F59E0B"          # Amber warning
COLOR_ERROR = "#EF4444"            # Rose red error
COLOR_TEXT_MAIN = "#111111"        # High contrast text
COLOR_TEXT_MUTED = "#666666"       # Muted label text

# Shared status label colors (summary / recording-management surfaces).
# sync_preview_page and the Page9 preview indicator previously used a drifting
# green/red pair (#16A34A / #DC2626); referencing these constants unifies the
# displayed values intentionally.
STATUS_OK = "#138A5B"
STATUS_ERROR = "#B42318"
STATUS_MUTED = "#77756D"

# Legacy Typography (Pixel sizes - preserved for backward compatibility)
FONT_SIZE_BODY = 14
FONT_SIZE_SUBTITLE = 16
FONT_SIZE_TITLE = 22
FONT_SIZE_HEADER = 24

# Metric Constraints
PRIMARY_NAV_HEIGHT = 54
ANALYSIS_TOP_NAV_HEIGHT = 56
MIN_BUTTON_HEIGHT = 36
TAB_RAIL_ITEM_HEIGHT = 46
TAB_RAIL_EXPANDED_WIDTH = 170
TAB_RAIL_COLLAPSED_WIDTH = 54
ANALYSIS_RAIL_WIDTH = 328


# ---------------------------------------------------------------------------
# Compact workspace density (UI information-density pass).
# Shared by the main workspaces; the QSS layer mirrors these numbers for
# stylesheet-only controls so the two stay in sync.
# ---------------------------------------------------------------------------
CONTROL_HEIGHT_COMPACT = 32      # dropdowns / inputs / toolbar controls
BUTTON_HEIGHT_COMPACT = 40       # page-level primary action buttons
MENU_ITEM_HEIGHT_COMPACT = 28    # popup menu entries
TABLE_ROW_HEIGHT_COMPACT = 40    # recording / event tables
CARD_HEIGHT_COMPACT = 72         # overview metric cards
CARD_PADDING_COMPACT = 12        # card inner vertical padding
SECTION_GAP_COMPACT = 12         # vertical gap between sections
HEADER_TO_CONTENT_GAP_COMPACT = 18


# ---------------------------------------------------------------------------
# Strict Design System Scales & Roles
# ---------------------------------------------------------------------------

class Spacing(IntEnum):
    XXS = 4
    XS = 8
    SM = 12
    MD = 16
    LG = 24
    XL = 32


class ControlHeight(IntEnum):
    COMPACT = 32
    DEFAULT = 36
    LARGE = 44


class Radius(IntEnum):
    CONTROL = 6
    CARD = 8
    ELEVATED = 12
    PILL = 999


class TypeSize(IntEnum):
    CAPTION = 12
    DENSE = 14
    BODY = 16
    CARD_TITLE = 16
    SECTION_TITLE = 20
    PAGE_TITLE = 28


class ButtonRole(StrEnum):
    PRIMARY = "primary"
    SECONDARY = "secondary"
    GHOST = "ghost"
    DANGER = "danger"
    ICON = "icon"


class ControlSize(StrEnum):
    COMPACT = "compact"
    DEFAULT = "default"
    LARGE = "large"


class SurfaceRole(StrEnum):
    FLAT = "flat"
    CARD = "card"
    OUTLINED = "outlined"
    ELEVATED = "elevated"


class StateKind(StrEnum):
    EMPTY = "empty"
    LOADING = "loading"
    UNAVAILABLE = "unavailable"
    WARNING = "warning"
    ERROR = "error"
    SUCCESS = "success"
