"""Registry of preprocessing methods (validity, smoothing and interpolation).

Each method is a descriptor (:class:`PreprocessingMethod`) plus a handler
function that performs the stage work. The stage entry points
(``validity.apply_validity_filter``, ``smoothing.apply_gaze_smoothing``,
``interpolation.reconstruct_short_gaps``) look the method up here, so adding a
method is a Core-only change: register one descriptor with a handler.

Built-in methods are registered first, in a fixed order. Methods shipped as
separate Python distributions are discovered through the
``hmet_analyzer.preprocessing_methods`` entry point group, mirroring the event
detector registry. Plugin failures are logged and recorded in
``PreprocessingMethodRegistry.load_errors`` and never abort startup. Plugins
cannot replace a method id that is already registered, so built-in ids are
always owned by the built-in methods. The id ``"none"`` is reserved for
"no stage" and is never registered.

Handler signatures (the stage config is passed as ``config``):

* validity:      ``handler(batch, config) -> (batch, exclusions)``
* smoothing:     ``handler(batch, config, carry) -> (batch, carry)``
* interpolation: ``handler(batch, config, carry) -> (batch, carry, reconstructed)``

Parameter ``name`` values are the config field names the method reads.

This module must not import the stage modules or ``headgaze_v01.api`` at import
time: ``config.py`` imports it for method validation, and the stage modules
import ``config.py``. The built-in handlers are imported lazily.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import metadata
import logging
import os
import threading
from typing import Any, Callable, Iterator, Literal, Mapping, Optional, Union

from headgaze_v01.domain.text import QT_TRANSLATE_NOOP

logger = logging.getLogger(__name__)

Stage = Literal["validity", "smoothing", "interpolation"]
STAGES: tuple[str, ...] = ("validity", "smoothing", "interpolation")
NONE_METHOD_ID = "none"
ENTRY_POINT_GROUP = "hmet_analyzer.preprocessing_methods"
DISABLE_PLUGINS_ENV = "HMET_DISABLE_PREPROCESSING_PLUGINS"
BUILTIN_SOURCE = "builtin"
_PLUGIN_SOURCE_PREFIX = "plugin:"

STAGE_LABELS: dict[str, str] = {
    "validity": "Validity filter",
    "smoothing": "Smoothing",
    "interpolation": "Interpolation",
}


@dataclass(frozen=True)
class PreprocessingParameter:
    """One tunable parameter. ``name`` is the stage config field it sets."""

    name: str
    label: str
    kind: Literal["int", "float"]
    unit: Optional[str]
    default: Optional[Union[int, float]]
    minimum: Optional[float]
    maximum: Optional[float]
    required: bool
    description: str = ""


@dataclass(frozen=True)
class PreprocessingMethod:
    """Descriptor plus handler for one preprocessing method.

    ``available=False`` means the method is listed (for the UI) but cannot run;
    dispatch raises ``NOT_IMPLEMENTED`` with ``"<Stage> method '<id>' is <reason>"``.
    """

    stage: Stage
    method_id: str
    display_name: str
    description: str
    parameters: tuple[PreprocessingParameter, ...]
    handler: Optional[Callable[..., Any]]
    available: bool = True
    unavailable_reason: Optional[str] = None
    # Raise this whenever the method's results change, so old runs are not reused.
    version: str = "1.0.0"


class PreprocessingMethodRegistrationError(ValueError):
    """Raised when a preprocessing method cannot be registered."""


class DuplicatePreprocessingMethodError(PreprocessingMethodRegistrationError):
    """Raised when a (stage, method_id) pair is already registered."""


class PreprocessingMethodRegistry:
    def __init__(self) -> None:
        self._methods: dict[tuple[str, str], PreprocessingMethod] = {}
        self._sources: dict[tuple[str, str], str] = {}
        # (entry_point_name, message) for plugins that could not be loaded.
        self.load_errors: list[tuple[str, str]] = []

    def register(self, method: Any, *, source: str = BUILTIN_SOURCE) -> None:
        if not isinstance(method, PreprocessingMethod):
            raise PreprocessingMethodRegistrationError(
                f"Object of type {type(method).__name__} is not a PreprocessingMethod"
            )
        if method.stage not in STAGES:
            raise PreprocessingMethodRegistrationError(
                f"Unknown preprocessing stage '{method.stage}' (expected one of {', '.join(STAGES)})"
            )
        method_id = method.method_id
        if not isinstance(method_id, str) or not method_id.strip():
            raise PreprocessingMethodRegistrationError("Preprocessing method must provide a non-empty method_id")
        if method_id == NONE_METHOD_ID:
            raise PreprocessingMethodRegistrationError(
                f"'{NONE_METHOD_ID}' is reserved and cannot be registered as a {method.stage} method"
            )
        key = (method.stage, method_id)
        if key in self._methods:
            raise DuplicatePreprocessingMethodError(
                f"Preprocessing method '{method_id}' is already registered for {method.stage} "
                f"(source: {self._sources[key]})"
            )
        if method.available and method.handler is None:
            raise PreprocessingMethodRegistrationError(
                f"Available preprocessing method '{method_id}' must provide a handler"
            )
        names = [parameter.name for parameter in method.parameters]
        if len(set(names)) != len(names):
            raise PreprocessingMethodRegistrationError(
                f"Preprocessing method '{method_id}' declares duplicate parameter names"
            )
        self._methods[key] = method
        self._sources[key] = source

    def get(self, stage: str, method_id: str) -> Optional[PreprocessingMethod]:
        return self._methods.get((stage, method_id))

    def list(self, stage: Optional[str] = None) -> list[PreprocessingMethod]:
        """Methods in registration order, optionally restricted to one stage."""
        return [m for (s, _), m in self._methods.items() if stage is None or s == stage]

    def source_of(self, stage: str, method_id: str) -> str:
        """Return ``"builtin"`` or ``"plugin:<distribution or entry point name>"``."""
        return self._sources[(stage, method_id)]

    def sources(self) -> dict[tuple[str, str], str]:
        """Copy of ``(stage, method_id) -> source`` for every registered method."""
        return dict(self._sources)

    def __contains__(self, key: object) -> bool:
        return key in self._methods

    def __iter__(self) -> Iterator[PreprocessingMethod]:
        return iter(list(self._methods.values()))

    def __len__(self) -> int:
        return len(self._methods)

    def _record_load_error(self, name: str, message: str) -> None:
        self.load_errors.append((name, message))
        logger.warning("Preprocessing method plugin skipped entry_point=%s reason=%s", name, message)


def builtin_preprocessing_methods() -> list[PreprocessingMethod]:
    """Descriptors of every built-in method, in registration order.

    Handlers are imported here (not at module import) to avoid an import cycle
    with the stage modules, which import ``config.py``.
    """
    from headgaze_v01.preprocessing import interpolation, smoothing, validity

    P = PreprocessingParameter
    window_ms = P(
        name="window_ms", label=QT_TRANSLATE_NOOP("HeadGazeCore", "Window length"), kind="int", unit="ms", default=20,
        minimum=1, maximum=None, required=True,
        description=QT_TRANSLATE_NOOP("HeadGazeCore", "Full time window centred on each sample."),
    )
    return [
        PreprocessingMethod(
            stage="validity",
            method_id="gaze_valid",
            display_name=QT_TRANSLATE_NOOP("HeadGazeCore", "Gaze validity flag"),
            description=QT_TRANSLATE_NOOP("HeadGazeCore", "Keep samples whose gaze_valid flag equals 1; exclude all others."),
            parameters=(),
            handler=validity.handle_gaze_valid,
        ),
        PreprocessingMethod(
            stage="smoothing",
            method_id="moving_average",
            display_name=QT_TRANSLATE_NOOP("HeadGazeCore", "Moving average"),
            description=QT_TRANSLATE_NOOP("HeadGazeCore", "Time-windowed mean of valid samples."),
            parameters=(window_ms,),
            handler=smoothing.handle_moving_average,
            version="2.0.0",
        ),
        PreprocessingMethod(
            stage="smoothing",
            method_id="median",
            display_name=QT_TRANSLATE_NOOP("HeadGazeCore", "Median"),
            description=QT_TRANSLATE_NOOP("HeadGazeCore", "Time-windowed median of valid samples."),
            parameters=(window_ms,),
            handler=smoothing.handle_median,
            version="2.0.0",
        ),
        PreprocessingMethod(
            stage="smoothing",
            method_id="savitzky_golay",
            display_name=QT_TRANSLATE_NOOP("HeadGazeCore", "Savitzky-Golay"),
            description=QT_TRANSLATE_NOOP("HeadGazeCore", "Fits a short polynomial around each sample, using real sample times."),
            parameters=(
                P(
                    name="window_ms", label=QT_TRANSLATE_NOOP("HeadGazeCore", "Window length"),
                    kind="int", unit="ms", default=60, minimum=1, maximum=1000, required=True,
                    description=QT_TRANSLATE_NOOP("HeadGazeCore", "Converted to an odd number of samples for each recording."),
                ),
                P(
                    name="poly_order", label=QT_TRANSLATE_NOOP("HeadGazeCore", "Polynomial order"), kind="int", unit=None,
                    default=smoothing.DEFAULT_POLY_ORDER, minimum=1, maximum=5, required=False,
                    description=QT_TRANSLATE_NOOP("HeadGazeCore", "The window must cover at least this number plus 2 samples."),
                ),
            ),
            handler=smoothing.handle_savitzky_golay,
        ),
        PreprocessingMethod(
            stage="smoothing",
            method_id="heuristic",
            display_name=QT_TRANSLATE_NOOP("HeadGazeCore", "Heuristic peak filter"),
            description=QT_TRANSLATE_NOOP("HeadGazeCore", "Removes short peaks without delaying the signal."),
            parameters=(
                P(
                    name="look_ahead", label=QT_TRANSLATE_NOOP("HeadGazeCore", "Look-ahead"), kind="int", unit=QT_TRANSLATE_NOOP("HeadGazeCore", "samples"),
                    default=1, minimum=1, maximum=None, required=True,
                    description=QT_TRANSLATE_NOOP("HeadGazeCore", "Number of samples to look ahead and behind."),
                ),
            ),
            handler=smoothing.handle_heuristic,
            version="2.0.0",
        ),
        PreprocessingMethod(
            stage="smoothing",
            method_id="one_euro",
            display_name=QT_TRANSLATE_NOOP("HeadGazeCore", "One Euro filter"),
            description=QT_TRANSLATE_NOOP("HeadGazeCore", "Adaptive low-pass filter that uses the real time between samples."),
            parameters=(
                P(
                    name="min_cutoff", label=QT_TRANSLATE_NOOP("HeadGazeCore", "Minimum cutoff"), kind="float", unit="Hz",
                    default=1.0, minimum=0.001, maximum=None, required=True,
                    description=QT_TRANSLATE_NOOP("HeadGazeCore", "Cutoff frequency at zero speed."),
                ),
                P(
                    name="beta_", label=QT_TRANSLATE_NOOP("HeadGazeCore", "Speed coefficient"), kind="float", unit=None,
                    default=0.007, minimum=0.0, maximum=None, required=True,
                    description=QT_TRANSLATE_NOOP("HeadGazeCore", "Speed coefficient beta."),
                ),
                P(
                    name="d_cutoff", label=QT_TRANSLATE_NOOP("HeadGazeCore", "Derivative cutoff"), kind="float", unit="Hz",
                    default=1.0, minimum=0.001, maximum=None, required=True,
                    description=QT_TRANSLATE_NOOP("HeadGazeCore", "Cutoff frequency for the speed estimate."),
                ),
            ),
            handler=smoothing.handle_one_euro,
            version="2.0.0",
        ),
        PreprocessingMethod(
            stage="interpolation",
            method_id="linear",
            display_name=QT_TRANSLATE_NOOP("HeadGazeCore", "Linear"),
            description=QT_TRANSLATE_NOOP("HeadGazeCore", "Fills short gaps with a straight line. Longer gaps stay empty."),
            parameters=(
                P(
                    name="max_gap_ms", label=QT_TRANSLATE_NOOP("HeadGazeCore", "Maximum gap"), kind="int", unit="ms", default=100,
                    minimum=1, maximum=None, required=True,
                    description=QT_TRANSLATE_NOOP("HeadGazeCore", "Time between the valid samples on both sides of the gap."),
                ),
            ),
            handler=interpolation.handle_linear,
            version="2.0.0",
        ),
        PreprocessingMethod(
            stage="interpolation",
            method_id="cubic_spline",
            display_name=QT_TRANSLATE_NOOP("HeadGazeCore", "Cubic spline"),
            description=QT_TRANSLATE_NOOP("HeadGazeCore", "Fills short gaps with a smooth curve. A straight line is used if nearby data are too few or the curve strays too far."),
            parameters=(
                P(
                    name="max_gap_ms", label=QT_TRANSLATE_NOOP("HeadGazeCore", "Maximum gap"), kind="int", unit="ms", default=100,
                    minimum=1, maximum=None, required=True,
                    description=QT_TRANSLATE_NOOP("HeadGazeCore", "Time between the valid samples on both sides of the gap."),
                ),
            ),
            handler=interpolation.handle_cubic_spline,
            version="2.0.0",
        ),
    ]


def _conforms(obj: Any) -> bool:
    return isinstance(obj, PreprocessingMethod)


def _instantiate(target: Any) -> Any:
    if _conforms(target):
        return target
    if callable(target):
        return target()
    return target


def _as_methods(obj: Any) -> Optional[list[PreprocessingMethod]]:
    if _conforms(obj):
        return [obj]
    if isinstance(obj, (list, tuple)) and all(_conforms(item) for item in obj):
        return list(obj)
    return None


def _distribution_name(entry_point: Any, fallback: str) -> str:
    dist = getattr(entry_point, "dist", None)
    name = None
    if dist is not None:
        try:
            name = dist.metadata["Name"]
        except Exception:  # noqa: BLE001 - metadata is best effort
            name = getattr(dist, "name", None)
    return name or fallback


def load_entry_point_preprocessing_methods(
    registry: PreprocessingMethodRegistry,
    *,
    group: str = ENTRY_POINT_GROUP,
) -> list[tuple[str, str]]:
    """Register methods exposed through ``group``; return the ``(stage, id)`` pairs added.

    An entry point may name a :class:`PreprocessingMethod`, a callable returning
    one, or a callable/list returning several. Never raises for plugin problems;
    each failure is logged and appended to ``registry.load_errors``.
    """
    try:
        entry_points = list(metadata.entry_points(group=group))
    except Exception as exc:  # noqa: BLE001 - discovery must not break startup
        registry._record_load_error(group, f"entry point discovery failed: {type(exc).__name__}: {exc}")
        return []

    added: list[tuple[str, str]] = []
    for entry_point in entry_points:
        name = str(getattr(entry_point, "name", "<unnamed>"))
        source = _PLUGIN_SOURCE_PREFIX + _distribution_name(entry_point, name)
        try:
            target = entry_point.load()
        except Exception as exc:  # noqa: BLE001
            registry._record_load_error(name, f"import failed: {type(exc).__name__}: {exc}")
            continue
        try:
            obj = _instantiate(target)
        except Exception as exc:  # noqa: BLE001
            registry._record_load_error(name, f"constructor failed: {type(exc).__name__}: {exc}")
            continue
        methods = _as_methods(obj)
        if methods is None:
            registry._record_load_error(
                name, f"object of type {type(obj).__name__} is not a PreprocessingMethod"
            )
            continue
        for method in methods:
            try:
                registry.register(method, source=source)
            except Exception as exc:  # noqa: BLE001
                registry._record_load_error(name, f"registration failed: {exc}")
                continue
            added.append((method.stage, method.method_id))
            logger.info(
                "Preprocessing method plugin loaded entry_point=%s stage=%s method_id=%s source=%s",
                name, method.stage, method.method_id, source,
            )
    return added


def _plugins_disabled_by_env() -> bool:
    value = os.environ.get(DISABLE_PLUGINS_ENV, "").strip().lower()
    return value in {"1", "true"}


def create_default_registry(*, load_plugins: Optional[bool] = None) -> PreprocessingMethodRegistry:
    """Built-in methods first, then plugins.

    ``load_plugins=None`` loads plugins unless ``HMET_DISABLE_PREPROCESSING_PLUGINS``
    is set to ``1`` or ``true``.
    """
    registry = PreprocessingMethodRegistry()
    for method in builtin_preprocessing_methods():
        registry.register(method, source=BUILTIN_SOURCE)
    if load_plugins is None:
        load_plugins = not _plugins_disabled_by_env()
    if load_plugins:
        load_entry_point_preprocessing_methods(registry)
    return registry


_default_registry: Optional[PreprocessingMethodRegistry] = None
_default_lock = threading.Lock()


def default_preprocessing_registry() -> PreprocessingMethodRegistry:
    """Process-wide registry, built once on first use (built-ins plus plugins)."""
    global _default_registry
    if _default_registry is None:
        with _default_lock:
            if _default_registry is None:
                _default_registry = create_default_registry()
    return _default_registry


_UNSUPPORTED_MESSAGES: dict[str, Callable[[str], str]] = {
    "validity": lambda method_id: f"Validity filter method '{method_id}' is not implemented",
    "smoothing": lambda method_id: f"Unsupported smoothing method: '{method_id}'",
    "interpolation": lambda method_id: f"Unsupported interpolation method: '{method_id}'",
}


def resolve_handler(stage: str, method_id: str) -> Callable[..., Any]:
    """Return the handler of an executable method, or raise the stage's error.

    Unknown ids raise ``NOT_IMPLEMENTED`` with the stage's historical
    "Unsupported ... method" text. Listed-but-unavailable methods raise
    ``NOT_IMPLEMENTED`` with ``"<Stage> method '<id>' is <unavailable_reason>"``.
    """
    from headgaze_v01.api.errors import ErrorCode, HeadGazeError

    method = default_preprocessing_registry().get(stage, method_id)
    if method is None:
        raise HeadGazeError(ErrorCode.NOT_IMPLEMENTED, _UNSUPPORTED_MESSAGES[stage](method_id))
    if not method.available or method.handler is None:
        reason = method.unavailable_reason or "not available"
        raise HeadGazeError(
            ErrorCode.NOT_IMPLEMENTED,
            f"{STAGE_LABELS[stage]} method '{method_id}' is {reason}",
        )
    return method.handler


def is_known_method(stage: str, method_id: str) -> bool:
    """True for ``"none"`` or any method registered for ``stage``."""
    return method_id == NONE_METHOD_ID or default_preprocessing_registry().get(stage, method_id) is not None


def validate_parameters(stage: str, method_id: str, values: Mapping[str, Any]) -> None:
    """Generic check of a registered method's parameters against ``values``.

    ``values`` maps parameter name to the config value. Raises ``ValueError``
    for a missing required value or a value outside ``minimum``/``maximum``.
    Built-in validators in ``config.py`` run first and keep their own messages.
    """
    if method_id == NONE_METHOD_ID:
        return
    method = default_preprocessing_registry().get(stage, method_id)
    if method is None:
        return
    for parameter in method.parameters:
        value = values.get(parameter.name)
        if value is None:
            if parameter.required:
                raise ValueError(f"Preprocessing method '{method_id}' requires {parameter.name}")
            continue
        if parameter.minimum is not None and value < parameter.minimum:
            raise ValueError(
                f"Preprocessing method '{method_id}' requires {parameter.name} >= {parameter.minimum:g} (got {value})"
            )
        if parameter.maximum is not None and value > parameter.maximum:
            raise ValueError(
                f"Preprocessing method '{method_id}' requires {parameter.name} <= {parameter.maximum:g} (got {value})"
            )


# Covers results that no single method owns: the whole recording is processed
# at once, and recorded 3D directions follow smoothing and gap filling.
PIPELINE_VERSION = "2.0.0"


def algorithm_versions(config: Any) -> dict[str, str]:
    """Name the pipeline and each active method with its version.

    ``config`` is a ``PreprocessingConfig``.  A finished run is reused only if
    this matches as well as its input and settings.
    """
    registry = default_preprocessing_registry()
    versions = {"pipeline": PIPELINE_VERSION}
    for stage in STAGES:
        settings = getattr(config, stage)
        if not settings.enabled or settings.method == NONE_METHOD_ID:
            continue
        method = registry.get(stage, settings.method)
        if method is None:
            continue
        source = registry.source_of(stage, settings.method)
        prefix = "" if source == BUILTIN_SOURCE else f"{source}/"
        versions[stage] = f"{prefix}{method.method_id}@{method.version}"
    return versions


__all__ = [
    "BUILTIN_SOURCE",
    "PIPELINE_VERSION",
    "algorithm_versions",
    "DISABLE_PLUGINS_ENV",
    "DuplicatePreprocessingMethodError",
    "ENTRY_POINT_GROUP",
    "NONE_METHOD_ID",
    "PreprocessingMethod",
    "PreprocessingMethodRegistrationError",
    "PreprocessingMethodRegistry",
    "PreprocessingParameter",
    "STAGES",
    "builtin_preprocessing_methods",
    "create_default_registry",
    "default_preprocessing_registry",
    "is_known_method",
    "load_entry_point_preprocessing_methods",
    "resolve_handler",
    "validate_parameters",
]
