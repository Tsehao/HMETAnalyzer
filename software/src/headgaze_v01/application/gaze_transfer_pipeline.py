#!/usr/bin/env python3
"""Sample-wise gaze-transfer mapping with bounded fixation-local controls.

The implementation follows ``fixation_centric_gaze_transfer_v2_plan.md``:

    scene gaze -> all-frame fixation quality scan -> ranked MASt3R anchor
    retries -> independent anchor-centred forward/backward CoTracker passes
    -> explicit merge -> bounded local repair -> fixation completeness report

P2 is opt-in (``--phase p2``) and adds only need-driven secondary anchors,
strictly local affine/RANSAC homography repair, bounded edge repair, and
obvious isolated-outlier repair.  ``--phase p0`` preserves the P0 path.

This is an offline validation script.  It keeps the source data read-only and
writes all derived files below the requested output directory.
"""

from __future__ import annotations

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
import csv
import gc
import json
import math
import os
import re
import subprocess

import sys
import time
import traceback
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Condition, Lock, Thread, current_thread, get_ident
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional, Sequence

import cv2
import numpy as np
import pandas as pd
import torch

_SRC_ROOT = Path(__file__).resolve().parents[2]
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from headgaze_v01.application.cuda_memory_policy import (
    CudaMemoryPlan,
    build_cuda_memory_plan,
    build_sync_cuda_workload,
    degrade_sync_memory_plan,
    sync_mast3r_resident_capacity,
)
from headgaze_v01.infrastructure.cuda_memory import (
    cuda_admission_slot,
    is_cuda_oom,
    probe_cuda_memory,
    record_cuda_stage,
    release_cuda_temporaries,
)
from headgaze_v01.application.sync_frame_map import (
    FrameSyncMap,
    FrameSyncMapError,
    load_frame_sync_map,
    validate_alignment_media_metadata,
    validate_required_scene_frames,
)

if TYPE_CHECKING:  # annotations only; keeps sync_interfaces out of the runtime import graph
    from headgaze_v01.application.sync_interfaces import (
        CorrespondenceMatcher,
        MatcherFactory,
        PointTracker,
        TrackerFactory,
    )

