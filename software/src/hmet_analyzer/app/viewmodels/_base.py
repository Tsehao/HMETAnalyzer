"""Base QObject view-model shared by all QML pages."""

from __future__ import annotations

from PySide6.QtCore import Property, QCoreApplication, QObject, QTimer, Signal, Slot

from hmet_analyzer.app.viewmodels._navigation import page_navigator

# Guard key for "a run was requested with no recording checked"; the page frames
# its RecordList rows and tints the checkbox column (GuardHint focusRect/accentRect).
GUARD_SELECT_RECORDS = "select_records"

# A data-source switch shows the video loading cue until the new video reports a
# frame; this caps it if no reload follows (same video, failed resolve).
VIDEO_SWITCH_TIMEOUT_MS = 12_000


def same_items(old: tuple, new: tuple) -> bool:
    """True when ``new`` holds the very same objects as ``old``, in order.

    Snapshots handed to the pages are immutable DTOs, so identical objects mean
    identical content; the check is O(n) pointer compares, without field-wise
    equality. Used to skip rebuilding a view when a cached snapshot is re-sent.
    """
    if old is new:
        return True
    return len(old) == len(new) and all(a is b for a, b in zip(old, new))


class PageViewModel(QObject):
    """Common busy/error/notice state and helpers for QML page view-models."""

    busyChanged = Signal()
    errorChanged = Signal()
    noticeChanged = Signal()
    pageVisibleChanged = Signal()
    guardChanged = Signal()
    # In-page guard action (``_guard_action`` target "#name"), e.g. switch a tab.
    guardLocalAction = Signal(str)
    videoLoadingChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._busy = False
        self._error = ""
        self._notice = ""
        self._page_visible = False
        self._guard_key = ""
        self._video_switching = False
        self._video_switch_saw_loading = False
        self._video_playback_loading = False
        self._video_switch_timer: QTimer | None = None

    # -- video loading cue ---------------------------------------------------
    # ``videoLoading`` drives the white orbit over the page's video (VideoStage
    # ``loading``). It is on while the decoder reports LOADING and, after the user
    # picks another data source, from the pick until the new video is ready.
    # Milliseconds between showing the loading cue and starting the switch, so the
    # cue is drawn before the reload occupies the GUI thread. 0 (tests) switches at
    # once; main.py sets it for the running app.
    paint_before_switch_ms = 0

    def _switch_after_paint(self, start) -> None:
        """Show the loading cue, then call ``start`` (which emits the switch)."""
        self._begin_video_switch()
        delay = int(PageViewModel.paint_before_switch_ms)
        if delay > 0:
            QTimer.singleShot(delay, self, start)
        else:
            start()

    def _begin_video_switch(self) -> None:
        self._video_switch_saw_loading = False
        if self._video_switch_timer is None:
            self._video_switch_timer = QTimer(self)
            self._video_switch_timer.setSingleShot(True)
            self._video_switch_timer.timeout.connect(self._end_video_switch)
        self._video_switch_timer.start(VIDEO_SWITCH_TIMEOUT_MS)
        if not self._video_switching:
            self._video_switching = True
            self.videoLoadingChanged.emit()

    def _end_video_switch(self) -> None:
        if self._video_switch_timer is not None:
            self._video_switch_timer.stop()
        if self._video_switching:
            self._video_switching = False
            self.videoLoadingChanged.emit()

    def _note_playback_loading(self, loading: bool) -> None:
        """Call from ``set_playback_state`` with ``state == LOADING``."""
        loading = bool(loading)
        if self._video_switching:
            if loading:
                self._video_switch_saw_loading = True
            elif self._video_switch_saw_loading:
                self._end_video_switch()
        if loading != self._video_playback_loading:
            self._video_playback_loading = loading
            self.videoLoadingChanged.emit()

    @Property(bool, notify=videoLoadingChanged)
    def videoLoading(self) -> bool:
        return self._video_switching or self._video_playback_loading

    # -- workflow guard hints ------------------------------------------------
    # A blocked action calls ``_show_guard(key)``; the page frames the item the
    # key names and shows ``guardTitle`` / ``guardMessage`` (GuardHint.qml).
    # Subclasses map keys to text in ``_guard_text`` so it follows the language,
    # and may offer a jump to another page in ``_guard_action``.
    #
    # Pattern for a workflow-locked action: keep the button clickable with
    # ``blocked: !vm.canX`` (Button.qml); the slot checks ``_x_block_reason()``
    # and calls ``_show_guard(reason)`` instead of running.
    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == GUARD_SELECT_RECORDS:
            return (
                QCoreApplication.translate("PageViewModel", "Check the recordings to run"),
                QCoreApplication.translate(
                    "PageViewModel",
                    "Use the checkboxes here. Check one recording, or several to run them as a "
                    "batch. The highlighted row is only a preview.",
                ),
            )
        return "", ""

    def _guard_action(self, key: str) -> tuple[str, str]:
        """``(button label, target)`` for the hint's action button, or empty.

        ``target`` is a shell page key ("events") to switch pages, or "#name" for an
        in-page action: the page handles ``guardLocalAction(name)`` (e.g. open a tab).
        """
        return "", ""

    def _show_guard(self, key: str) -> None:
        if key != self._guard_key:
            self._guard_key = key
            self.guardChanged.emit()

    @Slot()
    def dismissGuard(self) -> None:
        self._show_guard("")

    def _set_selection_hint(self, visible: bool) -> None:
        """Show / clear the "check the recordings" guard (pages with a RecordList)."""
        if visible:
            self._show_guard(GUARD_SELECT_RECORDS)
        elif self._guard_key == GUARD_SELECT_RECORDS:
            self._show_guard("")

    @Property(bool, notify=guardChanged)
    def selectionHintVisible(self) -> bool:
        return self._guard_key == GUARD_SELECT_RECORDS

    @Slot()
    def dismissSelectionHint(self) -> None:
        self._set_selection_hint(False)

    @Property(str, notify=guardChanged)
    def guardKey(self) -> str:
        return self._guard_key

    @Property(bool, notify=guardChanged)
    def guardVisible(self) -> bool:
        return bool(self._guard_key)

    @Property(str, notify=guardChanged)
    def guardTitle(self) -> str:
        return self._guard_text(self._guard_key)[0] if self._guard_key else ""

    @Property(str, notify=guardChanged)
    def guardMessage(self) -> str:
        return self._guard_text(self._guard_key)[1] if self._guard_key else ""

    @Property(str, notify=guardChanged)
    def guardActionLabel(self) -> str:
        return self._guard_action(self._guard_key)[0] if self._guard_key else ""

    @Slot()
    def triggerGuardAction(self) -> None:
        target = self._guard_action(self._guard_key)[1] if self._guard_key else ""
        self.dismissGuard()
        if target.startswith("#"):
            self.guardLocalAction.emit(target[1:])
        elif target:
            page_navigator().requested.emit(target)

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    @Property(bool, notify=pageVisibleChanged)
    def pageVisible(self) -> bool:
        return self._page_visible

    @Slot(bool)
    def set_page_visible(self, visible: bool) -> None:
        flag = bool(visible)
        if flag != self._page_visible:
            self._page_visible = flag
            self.pageVisibleChanged.emit()

    @Property(str, notify=errorChanged)
    def error(self) -> str:
        return self._error

    @Property(str, notify=noticeChanged)
    def notice(self) -> str:
        return self._notice

    @Slot(bool)
    def set_busy(self, busy: bool) -> None:
        flag = bool(busy)
        if flag != self._busy:
            self._busy = flag
            self.busyChanged.emit()

    @Slot(str)
    def set_error(self, message: object | None) -> None:
        # Controllers emit UserError objects; show their user-facing message.
        text = str(getattr(message, "message", message) or "")
        if text:
            self._end_video_switch()
        if text != self._error:
            self._error = text
            self.errorChanged.emit()

    @Slot()
    def clear_error(self) -> None:
        self.set_error("")

    @Slot(str)
    def set_notice(self, message: str | None) -> None:
        text = str(message or "")
        if text != self._notice:
            self._notice = text
            self.noticeChanged.emit()
