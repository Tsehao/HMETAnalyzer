"""GPU layer planning for llama-server and reading back its real VRAM use.

HMET starts llama-server with ``--fit off`` and sets ``-ngl`` itself. This
module chooses that number from the GGUF summary (``gguf_metadata``) and a
VRAM cap. It also parses the device buffer sizes that llama.cpp prints after
loading, so the caller can compare the estimate with what was used.

Layer planning
--------------
``-ngl N`` places the output layer and the last ``N - 1`` blocks on the GPU
(llama.cpp counts the output layer as layer ``block_count``; checked with
b13024: ``-ngl 21`` gives "offloading 20 repeating layers"). The planner
therefore reserves the output layer first, then adds blocks from the last one
backwards and stops at the first block that does not fit. The cost of a
block is its weight bytes plus its KV cache at ``ctx_tokens``.

KV cache estimate: ``cells * head_count_kv * (key_length + value_length) * 2``
bytes (f16).

- ``cells`` is ``ctx_tokens``; for a sliding-window layer it is
  ``min(ctx_tokens, round_up(sliding_window + 512, 256))`` (llama.cpp sizes
  the SWA cache as window plus one micro-batch).
- A layer is sliding-window when ``sliding_window_pattern`` says so; the
  ``_swa`` key and value lengths are used for it when the file gives them.
- The last ``shared_kv_layers`` blocks reuse earlier caches and cost nothing.
- When ``full_attention_interval`` (k) is set (hybrid recurrent models),
  layers where ``(index + 1) % k != 0`` are treated as having no KV cache.

When the attention fields are missing, KV is taken as 0 and the caller should
expect an underestimate.

Server log
----------
``parse_server_vram_mib`` sums the lines ``<Device> model | KV | compute |
RS | output buffer size = <n> MiB`` for devices whose name ends with a digit
(``Vulkan0``, ``CUDA0``, ``ROCm0``, ``SYCL0``). Host and CPU buffers
(``CPU``, ``CPU_Mapped``, ``Vulkan_Host``, ``CUDA_Host``) are excluded.
When the log holds several loads (the server restarted), only the lines
from the start of the last run of ``load_tensors:`` lines onwards are counted.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from headgaze_v01.application.gguf_metadata import GgufSummary

__all__ = [
    "GpuLayerPlan",
    "kv_bytes_per_layer",
    "parse_server_vram_mib",
    "plan_gpu_layers",
]

MIB = 1024 * 1024
DEFAULT_CTX_TOKENS = 8192
DEFAULT_RESERVE_MIB = 512

_LOAD_MARKER = "load_tensors:"
_DEVICE_BUFFER_RE = re.compile(
    r"\b([A-Za-z]+[0-9]+) (?:model|KV|compute|RS|output) buffer size\s*=\s*"
    r"([0-9]+(?:\.[0-9]+)?) MiB"
)


@dataclass(frozen=True)
class GpuLayerPlan:
    """How many layers to offload, and the estimated VRAM they need.

    ``n_gpu_layers`` is the value for ``-ngl``: the output layer plus
    ``n_gpu_layers - 1`` blocks. ``offload_all`` is true when every block is
    on the GPU (``n_gpu_layers == layer_count + 1``). ``est_vram_mib``
    includes the reserve.
    """

    n_gpu_layers: int
    offload_all: bool
    est_vram_mib: int
    layer_count: int


def kv_bytes_per_layer(summary: GgufSummary, layer_index: int, ctx_tokens: int) -> int:
    """Return the estimated f16 KV cache bytes for one layer at ``ctx_tokens``."""
    shared = summary.shared_kv_layers or 0
    if shared > 0 and layer_index >= summary.block_count - shared:
        return 0
    interval = summary.full_attention_interval
    if interval and interval > 0 and (layer_index + 1) % interval != 0:
        return 0
    pattern = summary.sliding_window_pattern
    is_swa = bool(pattern and 0 <= layer_index < len(pattern) and pattern[layer_index])
    key_length = summary.key_length
    value_length = summary.value_length
    cells = int(ctx_tokens)
    if is_swa:
        key_length = summary.key_length_swa or key_length
        value_length = summary.value_length_swa or value_length
        if summary.sliding_window:
            window_cells = -(-(int(summary.sliding_window) + 512) // 256) * 256
            cells = min(cells, window_cells)
    if not (summary.head_count_kv and key_length and value_length):
        return 0
    return cells * int(summary.head_count_kv) * (int(key_length) + int(value_length)) * 2


def plan_gpu_layers(
    summary: GgufSummary,
    cap_mib: int,
    *,
    ctx_tokens: int = DEFAULT_CTX_TOKENS,
    reserve_mib: int = DEFAULT_RESERVE_MIB,
) -> GpuLayerPlan:
    """Choose ``-ngl`` so that weights plus KV fit within ``cap_mib``.

    ``reserve_mib`` is kept free for compute buffers. Nothing is offloaded
    when the cap is zero or does not exceed the reserve.
    """
    layer_count = int(summary.block_count)
    if cap_mib <= 0:
        return GpuLayerPlan(0, False, 0, layer_count)
    budget = (int(cap_mib) - int(reserve_mib)) * MIB
    if budget <= 0:
        return GpuLayerPlan(0, False, 0, layer_count)

    # The output layer goes to the GPU with any -ngl > 0, so it is paid first.
    used = int(summary.output_bytes)
    if used > budget:
        return GpuLayerPlan(0, False, 0, layer_count)
    offloaded = 0
    for index in range(layer_count - 1, -1, -1):
        cost = summary.layer_bytes[index] + kv_bytes_per_layer(summary, index, ctx_tokens)
        if used + cost > budget:
            break
        used += cost
        offloaded += 1

    n_gpu_layers = offloaded + 1
    offload_all = offloaded == layer_count
    est_vram_mib = math.ceil(used / MIB) + int(reserve_mib)
    return GpuLayerPlan(n_gpu_layers, offload_all, est_vram_mib, layer_count)


def parse_server_vram_mib(log_text: str) -> int | None:
    """Return the GPU memory llama-server reports after loading, in whole MiB.

    Returns ``None`` when no GPU device buffer line is found (CPU-only run).
    """
    lines = log_text.splitlines()
    # The last load starts at the first "load_tensors:" line of the last run of
    # such lines; its device buffer lines follow directly.
    start = 0
    previous_is_marker = False
    for index, line in enumerate(lines):
        is_marker = _LOAD_MARKER in line
        if is_marker and not previous_is_marker:
            start = index
        previous_is_marker = is_marker
    total = 0.0
    found = False
    for line in lines[start:]:
        match = _DEVICE_BUFFER_RE.search(line)
        if match is None:
            continue
        found = True
        total += float(match.group(2))
    if not found:
        return None
    return math.ceil(total)
