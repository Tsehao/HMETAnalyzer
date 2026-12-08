"""Spot-check frame grabs for the custom import wizard (Bridge).

The wizard ViewModel lives in the UI layer and cannot import the FFmpeg decoder,
so bootstrap hands it the callable built here. One decoder of its own keeps the
grabs away from the playback decoders of the analysis pages.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from hmet_analyzer.application.dto.sync_preview import (
    DecodedVideoFrame,
    SceneVideoDescriptorView,
)
from hmet_analyzer.infrastructure.ffmpeg.video_decoder import FFmpegVideoDecoder

logger = logging.getLogger(__name__)

# (video path, scene width, scene height, frame index) -> decoded frame or None
FrameGrabber = Callable[[str, int, int, int], Optional[DecodedVideoFrame]]


def make_spot_frame_grabber(decoder: Any | None = None) -> FrameGrabber:
    """Return a callable that decodes one frame by index at preview size (at most 1280 x 720)."""
    active = decoder or FFmpegVideoDecoder(
        decoder_id="custom_import_check",
        decoder_label="Custom import · spot check",
    )
    generation = 0

    def grab(video_path: str, width: int, height: int, frame_index: int) -> Optional[DecodedVideoFrame]:
        nonlocal generation
        path = Path(video_path)
        if not path.is_file() or width <= 0 or height <= 0 or frame_index < 0:
            return None
        generation += 1
        source = SceneVideoDescriptorView(
            project_id="custom_import",
            recording_id="spot_check",
            display_label=path.name,
            local_video_path=str(path),
            file_name=path.name,
            width_px=int(width),
            height_px=int(height),
            duration_us=0,
            fps=0.0,
            total_frames=0,
        )
        try:
            # A negative frame time asks the decoder to seek by frame index.
            return active.decode_exact_frame_preview(source, int(frame_index), -1, generation)
        except Exception as exc:  # noqa: BLE001 - a missing picture is shown as a blank tile
            logger.warning("Custom import: spot-check frame %d not decoded: %s", frame_index, exc)
            return None

    return grab


__all__ = ["FrameGrabber", "make_spot_frame_grabber"]
