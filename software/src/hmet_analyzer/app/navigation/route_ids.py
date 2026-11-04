"""Primary and secondary navigation route definitions."""

from enum import StrEnum


class PrimaryRoute(StrEnum):
    """The 6 primary workspaces in HMET Analyzer."""

    WELCOME = "welcome"
    PROJECT = "project"
    ANALYSIS = "analysis"
    REVIEW = "review"
    RESULTS = "results"
    SETTINGS = "settings"


PRIMARY_NAV_ITEMS: tuple[tuple[PrimaryRoute, str], ...] = (
    (PrimaryRoute.PROJECT, "Project"),
    (PrimaryRoute.ANALYSIS, "Analysis"),
    (PrimaryRoute.REVIEW, "Review"),
    (PrimaryRoute.RESULTS, "Results"),
)

# Review remains an internal destination for completed workflows and the
# narrow drawer, but is intentionally not exposed as a top-bar action.
TOP_NAV_ITEMS: tuple[tuple[PrimaryRoute, str], ...] = tuple(
    item for item in PRIMARY_NAV_ITEMS if item[0] is not PrimaryRoute.REVIEW
)
