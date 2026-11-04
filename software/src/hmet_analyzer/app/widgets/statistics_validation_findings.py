"""Compact validation findings table for the Statistics Recipe page."""

from __future__ import annotations

from PySide6.QtWidgets import QTableWidget, QTableWidgetItem


class ValidationFindingsWidget(QTableWidget):
    HEADERS = ("Severity", "Code", "Message")

    def __init__(self, parent=None) -> None:
        super().__init__(0, len(self.HEADERS), parent)
        self.setObjectName("statisticsValidationTable")
        self.setHorizontalHeaderLabels(self.HEADERS)
        self.setAlternatingRowColors(True)
        self.setWordWrap(True)

    def set_findings(self, findings) -> None:
        self.setRowCount(0)
        for finding in findings:
            row = self.rowCount()
            self.insertRow(row)
            for column, value in enumerate((finding.severity, finding.code, finding.message)):
                self.setItem(row, column, QTableWidgetItem(str(value)))
