"""Onboarding tour for the AOI Define page (video source, AOI drawing, mapping run)."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

AOI_DEFINE_GUIDE = PageGuide(
    page_key="aoi-define",
    version=2,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Mark AOIs, then map fixations"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Draw areas of interest (AOIs) on a video frame, then map each fixation onto them. "
            "Choose the video, define the AOIs, then tick the recordings and run the mapping.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Choose the video"),
            (
                GuideStep(
                    "aoiDefine.videoSource",
                    QT_TRANSLATE_NOOP("Guide", "Video source"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Pick the video to draw AOIs on: the original scene video, or the "
                        "external-camera source created in Sync.",
                    ),
                ),
                GuideStep(
                    "aoiDefine.eventPreview",
                    QT_TRANSLATE_NOOP("Guide", "Preview: Event run"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "The event choice only changes the preview; mapping always uses each AOI's "
                        "own source. It is locked for an external-camera source, which uses the "
                        "events saved in Sync.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Define the AOIs"),
            (
                GuideStep(
                    "aoiDefine.video",
                    QT_TRANSLATE_NOOP("Guide", "Draw an AOI on a frame"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "After you click Frame, click the paused frame to add points on the object. "
                        "SAM2 segments the object from those points.",
                    ),
                    "left",
                ),
                GuideStep(
                    "aoiDefine.libraryTabs",
                    QT_TRANSLATE_NOOP("Guide", "Ways to add an AOI"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Frame draws an AOI on the current video frame. Photo builds an AOI from "
                        "your own photos of an object. YOLO creates semantic AOIs from detected "
                        "classes such as vehicles, pedestrians and traffic lights.",
                    ),
                ),
                GuideStep(
                    "aoiDefine.photoAoi",
                    QT_TRANSLATE_NOOP("Guide", "Photo AOI"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Use Photo for an object that moves or looks different between recordings. "
                        "Name the AOI, choose several photos of the object from different angles, "
                        "then mark the object in each photo with SAM2 and save. Before mapping, the "
                        "app trains a small model from these photos and asks you to check it.",
                    ),
                ),
                GuideStep(
                    "aoiDefine.library",
                    QT_TRANSLATE_NOOP("Guide", "AOI library"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Saved AOIs are listed here. Click a card to select it, or the × icon to "
                        "remove it. While you draw a frame AOI, Undo, Clear, Cancel and Save AOI "
                        "appear under the buttons above. Save AOI asks for a name and is enabled "
                        "once SAM2 has a mask.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Map the fixations"),
            (
                GuideStep(
                    "aoiDefine.recordList",
                    QT_TRANSLATE_NOOP("Guide", "Recordings to map"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Click a row to preview it. Tick the boxes to choose the recordings to map; "
                        "ticking several maps them together.",
                    ),
                ),
                GuideStep(
                    "aoiDefine.mappingParams",
                    QT_TRANSLATE_NOOP("Guide", "Mapping settings"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Frame coverage sets how many frames of each fixation are checked (25%, 50% "
                        "or 100%). Candidates per frame limits the AOIs considered in each frame. A "
                        "higher minimum match score or lead margin makes matching stricter.",
                    ),
                ),
                GuideStep(
                    "aoiDefine.run",
                    QT_TRANSLATE_NOOP("Guide", "Run mapping"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Maps the fixations of the ticked recordings onto the AOIs in the library. "
                        "It needs at least one AOI; with no recording ticked, the page asks you to "
                        "tick one. Progress shows above the button.",
                    ),
                ),
                GuideStep(
                    "aoiDefine.monitorLink",
                    QT_TRANSLATE_NOOP("Guide", "Run Monitor"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Opens the Run Monitor page to follow the mapping progress and its log.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Next: AOI Review"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "When mapping has finished, open AOI Review with the Review button at the top right "
            "to check each mapped fixation.",
        ),
    ),
)
