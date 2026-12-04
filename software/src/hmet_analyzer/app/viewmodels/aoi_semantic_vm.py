"""View-model for the YOLO semantic AOI dialog (AoiSemanticDialog.qml).

Holds the form state for creating or editing a pretrained-detector AOI and
builds the Bridge ``AoiSemanticSaveRequest``.  It never talks to the engine:
the hosting dialog forwards ``saveRequested`` to the AOI controller.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtGui import QColor

from hmet_analyzer.application.dto.aoi import AoiSemanticSaveRequest
from hmet_analyzer.app.theme.palette import COOL_CATEGORICAL, cool_tone, next_aoi_color
from PySide6.QtCore import QT_TRANSLATE_NOOP

DEFAULT_PALETTE = COOL_CATEGORICAL

# Standard BDD100k categories supported by BDD YOLO26s (raw labels and common aliases).
BDD100K_CLASSES = (
    "person",
    "pedestrian",
    "rider",
    "car",
    "truck",
    "bus",
    "train",
    "motor",
    "motorcycle",
    "bike",
    "bicycle",
    "traffic light",
    "traffic sign",
)

CUSTOM_PRESET = QT_TRANSLATE_NOOP("SemanticAoiViewModel", "Custom")

# Reference semantics: English label -> (default AOI name, target model classes).
# Labels and default names are shown through tr().
PRESET_CATEGORIES: dict[str, tuple[str, tuple[str, ...]]] = {
    QT_TRANSLATE_NOOP("SemanticAoiViewModel", "Vehicle"): ("Vehicle", ("car", "truck", "bus", "motor")),
    QT_TRANSLATE_NOOP("SemanticAoiViewModel", "Pedestrian"): ("Pedestrian", ("person", "pedestrian", "rider")),
    QT_TRANSLATE_NOOP("SemanticAoiViewModel", "Rider"): ("Rider", ("rider",)),
    QT_TRANSLATE_NOOP("SemanticAoiViewModel", "Traffic light"): ("Traffic light", ("traffic light",)),
    QT_TRANSLATE_NOOP("SemanticAoiViewModel", "Traffic sign"): ("Traffic sign", ("traffic sign",)),
    QT_TRANSLATE_NOOP("SemanticAoiViewModel", "Two-wheeler"): ("Two-wheeler", ("bike", "bicycle", "motor", "motorcycle", "rider")),
    QT_TRANSLATE_NOOP("SemanticAoiViewModel", "Truck"): ("Truck", ("truck",)),
    QT_TRANSLATE_NOOP("SemanticAoiViewModel", "Bus"): ("Bus", ("bus",)),
    QT_TRANSLATE_NOOP("SemanticAoiViewModel", "Train"): ("Train", ("train",)),
    CUSTOM_PRESET: ("", ()),
}

MODELS: tuple[tuple[str, str], ...] = (
    ("BDD100K YOLO26s", "bdd100k_yolo26s_det"),
)
DEFAULT_MODEL_ID = MODELS[0][1]
DEFAULT_CONFIDENCE = 0.25


def parse_classes(text: str) -> tuple[str, ...]:
    return tuple(part.strip().lower() for part in str(text or "").split(",") if part.strip())


class SemanticAoiViewModel(QObject):
    """Form state of the YOLO semantic AOI dialog."""

    formChanged = Signal()
    recordingsChanged = Signal()
    statusChanged = Signal()

    saveRequested = Signal(object)
    cancelRequested = Signal()
    moveRequested = Signal()
    modelSelectionRequested = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._project_id = ""
        self._current_recording_id = ""
        self._analysis_source_id = "original_scene"
        self._analysis_source_kind = "original_scene"
        self._source_display = ""
        self._editing_aoi_id: str | None = None
        self._preset_names = tuple(PRESET_CATEGORIES)
        self._preset_index = 0
        self._name = ""
        self._classes_text = ""
        self._color = DEFAULT_PALETTE[0]
        self._model_index = 0
        self._confidence = DEFAULT_CONFIDENCE
        self._scope_explicit = False
        self._recordings: tuple[dict[str, str], ...] = ()
        self._checked_ids: set[str] = set()
        self._error = ""
        self._busy = False
        self._supported = set(BDD100K_CLASSES)

    # ------------------------------------------------------------------
    # Inputs from the hosting dialog
    # ------------------------------------------------------------------
    def set_context(self, context: dict[str, Any] | None) -> None:
        ctx = context or {}
        self._project_id = str(ctx.get("project_id") or "")
        self._current_recording_id = str(ctx.get("current_recording_id") or "")
        self._analysis_source_id = str(ctx.get("analysis_source_id") or "original_scene")
        self._analysis_source_kind = str(ctx.get("analysis_source_kind") or "original_scene")
        self._source_display = str(ctx.get("analysis_source_display") or "")
        self.formChanged.emit()

    def set_recordings(
        self,
        recordings: Sequence[dict[str, str]],
        checked_ids: Sequence[str] = (),
        current_recording_id: str | None = None,
    ) -> None:
        """``recordings``: ``{"id", "label"}`` rows in display order."""
        if current_recording_id:
            self._current_recording_id = str(current_recording_id)
        self._recordings = tuple(
            {"id": str(r["id"]), "label": str(r.get("label") or r["id"])} for r in recordings
        )
        known = {r["id"] for r in self._recordings}
        self._checked_ids = {rid for rid in checked_ids if rid in known}
        self.recordingsChanged.emit()

    def begin_create(self, used_colors: Iterable[str] = ()) -> None:
        self._editing_aoi_id = None
        self._color = next_aoi_color(used_colors)
        self._scope_explicit = False
        self._model_index = 0
        self._confidence = DEFAULT_CONFIDENCE
        self._apply_preset(0)
        known = {r["id"] for r in self._recordings}
        self._checked_ids = {self._current_recording_id} & known
        self._error = ""
        self._busy = False
        self.recordingsChanged.emit()
        self.statusChanged.emit()

    def begin_edit(self, definition: Any) -> None:
        self._editing_aoi_id = str(getattr(definition, "aoi_id", "") or "").strip() or None
        self._name = str(getattr(definition, "name", "") or "")
        self._color = cool_tone(getattr(definition, "color_hex", ""), default=DEFAULT_PALETTE[0])
        variants = tuple(getattr(definition, "variants", ()) or ())
        variant = next((v for v in variants if getattr(v, "semantic_binding", None) is not None), None)
        self._preset_index = self._preset_names.index(CUSTOM_PRESET)
        self._scope_explicit = False
        if variant is not None:
            self._scope_explicit = str(getattr(variant, "scope_mode", "ALL") or "ALL").upper() != "ALL"
            binding = variant.semantic_binding
            classes = tuple(getattr(binding, "raw_class_names", ()) or ()) or tuple(
                getattr(binding, "target_classes", ()) or ()
            )
            self._classes_text = ", ".join(classes)
            model_id = str(getattr(binding, "model_asset_id", DEFAULT_MODEL_ID) or DEFAULT_MODEL_ID)
            self._model_index = next((i for i, m in enumerate(MODELS) if m[1] == model_id), 0)
            self._confidence = float(getattr(binding, "minimum_confidence", None) or DEFAULT_CONFIDENCE)
            known = {r["id"] for r in self._recordings}
            self._checked_ids = {
                str(rid) for rid in (getattr(variant, "recording_ids", ()) or ()) if str(rid) in known
            }
            wanted = set(parse_classes(self._classes_text))
            for i, (preset, (_name, preset_classes)) in enumerate(PRESET_CATEGORIES.items()):
                if preset != CUSTOM_PRESET and set(preset_classes) == wanted:
                    self._preset_index = i
                    break
        else:
            self._apply_preset(0, emit=False)
        self._error = ""
        self._busy = False
        self.formChanged.emit()
        self.recordingsChanged.emit()
        self.statusChanged.emit()

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self.statusChanged.emit()

    # ------------------------------------------------------------------
    # Payload / validation (also used by the dialog's public API)
    # ------------------------------------------------------------------
    def selected_recording_ids(self) -> tuple[str, ...]:
        return tuple(r["id"] for r in self._recordings if r["id"] in self._checked_ids)

    def validate(self) -> tuple[bool, str]:
        if not self._name.strip():
            return False, self.tr("The AOI name cannot be empty")
        classes = parse_classes(self._classes_text)
        if not classes:
            return False, self.tr("Select at least one model class")
        unsupported = [c for c in classes if c not in self._supported]
        if unsupported:
            return False, self.tr("The current model does not support class: {value}").format(value=', '.join(unsupported))
        if self._scope_explicit and not self.selected_recording_ids():
            return False, self.tr("Select at least one recording")
        if not QColor(self._color.strip()).isValid():
            return False, self.tr("Invalid colour format, e.g. #3B82F6")
        return True, ""

    def build_payload(self) -> AoiSemanticSaveRequest:
        scope_mode = "EXPLICIT" if self._scope_explicit else "ALL"
        return AoiSemanticSaveRequest(
            project_id=self._project_id,
            aoi_id=self._editing_aoi_id,
            name=self._name.strip(),
            target_classes=parse_classes(self._classes_text),
            color_hex=self._color.strip().upper() or DEFAULT_PALETTE[0],
            model_asset_id=MODELS[self._model_index][1],
            minimum_confidence=float(self._confidence),
            scope_mode=scope_mode,
            recording_ids=self.selected_recording_ids() if self._scope_explicit else (),
            analysis_source_id=self._analysis_source_id or "original_scene",
            analysis_source_kind=self._analysis_source_kind or "original_scene",
        )

    # ------------------------------------------------------------------
    # QML properties
    # ------------------------------------------------------------------
    @Property(bool, notify=formChanged)
    def isEditMode(self) -> bool:
        return self._editing_aoi_id is not None

    @Property(str, notify=formChanged)
    def sourceText(self) -> str:
        return self._source_display

    @Property("QVariantList", constant=True)
    def presetOptions(self) -> list[str]:
        return [self.tr(name) for name in self._preset_names]

    @Property(int, notify=formChanged)
    def presetIndex(self) -> int:
        return self._preset_index

    @Property(str, notify=formChanged)
    def name(self) -> str:
        return self._name

    @Property(str, notify=formChanged)
    def classesText(self) -> str:
        return self._classes_text

    @Property("QVariantList", constant=True)
    def supportedClasses(self) -> list[str]:
        return list(BDD100K_CLASSES)

    @Property("QVariantList", notify=formChanged)
    def selectedClasses(self) -> list[str]:
        return list(parse_classes(self._classes_text))

    @Property(str, notify=formChanged)
    def color(self) -> str:
        return self._color

    @Property("QVariantList", constant=True)
    def palette(self) -> list[str]:
        return list(DEFAULT_PALETTE)

    @Property("QVariantList", constant=True)
    def modelOptions(self) -> list[str]:
        return [label for label, _id in MODELS]

    @Property(int, notify=formChanged)
    def modelIndex(self) -> int:
        return self._model_index

    @Property(float, notify=formChanged)
    def confidence(self) -> float:
        return self._confidence

    @Property(int, notify=formChanged)
    def scopeIndex(self) -> int:
        return 1 if self._scope_explicit else 0

    @Property("QVariantList", notify=recordingsChanged)
    def recordings(self) -> list[dict[str, Any]]:
        return [dict(r, checked=r["id"] in self._checked_ids) for r in self._recordings]

    @Property(str, notify=recordingsChanged)
    def recordingSummary(self) -> str:
        return self.tr("{value} / {recordings} selected").format(value=len(self.selected_recording_ids()), recordings=len(self._recordings))

    @Property(str, notify=statusChanged)
    def errorText(self) -> str:
        return self._error

    @Property(bool, notify=statusChanged)
    def busy(self) -> bool:
        return self._busy

    # ------------------------------------------------------------------
    # QML slots
    # ------------------------------------------------------------------
    def _apply_preset(self, index: int, *, emit: bool = True) -> None:
        self._preset_index = max(0, min(len(self._preset_names) - 1, int(index)))
        default_name, classes = PRESET_CATEGORIES[self._preset_names[self._preset_index]]
        self._name = self.tr(default_name) if default_name else ""
        self._classes_text = ", ".join(classes)
        if emit:
            self.formChanged.emit()

    def _clear_error(self) -> None:
        if self._error:
            self._error = ""
            self.statusChanged.emit()

    @Slot(int)
    def setPresetIndex(self, index: int) -> None:
        self._apply_preset(index)
        self._clear_error()

    @Slot(str)
    def setName(self, text: str) -> None:
        if text != self._name:
            self._name = str(text)
            self.formChanged.emit()
            self._clear_error()

    @Slot(str)
    def setClassesText(self, text: str) -> None:
        if text != self._classes_text:
            self._classes_text = str(text)
            self.formChanged.emit()
            self._clear_error()

    @Slot(str)
    def toggleClass(self, cls: str) -> None:
        current = list(parse_classes(self._classes_text))
        cls = str(cls).strip().lower()
        if cls in current:
            current.remove(cls)
        else:
            current.append(cls)
        self.setClassesText(", ".join(current))

    @Slot(str)
    def setColor(self, value: str) -> None:
        if value != self._color:
            self._color = str(value)
            self.formChanged.emit()
            self._clear_error()

    @Slot(int)
    def setModelIndex(self, index: int) -> None:
        self._model_index = max(0, min(len(MODELS) - 1, int(index)))
        self.formChanged.emit()

    @Slot(float)
    def setConfidence(self, value: float) -> None:
        self._confidence = round(max(0.05, min(0.95, float(value))), 2)
        self.formChanged.emit()

    @Slot(int)
    def setScopeIndex(self, index: int) -> None:
        self._scope_explicit = int(index) == 1
        self.formChanged.emit()
        self._clear_error()

    @Slot(str)
    def toggleRecording(self, recording_id: str) -> None:
        rid = str(recording_id)
        if rid in self._checked_ids:
            self._checked_ids.discard(rid)
        else:
            self._checked_ids.add(rid)
        self.recordingsChanged.emit()
        self._clear_error()

    @Slot(bool)
    def setAllRecordings(self, checked: bool) -> None:
        self._checked_ids = {r["id"] for r in self._recordings} if checked else set()
        self.recordingsChanged.emit()
        self._clear_error()

    @Slot()
    def save(self) -> None:
        if self._busy:
            return
        valid, message = self.validate()
        if not valid:
            self._error = message
            self.statusChanged.emit()
            return
        self._clear_error()
        self.saveRequested.emit(self.build_payload())

    @Slot()
    def cancel(self) -> None:
        if not self._busy:
            self.cancelRequested.emit()

    @Slot()
    def startMove(self) -> None:
        self.moveRequested.emit()

    @Slot()
    def manageModels(self) -> None:
        self.modelSelectionRequested.emit()
