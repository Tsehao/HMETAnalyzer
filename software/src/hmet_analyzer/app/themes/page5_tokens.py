"""Golden Page visual tokens and opt-in shared geometry values.

Color, event-semantic, and typography values remain Page5-scoped. Geometry
values are available to sibling pages that are explicitly being aligned to
the Golden workspace; importing them does not apply Page5 styling.

Warm-paper colors intentionally mirror ``analysis_light_theme`` and the late
Page5 block in ``dark_theme.qss``.
"""

from __future__ import annotations

# --- Warm-paper base (must stay identical to the shared light theme) -------
PAGE5_COLOR_PAGE_BG = "#F5F0E5"
PAGE5_COLOR_PANEL_BG = "#FFFEFA"
PAGE5_COLOR_BORDER = "#DED8CB"
PAGE5_COLOR_BORDER_SUBTLE = "#E7E2D8"
PAGE5_COLOR_TEXT_PRIMARY = "#3D3B35"
PAGE5_COLOR_TEXT_SECONDARY = "#77756D"

# --- Interaction ------------------------------------------------------------
PAGE5_COLOR_INTERACTIVE = "#3B82F6"
PAGE5_COLOR_HOVER_BG = "#F3F0E8"

# --- Event semantics (scientific visualization colors) ----------------------
PAGE5_COLOR_EVENT_FIXATION = "#9257E8"  # 注视 fixation (purple)
PAGE5_COLOR_EVENT_SACCADE = "#009B8C"   # 扫视 saccade (teal)
PAGE5_COLOR_EVENT_BLINK = "#98A2B3"     # 眨眼 blink (neutral gray)

# --- Typography (logical pixels; apply with QFont.setPixelSize) -------------
PAGE5_FONT_PAGE_TITLE = 20      # 页面主标题
PAGE5_FONT_SECTION_TITLE = 16   # 区域标题（预留）
PAGE5_FONT_GROUP_TITLE = 14     # 分组/卡片标题
PAGE5_FONT_PARAM_NAME = 14      # 参数名/控件标签
PAGE5_FONT_BTN_TEXT = 14        # 按钮文字
PAGE5_FONT_BODY = 14            # 正文
PAGE5_FONT_RECORDING_NAME = 14  # Recording 主标识
PAGE5_FONT_CAPTION = 12         # 辅助说明/状态
PAGE5_FONT_TIMELINE_LABEL = 13  # 时间轴泳道名称
PAGE5_FONT_CHART_TICK = 12      # 图表/时间刻度
PAGE5_FONT_CHART_TITLE = 16     # 图表标题
PAGE5_FONT_TIMECODE = 13        # 播放器时间码

# --- Spacing & sizing --------------------------------------------------------
PAGE5_MARGIN_PAGE = 12
PAGE5_SPACING = 12
PAGE5_RECORDINGS_WIDTH = 172
PAGE5_CENTER_MIN_WIDTH = 560
PAGE5_INSPECTOR_WIDTH = 288

# Workspace height floor: below this the cards cannot compress further and
# the page falls back to vertical scrolling instead of hiding content.
PAGE5_WORKSPACE_MIN_HEIGHT = 520
PAGE5_WORKSPACE_SHADOW_GUTTER = 24
PAGE5_TIMELINE_HEIGHT_MIN = 184
PAGE5_TIMELINE_HEIGHT_MAX = 196
PAGE5_VIDEO_CARD_OVERHEAD = 104

PAGE5_HEIGHT_HEADER = 32       # single-row page header (title + inline hint)
PAGE5_HEADER_GAP = 6
PAGE5_HEIGHT_INPUT = 34
PAGE5_HEIGHT_BTN_NORMAL = 36
PAGE5_HEIGHT_BTN_PRIMARY = 40
PAGE5_HEIGHT_SEGMENT = 34
PAGE5_HEIGHT_TOOLBAR = 40
PAGE5_HEIGHT_CONTROL_BAR = 40

PAGE5_RECORDING_ROW_MIN = 44
PAGE5_RECORDING_ROW_MAX = 48

PAGE5_TIMELINE_GAP = 7         # video bottom -> timeline top (was 12)
PAGE5_TIMELINE_LANE_HEIGHT = 26
PAGE5_TIMELINE_EVENT_BAR_HEIGHT = 13
PAGE5_TIMELINE_CANVAS_HEIGHT = 112
# Both Epoch pages reserve the same taller signal-card and small-screen budget.
EPOCH_SIGNAL_LANE_HEIGHT = 34
EPOCH_TIMELINE_EXTRA_HEIGHT = 24
EPOCH_WORKSPACE_MIN_HEIGHT = 624
# GPS Epoch uses Label Epoch's 26 px lanes and adds a 4th (Epoch) lane under
# fixation/speed/acceleration. Its canvas, timeline card, annotation card and
# small-screen floor each grow by exactly one lane; the video row gives it up.
GPS_EPOCH_TIMELINE_CANVAS_HEIGHT = PAGE5_TIMELINE_CANVAS_HEIGHT + PAGE5_TIMELINE_LANE_HEIGHT
GPS_EPOCH_TIMELINE_EXTRA_HEIGHT = EPOCH_TIMELINE_EXTRA_HEIGHT + PAGE5_TIMELINE_LANE_HEIGHT
GPS_EPOCH_WORKSPACE_MIN_HEIGHT = EPOCH_WORKSPACE_MIN_HEIGHT + PAGE5_TIMELINE_LANE_HEIGHT
PAGE5_TIMELINE_CARD_HEIGHT = 190
PAGE5_TIMELINE_CARD_HEIGHT_COMPACT = 186
