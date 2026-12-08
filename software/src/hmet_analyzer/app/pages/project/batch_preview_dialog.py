"""QML-hosted review dialog for the two-stage batch import workflow."""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QDialog, QVBoxLayout, QWidget

from hmet_analyzer.application.dto.project import (
    BatchSourceCheckView,
    CreateProjectDraft,
)
from hmet_analyzer.app.qml.page_host import QML_PAGES_DIR, QmlPageHost
from hmet_analyzer.app.viewmodels._device_names import custom_device_name
from hmet_analyzer.app.viewmodels.import_review_vm import ImportReviewViewModel
from PySide6.QtCore import QCoreApplication, QT_TRANSLATE_NOOP

# Adapter-id to device display name for the review summary.
DEVICE_DISPLAY_NAMES: dict[str, str] = {
    "sol_glasses": "Sol Glasses",
    "ais_class4": "AIS Glasses (AIS Class 4)",
    "mindlink": "MindLink (AdHawk)",
}
_UNKNOWN_DEVICE_LABEL = QT_TRANSLATE_NOOP("BatchPreviewDialog", "Unknown device")
_AUTO_DEVICE_LABEL = QT_TRANSLATE_NOOP("BatchPreviewDialog", "Auto-detect")


def _translate_finished_message(message: str) -> str:
    """Translate fixed status lines while preserving dynamic details verbatim."""
    translated_lines: list[str] = []
    for line in message.split("\n"):
        if line == "Import incomplete — no recordings were created.":
            line = QCoreApplication.translate("BatchPreviewDialog", "Import incomplete; no recordings were created.")
        elif line == "Failed groups:":
            line = QCoreApplication.translate("BatchPreviewDialog", "Data groups that failed to import:")
        elif line == "Groups blocked by re-inspection:":
            line = QCoreApplication.translate("BatchPreviewDialog", "Data groups that could not be imported after re-check:")
        elif line == "Re-inspection blocked:":
            line = QCoreApplication.translate("BatchPreviewDialog", "Re-check failed:")
        else:
            completed = re.fullmatch(r"Completed: (\d+) imported, (\d+) skipped\.", line)
            failed = re.fullmatch(r"(\d+) failed\.", line)
            blocked = re.fullmatch(r"(\d+) blocked by re-inspection\.", line)
            empty_project = re.fullmatch(r"Project '(.*)' was created but is empty\.", line)
            changed_source = re.fullmatch(
                r"• (.+): source data changed after confirmation", line
            )
            if completed:
                line = QCoreApplication.translate("BatchPreviewDialog", "Done: {value} imported, {value2} skipped.").format(value=completed.group(1), value2=completed.group(2))
            elif failed:
                line = QCoreApplication.translate("BatchPreviewDialog", "{value} data group(s) failed to import.").format(value=failed.group(1))
            elif blocked:
                line = QCoreApplication.translate("BatchPreviewDialog", "{value} data group(s) failed the re-check.").format(value=blocked.group(1))
            elif empty_project:
                line = QCoreApplication.translate("BatchPreviewDialog", "Project “{value}” was created but has no recordings.").format(value=empty_project.group(1))
            elif changed_source:
                line = QCoreApplication.translate("BatchPreviewDialog", "• {value}: the source data changed after confirmation").format(value=changed_source.group(1))
            elif line.startswith("Import failed:"):
                detail = line[len("Import failed:"):].lstrip()
                if detail == "Project already exists at the selected analysis path":
                    detail = QCoreApplication.translate("BatchPreviewDialog", "This project already exists in the selected analysis path")
                line = QCoreApplication.translate("BatchPreviewDialog", "Import failed: {detail}").format(detail=detail)
            elif line.endswith(" (can retry)"):
                line = QCoreApplication.translate("BatchPreviewDialog", "{value} (can retry)").format(value=line[:-len(' (can retry)')])
        translated_lines.append(line)
    return "\n".join(translated_lines)


