"""Python-backed QML types (registered by :func:`register_types`).

Types are registered under the ``HmetItems 1.0`` QML module, e.g.
``import HmetItems`` then ``TimelineLanes { ... }``.
"""

from __future__ import annotations

_REGISTERED = False

QML_MODULE = "HmetItems"
QML_MAJOR = 1
QML_MINOR = 0


def register_types() -> None:
    """Register Python QML types once per process."""
    global _REGISTERED
    if _REGISTERED:
        return
    _REGISTERED = True

    from PySide6.QtQml import qmlRegisterType

    from hmet_analyzer.app.qml.chart_items import (
        BarItem,
        DurationHistogramItem,
        HistogramItem,
        MainSequenceItem,
        ScatterItem,
    )
    from hmet_analyzer.app.qml.guide_anchor import GuideTarget
    from hmet_analyzer.app.qml.map_item import TrajectoryMapItem
    from hmet_analyzer.app.qml.shared_state import SharedState
    from hmet_analyzer.app.qml.timeline_item import TimelineLanes
    from hmet_analyzer.app.qml.video_frame_item import VideoFrameItem

    qmlRegisterType(TimelineLanes, QML_MODULE, QML_MAJOR, QML_MINOR, "TimelineLanes")
    qmlRegisterType(VideoFrameItem, QML_MODULE, QML_MAJOR, QML_MINOR, "VideoFrameItem")
    qmlRegisterType(HistogramItem, QML_MODULE, QML_MAJOR, QML_MINOR, "HistogramItem")
    qmlRegisterType(ScatterItem, QML_MODULE, QML_MAJOR, QML_MINOR, "ScatterItem")
    qmlRegisterType(DurationHistogramItem, QML_MODULE, QML_MAJOR, QML_MINOR, "DurationHistogramItem")
    qmlRegisterType(MainSequenceItem, QML_MODULE, QML_MAJOR, QML_MINOR, "MainSequenceItem")
    qmlRegisterType(BarItem, QML_MODULE, QML_MAJOR, QML_MINOR, "BarItem")
    qmlRegisterType(TrajectoryMapItem, QML_MODULE, QML_MAJOR, QML_MINOR, "TrajectoryMapItem")
    qmlRegisterType(GuideTarget, QML_MODULE, QML_MAJOR, QML_MINOR, "GuideTarget")
    qmlRegisterType(SharedState, QML_MODULE, QML_MAJOR, QML_MINOR, "SharedState")
