"""Release unused CUDA cache blocks after a photo-YOLO pass. Light: never imports torch itself."""

from __future__ import annotations

import sys


def release_cuda_cache() -> None:
    """Free unused cached CUDA blocks; a no-op when torch was never loaded or CUDA is unavailable.

    Only unused cache blocks are released; tensors that other models still hold are not touched.
    """
    torch = sys.modules.get("torch")
    if torch is None:
        return
    try:
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # cache release is best effort
        pass
