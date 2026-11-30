"""Process-wide request to open the Overview data-management panel on one recording.

Stage pages ("Manage versions…") call ``request_data_manager``. The request is
stored by the Overview view-model until the Overview page is visible, then the
panel opens on that recording with only the requested result kinds listed.
"""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.app.viewmodels._navigation import page_navigator

OVERVIEW_PAGE_KEY = "overview"


class DataManagerRequests(QObject):
    # recording_id ("" = first recording), source_hint ("" = default source), kinds ([] = all).
    requested = Signal(str, str, object)


_REQUESTS: DataManagerRequests | None = None


def data_manager_requests() -> DataManagerRequests:
    global _REQUESTS
    if _REQUESTS is None:
        _REQUESTS = DataManagerRequests()
    return _REQUESTS


def request_data_manager(
    recording_id: str,
    kinds: Iterable[str] = (),
    source_hint: str = "",
) -> None:
    """Ask the Overview page to open the data panel, then switch to that page."""
    data_manager_requests().requested.emit(
        str(recording_id or ""),
        str(source_hint or ""),
        [str(kind) for kind in kinds],
    )
    page_navigator().requested.emit(OVERVIEW_PAGE_KEY)