class BatchPreviewDialog(QDialog):
    """Show the read-only source inventory before any V01 import is started."""

    import_confirmed = Signal()

    def __init__(
        self,
        draft: CreateProjectDraft,
        preview: BatchSourceCheckView,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.draft = draft
        self.preview = preview
        self._import_started = False
        self.setObjectName("batchPreviewDialog")
        self.setWindowTitle(QCoreApplication.translate("BatchPreviewDialog", "Import check"))
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self.setMinimumSize(860, 560)
        self.resize(1040, 680)

        adapter_id = (draft.adapter_id or "").strip()
        adapter_key = adapter_id.casefold()
        if adapter_key == "auto":
            device_name = QCoreApplication.translate("BatchPreviewDialog", _AUTO_DEVICE_LABEL)
            counts: dict[str, int] = {}
            for grp in preview.groups:
                gk = str(getattr(grp, "adapter_id", "") or "").strip().casefold()
                if gk and gk != "unknown":
                    label = DEVICE_DISPLAY_NAMES.get(gk) or custom_device_name(gk) or gk
                    counts[label] = counts.get(label, 0) + 1
            if counts:
                summary_parts = ", ".join(f"{n} {name}" for name, n in counts.items())
                device_detail = QCoreApplication.translate(
                    "BatchPreviewDialog", "Device adapter: auto ({summary})"
                ).format(summary=summary_parts)
            else:
                device_detail = QCoreApplication.translate(
                    "BatchPreviewDialog", "Device adapter: {value}"
                ).format(value="auto")
        else:
            device_name = (
                DEVICE_DISPLAY_NAMES.get(adapter_key)
                or custom_device_name(adapter_key)
                or QCoreApplication.translate("BatchPreviewDialog", _UNKNOWN_DEVICE_LABEL)
            )
            device_detail = QCoreApplication.translate(
                "BatchPreviewDialog", "Device adapter: {value}"
            ).format(value=adapter_id or QCoreApplication.translate("BatchPreviewDialog", "unknown"))

        self.vm = ImportReviewViewModel(
            project_name=draft.name,
            folder_text=self._short_path(preview.parent_dir),
            folder_full=str(preview.parent_dir),
            device_name=device_name,
            device_detail=device_detail,
            groups=preview.groups,
            eligible_count=preview.eligible_count,
            parent=self,
        )
        self.vm.confirmRequested.connect(self._confirm)
        self.vm.closeRequested.connect(self.reject)
        self.vm.moveRequested.connect(self._start_window_move)

        self.page = QmlPageHost(None, QML_PAGES_DIR / "ImportReviewDialog.qml", self.vm, self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.page)

    @staticmethod
    def _short_path(path: Path) -> str:
        parts = path.resolve().parts
        if len(parts) <= 3:
            return str(path)
        return "…/" + "/".join(parts[-3:])

    def _start_window_move(self) -> None:
        handle = self.windowHandle()
        if handle is not None:
            handle.startSystemMove()

    def _confirm(self) -> None:
        self._import_started = True
        self.vm.set_running(QCoreApplication.translate("BatchPreviewDialog", "Preparing project…"), 0.0)
        self.import_confirmed.emit()

    def set_progress(self, group_name: str, percent: float) -> None:
        self.vm.set_running(QCoreApplication.translate("BatchPreviewDialog", "Importing {group_name}").format(group_name=group_name), percent)

    def set_opening_project(self) -> None:
        """Keep the import dialog responsive while its project is activated."""
        self._import_started = True
        self.vm.set_running(QCoreApplication.translate("BatchPreviewDialog", "Opening the imported project…"), 100.0, indeterminate=True)

    def set_finished(self, message: str, *, success: bool) -> None:
        self._import_started = False
        self.vm.set_finished(_translate_finished_message(message), success=success)

    def reject(self) -> None:
        # Esc must not dismiss the dialog while an import owns it.
        if not self._import_started:
            super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._import_started:
            event.ignore()
            return
        super().closeEvent(event)
