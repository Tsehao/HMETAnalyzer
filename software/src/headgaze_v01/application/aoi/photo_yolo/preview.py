"""Preview of a trained photo model: a few annotated frames for a person to check.

The selection and drawing are testable without a GPU (fake detector and fetcher).
The JPEGs are only for checking; they are not accuracy results.
"""

from __future__ import annotations

import json
import logging
import shutil
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence, TypeVar

import numpy as np

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.composite.photo_yolo_strategy import detect_photo_objects
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

logger = logging.getLogger(__name__)

PREVIEW_FIXATIONS = 60
PREVIEW_MAX_IMAGES = 12
PREVIEW_WIDTH = 1280
LABEL_PX = 20  # label text height in the final PREVIEW_WIDTH image
PREVIEW_FILE_NAME = "preview.json"
PREVIEW_DIR_NAME = "preview"
PREVIEW_ROUNDS = 3
_CJK_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
)

T = TypeVar("T")


def spread_pick(items: Sequence[T], count: int) -> list[T]:
    """Evenly spaced items (first and last included when count allows), in order, without repeats."""
    total = len(items)
    if count <= 0 or total == 0:
        return []
    if count >= total:
        return list(items)
    if count == 1:
        return [items[total // 2]]
    positions = sorted({round(i * (total - 1) / (count - 1)) for i in range(count)})
    return [items[pos] for pos in positions]


def select_preview_fixations(candidates: Sequence[T], limit: int = PREVIEW_FIXATIONS) -> list[T]:
    """Fixations spread evenly over the recording, at most ``limit``."""
    return spread_pick(list(candidates), limit)


def fixation_frames_for_preview(inputs: Any) -> list[tuple[int, tuple[float, float]]]:
    """One ``(frame_idx, point)`` per fixation: its middle valid sample; 60 fixations spread over the recording."""
    candidates: list[tuple[int, tuple[float, float]]] = []
    for fixation in inputs.fixations:
        valid = [
            sample
            for sid in inputs.fixation_to_samples.get(fixation.fixation_id, ())
            if (sample := inputs.samples_by_id.get(sid)) is not None and sample.gaze_valid and sample.in_bounds
        ]
        if valid:
            middle = valid[len(valid) // 2]
            candidates.append((int(middle.frame_idx), (float(middle.x_px), float(middle.y_px))))
    return select_preview_fixations(candidates)


def load_label_font(size: int = LABEL_PX):
    """A font that can show Chinese names, or None (labels then use numbers)."""
    from PIL import ImageFont

    for path in _CJK_FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return None


_LABEL_PAD = 4
_LABEL_GAP = 2
_ELLIPSIS = "…"


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def channel(value: int) -> float:
        c = value / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def text_colour_for(background: tuple[int, int, int]) -> tuple[int, int, int]:
    """Black or white, whichever has the higher WCAG contrast with the background."""
    lum = _relative_luminance(background)
    return (0, 0, 0) if (lum + 0.05) / 0.05 >= 1.05 / (lum + 0.05) else (255, 255, 255)


def fit_label_text(text: str, max_width: float, measure: Callable[[str], float]) -> str:
    """Shorten a label with an ellipsis until ``measure`` says it fits ``max_width``."""
    if measure(text) <= max_width:
        return text
    trimmed = text
    while trimmed and measure(trimmed + _ELLIPSIS) > max_width:
        trimmed = trimmed[:-1]
    return (trimmed + _ELLIPSIS) if trimmed else _ELLIPSIS


def _overlaps(first: tuple[float, float, float, float], second: tuple[float, float, float, float]) -> bool:
    return first[0] < second[2] and second[0] < first[2] and first[1] < second[3] and second[1] < first[3]


def place_labels(
    boxes: Sequence[tuple[float, float, float, float]],
    sizes: Sequence[tuple[float, float]],
    image_w: int,
    image_h: int,
) -> list[tuple[float, float, float, float]]:
    """Label rectangles inside the image, in input order.

    Above the box when it fits, otherwise inside its top edge; moved left near the right
    edge.  A label that would overlap an earlier one moves down below it.  Labels that
    cannot fit below stay at the bottom edge (overlap is then accepted).
    """
    placed: list[tuple[float, float, float, float]] = []
    for (x1, y1, _x2, _y2), (w, h) in zip(boxes, sizes):
        w = min(float(w), float(image_w))
        h = min(float(h), float(image_h))
        x = min(max(0.0, x1), image_w - w)
        y = y1 - h - _LABEL_GAP
        if y < 0:
            y = y1 + _LABEL_GAP
        y = min(max(0.0, y), image_h - h)
        rect = (x, y, x + w, y + h)
        while True:
            clashes = [p for p in placed if _overlaps(rect, p)]
            if not clashes or rect[3] >= image_h:
                break
            y = max(p[3] for p in clashes) + _LABEL_GAP
            y = min(y, image_h - h)
            rect = (x, y, x + w, y + h)
        placed.append(rect)
    return placed


def _halo_for(colour: tuple[int, int, int]) -> tuple[int, int, int]:
    return (255, 255, 255) if _relative_luminance(colour) < 0.18 else (0, 0, 0)


def draw_preview_frame(
    frame_bgr: np.ndarray,
    objects: Sequence[Any],
    point: Optional[tuple[float, float]],
    names_colors: Mapping[str, tuple[str, str]],
    label_numbers: Mapping[str, int],
    font: Any,
):
    """Overlay masks, labels and the gaze point; returns a PIL image PREVIEW_WIDTH wide.

    Everything is drawn at the final size, so the 20 px labels are exact in the saved image.
    """
    from PIL import Image, ImageDraw, ImageFont

    rgb = np.ascontiguousarray(frame_bgr[:, :, ::-1]).astype(np.uint8)
    canvas = rgb.copy()
    for obj in objects:
        if obj.mask is None or obj.aoi_id not in names_colors:
            continue
        colour = np.array(_hex_to_rgb(names_colors[obj.aoi_id][1]), dtype=np.float32)
        region = obj.mask
        canvas[region] = (canvas[region].astype(np.float32) * 0.5 + colour * 0.5).astype(np.uint8)
    scale = PREVIEW_WIDTH / float(canvas.shape[1])
    out_h = max(1, round(canvas.shape[0] * scale))
    image = Image.fromarray(canvas).resize((PREVIEW_WIDTH, out_h), Image.BILINEAR)
    draw = ImageDraw.Draw(image)
    if font is None:
        try:
            font = ImageFont.load_default(size=LABEL_PX)
        except TypeError:  # Pillow without sized default font
            font = ImageFont.load_default()

    def measure(text: str) -> float:
        left, _top, right, _bottom = draw.textbbox((0, 0), text, font=font)
        return float(right - left)

    shown = [obj for obj in objects if obj.aoi_id in names_colors]
    boxes, sizes, labels = [], [], []
    for obj in shown:
        name = names_colors[obj.aoi_id][0]
        text = name if font is not None and name else str(label_numbers.get(obj.aoi_id, 0))
        text = fit_label_text(text, PREVIEW_WIDTH - 2 * _LABEL_PAD - 4, measure)
        left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
        labels.append((text, left, top))
        sizes.append((right - left + 2 * _LABEL_PAD, bottom - top + 2 * _LABEL_PAD))
        box = obj.bbox_xyxy if obj.bbox_xyxy is not None else (0.0, 0.0, 0.0, 0.0)
        boxes.append(tuple(float(v) * scale for v in box))

    for obj, box in zip(shown, boxes):
        if obj.bbox_xyxy is None:
            continue
        colour = _hex_to_rgb(names_colors[obj.aoi_id][1])
        draw.rectangle(
            (box[0] - 2, box[1] - 2, box[2] + 2, box[3] + 2), outline=_halo_for(colour), width=2
        )
        draw.rectangle(box, outline=colour, width=4)

    rects = place_labels(
        [box if obj.bbox_xyxy is not None else (0.0, 0.0, 0.0, 0.0) for obj, box in zip(shown, boxes)],
        sizes,
        PREVIEW_WIDTH,
        out_h,
    )
    for obj, (text, left, top), rect in zip(shown, labels, rects):
        colour = _hex_to_rgb(names_colors[obj.aoi_id][1])
        draw.rectangle(rect, fill=colour, outline=_halo_for(colour), width=1)
        draw.text(
            (rect[0] + _LABEL_PAD - left, rect[1] + _LABEL_PAD - top),
            text,
            fill=text_colour_for(colour),
            font=font,
        )

    if point is not None:
        px, py = float(point[0]) * scale, float(point[1]) * scale
        draw.ellipse((px - 11, py - 11, px + 11, py + 11), outline=(0, 0, 0), width=5)
        draw.ellipse((px - 9, py - 9, px + 9, py + 9), outline=(255, 255, 255), width=3)
    return image


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    text = str(value).lstrip("#")
    if len(text) != 6:
        return (59, 130, 246)
    return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))




def select_preview_frames(
    found_by_aoi: Mapping[str, Sequence[int]],
    readable_frames: Sequence[int],
    *,
    max_images: int = PREVIEW_MAX_IMAGES,
    rounds: int = PREVIEW_ROUNDS,
) -> list[int]:
    """Round-robin over AOIs: round 1 gives every found AOI one evenly spread found frame, then round 2, then 3.

    An AOI whose frame is already chosen for another AOI counts for both.  The remaining places
    are filled with evenly spread readable frames.  No frame is listed twice; at most ``max_images``.
    """
    picks = {
        aoi_id: spread_pick(sorted(set(frames)), rounds)
        for aoi_id, frames in sorted(found_by_aoi.items())
        if frames
    }
    chosen: list[int] = []
    for round_index in range(rounds):
        for aoi_id in sorted(picks):
            if len(chosen) >= max_images:
                break
            if round_index < len(picks[aoi_id]) and picks[aoi_id][round_index] not in chosen:
                chosen.append(picks[aoi_id][round_index])
    remaining = [f for f in sorted(set(readable_frames)) if f not in chosen]
    chosen.extend(spread_pick(remaining, max_images - len(chosen)))
    return sorted(chosen)


def _check_cancelled(cancellation_check: Optional[Callable[[], bool]]) -> None:
    if cancellation_check is not None and cancellation_check():
        raise HeadGazeError(ErrorCode.JOB_CANCELLED, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Mapping was cancelled.")))


def build_preview(
    *,
    models: Any,
    project_id: str,
    recording_id: str,
    revision_id: str,
    fixation_frames: Sequence[tuple[int, tuple[float, float]]],
    frame_fetcher: Callable[[int], Any],
    detector: Any,
    class_to_aoi: Mapping[int, str],
    names_colors: Mapping[str, tuple[str, str]],
    source_size: Optional[tuple[int, int]],
    cancellation_check: Optional[Callable[[], bool]] = None,
    progress: Optional[Callable[[int, int], None]] = None,
) -> dict[str, Any]:
    """Detect on the sampled frames, write the images to a new folder, then publish preview.json atomically.

    Only AOIs that are both in the model and enabled in the library are counted and drawn.  The new
    folder is removed on any failure or cancellation before preview.json is written, so the old preview
    stays valid.  Other preview folders are removed after the switch (failures are only logged).
    """
    shown = {aoi_id: names_colors[aoi_id] for aoi_id in sorted(set(class_to_aoi.values())) if aoi_id in names_colors}
    if not shown:
        raise HeadGazeError(
            ErrorCode.INVALID_ARGUMENT,
            CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "No enabled AOI is in this photo model.")),
            recoverable=True,
        )
    points_by_frame: dict[int, list[tuple[float, float]]] = {}
    for frame_idx, point in fixation_frames:
        points_by_frame.setdefault(frame_idx, []).append(point)
    frame_indices = sorted(points_by_frame)
    if not frame_indices:
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_READABLE,
            CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "No fixation with valid gaze is available for the preview.")),
            recoverable=True,
        )

    detections = detect_photo_objects(
        frame_indices=frame_indices,
        frame_fetcher=frame_fetcher,
        detector=detector,
        revision_id=revision_id,
        class_to_aoi={cls: aoi for cls, aoi in class_to_aoi.items() if aoi in shown},
        points_by_frame=points_by_frame,
        source_size=source_size,
        cancellation_check=cancellation_check,
        progress=progress,
        keep_all_masks=True,
    )
    readable = [f for f in frame_indices if f not in detections.unreadable_frames]
    if not readable:
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_READABLE,
            CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "No preview frame could be read from the video.")),
            recoverable=True,
        )
    found_by_aoi: dict[str, list[int]] = {aoi_id: [] for aoi_id in shown}
    for frame_idx in readable:
        for aoi_id in {obj.aoi_id for obj in detections.objects_by_frame.get(frame_idx, [])}:
            if aoi_id in found_by_aoi:
                found_by_aoi[aoi_id].append(frame_idx)
    selected = select_preview_frames(found_by_aoi, readable)
    _check_cancelled(cancellation_check)

    root = models.preview_root(project_id, revision_id)
    folder = uuid.uuid4().hex[:8]
    new_dir = root / folder
    new_dir.mkdir(parents=True, exist_ok=False)
    try:
        font = load_label_font()
        label_numbers = {aoi_id: index + 1 for index, aoi_id in enumerate(sorted(shown))}
        images: list[dict[str, Any]] = []
        for frame_idx in selected:
            _check_cancelled(cancellation_check)
            frame = frame_fetcher(frame_idx)
            if getattr(frame_fetcher, "last_read_ok", True) is False:
                continue  # a failed second read is left out, never drawn as black
            image = draw_preview_frame(
                np.asarray(frame),
                detections.objects_by_frame.get(frame_idx, []),
                points_by_frame[frame_idx][0],
                shown,
                label_numbers,
                font,
            )
            file_name = f"img_{len(images):02d}.jpg"
            image.convert("RGB").save(new_dir / file_name, format="JPEG", quality=90)
            images.append({
                "file": f"{PREVIEW_DIR_NAME}/{folder}/{file_name}",
                "frame_idx": int(frame_idx),
                "time_s": None,
            })
        if not images:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "No preview frame could be read from the video.")),
                recoverable=True,
            )
        _check_cancelled(cancellation_check)
        payload: dict[str, Any] = {
            "revision_id": revision_id,
            "recording_id": recording_id,
            "frames_checked": len(readable),
            "aois": [
                {
                    "aoi_id": aoi_id,
                    "name": shown[aoi_id][0],
                    "color": shown[aoi_id][1],
                    "found": len(found_by_aoi[aoi_id]),
                }
                for aoi_id in sorted(shown)
            ],
            "images": images,
        }
        models.write_json_atomic(project_id, models.preview_json_path(project_id, revision_id), payload)
    except BaseException:
        shutil.rmtree(new_dir, ignore_errors=True)
        raise

    for entry in root.iterdir():
        if entry.is_dir() and entry.name != folder:
            try:
                shutil.rmtree(entry)
            except OSError as error:
                logger.warning("photo_yolo_preview_cleanup_failed folder=%s error=%s", entry.name, error)
    logger.info("photo_yolo_preview revision=%s frames_checked=%d images=%d", revision_id, len(readable), len(images))
    return payload


