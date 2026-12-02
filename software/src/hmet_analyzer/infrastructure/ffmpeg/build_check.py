"""Check that an FFmpeg build can run the decode commands HMET uses.

Finding ``ffmpeg.exe`` on disk does not prove that playback works: FFmpeg 7.0
changed how an option is parsed and every decode failed. This check creates a
tiny clip and reads it back with the decoder's own commands, so an incompatible
build is rejected before it replaces a working one.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from hmet_analyzer.application.dto.sync_preview import SceneVideoDescriptorView
from hmet_analyzer.infrastructure.ffmpeg.video_decoder import (
    FFmpegVideoDecoder,
    VideoDecodeBackend,
)

_WIDTH = 64
_HEIGHT = 48
_FRAMES = 5
_FPS = 5
# The first start of a new program can wait for a virus scan.
_TIMEOUT_S = 60.0
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _run(command: list[str], step: str) -> tuple[bytes, str]:
    """Run one command and return ``(stdout, error text)``."""
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=_TIMEOUT_S,
            check=False,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return b"", f"{step} timed out"
    except OSError as error:
        return b"", f"{step} could not start ({type(error).__name__})"
    if proc.returncode != 0:
        detail = " ".join(proc.stderr.decode("utf-8", errors="replace").split())[:200]
        return b"", f"{step} exited with code {proc.returncode}; {detail}"
    return proc.stdout, ""


def check_ffmpeg_build(bin_dir: Path) -> str:
    """Return an error text, or an empty string when decoding works.

    Only software decoding is checked: it must work on every computer, while
    hardware decoding depends on the GPU and falls back to software.
    """
    suffix = ".exe" if sys.platform == "win32" else ""
    ffmpeg = str(bin_dir / f"ffmpeg{suffix}")
    ffprobe = str(bin_dir / f"ffprobe{suffix}")
    with tempfile.TemporaryDirectory(
        prefix="hmet_ffmpeg_check_", ignore_cleanup_errors=True
    ) as work_dir:
        clip = str(Path(work_dir) / "clip.mp4")
        # The built-in MPEG-4 encoder is part of every FFmpeg license variant.
        _out, error = _run(
            [
                ffmpeg, "-nostdin", "-v", "error", "-y",
                "-f", "lavfi",
                "-i", f"testsrc=size={_WIDTH}x{_HEIGHT}:rate={_FPS}",
                "-frames:v", str(_FRAMES),
                "-c:v", "mpeg4", "-pix_fmt", "yuv420p",
                clip,
            ],
            "Creating the test video",
        )
        if error:
            return error

        out, error = _run(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "json", clip,
            ],
            "ffprobe",
        )
        if error:
            return error
        try:
            stream = json.loads(out.decode("utf-8", errors="replace"))["streams"][0]
            size = (int(stream["width"]), int(stream["height"]))
        except (ValueError, KeyError, IndexError, TypeError):
            return "ffprobe returned no video information"
        if size != (_WIDTH, _HEIGHT):
            return "ffprobe returned the wrong video size"

        source = SceneVideoDescriptorView(
            project_id="",
            recording_id="",
            display_label="",
            local_video_path=clip,
            file_name="clip.mp4",
            width_px=_WIDTH,
            height_px=_HEIGHT,
            duration_us=_FRAMES * 1_000_000 // _FPS,
            fps=float(_FPS),
            total_frames=_FRAMES,
        )
        decoder = FFmpegVideoDecoder(ffmpeg_bin=ffmpeg, ffprobe_bin=ffprobe)
        frame_bytes = _WIDTH * _HEIGHT * 4
        checks = (
            (
                "Playback",
                decoder.build_stream_command(
                    source, 0, 0, backend=VideoDecodeBackend.SOFTWARE
                ),
                _FRAMES,
            ),
            (
                "Reading one frame",
                decoder.build_exact_frame_command(
                    source, 2, -1, backend=VideoDecodeBackend.SOFTWARE
                ),
                1,
            ),
        )
        for step, command, frames in checks:
            out, error = _run(command, step)
            if error:
                return error.replace(clip, "test video")
            if len(out) != frame_bytes * frames:
                return f"{step} returned {len(out)} bytes instead of {frame_bytes * frames}"
    return ""
