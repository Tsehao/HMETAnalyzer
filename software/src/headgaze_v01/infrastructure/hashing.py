from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from typing import Callable, Optional

from headgaze_v01.api.errors import HeadGazeError, ErrorCode
from headgaze_v01.application.jobs import CancellationToken

@dataclass(frozen=True)
class CopyResult:
    source_path: Path
    target_path: Path
    size_bytes: int
    sha256: str

def sha256_file(path: Path, chunk_size: int = 8 * 1024 * 1024) -> str:
    if not path.exists() or not path.is_file():
        raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"File not found: '{path}'")
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(chunk_size):
            hasher.update(chunk)
    return hasher.hexdigest()

def link_with_sha256(
    source: Path,
    target: Path,
    cancellation: Optional[CancellationToken] = None,
    chunk_size: int = 8 * 1024 * 1024,
) -> Optional[CopyResult]:
    """Hard-link ``source`` to ``target`` and hash it, avoiding a data write.

    Returns ``None`` when the filesystem cannot link these paths (another
    volume, link limit, no support) so the caller can fall back to a copy.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        return None

    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with open(target, "rb") as linked:
            while chunk := linked.read(chunk_size):
                if cancellation and cancellation.is_cancelled():
                    raise HeadGazeError(ErrorCode.JOB_CANCELLED, "File link cancelled")
                hasher.update(chunk)
                total_bytes += len(chunk)
    except Exception as error:
        target.unlink(missing_ok=True)
        if isinstance(error, HeadGazeError):
            raise
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_READABLE,
            f"Failed hashing linked file '{target}': {error}",
        ) from error
    return CopyResult(
        source_path=source,
        target_path=target,
        size_bytes=total_bytes,
        sha256=hasher.hexdigest(),
    )


def copy_with_sha256(
    source: Path,
    target: Path,
    cancellation: Optional[CancellationToken] = None,
    progress_callback: Optional[Callable[[int], None]] = None,
    chunk_size: int = 8 * 1024 * 1024,
) -> CopyResult:
    if not source.exists() or not source.is_file():
        raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Source file not found: '{source}'")
    
    target.parent.mkdir(parents=True, exist_ok=True)
    hasher = hashlib.sha256()
    total_bytes = 0

    try:
        with open(source, "rb") as src, open(target, "wb") as dst:
            while chunk := src.read(chunk_size):
                if cancellation and cancellation.is_cancelled():
                    raise HeadGazeError(ErrorCode.JOB_CANCELLED, "File copy cancelled")
                dst.write(chunk)
                hasher.update(chunk)
                bytes_read = len(chunk)
                total_bytes += bytes_read
                if progress_callback:
                    progress_callback(bytes_read)
    except Exception as e:
        if target.exists():
            target.unlink(missing_ok=True)
        if isinstance(e, HeadGazeError):
            raise
        raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Failed copying file '{source}' to '{target}': {e}") from e

    calculated_hash = hasher.hexdigest()
    
    # Destination Hash Verification
    dst_hash = sha256_file(target, chunk_size=chunk_size)
    if dst_hash != calculated_hash:
        target.unlink(missing_ok=True)
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_READABLE,
            f"Hash verification mismatch after copy for '{target}': expected {calculated_hash}, got {dst_hash}",
        )

    return CopyResult(
        source_path=source,
        target_path=target,
        size_bytes=total_bytes,
        sha256=calculated_hash,
    )
