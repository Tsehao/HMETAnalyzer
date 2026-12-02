"""Public compute-runtime probe surface for the app bridge."""

from __future__ import annotations

from typing import Any

from headgaze_v01.infrastructure.device_manager import (
    ComputeRuntimeInfo,
    probe_compute_runtime,
    probe_compute_runtime_isolated,
)
from headgaze_v01.infrastructure.nvidia_gpu import NvidiaGpuInfo, detect_nvidia_gpu


def collect_core_about_metadata() -> dict[str, Any]:
    """Collect read-only Core engine, schema, adapter, algorithm and model metadata."""
    package_version = "1.0.0"
    api_version = "v1"
    try:
        from headgaze_v01.api import API_VERSION, PACKAGE_VERSION

        package_version = str(PACKAGE_VERSION)
        api_version = str(API_VERSION)
    except Exception:
        pass

    native_avail = False
    native_ver = "NumPy reference fallback"
    try:
        from headgaze_v01 import native

        native_avail = bool(native.available())
        native_ver = native.version() or "NumPy reference fallback"
    except Exception:
        pass

    adapters: list[dict[str, str]] = []
    try:
        from headgaze_v01.adapters.registry import get_global_registry

        for desc in get_global_registry().list_descriptors():
            adapters.append(
                {
                    "id": str(desc.get("adapter_id", "")),
                    "name": str(desc.get("display_name", "")),
                    "version": str(desc.get("adapter_version", "")),
                    "vendor": str(desc.get("vendor_name", "")),
                }
            )
    except Exception:
        adapters = [
            {"id": "ais_class4", "name": "AIS Glasses (AIS Class 4)", "version": "1.2.0", "vendor": "AIS"},
            {"id": "sol_glasses", "name": "Sol Glasses Eye Tracker", "version": "1.0.0", "vendor": "Sol Glasses"},
            {"id": "mindlink", "name": "MindLink (AdHawk)", "version": "1.0.0", "vendor": "AdHawk"},
        ]

    prep_methods: list[dict[str, str]] = []
    try:
        from headgaze_v01.preprocessing.method_registry import default_preprocessing_registry

        prep_reg = default_preprocessing_registry()
        for m in prep_reg.list():
            prep_methods.append(
                {
                    "stage": str(m.stage),
                    "id": str(m.method_id),
                    "name": str(m.display_name),
                    "version": str(m.version) if m.available else "reserved",
                    "status": "Active" if m.available else str(m.unavailable_reason or "Reserved"),
                }
            )
    except Exception:
        prep_methods = [
            {"stage": "validity", "id": "gaze_valid", "name": "Gaze validity flag", "version": "1.0.0", "status": "Active"},
            {"stage": "smoothing", "id": "moving_average", "name": "Moving average", "version": "2.0.0", "status": "Active"},
            {"stage": "smoothing", "id": "median", "name": "Median", "version": "2.0.0", "status": "Active"},
            {"stage": "smoothing", "id": "one_euro", "name": "One Euro filter", "version": "2.0.0", "status": "Active"},
            {"stage": "smoothing", "id": "heuristic", "name": "Heuristic peak filter", "version": "2.0.0", "status": "Active"},
            {"stage": "smoothing", "id": "savitzky_golay", "name": "Savitzky-Golay", "version": "1.0.0", "status": "Active"},
            {"stage": "interpolation", "id": "linear", "name": "Linear", "version": "2.0.0", "status": "Active"},
            {"stage": "interpolation", "id": "cubic_spline", "name": "Cubic spline", "version": "2.0.0", "status": "Active"},
        ]

    detectors: list[dict[str, str]] = []
    try:
        from headgaze_v01.events.registry import create_default_registry

        det_reg = create_default_registry()
        for det in det_reg.detectors():
            d = det.descriptor
            detectors.append(
                {
                    "id": str(d.algorithm_id),
                    "name": str(d.display_name),
                    "version": str(d.version),
                    "kind": str(getattr(d, "detector_kind", "algorithm")),
                    "events": ", ".join(str(t) for t in getattr(d, "supported_event_types", ())),
                }
            )
    except Exception:
        detectors = [
            {"id": "ivt_spatial", "name": "2D Spatial Velocity I-VT Detector", "version": "1.0.0", "kind": "algorithm", "events": "fixation, saccade"},
            {"id": "ivt_angular", "name": "3D Angular Velocity I-VT Detector", "version": "1.0.0", "kind": "algorithm", "events": "fixation, saccade"},
        ]

    try:
        from headgaze_v01.events.vendor import (
            AIS_CLOSED_BLINK_IDENTITY_SOURCE,
            AIS_EXPLICIT_BLINK_IDENTITY_SOURCE,
            VENDOR_EVENT_CONVERTER_VERSION,
            VENDOR_EVENT_FALLBACK_VERSION,
        )

        detectors.append(
            {
                "id": "vendor_native_converter",
                "name": "Vendor Native Event Converter",
                "version": f"{VENDOR_EVENT_CONVERTER_VERSION} (fallback: {VENDOR_EVENT_FALLBACK_VERSION})",
                "kind": "converter",
                "events": f"fixation, saccade, blink ({AIS_EXPLICIT_BLINK_IDENTITY_SOURCE}, {AIS_CLOSED_BLINK_IDENTITY_SOURCE})",
            }
        )
    except Exception:
        detectors.append(
            {
                "id": "vendor_native_converter",
                "name": "Vendor Native Event Converter",
                "version": "1.2.0 (fallback: vendor-native-fallback/v1)",
                "kind": "converter",
                "events": "fixation, saccade, blink (ais-explicit-blink-onset/v1, ais-valid-closed-state-blink/v1)",
            }
        )

    yolo_models: list[dict[str, str]] = []
    try:
        from headgaze_v01.application.aoi.composite.model_registry import PretrainedYoloModelRegistry

        for info in PretrainedYoloModelRegistry().list_models():
            classes_preview = ", ".join(info.class_names[:4])
            yolo_models.append(
                {
                    "id": str(info.asset_id),
                    "name": str(info.name),
                    "task": str(info.task),
                    "revision": str(info.revision),
                    "classes": f"{len(info.class_names)} classes ({classes_preview}…)" if info.class_names else "",
                    "checkpoint": str(info.checkpoint_rel_path),
                }
            )
    except Exception:
        yolo_models = [
            {
                "id": "bdd100k_yolo26s_det",
                "name": "BDD100K YOLO26s Detection",
                "task": "detect",
                "revision": "main",
                "classes": "10 classes (person, rider, car, truck…)",
                "checkpoint": "assets/checkpoints/aoi_semantic/bdd100k_yolo26s/best.pt",
            }
        ]

    return {
        "engine_name": "HeadGaze Engine v01",
        "package_version": package_version,
        "api_version": api_version,
        "native_available": native_avail,
        "native_version": str(native_ver),
        "schemas": [
            {"name": "Events & Sample Membership Parquet", "version": "1.0.0"},
            {"name": "AOI Library Manifest", "version": "v3"},
            {"name": "Recording Resources Inventory", "version": "recording-resources/v1"},
            {"name": "App Preferences Payload", "version": "v1"},
            {"name": "Model Import Links", "version": "v1"},
        ],
        "device_adapters": adapters,
        "preprocessing_methods": prep_methods,
        "event_detectors": detectors,
        "pretrained_yolo_models": yolo_models,
    }


__all__ = [
    "ComputeRuntimeInfo",
    "collect_core_about_metadata",
    "probe_compute_runtime",
    "probe_compute_runtime_isolated",
    "NvidiaGpuInfo",
    "detect_nvidia_gpu",
]
