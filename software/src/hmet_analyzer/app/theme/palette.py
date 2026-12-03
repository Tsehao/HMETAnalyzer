"""Cool categorical palette for AOIs, geofence zones, epoch conditions and review lanes.

Projects store a colour per AOI / zone / condition (``color_hex``). Older projects were
created with the bright default palette (Tailwind blue, emerald, amber, red, violet, pink,
cyan, lime). ``cool_tone`` maps exactly those defaults onto the graphite theme's cool
palette at display time, so every view (lists, lanes, map, video overlays) shows the same
cool colour for one item. Colours a user picked by hand pass through unchanged, and the
stored project data is never rewritten.
"""

from __future__ import annotations

from hmet_analyzer.app.theme.generated_tokens import COLORS

_LIGHT = COLORS["light"]

# Distinct, low-saturation cool hues; used in this order for new items.
COOL_CATEGORICAL: tuple[str, ...] = (
    "#2F7A99",  # lake blue
    "#5B6BA8",  # indigo
    "#3E8E85",  # sea teal
    "#7C6FA6",  # dusty violet
    "#5E9BB8",  # sky steel
    "#4A6680",  # slate navy
    "#6E8C9E",  # blue grey
    "#9AA9C4",  # light periwinkle
)

LAKE, INDIGO, SEA, VIOLET, SKY, NAVY, BLUE_GREY, PERIWINKLE = COOL_CATEGORICAL

# Fixed roles.
GEOFENCE = SKY  # GPS-computed intervals and geofence zones (was amber)
MANUAL = VIOLET  # manually labelled intervals / manual AOI edits (was violet #7C3AED / #8B5CF6)
AOI_DEFAULT = LAKE  # new AOI default (was #3B82F6)
NEUTRAL = "#64748B"  # unassigned / unknown stays neutral grey

# AOI review confidence lane: a green -> amber -> red scale, so a low-confidence
# fixation (needs a look) stands out at once. Softened to sit with the cool theme.
CONFIDENCE = {
    "high": "#4FA874",
    "medium": "#E0AE3E",
    "low": "#D65A4F",
    "missing": "#D5DBE2",
    "cleared": "#E5E8EC",
}

# Old bright defaults -> cool equivalents (upper-case keys).
_LEGACY = {
    "#3B82F6": LAKE,
    "#2563EB": LAKE,
    "#1D4ED8": LAKE,
    "#10B981": SEA,
    "#22C55E": SEA,
    "#16A34A": SEA,
    "#84CC16": PERIWINKLE,
    "#F59E0B": SKY,
    "#F97316": SKY,
    "#EAB308": BLUE_GREY,
    "#EF4444": NAVY,
    "#DC2626": NAVY,
    "#F43F5E": NAVY,
    "#8B5CF6": VIOLET,
    "#A855F7": VIOLET,
    "#7C3AED": VIOLET,
    "#EC4899": INDIGO,
    "#06B6D4": BLUE_GREY,
    "#14B8A6": SEA,
    "#0EA5E9": LAKE,
    # Rest of the old AOI palettes (save dialog, review mask palette).
    "#E11D48": INDIGO,
    "#6366F1": INDIGO,
    "#D946EF": VIOLET,
    "#00D2D3": SEA,
    "#FF6B6B": NAVY,
    "#48DBFB": SKY,
    "#38BDF8": SKY,
    "#20BF6B": SEA,
    "#FA8231": SKY,
}


def cool_tone(color: str | None, default: str = NEUTRAL) -> str:
    """Return the cool display colour for a stored colour (unknown colours pass through)."""
    text = str(color or "").strip()
    if not text:
        return default
    return _LEGACY.get(text.upper(), text)


def cool_categorical(index: int) -> str:
    """Palette colour for the ``index``-th new item (wraps around)."""
    return COOL_CATEGORICAL[index % len(COOL_CATEGORICAL)]


FIXATION = _LIGHT["data-fixation"]
