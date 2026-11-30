"""Interfaces for the sync (gaze transfer) correspondence and tracking backends.

The gaze transfer pipeline uses two heavy model backends:

* ``CorrespondenceMatcher`` - image-pair correspondences (default: MASt3R,
  ``Mast3RMatcher`` in ``gaze_transfer_pipeline``).
* ``PointTracker`` - dense point tracking through video clips (default:
  CoTracker3, ``CoTrackerRunner`` in ``gaze_transfer_pipeline``).

The protocols below describe exactly the surface that ``run_pipeline`` and its
helpers use. They are structural (``typing.Protocol``): the default classes do
not need to inherit from them. They are not ``runtime_checkable``; conformance
is verified statically and by ``tests/unit/sync/test_sync_interfaces.py``.

Factory call convention
-----------------------
``MatcherFactory`` and ``TrackerFactory`` are called as::

    factory(config, logger, device, memory_plan=memory_plan)

and, if that call raises ``TypeError``, again as::

    factory(config, logger, device)

The second form exists for backends that predate ``memory_plan``. This is the
same fallback that ``run_pipeline`` has always used, and it is kept there. A
``TypeError`` raised from inside the constructor on the first attempt also
triggers the fallback, exactly as before. ``run_pipeline`` accepts the optional
``matcher_factory=`` / ``tracker_factory=`` keywords. ``None`` selects the
default class.

Optional attributes
-------------------
Some attributes and methods are read through ``getattr``/``hasattr`` with a
default, so an implementation may omit them. They are documented on each
protocol and are not declared as required members.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Optional, Protocol

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids runtime import cycles
    from pathlib import Path

    import numpy as np

    from headgaze_v01.application.gaze_transfer_pipeline import (
        CorrespondenceSet,
        PreparedCoTrackerCPUClip,
        PreparedMast3RViewPair,
    )


class CorrespondenceMatcher(Protocol):
    """Image-pair correspondence backend used by keyframe and samplewise mapping.

    Required members:
        match(...), correspondence_device

    Optional members (read with ``getattr``/``hasattr`` by the pipeline, may be absent):
        prepare_view_pair(frame_pair, scene_bgr, action_bgr)
            Pre-processing for the view prefetcher. The prefetcher is only
            created when this attribute is callable.
        memory_plan
            Assigned by the pipeline after an init-time OOM degrade (guarded by
            ``hasattr``). Read to pick up a degraded plan.
        stage_diagnostics
            ``list[dict]`` appended to the run diagnostics. Read with
            ``getattr(..., None)``.
        close()
            Releases model residency. Called only when callable.
        runtime_metrics() -> dict
            Merged into the run stats when callable.
    """

    correspondence_device: str

    def match(
        self,
        scene_frame_bgr: np.ndarray,
        action_frame_bgr: np.ndarray,
        *,
        timing_sink: Optional[dict[str, Any]] = None,
        timing_context: Optional[dict[str, Any]] = None,
        prepared_views: Optional[PreparedMast3RViewPair] = None,
    ) -> CorrespondenceSet:
        ...


class PointTracker(Protocol):
    """Point-tracking backend (CoTracker-style) for secondary anchors and visual controls.

    Required members:
        available, model (written back to ``None`` on teardown),
        track_bidirectional(...), track_control_points_bidirectional(...),
        prepare_video_file_cpu(...)

    Optional members (read with ``getattr``/``hasattr`` by the pipeline, may be absent):
        reason
            Human-readable reason when ``available`` is False. Read with
            ``getattr(..., None)``.
        init_oom_degraded
            ``bool``. Read with ``getattr(..., False)``.
        memory_plan
            Assigned by the pipeline after an init-time OOM degrade (guarded by
            ``hasattr``).
        stage_diagnostics
            ``list[dict]`` read with ``getattr(..., None)``.
    """

    available: bool
    model: Any

    def track_bidirectional(
        self,
        frames_bgr: Optional[list[np.ndarray]],
        anchor_index: int,
        anchor_xy_original: np.ndarray,
        *,
        cpu_clip: Optional[PreparedCoTrackerCPUClip] = None,
    ) -> Optional[dict[str, np.ndarray]]:
        ...

    def track_control_points_bidirectional(
        self,
        frames_bgr: Optional[list[np.ndarray]],
        anchor_index: int,
        anchor_points_original: np.ndarray,
    ) -> Optional[dict[str, np.ndarray]]:
        ...

    def prepare_video_file_cpu(
        self,
        path: Path,
        start_frame: int,
        end_frame: int,
        run_stats: dict[str, Any],
        fixation_id: int,
    ) -> PreparedCoTrackerCPUClip:
        ...


# Factory call convention: ``factory(config, logger, device, memory_plan=...)``,
# with a ``TypeError`` fallback to ``factory(config, logger, device)``.
# See the module docstring.
MatcherFactory = Callable[..., CorrespondenceMatcher]
TrackerFactory = Callable[..., PointTracker]

__all__ = [
    "CorrespondenceMatcher",
    "MatcherFactory",
    "PointTracker",
    "TrackerFactory",
]
