"""Onboarding tour for the GPS Epoch page (geofences on the map, then epoch computation)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

GPS_EPOCH_GUIDE = PageGuide(
    page_key="gps-epoch",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "What this page does"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Draw geofences on the map, bind each one to a factor and level, then compute the "
            "epochs from the vehicle's GPS track.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Before you draw"),
            (
                GuideStep(
                    "gpsEpoch.tabs",
                    QT_TRANSLATE_NOOP("Guide", "Switch between the tabs"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "GPS Epoch is the tab you are on. Labels goes back to the labelling page, "
                        "Review opens the check page, and Experiment design, the fourth tab, is "
                        "where factors and levels are defined.",
                    ),
                ),
                GuideStep(
                    "gpsEpoch.design",
                    QT_TRANSLATE_NOOP("Guide", "Define Factors & Levels first"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Drawing unlocks once at least one Factor and Level exist. Until then this "
                        "panel shows a card to create them here. Afterwards it shows the Auto-bind "
                        "target that new zones receive.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Draw on the map"),
            (
                GuideStep(
                    "gpsEpoch.map",
                    QT_TRANSLATE_NOOP("Guide", "Map and track"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Road and Satellite, above the map, switch the basemap. The track is the "
                        "vehicle's path: click a point on it to jump the video there. The panel in "
                        "the lower left shows speed and the vehicle's GPS position.",
                    ),
                ),
                GuideStep(
                    "gpsEpoch.tools",
                    QT_TRANSLATE_NOOP("Guide", "Pan, Circle, Polygon, Edit pts"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Pan moves and zooms the map. Circle: drag from the centre to set the "
                        "radius. Polygon: click the vertices, then click the first vertex again, "
                        "double-click or press Enter. Edit pts drags vertices and circle handles.",
                    ),
                ),
                GuideStep(
                    "gpsEpoch.pip",
                    QT_TRANSLATE_NOOP("Guide", "Scene PiP and map chips"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Scene PiP shows the scene video frame at the current position on the "
                        "track. Follow keeps the map on the vehicle, and Geofences shows or hides "
                        "the zone outlines.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Zone settings"),
            (
                GuideStep(
                    "gpsEpoch.zones",
                    QT_TRANSLATE_NOOP("Guide", "Geofence zones"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Each zone you draw is listed here. Click a zone to edit its name, its "
                        "factor and level, its coordinates, and the MIN DWELL, MERGE, BUF and PRIO "
                        "values below.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Compute"),
            (
                GuideStep(
                    "gpsEpoch.recordList",
                    QT_TRANSLATE_NOOP("Guide", "Tick the recordings"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Tick the recordings whose GPS track should be used. Several ticked "
                        "recordings are computed together.",
                    ),
                ),
                GuideStep(
                    "gpsEpoch.compute",
                    QT_TRANSLATE_NOOP("Guide", "Compute Epochs from Geofences"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Computes epochs for the ticked recordings from the zones. It needs at "
                        "least one zone and one ticked recording. The results appear under "
                        "Computed & saved epochs in Manual frame.",
                    ),
                    "left",
                ),
                GuideStep(
                    "gpsEpoch.manual",
                    QT_TRANSLATE_NOOP("Guide", "Geofences or Manual frame"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Switch to Manual frame to add or override a frame range next to the GPS "
                        "epochs. The same panel lists every computed and saved epoch.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: Review"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Open the Review tab, the third one, to check each computed interval's boundaries "
            "against the scene video and the GPS track before you publish.",
        ),
    ),
)
