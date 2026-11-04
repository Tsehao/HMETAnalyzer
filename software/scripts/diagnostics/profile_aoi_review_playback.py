#!/usr/bin/env python3
"""Profile the AOI Review playback pipeline without launching HMET.

This is an opt-in diagnostic script.  It never opens the application window
and never writes into a project.  It can use a real video for the FFmpeg
section and a real JSON gaze artifact, while the mask section defaults to a
deterministic synthetic RLE fixture.

Examples
--------
    python software/scripts/diagnostics/profile_aoi_review_playback.py
    python software/scripts/diagnostics/profile_aoi_review_playback.py \
        --video /path/to/action.mp4 --frames 30 --qt
    python software/scripts/diagnostics/profile_aoi_review_playback.py \
        --mask-rle '{"counts":[1,2,3]}' --output review_perf.json

Set ``--csv`` to write a flat bucket table in addition to the JSON summary.
The production telemetry path is separate and is enabled only with
``HMET_REVIEW_PERF=1``.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import statistics
import sys
import math
from time import perf_counter
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parents[1]
SOFTWARE_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = SOFTWARE_DIR / "src"
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPT_DIR))
import dev_env

dev_env.configure_environment()

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _timed(fn, repeat: int) -> list[float]:
    values: list[float] = []
    for _ in range(max(1, int(repeat))):
        started = perf_counter()
        fn()
        values.append((perf_counter() - started) * 1000.0)
    return values


def _summary(values: list[float]) -> dict[str, Any]:
    if not values:
        return {
            "count": 0,
            "mean_ms": None,
            "median_ms": None,
            "p95_ms": None,
            "max_ms": None,
        }
    ordered = sorted(values)
    p95_index = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * 0.95) - 1))
    return {
        "count": len(values),
        "mean_ms": round(statistics.fmean(values), 3),
        "median_ms": round(statistics.median(values), 3),
        "p95_ms": round(ordered[p95_index], 3),
        "max_ms": round(max(values), 3),
    }


def _synthetic_rle(width: int, height: int, run_count: int) -> str:
    """Build a bounded, valid alternating RLE without a native mask array."""
    total = max(1, int(width) * int(height))
    count = max(2, int(run_count))
    counts: list[int] = []
    remaining = total
    for index in range(count - 1):
        # Vary the runs so the decoder exercises boundary lookup rather than
        # a single full-frame run; never emit a negative or empty remainder.
        target = max(1, min(remaining, 1 + ((index * 7919) % 4096)))
        counts.append(target)
        remaining -= target
        if remaining <= 0:
            break
    counts.append(max(0, remaining))
    return f"{width},{height}:" + ",".join(str(item) for item in counts)


def _read_mask_rle(value: str | None, width: int, height: int, run_count: int) -> str:
    if not value:
        return _synthetic_rle(width, height, run_count)
    path = Path(value).expanduser()
    if path.is_file():
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, str):
            return payload
        if isinstance(payload, dict):
            for key in ("mask_rle", "rle", "counts"):
                raw = payload.get(key)
                if isinstance(raw, str):
                    return raw
            counts = payload.get("counts")
            if isinstance(counts, list):
                return f"{width},{height}:" + ",".join(str(item) for item in counts)
        raise ValueError(f"No RLE string found in {path}")
    return value


def _benchmark_mask(args, results: dict[str, Any]) -> None:
    from hmet_analyzer.app.widgets.aoi_frame_canvas import AoiFrameCanvas

    rle = _read_mask_rle(args.mask_rle, args.mask_width, args.mask_height, args.rle_runs)
    decode_values: list[float] = []
    render_values: list[float] = []
    preview_shape: tuple[int, int] | None = None

    def decode() -> None:
        nonlocal preview_shape
        rendered = AoiFrameCanvas._decode_rle_preview(
            rle,
            args.mask_width,
            args.mask_height,
            max_side=args.preview_max_side,
        )
        if rendered is None:
            raise ValueError("RLE could not be decoded")
        preview_shape = tuple(int(item) for item in rendered[0].shape)

    rendered = AoiFrameCanvas._decode_rle_preview(
        rle,
        args.mask_width,
        args.mask_height,
        max_side=args.preview_max_side,
    )
    if rendered is None:
        raise ValueError("RLE could not be decoded")
    preview, _anchor = rendered

    def render() -> None:
        AoiFrameCanvas._render_mask_overlay_array(
            preview,
            int(preview.shape[1]),
            int(preview.shape[0]),
            "#3B82F6",
            160,
        )

    decode_values = _timed(decode, args.repeat)
    render_values = _timed(render, args.repeat)
    results["mapping_rle_decode_downsample_render"] = {
        "input_geometry": [int(args.mask_width), int(args.mask_height)],
        "preview_geometry": [int(preview.shape[1]), int(preview.shape[0])],
        "preview_max_side": int(args.preview_max_side),
        "rle_length": len(rle),
        "decode_ms": _summary(decode_values),
        "render_ms": _summary(render_values),
        "native_raster_materialized": False,
    }

    if args.qt:
        try:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PySide6.QtWidgets import QApplication
            from hmet_analyzer.application.dto.sync_preview import DecodedVideoFrame
            from hmet_analyzer.infrastructure.ffmpeg.video_decoder import FFmpegVideoDecoder

            app = QApplication.instance() or QApplication([])
            canvas = AoiFrameCanvas()
            canvas.resize(576, 1024)
            preview_width, preview_height = FFmpegVideoDecoder.preview_size(
                _source_descriptor(Path("synthetic.mp4"), args)
            )
            bytes_per_line = int(preview_width) * 4
            frame_bytes = b"\x00" * (bytes_per_line * int(preview_height))
            canvas.set_frame(
                DecodedVideoFrame(
                    generation=1,
                    frame_index=0,
                    width_px=int(preview_width),
                    height_px=int(preview_height),
                    bytes_per_line=bytes_per_line,
                    bgra_bytes=frame_bytes,
                    source_width_px=int(args.mask_width),
                    source_height_px=int(args.mask_height),
                )
            )
            frame_index = 0

            def present_frame() -> None:
                nonlocal frame_index
                frame_index += 1
                canvas.set_frame(
                    DecodedVideoFrame(
                        generation=1,
                        frame_index=frame_index,
                        width_px=int(preview_width),
                        height_px=int(preview_height),
                        bytes_per_line=bytes_per_line,
                        bgra_bytes=frame_bytes,
                        source_width_px=int(args.mask_width),
                        source_height_px=int(args.mask_height),
                    )
                )

            frame_values = _timed(present_frame, args.repeat)
            payload = {
                "aoi_id": "AOI_PROFILE",
                "mask_rle": rle,
                "mask_width": int(args.mask_width),
                "mask_height": int(args.mask_height),
                "label": "profile",
            }
            canvas.set_mapping_masks((payload,))
            cached_values = _timed(canvas._prepare_mapping_overlays, args.repeat)
            results["frame_presentation_qpixmap_and_cache"] = {
                "set_frame_geometry": [int(preview_width), int(preview_height)],
                "frame_set_qpixmap_ms": _summary(frame_values),
                "prepare_cache_hit_ms": _summary(cached_values),
                "cache_entries": len(canvas._mapping_overlay_cache),
                "paint_event": "not_run_without_showing_widget",
            }
            # Keep the offscreen object alive until all timing calls complete.
            app.processEvents()
        except Exception as error:  # pragma: no cover - environment-specific Qt
            results["frame_presentation_qpixmap_and_cache"] = {
                "skipped": True,
                "reason": f"Qt section unavailable: {error}",
            }
    else:
        results["frame_presentation_qpixmap_and_cache"] = {
            "skipped": True,
            "reason": "pass --qt to measure QImage/QPixmap and cache on an offscreen Qt widget",
        }


def _source_descriptor(video: Path, args):
    from hmet_analyzer.application.dto.sync_preview import SceneVideoDescriptorView

    return SceneVideoDescriptorView(
        project_id="profile",
        recording_id="profile",
        display_label=video.name,
        local_video_path=str(video),
        file_name=video.name,
        width_px=int(args.video_width),
        height_px=int(args.video_height),
        duration_us=0,
        fps=float(args.video_fps),
        total_frames=int(args.video_frames),
        analysis_source_id="profile",
        analysis_source_kind="synced_external",
    )


def _benchmark_ffmpeg(args, results: dict[str, Any], skipped: list[str]) -> None:
    if not args.video:
        skipped.append("ffmpeg_preview_decode: no --video supplied")
        return
    video = Path(args.video).expanduser()
    if not video.is_file():
        skipped.append(f"ffmpeg_preview_decode: video not found: {video}")
        return
    try:
        from hmet_analyzer.infrastructure.ffmpeg.video_decoder import FFmpegVideoDecoder

        decoder = FFmpegVideoDecoder()
        if not decoder.is_available():
            skipped.append("ffmpeg_preview_decode: ffmpeg/ffprobe unavailable")
            return
        source = _source_descriptor(video, args)
        started = perf_counter()
        frames = 0
        stream = decoder.decode_stream_preview(source, 0, 0, 1)
        try:
            for _frame in stream:
                frames += 1
                if frames >= max(1, int(args.frames)):
                    break
        finally:
            decode_elapsed = (perf_counter() - started) * 1000.0
            cleanup_started = perf_counter()
            stream.close()
            decoder.cancel()
            cleanup_elapsed = (perf_counter() - cleanup_started) * 1000.0
        results["ffmpeg_preview_decode"] = {
            "video": str(video),
            "frames": frames,
            "decode_ms": round(decode_elapsed, 3),
            "mean_frame_ms": round(decode_elapsed / frames, 3) if frames else None,
            "process_cleanup_ms": round(cleanup_elapsed, 3),
            "preview_geometry": [
                int(FFmpegVideoDecoder.preview_size(source)[0]),
                int(FFmpegVideoDecoder.preview_size(source)[1]),
            ],
            "filter": "scale=*:*:flags=fast_bilinear",
        }
    except Exception as error:  # pragma: no cover - machine/video-specific
        skipped.append(f"ffmpeg_preview_decode: {error}")


def _benchmark_gaze(args, results: dict[str, Any]) -> None:
    if args.gaze_json:
        path = Path(args.gaze_json).expanduser()
        if not path.is_file():
            results["external_gaze_window_processing"] = {
                "skipped": True,
                "reason": f"gaze JSON not found: {path}",
            }
            return
        raw = json.loads(path.read_text(encoding="utf-8"))
    else:
        raw = [
            {
                "sample_id": index,
                "timestamp_ms": index * 33.333,
                "x_px": 1080.0,
                "y_px": 1920.0,
                "valid": True,
            }
            for index in range(max(1, int(args.gaze_samples)))
        ]
    rows = tuple(raw if isinstance(raw, list) else raw.get("samples", ()))

    def process() -> tuple[dict[str, Any], ...]:
        return tuple(
            sorted(
                (
                    {
                        "sample_id": int(item.get("sample_id", index)),
                        "timestamp_ms": float(item.get("timestamp_ms", 0.0)),
                        "x_px": float(item.get("x_px", item.get("action_gaze_x", 0.0))),
                        "y_px": float(item.get("y_px", item.get("action_gaze_y", 0.0))),
                        "valid": bool(item.get("valid", item.get("gaze_valid", True))),
                    }
                    for index, item in enumerate(rows)
                ),
                key=lambda item: (item["timestamp_ms"], item["sample_id"]),
            )
        )

    values = _timed(process, args.repeat)
    results["external_gaze_window_processing"] = {
        "input": str(args.gaze_json) if args.gaze_json else "synthetic",
        "sample_count": len(rows),
        "processing_ms": _summary(values),
        "windowed": True,
    }


def _write_csv(path: Path, results: dict[str, Any]) -> None:
    rows: list[dict[str, Any]] = []
    for section, payload in results.items():
        if not isinstance(payload, dict):
            continue
        for name, value in payload.items():
            if isinstance(value, dict) and "mean_ms" in value:
                rows.append(
                    {
                        "section": section,
                        "bucket": name,
                        "count": value.get("count"),
                        "mean_ms": value.get("mean_ms"),
                        "median_ms": value.get("median_ms"),
                        "p95_ms": value.get("p95_ms"),
                        "max_ms": value.get("max_ms"),
                    }
                )
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=(
                "section",
                "bucket",
                "count",
                "mean_ms",
                "median_ms",
                "p95_ms",
                "max_ms",
            ),
        )
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", help="optional video path for the FFmpeg preview bucket")
    parser.add_argument("--frames", type=int, default=30, help="number of FFmpeg frames to decode")
    parser.add_argument("--video-width", type=int, default=2160)
    parser.add_argument("--video-height", type=int, default=3840)
    parser.add_argument("--video-fps", type=float, default=30.0)
    parser.add_argument("--video-frames", type=int, default=0)
    parser.add_argument("--mask-rle", help="RLE string or JSON file containing mask_rle/counts")
    parser.add_argument("--mask-width", type=int, default=2160)
    parser.add_argument("--mask-height", type=int, default=3840)
    parser.add_argument("--preview-max-side", type=int, default=720)
    parser.add_argument("--rle-runs", type=int, default=512)
    parser.add_argument("--gaze-json", help="optional JSON list of gaze samples")
    parser.add_argument("--gaze-samples", type=int, default=900)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--qt", action="store_true", help="measure offscreen QPixmap/cache work")
    parser.add_argument(
        "--output",
        type=Path,
        help="write JSON summary under project TMP (relative paths use TMP/dev/software/reports)",
    )
    parser.add_argument(
        "--csv",
        type=Path,
        help="write CSV under project TMP (relative paths use TMP/dev/software/reports)",
    )
    args = parser.parse_args()
    if args.output:
        args.output = dev_env.managed_output_file(args.output, category="reports")
    if args.csv:
        args.csv = dev_env.managed_output_file(args.csv, category="reports")
    if args.qt:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    results: dict[str, Any] = {}
    skipped: list[str] = []
    _benchmark_mask(args, results)
    _benchmark_ffmpeg(args, results, skipped)
    _benchmark_gaze(args, results)
    results["skipped"] = skipped
    results["notes"] = [
        "Synthetic and artifact reads are read-only; no HMET GUI is launched.",
        "Mask preview timing uses the bounded RLE renderer and never allocates a native 4K mask raster.",
        "Use HMET_REVIEW_PERF=1 during a real Review session for bounded production telemetry.",
    ]
    encoded = json.dumps(results, ensure_ascii=False, indent=2)
    if args.output:
        args.output.expanduser().write_text(encoded + "\n", encoding="utf-8")
    if args.csv:
        _write_csv(args.csv.expanduser(), results)
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