# Compatibility re-exports: the implementation now lives in the gaze_transfer package.
# ruff: noqa: F401
from headgaze_v01.application.gaze_transfer.models import (
    Config,
    PipelineCancelled,
    VideoMeta,
    PreparedCoTrackerCPUClip,
    ImageTransform,
    PreparedMast3RViewPair,
    CorrespondenceSet,
    LocalTransfer,
    FrameQuality,
    HeadMotionMetrics,
    Anchor,
    FixationSegment,
    FixationMappingState,
    AnchorCandidate,
)
from headgaze_v01.application.gaze_transfer._shared import (
    raise_if_cancelled,
    report_progress,
    _record_execution_timing,
    _record_execution_duration,
    _capture_run_resource_metrics,
    _timed_call,
    utc_now,
    as_numpy,
    empty_cache,
    parse_bool_series,
    find_file,
    safe_float,
    _finite_or_none,
    _inside_frame_xy,
    _bump_stat,
)
from headgaze_v01.application.gaze_transfer.logging_io import (
    _NO_WINDOW,
    CsvLogger,
    write_csv,
    normalize_csv_value,
    _summarize_execution_timing,
    _write_execution_timing,
    _flush_execution_timing,
    get_git_revision,
    smooth_results,
    build_fixation_summary,
    fixation_mapping_summary_row,
    write_report,
)
from headgaze_v01.application.gaze_transfer.inputs import (
    nearest_indices,
    infer_gaze_coord_mode,
    infer_timestamp_scale,
    derive_fixation_ids,
    derive_fixation_ids_from_event_identity,
    load_samples,
    _load_canonical_samples,
    config_action_fps,
    update_action_frame_mapping,
    update_action_frame_mapping_affine,
    update_action_frame_mapping_from_frame_sync_map,
)
from headgaze_v01.application.gaze_transfer.frame_reader import (
    load_video_meta,
    load_video_timestamps,
    read_frame_at,
    VideoFrameReader,
    read_frame_range,
    _FRAME_READER_DEFAULTS,
    _cached_frame,
    _prune_frame_cache,
)
from headgaze_v01.application.gaze_transfer.cotracker_runner import (
    iter_tracking_chunks,
    merge_tracking_chunk_outputs,
    CoTrackerRunner,
    _PinnedSubmoduleStager,
    _module_tensor_storage_bytes,
)
from headgaze_v01.application.gaze_transfer.mast3r_matcher import (
    Mast3RMatcher,
    _Mast3RViewPrefetcher,
)
from headgaze_v01.application.gaze_transfer.geometry import (
    _transfer_gaze_local_radius,
    transfer_gaze_local,
    _local_control_indices,
    _non_degenerate_support,
    _transform_well_conditioned,
    _fit_local_affine,
    _fit_local_homography,
    apply_normalized_transform_to_samples,
    samplewise_transform_refresh_reason,
    _predict_local_transform,
    _gaze_near_visual_controls,
    _gaze_within_visual_control_hull,
    _sample_time_seconds,
)
from headgaze_v01.application.gaze_transfer.frame_quality import (
    _small_gray,
    _frame_sharpness,
    compute_frame_quality,
    compute_head_motion,
    assess_head_motion_at,
    _sharpness_sample_indices,
    _sample_sharpness_values,
    calibrate_sharpness_thresholds,
    _sharpness_calibration_report_lines,
    assess_frame_quality_at,
    pair_quality_reason,
    rank_anchor_candidates,
    _normalize_quality_values,
    scan_fixation_frame_quality,
    detect_imu_motion_intervals,
    detect_fixation_large_head_motion,
)
from headgaze_v01.application.gaze_transfer.track_merge import (
    merge_bidirectional_tracks,
    repair_short_internal_gaps,
    force_complete_fixation_candidates,
    _scene_gaze_guard,
    _contiguous_false_runs,
    select_secondary_anchor_candidates,
    select_visual_control_pairs,
    rank_visual_control_seed_candidates,
    fit_visual_control_transform,
    merge_visual_control_track_frame,
)
from headgaze_v01.application.gaze_transfer.fixation_repair import (
    _repair_edge_gaps_phase2,
    repair_fixation_phase2,
    _track_secondary_anchor,
)
from headgaze_v01.application.gaze_transfer.keyframes import (
    _track_keyframe_view_controls,
    _correspondences_from_keyframe_controls,
    _nearest_cached_correspondence_pair,
    GlobalKeyframeBank,
    _global_keyframe_bank,
    _global_keyframe_motion_trigger,
    _global_keyframe_postfixation_snapshot,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping import (
    base_result,
    _compat_transfer_source,
    _is_low_confidence_mapping,
    _bounded_confidence,
    cotracker_required_for_mode,
    validate_mapping_mode_config,
    mapping_algorithm_name,
    _apply_candidate_quality,
    _samplewise_transform_window,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping_global import (
    map_fixation_global_keyframe,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping_keyframe import (
    map_fixation_keyframe_mast3r,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping_samplewise import (
    map_fixation_samplewise,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping_v2 import map_fixation_v2
from headgaze_v01.application.gaze_transfer.visualization import (
    resize_for_display,
    draw_point,
    save_keyframe_debug,
    build_frame_annotations,
    render_video,
    choose_qa_fixations,
    make_qa_contact_sheet,
)
from headgaze_v01.application.gaze_transfer.pipeline import (
    select_device,
    POSTFIXATION_CONTROL_EXPORT_MODES,
    run_pipeline,
    parse_args,
)

# Re-bind with the original annotation so the module keeps its __annotations__ entry.
_FRAME_READER_DEFAULTS: dict[str, Any] = _FRAME_READER_DEFAULTS


if __name__ == "__main__":
    raise SystemExit(run_pipeline(parse_args()))
