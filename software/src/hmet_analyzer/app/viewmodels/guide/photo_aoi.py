"""Onboarding tours for the two steps of the Photo AOI dialog.

The dialog is a Qt Widgets window over the main window, so the shell's tour
layer cannot reach it; ``pages.analysis.photo_aoi_tour.DialogTour`` shows these
inside the dialog. Anchors are attribute names of ``AoiPhotoDialog`` widgets.
They share the shell tours' store, so "Don't show again", "Skip all tips" and
turning tours back on in Settings apply here too.
"""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

from hmet_analyzer.app.viewmodels.guide.model import GuideStage, GuideStep, PageGuide

PHOTO_AOI_DEFINE_GUIDE = PageGuide(
    page_key="photo-aoi-define",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Add an AOI from photos"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "A photo AOI finds an object in the videos from photos you took of it. Fill in "
            "this form and choose the photos; in the next step you mark the object in each "
            "photo.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Describe the AOI"),
            (
                GuideStep(
                    "name_edit",
                    QT_TRANSLATE_NOOP("Guide", "Name"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "A short name for the object, such as \"Dashboard\" or \"Left mirror\". "
                        "It appears in the AOI library, the results and the exported tables. "
                        "The description below is optional.",
                    ),
                ),
                GuideStep(
                    "color_container",
                    QT_TRANSLATE_NOOP("Guide", "Colour"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "The colour of this AOI on the video and in the charts. Click the "
                        "swatch to pick another one.",
                    ),
                ),
                GuideStep(
                    "scope_combo",
                    QT_TRANSLATE_NOOP("Guide", "Which recordings"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Choose \"All participants\" when the object is in every recording. "
                        "Otherwise choose \"Only the selected recordings\" and tick them in the "
                        "list below.",
                    ),
                ),
            ),
        ),
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Choose the photos"),
            (
                GuideStep(
                    "select_photos_button",
                    QT_TRANSLATE_NOOP("Guide", "Select the photo files"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Open the folder with your photos of the object and select the files; "
                        "hold Ctrl or Shift to select several at once. PNG and JPEG files work, "
                        "and identical files are added only once.",
                    ),
                ),
                GuideStep(
                    "photo_hint_label",
                    QT_TRANSLATE_NOOP("Guide", "How many photos"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "We suggest 5 to 10 clear photos of the same object, from the front, the "
                        "sides and different distances, in light like that of the recordings. "
                        "Photo-trained YOLO needs at least 2; existing matching uses one photo "
                        "that you choose before saving.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        "enter_edit_button",
        QT_TRANSLATE_NOOP("Guide", "Next: mark the object"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "This button unlocks once a photo can be read. It opens the editor, where you mark "
            "the object in each photo.",
        ),
    ),
)

PHOTO_AOI_EDIT_GUIDE = PageGuide(
    page_key="photo-aoi-edit",
    version=1,
    goal=GuideStep(
        None,
        QT_TRANSLATE_NOOP("Guide", "Mark the object in each photo"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Every photo needs a mask of the object. SAM2 draws the mask from the points you "
            "click; you check it and confirm it, one photo after another.",
        ),
    ),
    stages=(
        GuideStage(
            QT_TRANSLATE_NOOP("Guide", "Mark with SAM2"),
            (
                GuideStep(
                    "photo_canvas",
                    QT_TRANSLATE_NOOP("Guide", "Click the object"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Left-click on the object to add a point that belongs to it; right-click "
                        "on the background to add a point that does not. The mask updates after "
                        "each click. A few points spread over the object are usually enough.",
                    ),
                ),
                GuideStep(
                    "reset_points_button",
                    QT_TRANSLATE_NOOP("Guide", "Start over"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "Reset points clears this photo's points and its unconfirmed mask. "
                        "Cancel goes back to the last mask you confirmed for it.",
                    ),
                ),
                GuideStep(
                    "confirm_button",
                    QT_TRANSLATE_NOOP("Guide", "Confirm the mask"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "When the mask covers the whole object and nothing else, click Confirm. "
                        "The next photo opens.",
                    ),
                ),
                GuideStep(
                    "reference_rail",
                    QT_TRANSLATE_NOOP("Guide", "Reference images"),
                    QT_TRANSLATE_NOOP(
                        "Guide",
                        "All chosen photos and whether each one is confirmed. Click a photo to "
                        "open it again.",
                    ),
                ),
            ),
        ),
    ),
    outro=GuideStep(
        "save_button",
        QT_TRANSLATE_NOOP("Guide", "Save the AOI"),
        QT_TRANSLATE_NOOP(
            "Guide",
            "Once every photo is confirmed, choose how the AOI is matched in the videos and save "
            "it. Back to Define returns to the form without losing the masks.",
        ),
    ),
)

PHOTO_AOI_GUIDES: dict[str, PageGuide] = {
    guide.page_key: guide for guide in (PHOTO_AOI_DEFINE_GUIDE, PHOTO_AOI_EDIT_GUIDE)
}
