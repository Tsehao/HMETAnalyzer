from __future__ import annotations

import numpy as np
import numpy.typing as npt

INT64_MAX = 9_223_372_036_854_775_807
INT64_MIN = -9_223_372_036_854_775_808

def batch_to_session_us(
    source_timestamps_ms: npt.NDArray[np.int64],
    scene_frame_0_ms: int,
) -> npt.NDArray[np.int64]:
    diff_ms = source_timestamps_ms.astype(np.int64) - np.int64(scene_frame_0_ms)
    return diff_ms * np.int64(1000)
