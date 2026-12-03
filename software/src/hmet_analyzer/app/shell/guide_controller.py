"""Page onboarding tour controller (spotlight walkthrough).

Exposed to the full-window ``GuideOverlay.qml`` as the ``guide`` context
property.  It starts a page's tour on first visit, walks its steps, and
stores the per-page "don't show again" choice through an
:class:`OnboardingStore`.

Rules (docs: TMP/tasks/2026-11-28-onboarding-guide/PLAN.md §1.1, TOUR_V2_BRIEF.md):

* A page's tour auto-starts once per app run, unless that page was finished
  with "Don't show again" for the tour's current version.
* "Don't show again" is per page and is offered on every step.  Done and Esc both
  close through ``finish(dont_show_again)``; closing without ticking it brings the
  tour back on the next launch.
* "Skip all tips" (and Settings > Interface > Onboarding tour) turns auto-start off
  for every page until it is switched back on.  Manual replay (F1, "?") still works.
  Switching back on clears every page's "don't show again" choice.
"""

from __future__ import annotations

import time

from typing import Protocol

from PySide6.QtCore import (
    Property,
    QCoreApplication,
    QObject,
    QPoint,
    QRectF,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtWidgets import QWidget

from hmet_analyzer.app import foreground_activity
from hmet_analyzer.app.i18n.runtime import language_notifier
from hmet_analyzer.app.qml.guide_anchor import anchor_registry
from hmet_analyzer.app.viewmodels._guide_context import guide_context
from hmet_analyzer.app.viewmodels._onboarding import onboarding_switch
from hmet_analyzer.app.viewmodels.guide import GUIDE_TR_CONTEXT, GUIDES, FlatGuideStep, PageGuide
from hmet_analyzer.infrastructure.logging.logger import log_event

_START_DELAY_MS = 450  # let the page lay out before measuring anchors
_SWAP_DELAY_MS = 160  # fade-out time before the next step is applied
_TRACK_INTERVAL_MS = 120  # follow resizes / collapsing panels while shown
# While a first-visit tour is about to open, page switches wait (see navigation_locked).
# Capped so a tour that cannot start (anchors hidden, an alert open) never traps the user.
_NAV_LOCK_MAX_MS = 1500
# A tour waits until the GUI thread is free: the start timer must fire on time
# (at most _BUSY_LATE_MS late) twice in a row. While a page is still loading its
# data the timer fires late, and a tour opened then could not be clicked. After
# _SETTLE_MAX_MS it opens anyway.
_BUSY_LATE_MS = 120
_QUIET_TICKS_NEEDED = 2
_SETTLE_MAX_MS = 12_000
_HOLE_PADDING = 6.0


class OnboardingStore(Protocol):
    def is_dismissed(self, page_key: str, version: int) -> bool: ...

    def set_dismissed(self, page_key: str, version: int) -> None: ...

    def is_all_disabled(self) -> bool: ...

    def set_all_disabled(self, flag: bool) -> None: ...

    def reset(self) -> None: ...


class MemoryOnboardingStore:
    """Process-lifetime store (tests, and the fallback when none is injected)."""

    def __init__(self) -> None:
        self._dismissed: dict[str, int] = {}
        self._all_disabled = False

    def is_dismissed(self, page_key: str, version: int) -> bool:
        return self._dismissed.get(page_key, 0) >= version

    def set_dismissed(self, page_key: str, version: int) -> None:
        self._dismissed[page_key] = version

    def is_all_disabled(self) -> bool:
        return self._all_disabled

    def set_all_disabled(self, flag: bool) -> None:
        self._all_disabled = bool(flag)

    def reset(self) -> None:
        self._dismissed.clear()
        self._all_disabled = False


def _tr(text: str) -> str:
    return QCoreApplication.translate(GUIDE_TR_CONTEXT, text) if text else ""


class GuideController(QObject):
    activeChanged = Signal()
    stepChanged = Signal()
    transitioningChanged = Signal()
    targetChanged = Signal()
    toursEnabledChanged = Signal()

    def __init__(
        self,
        store: OnboardingStore | None = None,
        guides: dict[str, PageGuide] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._store: OnboardingStore = store or MemoryOnboardingStore()
        self._guides = dict(GUIDES if guides is None else guides)
        self._overlay: QWidget | None = None
        self._blocked = lambda: False

        self._guide: PageGuide | None = None
        self._steps: tuple[FlatGuideStep, ...] = ()
        self._index = 0
        self._active = False
        # While a tour is open, large background reads wait (foreground_activity).
        busy_key = f"tour:{id(self)}"
        self._busy_key = busy_key
        self.destroyed.connect(lambda *_: foreground_activity.release(busy_key))
        self._transitioning = False
        self._target = QRectF()
        self._has_target = False
        self._missing_logged = ""
        self._shown_this_run: set[str] = set()
        self._pending_key = ""
        self._pending_since = 0.0
        self._start_armed_at = 0.0
        self._quiet_ticks = 0
        self._current_page = ""
        self._shell_page = ""
        self._pending_index = 0
        self._revealed_step: tuple[str, int] | None = None

        self._start_timer = QTimer(self)
        self._start_timer.setSingleShot(True)
        self._start_timer.setInterval(_START_DELAY_MS)
        self._start_timer.timeout.connect(self._start_pending)

        self._swap_timer = QTimer(self)
        self._swap_timer.setSingleShot(True)
        self._swap_timer.setInterval(_SWAP_DELAY_MS)
        self._swap_timer.timeout.connect(self._apply_pending_step)

        self._track_timer = QTimer(self)
        self._track_timer.setInterval(_TRACK_INTERVAL_MS)
        self._track_timer.timeout.connect(self._update_target)

        # A bound slot, not a lambda: Qt drops the connection when this object is deleted.
        language_notifier().changed.connect(self._on_language_changed)
        # Settings reaches the on/off switch through this singleton (viewmodels/_onboarding.py).
        onboarding_switch().bind(self._tours_enabled, self.setToursEnabled)
        # A panel with its own tour (Overview > Data management) counts as the page being visited.
        guide_context().changed.connect(self._on_context_changed)

    # -- wiring -----------------------------------------------------------
    def set_overlay_widget(self, widget: QWidget) -> None:
        """The full-window widget whose coordinates ``targetRect`` is expressed in."""
        self._overlay = widget

    def set_blocker(self, blocked) -> None:
        """``blocked()`` True defers auto-start (an alert or popup is open)."""
        self._blocked = blocked

    def has_guide(self, page_key: str) -> bool:
        return page_key in self._guides

    # -- triggering -------------------------------------------------------
    def on_page_entered(self, page_key: str) -> None:
        """Called on every page change; schedules the tour on a first visit.

        ``page_key`` is the shell page.  When that page shows a panel with its own
        tour (guide_context), the panel's tour is the one scheduled.
        """
        self._shell_page = page_key
        resolved = guide_context().resolve(page_key)
        if resolved in self._guides:
            page_key = resolved
        self._current_page = page_key
        if self._active:
            return
        # A tour still waiting for the page the user just left must never open on this one.
        self._pending_key = ""
        self._start_timer.stop()
        guide = self._guides.get(page_key)
        if not self._tours_enabled() or guide is None or page_key in self._shown_this_run:
            return
        if self._store.is_dismissed(page_key, guide.version):
            return
        self._pending_key = page_key
        self._pending_since = time.monotonic()
        self._quiet_ticks = 0
        self._arm_start()

    def navigation_locked(self) -> bool:
        """True while this page's first-visit tour is about to open (page switches wait).

        Lasts at most _NAV_LOCK_MAX_MS and never while an alert or popup blocks the tour.
        """
        if not self._pending_key or self._active or self._blocked():
            return False
        return (time.monotonic() - self._pending_since) * 1000.0 < _NAV_LOCK_MAX_MS

    def _start_pending(self) -> None:
        key = self._pending_key
        if not key or self._active:
            return
        if self._current_page and key != self._current_page:
            # The user is on another page now: drop the stale tour.
            self._pending_key = ""
            return
        if not self._tours_enabled():
            self._pending_key = ""
            return
        if self._blocked() or not self._first_anchor_shown(key):
            # Wait until the page shows what the tour starts with: one page key can
            # cover several sub-steps (Statistics), and the tour must not open on
            # a sub-step where its anchors are hidden.  Re-checked until the user
            # leaves the page (on_page_entered clears the pending key).
            self._arm_start()
            return
        now = time.monotonic()
        late_ms = (now - self._start_armed_at) * 1000.0 - self._start_timer.interval()
        self._quiet_ticks = 0 if late_ms > _BUSY_LATE_MS else self._quiet_ticks + 1
        if (
            self._quiet_ticks < _QUIET_TICKS_NEEDED
            and (now - self._pending_since) * 1000.0 < _SETTLE_MAX_MS
        ):
            self._arm_start()
            return
        self._pending_key = ""
        self.start(key)

    def _arm_start(self) -> None:
        self._start_armed_at = time.monotonic()
        self._start_timer.start()

    def _first_anchor_shown(self, page_key: str) -> bool:
        guide = self._guides.get(page_key)
        if guide is None:
            return False
        anchors = guide.anchor_keys()
        return not anchors or anchor_registry().global_rect(anchors[0]) is not None

    @Slot(object)
    def _on_language_changed(self, _language: object) -> None:
        self.stepChanged.emit()

    def _on_context_changed(self, page_key: str, _tour_key: str) -> None:
        if page_key and page_key == self._shell_page:
            self.on_page_entered(page_key)

    @Slot(str)
    def start(self, page_key: str) -> None:
        """Start ``page_key``'s tour now, ignoring "don't show again" (the ? button)."""
        resolved = guide_context().resolve(page_key)
        if resolved in self._guides:
            page_key = resolved
        guide = self._guides.get(page_key)
        if guide is None:
            return
        self._guide = guide
        self._steps = guide.flat_steps()
        self._index = 0
        self._revealed_step = None
        self._shown_this_run.add(page_key)
        self._transitioning = False
        self._update_target()
        self._active = True
        foreground_activity.hold(self._busy_key)  # large background reads wait
        self._track_timer.start()
        log_event("ui.guide_started", "Onboarding tour started", page=page_key, version=guide.version)
        self.activeChanged.emit()
        self.stepChanged.emit()
        self.transitioningChanged.emit()

    @Slot()
    def replayCurrent(self) -> None:
        if self._guide is not None:
            self.start(self._guide.page_key)

    def onboarding_store(self) -> OnboardingStore:
        """The store of "don't show again" choices; dialogs with their own tours share it."""
        return self._store

    @Slot()
    def resetDismissed(self) -> None:
        """Forget every page's "don't show again" choice and the Skip-all switch."""
        self._store.reset()
        self._shown_this_run.clear()
        self._emit_enabled_changed()

    # -- on / off ---------------------------------------------------------
    def _tours_enabled(self) -> bool:
        return not self._store.is_all_disabled()

    @Slot()
    def skipAll(self) -> None:
        """Skip all tips: no tour opens on its own until the switch is turned back on."""
        self._turn_tours_off()

    @Slot(bool)
    def setToursEnabled(self, enabled: bool) -> None:
        """Settings switch.  Off is the same as skipAll; on clears every page's choice.

        Turning it on also schedules the tour of the page on screen (Settings itself),
        so the user sees at once that tours are back; other pages show theirs on the
        next visit.
        """
        if not enabled:
            self._turn_tours_off()
            return
        self._store.reset()
        self._shown_this_run.clear()
        log_event("ui.guide_enabled", "Onboarding tours turned on", page=self._shell_page)
        self._emit_enabled_changed()
        if self._shell_page and not self._active:
            self.on_page_entered(self._shell_page)

    def _turn_tours_off(self) -> None:
        self._store.set_all_disabled(True)
        self._pending_key = ""
        self._start_timer.stop()
        page = self._guide.page_key if self._active and self._guide is not None else ""
        log_event("ui.guide_skip_all", "Onboarding tours turned off", page=page)
        if page:
            self._close()
        self._emit_enabled_changed()

    def _emit_enabled_changed(self) -> None:
        self.toursEnabledChanged.emit()
        onboarding_switch().enabledChanged.emit()

    # -- navigation -------------------------------------------------------
    @Slot()
    def next(self) -> None:
        if self._active and self._index + 1 < len(self._steps):
            self._go_to(self._index + 1)

    @Slot()
    def previous(self) -> None:
        if self._active and self._index > 0:
            self._go_to(self._index - 1)

    def _go_to(self, index: int) -> None:
        self._pending_index = index
        if not self._transitioning:
            self._transitioning = True
            self.transitioningChanged.emit()
        self._swap_timer.start()

    def _apply_pending_step(self) -> None:
        self._index = self._pending_index
        self._update_target()
        self.stepChanged.emit()
        self._transitioning = False
        self.transitioningChanged.emit()

    @Slot(bool)
    def finish(self, dont_show_again: bool) -> None:
        if not self._active or self._guide is None:
            return
        if dont_show_again:
            self._store.set_dismissed(self._guide.page_key, self._guide.version)
        log_event(
            "ui.guide_finished",
            "Onboarding tour closed",
            page=self._guide.page_key,
            step=self._index + 1,
            steps=len(self._steps),
            dont_show_again=bool(dont_show_again),
        )
        self._close()

    @Slot()
    def dismiss(self) -> None:
        """Close without ticking "Don't show again": the tour returns on the next launch."""
        self.finish(False)

    def _close(self) -> None:
        self._swap_timer.stop()
        self._track_timer.stop()
        self._active = False
        foreground_activity.release(self._busy_key)
        self._transitioning = False
        self.activeChanged.emit()
        self.transitioningChanged.emit()

    # -- geometry ---------------------------------------------------------
    def _update_target(self) -> None:
        rect = QRectF()
        has = False
        if self._steps and self._overlay is not None:
            anchor = self._steps[self._index].step.anchor
            if anchor:
                global_rect = anchor_registry().global_rect(anchor)
                if global_rect is None:
                    if anchor != self._missing_logged:
                        self._missing_logged = anchor
                        log_event(
                            "ui.guide_anchor_missing",
                            "Tour anchor not shown; using a centred bubble",
                            level="DEBUG",
                            anchor=anchor,
                        )
                else:
                    if self._reveal_once(anchor, global_rect):
                        global_rect = anchor_registry().global_rect(anchor) or global_rect
                    origin = self._overlay.mapFromGlobal(
                        QPoint(round(global_rect.x()), round(global_rect.y()))
                    )
                    rect = QRectF(
                        origin.x() - _HOLE_PADDING,
                        origin.y() - _HOLE_PADDING,
                        global_rect.width() + 2 * _HOLE_PADDING,
                        global_rect.height() + 2 * _HOLE_PADDING,
                    )
                    # Keep the ring inside the window for items touching its edge.
                    bounds = QRectF(self._overlay.rect()).adjusted(2, 2, -2, -2)
                    rect = rect.intersected(bounds)
                    has = not rect.isEmpty()
        if has != self._has_target or rect != self._target:
            self._has_target = has
            self._target = rect
            self.targetChanged.emit()

    def _reveal_once(self, anchor: str, global_rect: QRectF) -> bool:
        """Scroll a step's anchor into view once, when it lies (partly) outside the window."""
        step = (self._guide.page_key if self._guide is not None else "", self._index)
        if self._overlay is None or self._revealed_step == step:
            return False
        top_left = self._overlay.mapToGlobal(QPoint(0, 0))
        window = QRectF(top_left.x(), top_left.y(), self._overlay.width(), self._overlay.height())
        if window.contains(global_rect):
            return False
        self._revealed_step = step
        return anchor_registry().reveal(anchor)

    # -- QML properties ---------------------------------------------------
    def _current(self) -> FlatGuideStep | None:
        return self._steps[self._index] if self._steps else None

    @Property(bool, notify=activeChanged)
    def active(self) -> bool:
        return self._active

    @Property(bool, notify=transitioningChanged)
    def transitioning(self) -> bool:
        return self._transitioning

    @Property(int, notify=stepChanged)
    def stepIndex(self) -> int:
        return self._index

    @Property(int, notify=stepChanged)
    def stepCount(self) -> int:
        return len(self._steps)

    @Property(bool, notify=stepChanged)
    def isFirst(self) -> bool:
        return self._index == 0

    @Property(bool, notify=stepChanged)
    def isLast(self) -> bool:
        return bool(self._steps) and self._index == len(self._steps) - 1

    @Property(str, notify=stepChanged)
    def stageLabel(self) -> str:
        current = self._current()
        if current is None or current.stage_index < 0:
            return ""
        # Literal context so lupdate extracts it (GUIDE_TR_CONTEXT == "Guide").
        return QCoreApplication.translate("Guide", "Stage %1 of %2 · %3").replace(
            "%1", str(current.stage_index + 1)
        ).replace("%2", str(current.stage_count)).replace("%3", _tr(current.stage_title))

    @Property(str, notify=stepChanged)
    def title(self) -> str:
        current = self._current()
        return _tr(current.step.title) if current else ""

    @Property(str, notify=stepChanged)
    def body(self) -> str:
        current = self._current()
        return _tr(current.step.body) if current else ""

    @Property(str, notify=stepChanged)
    def placement(self) -> str:
        current = self._current()
        return current.step.placement if current else "auto"

    @Property(str, notify=stepChanged)
    def illustration(self) -> str:
        current = self._current()
        return current.step.illustration if current else ""

    @Property(bool, notify=targetChanged)
    def hasTarget(self) -> bool:
        return self._has_target

    @Property(QRectF, notify=targetChanged)
    def targetRect(self) -> QRectF:
        return QRectF(self._target)

    @Property(bool, notify=toursEnabledChanged)
    def toursEnabled(self) -> bool:
        return self._tours_enabled()