def load_preview(revision_dir: Path, revision_id: str) -> Optional[dict[str, Any]]:
    """The saved preview with absolute image paths, or None when missing, damaged or inconsistent."""
    try:
        data = json.loads((revision_dir / PREVIEW_FILE_NAME).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("revision_id") != revision_id:
            return None
        if not isinstance(data.get("recording_id"), str) or not isinstance(data.get("frames_checked"), int):
            return None
        aois = data.get("aois")
        if not isinstance(aois, list) or not all(
            isinstance(a, dict)
            and isinstance(a.get("aoi_id"), str)
            and isinstance(a.get("name"), str)
            and isinstance(a.get("color"), str)
            and isinstance(a.get("found"), int)
            for a in aois
        ):
            return None
        images_raw = data.get("images")
        if not isinstance(images_raw, list):
            return None
        preview_root = (revision_dir / PREVIEW_DIR_NAME).resolve()
        images = []
        for item in images_raw:
            if not isinstance(item, dict) or not isinstance(item.get("file"), str):
                return None
            if not isinstance(item.get("frame_idx"), int) or not (item.get("time_s") is None or isinstance(item.get("time_s"), (int, float))):
                return None
            image_path = (revision_dir / item["file"]).resolve()
            if not image_path.is_relative_to(preview_root) or not image_path.is_file():
                return None
            images.append({**item, "file": str(image_path)})
        data["images"] = images
        return data
    except (OSError, ValueError, TypeError):
        return None


