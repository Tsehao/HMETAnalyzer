"""Stdlib-only HTTPS asset downloader with first-party host verification.

Provides:
- Official upstream domain allowlist validation (including redirect hops).
- Dual-mode writable directory resolution: Mode A (Windows EXE install dir if
  writable, else %LOCALAPPDATA% fallback) and Mode B (GitHub source checkout).
- HTTP Range resume onto a ``*.part`` temporary file, free-disk precheck,
  streaming SHA-256 verification, cancellation, and atomic ``os.replace``.
- Network calls run on a helper thread, so a cancel never waits for the network.
"""

from __future__ import annotations

import hashlib
import http.client
import logging
import os
import queue
import shutil
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from headgaze_v01.application.asset_paths import software_root

logger = logging.getLogger(__name__)

_CHUNK_BYTES = 64 * 1024
_PROGRESS_INTERVAL_SEC = 0.15
_USER_AGENT = "HMETAnalyzer/0.2.0-beta"
# How often a cancel is checked while waiting for the network.
_CANCEL_POLL_SEC = 0.1
_READ_QUEUE_CHUNKS = 16
# This much new data makes a broken transfer count as working again.
_RETRY_RESET_BYTES = 1024 * 1024
# No more retries after this much time in attempts that received nothing.
_MAX_IDLE_SEC = 60.0
_RETRYABLE_HTTP_CODES = frozenset({408, 416, 425, 429})
# Virus scanners can briefly lock a new file or folder.
_REPLACE_RETRY_SEC = 10.0

ALLOWED_DOWNLOAD_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "codeload.github.com",
        "raw.githubusercontent.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "dl.fbaipublicfiles.com",
        "download.europe.naverlabs.com",
        "download.pytorch.org",
        "huggingface.co",
        "hf.co",
        "modelscope.cn",
        "www.modelscope.cn",
    }
)

ALLOWED_DOWNLOAD_HOST_SUFFIXES: tuple[str, ...] = (
    ".cdn.hf.co",
    ".xethub.hf.co",
    ".githubusercontent.com",
    ".modelscope.cn",
)


class DownloadCancelledError(Exception):
    """Raised inside a download or installation when the user cancels it."""


class UnsafeDownloadUrlError(ValueError):
    """Raised when a URL or HTTP redirect targets a non-HTTPS or non-official host."""


@dataclass(frozen=True)
class DownloadProgress:
    """Progress update emitted while downloading, verifying, or extracting."""

    bytes_downloaded: int
    total_bytes: int
    speed_bps: float
    phase: str = "downloading"  # "downloading" | "verifying" | "extracting"


@dataclass(frozen=True)
class DownloadResult:
    """Outcome of one official-source download operation."""

    ok: bool
    dest_path: Path | None
    reason: str  # "ok"|"cancelled"|"unsafe_url"|"disk_full"|"network_error"|"size_mismatch"|"hash_mismatch"|"permission_error"|"certificate_error"|"http_error"|"install_error"
    message: str
    bytes_downloaded: int = 0
    sha256: str = ""


def _is_localhost(hostname: str) -> bool:
    return hostname in {"127.0.0.1", "localhost", "::1"}


def validate_official_url(
    url: str,
    *,
    allow_untrusted_localhost: bool = False,
) -> str:
    """Validate that *url* uses HTTPS and points to an allowlisted official host."""
    raw = str(url or "").strip()
    if not raw:
        raise UnsafeDownloadUrlError("Download URL is empty.")
    parsed = urllib.parse.urlparse(raw)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not host:
        raise UnsafeDownloadUrlError(f"Download URL has no host: {raw}")

    if allow_untrusted_localhost and _is_localhost(host) and scheme in {"http", "https"}:
        return raw

    if scheme != "https":
        raise UnsafeDownloadUrlError(
            f"Only HTTPS official URLs are permitted (got scheme '{scheme}'): {raw}"
        )
    if host in ALLOWED_DOWNLOAD_HOSTS or any(
        host.endswith(suffix) for suffix in ALLOWED_DOWNLOAD_HOST_SUFFIXES
    ):
        return raw
    raise UnsafeDownloadUrlError(
        f"Host '{host}' is not in the verified first-party download allowlist: {raw}"
    )


