"""Scene-clock time -> time on a synced source's video.

A synced source's video does not share the scene clock: on the AIS test
recording it runs 5.2-5.7 s later, and not by a constant amount. Data stamped on
the scene clock (GPS points, markers) is placed on that video through the same
frame sync map the gaze transfer used: the scene frame on screen at a time
gives the action frame and its time.
"""

from __future__ import annotations

import bisect

from headgaze_v01.application.sync_frame_map import FrameSyncMap


class SceneToSourceClock:
    """Maps scene-clock microseconds to the synced video's microseconds."""

    def __init__(self, scene_us: list[int], source_us: list[int | None]) -> None:
        if not scene_us or len(scene_us) != len(source_us):
            raise ValueError("a scene clock map needs paired rows")
        if any(b < a for a, b in zip(scene_us, scene_us[1:])):
            raise ValueError("scene times must be non-decreasing")
        self._scene_us = list(scene_us)
        self._source_us = list(source_us)
        steps = [b - a for a, b in zip(scene_us, scene_us[1:]) if b > a]
        # Within one scene frame of either end still belongs to that frame.
        self._edge_us = max(steps) if steps else 0

    @classmethod
    def from_frame_sync_map(cls, frame_sync_map: FrameSyncMap) -> "SceneToSourceClock":
        rows = sorted(frame_sync_map.rows.values(), key=lambda row: row.scene_frame)
        scene_us = [
            int(row.scene_pts_us)
            if row.scene_pts_us is not None
            else int(round(row.scene_time_sec * 1_000_000.0))
            for row in rows
        ]
        source_us = [
            int(round(row.action_time_sec * 1_000_000.0))
            if row.mapping_status == "MAPPED" and row.action_frame >= 0
            else None
            for row in rows
        ]
        return cls(scene_us, source_us)

    def source_time_us(self, scene_time_us: int | float) -> int | None:
        """The synced video's time of the scene frame on screen; None outside the map."""
        time_us = float(scene_time_us)
        if time_us < self._scene_us[0] - self._edge_us:
            return None
        if time_us > self._scene_us[-1] + self._edge_us:
            return None
        index = max(0, bisect.bisect_right(self._scene_us, time_us) - 1)
        return self._source_us[index]
