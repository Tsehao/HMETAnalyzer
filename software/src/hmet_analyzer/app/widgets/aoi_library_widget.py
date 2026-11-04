"""Persistent AOI Library view with Recording group and resolution status."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.application.dto.aoi import AoiDefinitionView, AoiResolvedReferenceView


class AoiLibraryWidget(QWidget):
    aoi_selected = Signal(str)
    edit_group_requested = Signal(str, str)
    edit_scope_requested = Signal(str, str)
    create_override_requested = Signal(str)
    delete_override_requested = Signal(str)
    create_group_requested = Signal(str)
    delete_aoi_requested = Signal(str)
    new_aoi_requested = Signal()

    status_label_type = QLabel

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiLibrary")
        self.setMinimumWidth(300)
        self.setMaximumWidth(390)
        self._aois: tuple[AoiDefinitionView, ...] = ()
        self._current_recording_id: str | None = None
        self._resolution: AoiResolvedReferenceView | None = None
        self._asset_root: Path | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(QLabel("AOI library", objectName="aoiLibraryTitle"))
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("aoiLibrarySearch")
        self.search_edit.setPlaceholderText("⌕  Search AOIs...")
        self.search_edit.textChanged.connect(self._render)
        layout.addWidget(self.search_edit)
        self.new_aoi_btn = QPushButton("＋  New AOI")
        self.new_aoi_btn.setObjectName("aoiNewButton")
        self.new_aoi_btn.clicked.connect(self.new_aoi_requested.emit)
        layout.addWidget(self.new_aoi_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        scroll = QScrollArea()
        scroll.setObjectName("aoiLibraryScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("aoiLibraryContent")
        self.library_items_layout = QVBoxLayout(content)
        self.library_items_layout.setContentsMargins(0, 4, 0, 0)
        self.library_items_layout.setSpacing(5)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        self.library_total = QLabel("Total AOIs: 0")
        self.library_total.setObjectName("aoiLibraryTotal")
        layout.addWidget(self.library_total)

    def set_aois(self, aois: Sequence[AoiDefinitionView]) -> None:
        self._aois = tuple(aois)
        self._render()

    def set_current_recording(self, recording_id: str | None) -> None:
        # Recording refreshes fire repeatedly while a page loads; rebuilding
        # every AOI card (with preview images) for an unchanged recording was
        # a visible part of the first Review entry stall.
        if recording_id == getattr(self, "_current_recording_id", object()) and getattr(
            self, "_rendered_once", False
        ):
            return
        self._current_recording_id = recording_id
        self._render()
        self._rendered_once = True

    def set_resolution(self, resolution: AoiResolvedReferenceView | None) -> None:
        self._resolution = resolution
        self._render()

    def set_asset_root(self, root: str | Path | None) -> None:
        """Set the project root used to resolve persisted AOI preview assets."""
        self._asset_root = Path(root).expanduser().resolve() if root else None
        self._render()

    def _render(self) -> None:
        while self.library_items_layout.count():
            item = self.library_items_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        query = self.search_edit.text().strip().lower()
        visible = tuple(aoi for aoi in self._aois if not query or query in aoi.name.lower())
        if not visible:
            empty = QLabel("No AOIs in library")
            empty.setObjectName("aoiLibraryEmpty")
            empty.setMinimumHeight(60)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.library_items_layout.addWidget(empty)
        for aoi in visible:
            self.library_items_layout.addWidget(self._aoi_card(aoi))
        self.library_items_layout.addStretch()
        self.library_total.setText(f"Total AOIs: {len(self._aois)}")

    def _aoi_card(self, aoi: AoiDefinitionView) -> QFrame:
        card = QFrame()
        card.setObjectName("aoiLibraryItemCard")
        card.setFrameShape(QFrame.Shape.StyledPanel)
        card.setFrameShadow(QFrame.Shadow.Raised)
        card.setLineWidth(1)
        # Keep every card inside the fixed-width library column even when an
        # AOI name, group id, or recording id is unusually long.
        card.setMaximumWidth(self.maximumWidth())
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(10, 8, 10, 8)
        card_layout.setSpacing(5)
        header = QHBoxLayout()
        select = QPushButton(aoi.name)
        select.setObjectName("aoiLibraryItemName")
        select.setFlat(True)
        select.clicked.connect(lambda: self.aoi_selected.emit(aoi.aoi_id))
        header.addWidget(select)
        header.addStretch()
        color = QLabel()
        color.setFixedSize(12, 12)
        color.setStyleSheet(f"background-color: {aoi.color_hex}; border-radius: 6px;")
        header.addWidget(color)
        thumbnail = QLabel()
        thumbnail.setObjectName("aoiLibraryThumbnail")
        thumbnail.setFixedSize(76, 58)
        thumbnail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumbnail.setStyleSheet(
            "QLabel { background: #F3F6FA; border: 1px solid #D7DEE8; border-radius: 5px; color: #7A8696; }"
        )
        thumbnail.setText("No preview")
        semantic_binding = next(
            (
                getattr(variant, "semantic_binding", None)
                for variant in aoi.variants
                if getattr(variant, "semantic_binding", None) is not None
            ),
            None,
        )
        preview_path = self._object_preview_path(aoi)
        if preview_path is not None:
            pixmap = QPixmap(str(preview_path))
            if not pixmap.isNull():
                thumbnail.setText("")
                thumbnail.setPixmap(
                    pixmap.scaled(
                        thumbnail.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
        elif semantic_binding is not None:
            # Semantic (YOLO) AOIs have no frame reference yet: mark the
            # thumbnail slot with the detector kind instead of "No preview".
            thumbnail.setText("YOLO")
            f = thumbnail.font()
            f.setBold(True)
            thumbnail.setFont(f)
        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        header_row.addWidget(thumbnail)
        header_row.addLayout(header, 1)
        card_layout.addLayout(header_row)

        status = QLabel(self._status_for(aoi))
        status.setObjectName("aoiLibraryStatus")
        status.setWordWrap(True)
        card_layout.addWidget(status)
        if semantic_binding is not None:
            classes = tuple(getattr(semantic_binding, "raw_class_names", ()) or ())
            if classes:
                classes_label = QLabel("识别目标: " + ", ".join(classes))
                classes_label.setObjectName("aoiLibrarySemanticClasses")
                classes_label.setWordWrap(True)
                card_layout.addWidget(classes_label)
        if aoi.description.strip():
            description = QLabel(aoi.description.strip())
            description.setObjectName("aoiLibraryDescription")
            description.setWordWrap(True)
            description.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            card_layout.addWidget(description)
        resolution = self._resolution if self._resolution and self._resolution.aoi_id == aoi.aoi_id else None
        if resolution is not None:
            if resolution.reference_type == "OVERRIDE":
                source_text = f"{self._current_recording_id or 'Recording'} recording override"
            else:
                source_text = f"Group reference from {resolution.source_recording_id or '—'}"
            frame_text = f" · Frame {resolution.frame_idx}" if resolution.frame_idx is not None else ""
            resolution_label = QLabel(
                f"Reference source: {source_text}{frame_text}",
                objectName="aoiLibraryResolution",
            )
            resolution_label.setWordWrap(True)
            card_layout.addWidget(resolution_label)
        group_count = QLabel(
            f"{len(aoi.variants)} recording group" + ("s" if len(aoi.variants) != 1 else ""),
            objectName="aoiLibraryGroupCount",
        )
        group_count.setWordWrap(True)
        card_layout.addWidget(group_count)
        references = QLabel(f"References: {len(aoi.references)}")
        references.setObjectName("aoiLibraryItemRef")
        references.setWordWrap(True)
        card_layout.addWidget(references)

        for variant in aoi.variants:
            toggle = QToolButton()
            toggle.setText(f"Recording group · {variant.variant_id}")
            toggle.setCheckable(True)
            toggle.setChecked(False)
            toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            details = QWidget()
            details_layout = QVBoxLayout(details)
            details_layout.setContentsMargins(12, 0, 0, 0)
            scope = "All recordings / future recordings" if variant.scope_mode == "ALL" else ", ".join(variant.recording_ids)
            scope_label = QLabel(f"Scope: {scope}", objectName="aoiLibraryGroupDetail")
            scope_label.setWordWrap(True)
            details_layout.addWidget(scope_label)
            group_reference_label = QLabel(
                f"Group reference: {variant.canonical_recording_id or 'not set'}",
                objectName="aoiLibraryGroupDetail",
            )
            group_reference_label.setWordWrap(True)
            details_layout.addWidget(group_reference_label)
            override_by_recording = {
                item.recording_id: item
                for item in variant.overrides
                if item.active
            }
            group_recordings = (
                tuple(variant.recording_ids)
                if variant.scope_mode == "EXPLICIT"
                else ((self._current_recording_id,) if self._current_recording_id else ())
            )
            for recording_id in group_recordings:
                if recording_id in override_by_recording:
                    detail = "Recording override"
                elif recording_id == variant.canonical_recording_id:
                    detail = "Group reference"
                else:
                    detail = "Uses group reference"
                detail_label = QLabel(
                    f"{recording_id}: {detail}",
                    objectName="aoiLibraryGroupDetail",
                )
                detail_label.setWordWrap(True)
                details_layout.addWidget(detail_label)
            edit = QPushButton("Edit group reference")
            edit.clicked.connect(lambda _checked=False, aid=aoi.aoi_id, vid=variant.variant_id: self.edit_group_requested.emit(aid, vid))
            details_layout.addWidget(edit)
            scope_edit = QPushButton("Edit recording scope")
            scope_edit.clicked.connect(lambda _checked=False, aid=aoi.aoi_id, vid=variant.variant_id: self.edit_scope_requested.emit(aid, vid))
            details_layout.addWidget(scope_edit)
            details.setVisible(False)
            toggle.toggled.connect(details.setVisible)
            card_layout.addWidget(toggle)
            card_layout.addWidget(details)

        add_group = QPushButton("＋ Add recording group")
        add_group.clicked.connect(lambda: self.create_group_requested.emit(aoi.aoi_id))
        card_layout.addWidget(add_group)

        override = QPushButton("Create recording override")
        override.clicked.connect(lambda: self.create_override_requested.emit(aoi.aoi_id))
        card_layout.addWidget(override)

        delete = QPushButton("Delete AOI")
        delete.setObjectName("aoiLibraryDeleteButton")
        delete.setToolTip("Delete this AOI from the library after confirmation.")
        delete.clicked.connect(lambda: self.delete_aoi_requested.emit(aoi.aoi_id))
        card_layout.addWidget(delete)
        return card

    def _object_preview_path(self, aoi: AoiDefinitionView) -> Path | None:
        if self._asset_root is None:
            return None
        root = self._asset_root
        for reference in aoi.references:
            relative = reference.metadata.get("object_image_rel_path")
            if not relative:
                continue
            candidate = Path(str(relative))
            bases = (root, root / "derived" / "aoi_library")
            for base in bases:
                try:
                    resolved = (base / candidate).resolve()
                    resolved.relative_to(base.resolve())
                except (OSError, ValueError):
                    continue
                if resolved.is_file():
                    return resolved
        return None

    def _status_for(self, aoi: AoiDefinitionView) -> str:
        semantic_label = str(getattr(aoi, "semantic_label", "") or "").strip()
        if semantic_label:
            return f"Custom semantic AOI · {semantic_label}"
        resolution = self._resolution if self._resolution and self._resolution.aoi_id == aoi.aoi_id else None
        if resolution is None:
            return "No reference"
        if resolution.reference_type == "OVERRIDE":
            return "Recording override"
        if resolution.source_recording_id == self._current_recording_id:
            return "Group reference"
        return "Uses group reference"
