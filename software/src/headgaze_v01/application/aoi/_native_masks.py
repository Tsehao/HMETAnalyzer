"""Shared routing test for the AOI mask kernels (R4).

The native kernels accept 2-D bool or uint8 arrays of any strides. Every other
input (other dtypes, ndim != 2, lists, ``None``) stays on the NumPy path.
"""

from __future__ import annotations

from typing import Any

import numpy as np

_NATIVE_MASK_DTYPES = (np.dtype(np.bool_), np.dtype(np.uint8))


def is_native_mask(mask: Any) -> bool:
    """True when ``mask`` is a 2-D bool or uint8 ndarray."""
    return (
        isinstance(mask, np.ndarray)
        and mask.ndim == 2
        and mask.dtype in _NATIVE_MASK_DTYPES
    )
