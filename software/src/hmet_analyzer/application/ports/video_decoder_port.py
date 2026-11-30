from __future__ import annotations

from collections.abc import Iterator
from typing import Protocol

from hmet_analyzer.application.dto.sync_preview import (
    DecodedVideoFrame,
    SceneVideoDescriptorView,
)
from headgaze_v01.api.media import VideoFrameTimeline


class VideoDecoderPort(Protocol):
    def is_available(self) -> bool: ...

    def get_frame_timeline(
        self, source: SceneVideoDescriptorView
    ) -> VideoFrameTimeline: ...

    def decode_stream(
        self,
        source: SceneVideoDescriptorView,
        start_frame_index: int,
        start_time_us: int,
        generation: int,
    ) -> Iterator[DecodedVideoFrame]: ...

    def decode_exact_frame(
        self,
        source: SceneVideoDescriptorView,
        frame_index: int,
        frame_time_us: int,
        generation: int,
    ) -> DecodedVideoFrame: ...

    def cancel(self) -> None: ...
