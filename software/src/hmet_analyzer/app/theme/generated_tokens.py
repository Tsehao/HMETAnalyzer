# GENERATED from app/theme/tokens.json by hmet_analyzer.app.theme.generate — do not edit
"""Token values keyed by CSS custom-property name (without the leading ``--``)."""

from __future__ import annotations

COLORS: dict[str, dict[str, str]] = {
    "light": {
        "bg-canvas": "#F7F7F8",
        "bg-surface": "#FFFFFF",
        "bg-subtle": "#F1F2F4",
        "bg-hover": "#F1F2F4",
        "border-default": "#E3E5E8",
        "border-strong": "#CDD1D6",
        "text-primary": "#111827",
        "text-secondary": "#4B5563",
        "text-muted": "#9CA3AF",
        "text-on-primary": "#FFFFFF",
        "primary": "#1F2937",
        "primary-hover": "#374151",
        "primary-subtle": "#EEF0F3",
        "primary-border": "#CBD2DA",
        "success": "#3D6A8C",
        "success-subtle": "#EDF3F8",
        "warning": "#D97706",
        "warning-subtle": "#FFFBEB",
        "danger": "#DC2626",
        "danger-subtle": "#FEF2F2",
        "stage-bg": "#0B0F14",
        "data-fixation": "#1F7A63",
        "data-saccade": "#F59E0B",
        "data-blink": "#64748B",
        "data-1": "#0EA5E9",
        "data-2": "#F43F5E",
        "data-3": "#10B981",
        "data-4": "#F97316",
        "data-5": "#A855F7",
        "data-6": "#EAB308",
        "data-7": "#14B8A6",
        "data-8": "#EC4899",
    },
}

FONT = {
    "font-sans": ["Nunito", "Resource Han Rounded CN", "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Noto Sans SC", "sans-serif"],
    "font-display": ["Nunito", "Resource Han Rounded CN", "Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Noto Sans SC", "sans-serif"],
    "font-mono": ["JetBrains Mono", "Cascadia Mono", "Consolas", "Resource Han Rounded CN", "Microsoft YaHei UI", "monospace"],
    "fs-caption": 12,
    "fs-label": 13,
    "fs-body": 14,
    "fs-section": 16,
    "fs-card-title": 20,
    "fs-page-title": 24,
    "fs-kpi": 32,
}

SPACE = {
    "sp-1": 4,
    "sp-2": 8,
    "sp-3": 12,
    "sp-4": 16,
    "sp-5": 20,
    "sp-6": 24,
    "sp-8": 32,
}

RADIUS = {
    "r-sm": 6,
    "r-md": 8,
    "r-lg": 12,
}

SIZE = {
    "sidebar-w": 176,
    "sidebar-w-collapsed": 64,
    "topbar-h": 52,
    "records-w": 176,
    "inspector-w": 320,
}

SHADOW = {
    "shadow-popover": {"x": 0, "y": 4, "blur": 16, "spread": 0, "color": "#0F172A", "opacity": 0.08},
    "shadow-dialog": {"x": 0, "y": 12, "blur": 32, "spread": 0, "color": "#0F172A", "opacity": 0.12},
    "focus-ring": {"gap": 2, "width": 2, "color_ref": "primary", "gap_color_ref": "bgSurface"},
}

MOTION_MS = {
    "motion-instant": 80,
    "motion-fast": 120,
    "motion-base": 200,
    "motion-page": 240,
    "motion-emphasis": 360,
    "motion-count-max": 600,
    "motion-loop-shimmer": 1200,
    "motion-loop-pulse": 1600,
    "motion-loop-sweep": 6000,
    "motion-loop-orbit": 8000,
    "motion-stagger": 30,
    "motion-stagger-max": 8,
    "motion-toast-hide": 4000,
    "motion-done-reset": 1500,
}

EASING = {
    "ease-standard": [0.2, 0.8, 0.2, 1.0],
    "ease-decelerate": [0, 0, 0.2, 1.0],
    "ease-accelerate": [0.4, 0, 1, 1],
    "ease-emphasized": [0.3, 0, 0, 1],
    "ease-spring": [0.34, 1.35, 0.64, 1],
}
