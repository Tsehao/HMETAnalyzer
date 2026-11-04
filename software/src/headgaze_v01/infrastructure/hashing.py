from __future__ import annotations

from dataclasses import dataclass
import hashlib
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
