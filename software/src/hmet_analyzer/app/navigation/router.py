"""Central Application Navigation Router.

Manages switching between primary routes in the main QStackedWidget,
previous route history for Settings, and route guards for project-gated routes.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QStackedWidget

from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.infrastructure.logging.logger import log_event


# Routes that require an active project to enter
_PROJECT_GATED_ROUTES: frozenset[PrimaryRoute] = frozenset({
    PrimaryRoute.ANALYSIS,
    PrimaryRoute.RESULTS,
})


class RouteGuardError(Exception):
    """Raised when a navigation attempt is blocked by a route guard."""

    def __init__(self, route: PrimaryRoute, reason: str) -> None:
        super().__init__(f"Cannot navigate to '{route}': {reason}")
        self.route = route
        self.reason = reason


class Router(QObject):
    """Controls primary workspace page navigation with optional route guards."""

    route_changed = Signal(str, str)  # (old_route, new_route)
    route_blocked = Signal(str, str)  # (attempted_route, reason) — for UI feedback

    def __init__(self, stack_widget: QStackedWidget) -> None:
        super().__init__()
        self._stack = stack_widget
        self._routes: dict[PrimaryRoute, int] = {}
        self._current_route: PrimaryRoute = PrimaryRoute.WELCOME
        self._previous_route: PrimaryRoute | None = None
        self._has_active_project: bool = False
        self._analysis_ready: bool = False

    def register_route(self, route: PrimaryRoute, page_index: int) -> None:
        """Register a PrimaryRoute with its QStackedWidget index."""
        self._routes[route] = page_index
        log_event(
            "navigation.route_registered",
            "Primary route registered",
            level="DEBUG",
            route=getattr(route, "value", str(route)),
            page_index=page_index,
        )

    def set_project_active(self, active: bool) -> None:
        """Notify the router whether an active project is loaded."""
        self._has_active_project = active
        log_event(
            "navigation.project_state_changed",
            "Router project state updated",
            level="DEBUG",
            active=active,
        )
        if not active:
            self._analysis_ready = False
        if not active and self._current_route in _PROJECT_GATED_ROUTES:
            self.navigate(PrimaryRoute.WELCOME, force=True)

    def set_analysis_ready(self, ready: bool) -> None:
        """Record pipeline readiness without hiding the Analysis summary page."""
        self._analysis_ready = ready

    @property
    def has_active_project(self) -> bool:
        return self._has_active_project

    @property
    def current_route(self) -> PrimaryRoute:
        return self._current_route

    @property
    def active_route(self) -> PrimaryRoute:
        return self._current_route

    @property
    def previous_route(self) -> PrimaryRoute | None:
        return self._previous_route

    def navigate_to(self, route: PrimaryRoute) -> None:
        self.navigate(route)

    def navigate(self, route: PrimaryRoute, force: bool = False) -> None:
        """Switch current primary route.

        Args:
            route: Target route to navigate to.
            force: If True, skip route guard checks (for internal use only).

        Raises:
            RouteGuardError: If route is project-gated and no project is active.
        """
        if route not in self._routes:
            log_event(
                "navigation.route_invalid",
                "Navigation requested an unregistered route",
                level="ERROR",
                route=str(route),
            )
            raise KeyError(f"Route '{route}' is not registered in Router.")

        if route == self._current_route:
            log_event(
                "navigation.route_unchanged",
                "Navigation requested the current route",
                level="DEBUG",
                route=route.value,
            )
            return

        # Route guard: project-gated routes require an active project
        if not force and route in _PROJECT_GATED_ROUTES and not self._has_active_project:
            reason = self.tr("Open or create a project before entering this workspace.")
            log_event(
                "navigation.route_blocked",
                "Navigation blocked because no project is active",
                level="WARNING",
                route=route.value,
                reason=reason,
            )
            self.route_blocked.emit(route.value, reason)
            return
        old_route = self._current_route
        self._previous_route = old_route
        self._current_route = route

        target_index = self._routes[route]
        self._stack.setCurrentIndex(target_index)
        log_event(
            "navigation.route_changed",
            "Primary route changed",
            level="INFO",
            old_route=old_route.value,
            new_route=route.value,
            forced=force,
        )
        self.route_changed.emit(old_route.value, route.value)

    def return_from_settings(self) -> None:
        """Return from Settings to the route active prior to entering Settings."""
        target = self._previous_route or PrimaryRoute.WELCOME
        if target == PrimaryRoute.SETTINGS:
            target = PrimaryRoute.WELCOME
        self.navigate(target)