class _ValidatingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP redirects whose target host leaves the official allowlist."""

    def __init__(self, *, allow_untrusted_localhost: bool = False) -> None:
        super().__init__()
        self._allow_untrusted_localhost = allow_untrusted_localhost

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        absolute_target = urllib.parse.urljoin(req.full_url, str(newurl))
        validate_official_url(
            absolute_target,
            allow_untrusted_localhost=self._allow_untrusted_localhost,
        )
        return super().redirect_request(req, fp, code, msg, headers, absolute_target)


def _default_user_assets_dir() -> Path:
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            return (Path(local_app_data) / "HMET Analyzer" / "assets").resolve()
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg_data:
        return (Path(xdg_data) / "HMET Analyzer" / "assets").resolve()
    return (Path.home() / ".hmet_analyzer" / "assets").resolve()


def probe_directory_writable(directory: str | Path) -> bool:
    """Return True if a temporary probe file can actually be written & deleted."""
    try:
        candidate = Path(directory).expanduser().resolve()
    except OSError:
        return False

    probe_dir = candidate
    created_probe_dir = False
    while not probe_dir.exists():
        parent = probe_dir.parent
        if parent == probe_dir:
            return False
        probe_dir = parent

    # If the target itself already exists, test inside it directly; if we had to
    # walk up, verify we can create directories or write into the nearest parent.
    if not probe_dir.is_dir():
        return False

    if not candidate.exists():
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            created_probe_dir = True
            probe_dir = candidate
        except OSError:
            return False

    probe_file = probe_dir / f".hmet_write_probe_{os.getpid()}_{time.monotonic_ns()}.tmp"
    try:
        with probe_file.open("wb") as handle:
            handle.write(b"1")
        return True
    except OSError:
        return False
    finally:
        try:
            if probe_file.exists():
                probe_file.unlink()
        except OSError:
            pass
        if created_probe_dir:
            # Remove empty directory we created only for probing if convenient;
            # ignore errors if anything else is inside.
            try:
                candidate.rmdir()
            except OSError:
                pass


def resolve_default_download_root(
    *,
    custom_root: str | Path | None = None,
    frozen: bool | None = None,
    app_root: str | Path | None = None,
    user_data_root: str | Path | None = None,
) -> tuple[Path, str]:
    """Determine the target root directory for downloaded assets.

    Returns ``(resolved_root, mode)`` where ``mode`` is one of:
    - ``"custom"``: explicit user-configured directory
    - ``"exe_install_dir"``: Mode A writable Windows EXE install root
    - ``"source_repo"``: Mode B GitHub source checkout ``software/`` root
    - ``"user_fallback"``: ``%LOCALAPPDATA%\\HMET Analyzer\\assets`` fallback
      when install dir / source dir is read-only
    """
    custom = str(custom_root or "").strip()
    if custom:
        return Path(custom).expanduser().resolve(), "custom"

    fallback = (
        Path(user_data_root).expanduser().resolve()
        if user_data_root
        else _default_user_assets_dir()
    )
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)

    if is_frozen:
        exe_root = (
            Path(app_root).expanduser().resolve()
            if app_root
            else Path(sys.executable).resolve().parent
        )
        if probe_directory_writable(exe_root):
            return exe_root, "exe_install_dir"
        return fallback, "user_fallback"

    src_root = (
        Path(app_root).expanduser().resolve()
        if app_root
        else software_root().resolve()
    )
    if probe_directory_writable(src_root):
        return src_root, "source_repo"
    return fallback, "user_fallback"


def _free_space_bytes(path: Path) -> int | None:
    target = path
    while not target.exists():
        parent = target.parent
        if parent == target:
            break
        target = parent
    try:
        return int(shutil.disk_usage(target).free)
    except OSError:
        return None


def raise_if_cancelled(cancel_check: Callable[[], bool] | None) -> None:
    if cancel_check is not None and cancel_check():
        raise DownloadCancelledError("Download cancelled by user.")


def replace_with_retry(
    source: Path,
    target: Path,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> None:
    """``os.replace`` that waits for a short lock, such as a virus scan, to clear."""
    deadline = time.monotonic() + _REPLACE_RETRY_SEC
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
        raise_if_cancelled(cancel_check)
        time.sleep(0.2)


def _streaming_sha256(
    path: Path, cancel_check: Callable[[], bool] | None = None
) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            raise_if_cancelled(cancel_check)
            chunk = handle.read(_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _unlink_quiet(path: Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


_ENOSPC = 28
# ERROR_DISK_FULL (112) and ERROR_HANDLE_DISK_FULL (39) on Windows.
_WINDOWS_DISK_FULL_CODES = frozenset({112, 39})


def local_disk_error_reason(error: BaseException) -> str | None:
    """Map a local file-system error to a fatal reason, or None for anything else.

    Only the error's own ``errno`` / ``winerror`` counts: a ``URLError`` wraps a
    network reason that is never inspected, so it stays a network problem.
    """
    if isinstance(error, PermissionError):
        return "permission_error"
    if not isinstance(error, OSError):
        return None
    if error.errno == _ENOSPC:
        return "disk_full"
    if getattr(error, "winerror", None) in _WINDOWS_DISK_FULL_CODES:
        return "disk_full"
    return None


def _build_ssl_context() -> ssl.SSLContext:
    """Trust the system certificates plus the certifi bundle.

    Windows installs some root certificates only when its own network code
    needs them, and Python cannot trigger that. Without the bundle, a computer
    missing GitHub's root certificate fails every github.com download while
    other hosts still work. Certificate checks stay on.
    """
    context = ssl.create_default_context()
    try:
        import certifi

        context.load_verify_locations(cadata=certifi.contents())
    except Exception as error:  # the system certificates still apply
        logger.warning("Bundled certificates unavailable: %s", error)
    return context


def _classify_network_error(error: BaseException) -> tuple[str, bool]:
    """Return ``(reason, retryable)`` for a failed request."""
    if isinstance(error, urllib.error.HTTPError):
        return "http_error", error.code in _RETRYABLE_HTTP_CODES or error.code >= 500
    cause = getattr(error, "reason", None) if isinstance(error, urllib.error.URLError) else error
    if isinstance(cause, ssl.SSLCertVerificationError):
        return "certificate_error", False
    return "network_error", True


def _read_response(
    opener: Any,
    request: urllib.request.Request,
    timeout_sec: float,
    items: queue.Queue,
    stop: threading.Event,
) -> None:
    """Run the blocking network calls and pass the results on through *items*.

    This thread never touches the download file. After a cancel it can be left
    behind safely and ends at its next read or socket timeout.
    """

    def put(kind: str, value: Any) -> bool:
        while not stop.is_set():
            try:
                items.put((kind, value), timeout=0.2)
                return True
            except queue.Full:
                continue
        return False

    try:
        with opener.open(request, timeout=timeout_sec) as resp:
            if not put("open", resp):
                return
            # read1 returns what has arrived; read would wait for a full chunk.
            read = getattr(resp, "read1", None) or resp.read
            pending = bytearray()
            sent_at = time.monotonic()
            while not stop.is_set():
                chunk = read(_CHUNK_BYTES)
                if not chunk:
                    break
                pending += chunk
                now = time.monotonic()
                if len(pending) >= _CHUNK_BYTES or now - sent_at >= _CANCEL_POLL_SEC:
                    if not put("data", bytes(pending)):
                        return
                    pending.clear()
                    sent_at = now
            if pending and not put("data", bytes(pending)):
                return
        put("end", None)
    except Exception as error:  # noqa: BLE001 - raised again by the download thread
        put("error", error)


def _next_item(
    items: queue.Queue, cancel_check: Callable[[], bool] | None
) -> tuple[str, Any]:
    while True:
        raise_if_cancelled(cancel_check)
        try:
            kind, value = items.get(timeout=_CANCEL_POLL_SEC)
        except queue.Empty:
            continue
        if kind == "error":
            raise value
        return kind, value


def download_file(
    url: str,
    dest_path: str | Path,
    *,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
    cancel_check: Callable[[], bool] | None = None,
    progress_cb: Callable[[DownloadProgress], None] | None = None,
    timeout_sec: float = 30.0,
    max_retries: int = 4,
    allow_untrusted_localhost: bool = False,
) -> DownloadResult:
    """Download *url* to *dest_path* using HTTPS allowlist, Range resume, & SHA-256."""
    try:
        validated_url = validate_official_url(
            url, allow_untrusted_localhost=allow_untrusted_localhost
        )
    except UnsafeDownloadUrlError as error:
        return DownloadResult(
            ok=False, dest_path=None, reason="unsafe_url", message=str(error)
        )

    target = Path(dest_path).expanduser().resolve()
    if not probe_directory_writable(target.parent):
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason="permission_error",
            message=f"Destination directory is not writable: {target.parent}",
        )

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason="permission_error",
            message=f"Could not create directory {target.parent}: {error}",
        )

    part_path = target.with_name(target.name + ".part")
    existing_part_size = part_path.stat().st_size if part_path.is_file() else 0

    if expected_size is not None and expected_size > 0:
        if existing_part_size > expected_size:
            _unlink_quiet(part_path)
            existing_part_size = 0
        free_bytes = _free_space_bytes(target.parent)
        needed_bytes = int(expected_size * 1.25) - existing_part_size
        if free_bytes is not None and free_bytes < max(0, needed_bytes):
            return DownloadResult(
                ok=False,
                dest_path=None,
                reason="disk_full",
                message=(
                    f"Insufficient disk space in {target.parent} "
                    f"(free={free_bytes} B, required>={needed_bytes} B)."
                ),
            )

    if cancel_check is not None and cancel_check():
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason="cancelled",
            message="Download cancelled before starting.",
            bytes_downloaded=existing_part_size,
        )

    opener = urllib.request.build_opener(
        _ValidatingRedirectHandler(
            allow_untrusted_localhost=allow_untrusted_localhost
        ),
        urllib.request.HTTPSHandler(context=_build_ssl_context()),
    )

    last_error: Exception | None = None
    retry_limit = max(0, int(max_retries))
    retry_count = 0
    idle_seconds = 0.0
    largest_part = existing_part_size
    while True:
        if cancel_check is not None and cancel_check():
            return DownloadResult(
                ok=False,
                dest_path=None,
                reason="cancelled",
                message="Download cancelled by user.",
                bytes_downloaded=part_path.stat().st_size if part_path.is_file() else 0,
            )

        resume_from = part_path.stat().st_size if part_path.is_file() else 0
        headers = {"User-Agent": _USER_AGENT}
        if resume_from > 0 and (expected_size is None or resume_from < expected_size):
            headers["Range"] = f"bytes={resume_from}-"
        elif expected_size is not None and resume_from == expected_size and expected_size > 0:
            # Part file is already full size; skip straight to verification below.
            last_error = None
            break

        req = urllib.request.Request(validated_url, headers=headers)
        items: queue.Queue = queue.Queue(maxsize=_READ_QUEUE_CHUNKS)
        stop_reader = threading.Event()
        attempt_started_at = time.monotonic()
        session_bytes = 0
        try:
            threading.Thread(
                target=_read_response,
                args=(opener, req, timeout_sec, items, stop_reader),
                name="hmet-download-reader",
                daemon=True,
            ).start()
            _, resp = _next_item(items, cancel_check)
            status = getattr(resp, "status", 200) or 200
            final_url = resp.geturl()
            validate_official_url(
                final_url, allow_untrusted_localhost=allow_untrusted_localhost
            )

            appending = status == 206 and resume_from > 0
            if not appending:
                resume_from = 0

            content_len_hdr = resp.headers.get("Content-Length")
            try:
                stream_len = int(content_len_hdr) if content_len_hdr else 0
            except ValueError:
                stream_len = 0

            total_bytes = (
                int(expected_size)
                if expected_size and expected_size > 0
                else (resume_from + stream_len if stream_len > 0 else 0)
            )

            # If Content-Length was unknown before request, check disk now.
            if expected_size is None and total_bytes > 0:
                free_bytes = _free_space_bytes(target.parent)
                needed = int(total_bytes * 1.25) - resume_from
                if free_bytes is not None and free_bytes < max(0, needed):
                    return DownloadResult(
                        ok=False,
                        dest_path=None,
                        reason="disk_full",
                        message=(
                            f"Insufficient disk space in {target.parent} "
                            f"(free={free_bytes} B, required>={needed} B)."
                        ),
                    )

            downloaded = resume_from
            started_at = time.monotonic()
            last_progress_at = 0.0

            mode = "ab" if appending else "wb"
            with part_path.open(mode) as handle:
                while True:
                    kind, chunk = _next_item(items, cancel_check)
                    if kind == "end":
                        break
                    handle.write(chunk)
                    downloaded += len(chunk)
                    session_bytes += len(chunk)
                    now = time.monotonic()
                    if progress_cb is not None and (
                        now - last_progress_at >= _PROGRESS_INTERVAL_SEC
                    ):
                        elapsed = max(0.001, now - started_at)
                        progress_cb(
                            DownloadProgress(
                                bytes_downloaded=downloaded,
                                total_bytes=total_bytes,
                                speed_bps=session_bytes / elapsed,
                                phase="downloading",
                            )
                        )
                        last_progress_at = now

            if session_bytes < stream_len:
                # The connection closed early: keep the part file and resume.
                raise http.client.IncompleteRead(b"", stream_len - session_bytes)

            if progress_cb is not None:
                elapsed = max(0.001, time.monotonic() - started_at)
                progress_cb(
                    DownloadProgress(
                        bytes_downloaded=downloaded,
                        total_bytes=total_bytes or downloaded,
                        speed_bps=session_bytes / elapsed,
                        phase="downloading",
                    )
                )
            last_error = None
            break
        except DownloadCancelledError as error:
            return DownloadResult(
                ok=False,
                dest_path=None,
                reason="cancelled",
                message=str(error),
                bytes_downloaded=part_path.stat().st_size if part_path.is_file() else 0,
            )
        except UnsafeDownloadUrlError as error:
            _unlink_quiet(part_path)
            return DownloadResult(
                ok=False, dest_path=None, reason="unsafe_url", message=str(error)
            )
        except urllib.error.HTTPError as error:
            if error.code == 416 and part_path.is_file():
                _unlink_quiet(part_path)
            error.close()
            last_error = error
        except (OSError, http.client.HTTPException) as error:
            local_reason = local_disk_error_reason(error)
            if local_reason is not None:
                # Local disk trouble does not heal by retrying the network.
                return DownloadResult(
                    ok=False,
                    dest_path=None,
                    reason=local_reason,
                    message=f"Could not write {target.name}: {error}",
                    bytes_downloaded=part_path.stat().st_size if part_path.is_file() else 0,
                )
            last_error = error
        finally:
            stop_reader.set()

        reason, retryable = _classify_network_error(last_error)
        logger.warning(
            "Download attempt failed: file=%s host=%s reason=%s received=%d retry=%d error=%s: %s",
            target.name,
            urllib.parse.urlparse(validated_url).hostname,
            reason,
            session_bytes,
            retry_count,
            type(last_error).__name__,
            last_error,
        )
        if session_bytes == 0:
            idle_seconds += time.monotonic() - attempt_started_at
        part_size = part_path.stat().st_size if part_path.is_file() else 0
        if part_size - largest_part >= _RETRY_RESET_BYTES:
            # Real progress: a long download may survive many short drops.
            largest_part = part_size
            retry_count = 0
            idle_seconds = 0.0
        if not retryable or retry_count >= retry_limit or idle_seconds >= _MAX_IDLE_SEC:
            break
        deadline = time.monotonic() + 0.5 * (2**retry_count)
        retry_count += 1
        # A cancel ends the wait; the check at the top of the loop reports it.
        while time.monotonic() < deadline and not (
            cancel_check is not None and cancel_check()
        ):
            time.sleep(0.05)

    if last_error is not None:
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason=_classify_network_error(last_error)[0],
            message=f"Download failed from {validated_url}: {last_error}",
            bytes_downloaded=part_path.stat().st_size if part_path.is_file() else 0,
        )

    actual_size = part_path.stat().st_size if part_path.is_file() else 0
    if expected_size is not None and expected_size > 0 and actual_size != expected_size:
        _unlink_quiet(part_path)
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason="size_mismatch",
            message=(
                f"Downloaded size mismatch for {target.name}: "
                f"expected {expected_size} B, got {actual_size} B."
            ),
            bytes_downloaded=actual_size,
        )

    if progress_cb is not None:
        progress_cb(
            DownloadProgress(
                bytes_downloaded=actual_size,
                total_bytes=expected_size or actual_size,
                speed_bps=0.0,
                phase="verifying",
            )
        )

    try:
        actual_sha256 = _streaming_sha256(part_path, cancel_check)
    except DownloadCancelledError as error:
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason="cancelled",
            message=str(error),
            bytes_downloaded=actual_size,
        )
    expected_norm = str(expected_sha256 or "").strip().lower()
    if expected_norm and actual_sha256 != expected_norm:
        _unlink_quiet(part_path)
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason="hash_mismatch",
            message=(
                f"SHA-256 mismatch for {target.name}: "
                f"expected {expected_norm[:12]}..., got {actual_sha256[:12]}..."
            ),
            bytes_downloaded=actual_size,
            sha256=actual_sha256,
        )

    try:
        replace_with_retry(part_path, target, cancel_check=cancel_check)
    except DownloadCancelledError as error:
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason="cancelled",
            message=str(error),
            bytes_downloaded=actual_size,
        )
    except OSError as error:
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason=local_disk_error_reason(error) or "permission_error",
            message=f"Could not place verified file {target}: {error}",
            bytes_downloaded=actual_size,
            sha256=actual_sha256,
        )

    return DownloadResult(
        ok=True,
        dest_path=target,
        reason="ok",
        message=f"Downloaded and verified {target.name}.",
        bytes_downloaded=actual_size,
        sha256=actual_sha256,
    )
