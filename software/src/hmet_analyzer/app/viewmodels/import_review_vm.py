"""View-model for the QML import review dialog."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtCore import QCoreApplication, QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels._device_names import device_name


_SHORT_DEVICE_NAMES: dict[str, str] = {
    "sol_glasses": "Sol Glasses",
    "ais_class4": "AIS Class 4",
    "mindlink": "MindLink",
}

# The four kinds of extra data, in overview column order.
_STREAM_NAMES = (
    ("gps", QT_TRANSLATE_NOOP("ImportReviewViewModel", "GPS")),
    ("imu", QT_TRANSLATE_NOOP("ImportReviewViewModel", "IMU")),
    ("markers", QT_TRANSLATE_NOOP("ImportReviewViewModel", "External events")),
    ("external_video", QT_TRANSLATE_NOOP("ImportReviewViewModel", "External video")),
)


def _tr(text: str) -> str:
    return QCoreApplication.translate("ImportReviewViewModel", text)


def _stream_texts(group: Any) -> tuple[str, str]:
    """Short list of the extra data found, and one line per kind for the tooltip."""
    found = dict(getattr(group, "streams_found", ()) or ())
    names = [_tr(name) for role, name in _STREAM_NAMES if role in found]
    lines = []
    for role, name in _STREAM_NAMES:
        if role in found:
            lines.append(QCoreApplication.translate("ImportReviewViewModel", "%1: %2").replace("%1", _tr(name)).replace("%2", found[role]))
        else:
            lines.append(QCoreApplication.translate("ImportReviewViewModel", "%1: none, can be bound on the project overview").replace("%1", _tr(name)))
    return (_tr(", ").join(names) if names else "—"), "\n".join(lines)


def _review_row(group: Any) -> dict[str, Any]:
    eligible = bool(group.import_eligible)
    if not eligible:
        status, tone = QCoreApplication.translate("ImportReviewViewModel", "Blocked"), "danger"
    elif group.status == "warning":
        status, tone = QCoreApplication.translate("ImportReviewViewModel", "Warning"), "warning"
    else:
        status, tone = QCoreApplication.translate("ImportReviewViewModel", "Importable"), "success"

    adapter_raw = str(getattr(group, "adapter_id", "") or "").strip()
    adapter_key = adapter_raw.casefold()
    if not adapter_key or adapter_key in {"unknown", "auto"}:
        device_text = QCoreApplication.translate("ImportReviewViewModel", "Unrecognized")
        device_tone = "danger"
    else:
        device_text = device_name(adapter_key, _SHORT_DEVICE_NAMES, adapter_raw)
        device_tone = "neutral"

    missing = tuple(group.required_missing)
    found = tuple(group.required_found)
    stream_text, stream_detail = _stream_texts(group)
    if missing:
        required_text = QCoreApplication.translate("ImportReviewViewModel", "{missing} missing: ").format(missing=len(missing)) + QCoreApplication.translate(
            "ImportReviewViewModel", ", "
        ).join(missing[:3])
        if len(missing) > 3:
            required_text += QCoreApplication.translate("ImportReviewViewModel", " and more")
        required_tone = "danger"
    elif found:
        required_text = QCoreApplication.translate("ImportReviewViewModel", "All {found} present").format(found=len(found))
        required_tone = "success"
    else:
        required_text = "—"
        required_tone = "neutral"

    if eligible:
        note = QCoreApplication.translate("ImportReviewViewModel", "Imported on confirm")
    elif adapter_key in {"", "unknown"}:
        note = QCoreApplication.translate("ImportReviewViewModel", "Unrecognized format")
    elif missing:
        note = QCoreApplication.translate("ImportReviewViewModel", "Add the required files")
    else:
        note = QCoreApplication.translate("ImportReviewViewModel", "Fix the data source")
    return {
        "name": str(group.group_name),
        "device": device_text,
        "deviceTone": device_tone,
        "status": status,
        "tone": tone,
        "eligible": eligible,
        "requiredText": required_text,
        "requiredTone": required_tone,
        "requiredDetail": "\n".join(missing or found),
        "optionalText": stream_text,
        "optionalDetail": stream_detail,
        "note": note,
    }


class ImportReviewViewModel(QObject):
    """Presents one read-only source inventory and the running import state."""

    confirmRequested = Signal()
    closeRequested = Signal()
    moveRequested = Signal()
    stateChanged = Signal()

    def __init__(
        self,
        *,
        project_name: str,
        folder_text: str,
        folder_full: str,
        device_name: str,
        device_detail: str,
        groups: Iterable[Any],
        eligible_count: int,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._project_name = project_name
        self._folder_text = folder_text
        self._folder_full = folder_full
        self._device_name = device_name
        self._device_detail = device_detail
        # The inspection service orders groups problem-first; keep that order.
        self._rows = [_review_row(group) for group in groups]
        self._eligible_count = int(eligible_count)
        self._phase = "review"
        self._progress = 0.0
        self._indeterminate = False
        self._status_text = ""
        self._success = False
        self._close_text = self.tr("Cancel")

    def set_running(self, text: str, percent: float, *, indeterminate: bool = False) -> None:
        self._phase = "running"
        self._status_text = text
        self._progress = max(0.0, min(100.0, float(percent)))
        self._indeterminate = indeterminate
        self.stateChanged.emit()

    def set_finished(self, text: str, *, success: bool) -> None:
        self._phase = "finished"
        self._status_text = text
        self._success = success
        self._indeterminate = False
        if success:
            self._progress = 100.0
        self._close_text = self.tr("Close")
        self.stateChanged.emit()

    @Property(str, constant=True)
    def projectName(self) -> str:
        return self._project_name

    @Property(str, constant=True)
    def folderText(self) -> str:
        return self._folder_text

    @Property(str, constant=True)
    def folderFull(self) -> str:
        return self._folder_full

    @Property(str, constant=True)
    def deviceName(self) -> str:
        return self._device_name

    @Property(str, constant=True)
    def deviceDetail(self) -> str:
        return self._device_detail

    @Property("QVariantList", constant=True)
    def rows(self) -> list[dict[str, Any]]:
        return self._rows

    @Property(int, constant=True)
    def totalCount(self) -> int:
        return len(self._rows)

    @Property(int, constant=True)
    def eligibleCount(self) -> int:
        return self._eligible_count

    @Property(int, constant=True)
    def blockedCount(self) -> int:
        return max(0, len(self._rows) - self._eligible_count)

    @Property(str, constant=True)
    def calloutText(self) -> str:
        if self._eligible_count:
            text = self.tr("{eligible_count} eligible data groups will be imported on confirm").format(eligible_count=self._eligible_count)
            blocked = len(self._rows) - self._eligible_count
            return self.tr("{text}; {blocked} blocked groups are skipped.").format(text=text, blocked=blocked) if blocked > 0 else f"{text}。"
        return self.tr("{rows} data groups cannot be imported yet. Add the required files, then confirm.").format(rows=len(self._rows))

    @Property(str, notify=stateChanged)
    def phase(self) -> str:
        return self._phase

    @Property(float, notify=stateChanged)
    def progress(self) -> float:
        return self._progress / 100.0

    @Property(str, notify=stateChanged)
    def progressText(self) -> str:
        return f"{round(self._progress)}%"

    @Property(bool, notify=stateChanged)
    def indeterminate(self) -> bool:
        return self._indeterminate

    @Property(str, notify=stateChanged)
    def statusText(self) -> str:
        return self._status_text

    @Property(bool, notify=stateChanged)
    def success(self) -> bool:
        return self._success

    @Property(bool, notify=stateChanged)
    def canConfirm(self) -> bool:
        return self._phase == "review" and self._eligible_count > 0

    @Property(bool, notify=stateChanged)
    def canClose(self) -> bool:
        return self._phase != "running"

    @Property(str, notify=stateChanged)
    def closeText(self) -> str:
        return self._close_text

    @Slot()
    def confirm(self) -> None:
        if self.canConfirm:
            self.confirmRequested.emit()

    @Slot()
    def close(self) -> None:
        if self.canClose:
            self.closeRequested.emit()

    @Slot()
    def startMove(self) -> None:
        self.moveRequested.emit()
