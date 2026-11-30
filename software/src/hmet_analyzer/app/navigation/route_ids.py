"""Primary and secondary navigation route definitions."""

from enum import StrEnum


class PrimaryRoute(StrEnum):
    """The primary workspaces in HMET Analyzer."""

    WELCOME = "welcome"
    PROJECT = "project"
    ANALYSIS = "analysis"
    RESULTS = "results"
    SETTINGS = "settings"
