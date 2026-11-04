"""Main-thread-only FigureSpec renderer with a table-equivalent fallback."""

from __future__ import annotations

from math import cos, sin

from PySide6.QtCore import QThread, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from hmet_analyzer.app.themes.analysis_light_theme import (
    ANALYSIS_LIGHT_ACCENT,
    ANALYSIS_LIGHT_BORDER,
    ANALYSIS_LIGHT_CARD,
    ANALYSIS_LIGHT_MUTED,
    ANALYSIS_LIGHT_TEXT,
)

try:  # Matplotlib is an optional GUI extra; the table remains the fallback.
    from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
    from matplotlib.figure import Figure
    from headgaze_v01.application.statistics_rtgct_renderer import draw_rtgct_figure
except Exception:  # pragma: no cover - exercised only in minimal headless envs
    FigureCanvasQTAgg = None
    Figure = None
    draw_rtgct_figure = None


class StatisticsFigureCanvas(QWidget):
    """Render immutable FigureSpec data; no worker is allowed to call this."""

    def __init__(self, parent=None, *, show_data_table: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("statisticsFigureCanvas")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self.caption = QLabel("No figure computed", objectName="statisticsMuted")
        self.caption.setWordWrap(True)
        self.caption.setToolTip(self.caption.text())
        layout.addWidget(self.caption)
        self._mpl_canvas = None
        self._preview_full_tick_labels: dict[object, tuple[tuple[float, ...], tuple[str, ...]]] = {}
        if FigureCanvasQTAgg is not None and Figure is not None:
            self._figure = Figure(
                figsize=(5.0, 3.0),
                dpi=100,
                facecolor=ANALYSIS_LIGHT_CARD,
            )
            self._mpl_canvas = FigureCanvasQTAgg(self._figure)
            self._mpl_canvas.setObjectName("statisticsMatplotlibCanvas")
            self._mpl_canvas.setMinimumHeight(180)
            self._mpl_canvas.mpl_connect(
                "resize_event",
                self._on_matplotlib_canvas_resize,
            )
            layout.addWidget(self._mpl_canvas, 1)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(("Field", "Value"))
        self.table.setObjectName("statisticsFigureDataTable")
        layout.addWidget(self.table, 1)
        self._show_data_table = bool(show_data_table)
        self.table.setVisible(self._show_data_table)
        self.figure_spec: dict = {}
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._apply_preview_layout)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._schedule_preview_layout()

    def _on_matplotlib_canvas_resize(self, _event) -> None:
        # Caption wrapping or a visible data table can change the canvas size
        # without resizing this outer widget. Matplotlib's resize event tracks
        # that inner geometry without creating a draw-event feedback loop.
        self._schedule_preview_layout()

    def _schedule_preview_layout(self) -> None:
        kind = str(self.figure_spec.get("figure_type", "table")).lower()
        if self._mpl_canvas is not None and self._figure.axes and kind != "radial_transition":
            self._layout_timer.start(0)

    def set_figure_spec(self, spec) -> None:
        # FigureCanvasQTAgg owns Qt objects and must only be touched from the
        # GUI thread.  Workers deliver a serialisable FigureSpec and the
        # controller invokes this method on the page's main thread.
        app = QApplication.instance()
        if app is not None and QThread.currentThread() != app.thread():
            return
        self.figure_spec = dict(spec or {})
        kind = str(self.figure_spec.get("figure_type") or self.figure_spec.get("kind") or "table").lower()
        caption_text = str(self.figure_spec.get("title") or (
                f"{kind} · {self.figure_spec.get('metric_id', '')} · {self.figure_spec.get('normalisation', 'count')}"
            ))
        self.caption.setText(caption_text)
        self.caption.setToolTip(caption_text)
        if kind == "radial_transition" and self._mpl_canvas is None:
            caption_text = (
                f"{self.figure_spec.get('title') or 'RTGCT'} · Matplotlib is unavailable; this figure cannot be rendered."
            )
            self.caption.setText(caption_text)
            self.caption.setToolTip(caption_text)
        self.table.setVisible(self._show_data_table and kind != "radial_transition")
        self._render_matplotlib()
        if kind == "radial_transition" and draw_rtgct_figure is not None:
            self.table.setRowCount(0)
            return
        rows = self.figure_spec.get("table_rows", [])
        self.table.setRowCount(0)
        for row in rows:
            for key, value in row.items():
                index = self.table.rowCount()
                self.table.insertRow(index)
                self.table.setItem(index, 0, QTableWidgetItem(str(key)))
                self.table.setItem(index, 1, QTableWidgetItem(str(value)))

    def clear_figure(self, message: str) -> None:
        self.figure_spec = {}
        self.caption.setText(message)
        self.caption.setToolTip(str(message))
        self.table.setRowCount(0)

    def _render_matplotlib(self) -> None:
        if self._mpl_canvas is None:
            return
        figure = self._figure
        kind = str(self.figure_spec.get("figure_type", "table")).lower()
        if kind == "radial_transition":
            figure.patch.set_facecolor(ANALYSIS_LIGHT_CARD)
            draw_rtgct_figure(figure, self.figure_spec)
            self._style_axes(figure)
            self._mpl_canvas.draw_idle()
            return
        has_plot = kind not in {"table", ""} and (
            bool(self.figure_spec.get("y"))
            or bool(self.figure_spec.get("table_rows"))
        )
        if not has_plot:
            figure.clear()
            self._preview_full_tick_labels = {}
            self._mpl_canvas.setToolTip("")
            figure.patch.set_facecolor(ANALYSIS_LIGHT_CARD)
            axis = figure.add_axes((0, 0, 1, 1))
            axis.set_facecolor(ANALYSIS_LIGHT_CARD)
            axis.set_xlim(0, 1)
            axis.set_ylim(0, 1)
            axis.axis("off")
            for offset in [index / 20 for index in range(-20, 40)]:
                axis.plot(
                    (offset, offset + 1),
                    (0, 1),
                    color="#E9E3D7",
                    linewidth=0.65,
                    zorder=0,
                )
            self._mpl_canvas.draw_idle()
            return

        figure.clear()
        self._preview_full_tick_labels = {}
        figure.patch.set_facecolor(ANALYSIS_LIGHT_CARD)
        axis = figure.add_subplot(111)
        axis.set_facecolor(ANALYSIS_LIGHT_CARD)
        kind = str(self.figure_spec.get("figure_type", "table")).lower()
        x = list(self.figure_spec.get("x", ()) or ())
        y = [float(value) for value in (self.figure_spec.get("y", ()) or ())]
        rows = list(self.figure_spec.get("table_rows", ()) or ())
        if kind in {"bar", "column"} and y:
            axis.bar(range(len(y)), y, color=ANALYSIS_LIGHT_ACCENT, alpha=0.86)
            axis.set_xticks(range(len(x)), [str(value) for value in x], rotation=25, ha="right")
        elif kind in {"violin", "violinplot"}:
            values = [list(row.get("values", ())) for row in rows if row.get("values")]
            if values:
                axis.violinplot(values, showmeans=True, showmedians=True)
                axis.set_xticks(range(1, len(values) + 1), [str(row.get("group_id", index + 1)) for index, row in enumerate(rows) if row.get("values")], rotation=25, ha="right")
        elif kind in {"scatter", "scatterplot"} and y:
            axis.scatter(range(len(y)), y, color=ANALYSIS_LIGHT_ACCENT, alpha=0.84)
            axis.set_xticks(range(len(x)), [str(value) for value in x], rotation=25, ha="right")
        elif kind in {"line", "curve"} and y:
            axis.plot(range(len(y)), y, color=ANALYSIS_LIGHT_ACCENT, marker="o", linewidth=2)
            axis.set_xticks(range(len(x)), [str(value) for value in x], rotation=25, ha="right")
        elif kind in {"donut", "ring", "pie"} and y and sum(y) > 0:
            axis.pie(y, labels=[str(value) for value in x], startangle=90, wedgeprops={"width": 0.42, "edgecolor": "white"})
        elif y:
            axis.plot(range(len(y)), y, color=ANALYSIS_LIGHT_ACCENT, marker="o")
            axis.set_xticks(range(len(x)), [str(value) for value in x], rotation=25, ha="right")
        axis.tick_params(axis="both", colors=ANALYSIS_LIGHT_MUTED, labelsize=9)
        for spine in axis.spines.values():
            spine.set_color(ANALYSIS_LIGHT_BORDER)
        axis.grid(axis="y", color="#E9E3D7", linewidth=0.8)
        self._style_axes(figure)
        self._capture_preview_tick_labels(figure)
        self._apply_preview_layout()

    def _apply_preview_layout(self) -> None:
        """Fit only the in-app preview axes to current tick and caption metrics."""
        if self._mpl_canvas is None or not self._figure.axes:
            return
        if str(self.figure_spec.get("figure_type", "table")).lower() == "radial_transition":
            return
        figure = self._figure
        # Restore the original category text before measuring. The saved
        # FigureSpec remains untouched; only the labels drawn in this preview
        # are shortened when the available plot width cannot fit them.
        for axis, (positions, labels) in self._preview_full_tick_labels.items():
            if axis not in figure.axes:
                continue
            axis.set_xticks(positions, labels=labels, rotation=25, ha="right")
        self._mpl_canvas.draw()
        renderer = figure.canvas.get_renderer()
        for axis, (positions, labels) in self._preview_full_tick_labels.items():
            if axis not in figure.axes or not labels:
                continue
            slot_width = max(20.0, axis.bbox.width / len(labels) * 0.66)
            rotation = 25.0
            radians = rotation * 3.141592653589793 / 180.0
            display_labels = tuple(
                self._elide_preview_tick_label(
                    renderer,
                    label,
                    axis.get_xticklabels()[index].get_fontproperties(),
                    slot_width,
                    rotation_radians=radians,
                )
                for index, label in enumerate(labels)
            )
            axis.set_xticks(positions, labels=display_labels, rotation=rotation, ha="right")
        self._figure.tight_layout(pad=0.9)
        self._mpl_canvas.draw()

    def _capture_preview_tick_labels(self, figure) -> None:
        """Save full axis categories so a wider preview can reveal more text."""

        self._preview_full_tick_labels = {}
        full_labels = []
        for axis in tuple(figure.axes):
            tick_labels = tuple(axis.get_xticklabels())
            labels = tuple(label.get_text() for label in tick_labels)
            if not labels:
                continue
            locator = axis.get_xticks()
            positions = tuple(float(value) for value in locator[: len(labels)])
            if len(positions) != len(labels):
                continue
            self._preview_full_tick_labels[axis] = (positions, labels)
            full_labels.extend(labels)
        self._mpl_canvas.setToolTip(
            "Complete category labels:\n" + "\n".join(full_labels)
            if full_labels
            else ""
        )

    @staticmethod
    def _elide_preview_tick_label(
        renderer,
        text: str,
        font_properties,
        maximum_rotated_width: float,
        *,
        rotation_radians: float,
    ) -> str:
        """Elide a category to its measured slot after accounting for rotation."""

        width, height, _descent = renderer.get_text_width_height_descent(
            text, font_properties, ismath=False
        )
        cosine = abs(cos(rotation_radians))
        sine = abs(sin(rotation_radians))
        maximum_text_width = max(
            0.0,
            (maximum_rotated_width - height * sine) / max(cosine, 0.01),
        )
        if width <= maximum_text_width:
            return text
        ellipsis = "…"
        ellipsis_width = renderer.get_text_width_height_descent(
            ellipsis, font_properties, ismath=False
        )[0]
        if ellipsis_width > maximum_text_width:
            return ""
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            candidate = text[:middle] + ellipsis
            candidate_width = renderer.get_text_width_height_descent(
                candidate, font_properties, ismath=False
            )[0]
            if candidate_width <= maximum_text_width:
                low = middle
            else:
                high = middle - 1
        return text[:low] + ellipsis

    @staticmethod
    def _style_axes(figure) -> None:
        """Give the in-app preview a warm surface without touching export renderers."""

        for axis in tuple(figure.axes):
            axis.set_facecolor(ANALYSIS_LIGHT_CARD)
            axis.tick_params(axis="both", colors=ANALYSIS_LIGHT_MUTED, labelsize=9)
            for spine in axis.spines.values():
                spine.set_color(ANALYSIS_LIGHT_BORDER)
            for label in (*axis.get_xticklabels(), *axis.get_yticklabels()):
                label.set_color(ANALYSIS_LIGHT_MUTED)
            for title in (axis.title, axis.xaxis.label, axis.yaxis.label):
                title.set_color(ANALYSIS_LIGHT_TEXT)
            legend = axis.get_legend()
            if legend is not None:
                for label in legend.get_texts():
                    label.set_color(ANALYSIS_LIGHT_TEXT)
