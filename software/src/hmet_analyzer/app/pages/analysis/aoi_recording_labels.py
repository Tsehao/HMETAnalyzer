"""Display helpers for recording-scoped AOI controls.

Recording scope is persisted by the immutable ``recording_id``.  The UI must
show the human-facing recording label, however, and must never make an
analysis-source id look like an application target.
"""

from __future__ import annotations


def recording_display_name(recording: object) -> str:
    """Return the best available recording name without exposing a source id."""

    for attribute in (
        "display_label",
        "participant_id",
        "recording_label",
        "name",
        "subject_id",
        "file_name",
        "recording_id",
    ):
        value = str(getattr(recording, attribute, "") or "").strip()
        if value:
            return value
    return "—"
