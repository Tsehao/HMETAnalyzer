"""Public Core surface for the local LLM runtime (llama.cpp).

The Bridge imports these names instead of the application modules. They cover
reading GGUF headers, planning GPU layers from a VRAM cap, reading llama-server
memory from its log, the GPU workload hook that lets a running model server
stop before CUDA work starts, and the llama.cpp download component.

Nothing here starts a process or loads a model.
"""

from __future__ import annotations

from headgaze_v01.application.gguf_metadata import (
    GgufFormatError,
    GgufSummary,
    read_gguf_summary,
)
from headgaze_v01.application.llm_gpu_plan import (
    GpuLayerPlan,
    kv_bytes_per_layer,
    parse_server_vram_mib,
    plan_gpu_layers,
)
from headgaze_v01.application.third_party_source_service import (
    LLAMA_CPP_COMPONENT_ID,
    llama_cpp_variant,
)
from headgaze_v01.infrastructure.cuda_memory import (
    notify_gpu_workload_starting,
    register_gpu_workload_hook,
)

__all__ = [
    "GgufFormatError",
    "GgufSummary",
    "GpuLayerPlan",
    "LLAMA_CPP_COMPONENT_ID",
    "kv_bytes_per_layer",
    "llama_cpp_variant",
    "notify_gpu_workload_starting",
    "parse_server_vram_mib",
    "plan_gpu_layers",
    "read_gguf_summary",
    "register_gpu_workload_hook",
]
