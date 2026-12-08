"""Single-file knowledge pack: the assistant's Markdown sources in one checked file.

The pack replaces the loose Markdown folders (software, faq, eye_tracking,
device_notes) in releases. Layout::

    MAGIC (8 bytes) | SHA-256 of the JSON payload (32 bytes) | masked zlib(JSON payload)

The JSON payload is ``{"format": 1, "files": {"<folder>/<path>.md": "<text>"}}``.
The mask is a XOR with a fixed SHA-256 keystream. It only stops the text being
read in a plain editor; the key is in this file, so it is not encryption. The
SHA-256 is checked on read, so a changed or damaged pack is refused.

Writing is deterministic (sorted keys, fixed compression level), so the same
sources always give the same bytes.
"""

from __future__ import annotations

import hashlib
import json
import zlib
from collections.abc import Mapping
from pathlib import Path

PACK_FILENAME: str = "knowledge.hmetkb"
PACK_FORMAT: int = 1

_MAGIC: bytes = b"HMETKB\x00\x01"
_DIGEST_SIZE: int = 32
_MASK_SEED: bytes = b"hmet-analyzer/knowledge-pack/v1"


class KnowledgePackError(ValueError):
    """The pack is not a knowledge pack, is damaged, or has an unknown format."""


def _keystream(length: int) -> bytes:
    blocks = []
    for counter in range((length + _DIGEST_SIZE - 1) // _DIGEST_SIZE):
        blocks.append(hashlib.sha256(_MASK_SEED + counter.to_bytes(8, "big")).digest())
    return b"".join(blocks)[:length]


def _mask(data: bytes) -> bytes:
    if not data:
        return data
    key = _keystream(len(data))
    masked = int.from_bytes(data, "big") ^ int.from_bytes(key, "big")
    return masked.to_bytes(len(data), "big")


def _check_path(path: str) -> None:
    parts = path.split("/")
    if not path or path.startswith("/") or "\\" in path or any(p in ("", ".", "..") for p in parts):
        raise KnowledgePackError(f"invalid path in knowledge pack: {path!r}")


def encode_pack(files: Mapping[str, str]) -> bytes:
    """Pack ``{relative posix path: Markdown text}`` into pack bytes."""
    for path in files:
        _check_path(path)
    payload = json.dumps(
        {"format": PACK_FORMAT, "files": dict(sorted(files.items()))},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(payload).digest()
    return _MAGIC + digest + _mask(zlib.compress(payload, 9))


def decode_pack(data: bytes) -> dict[str, str]:
    """Unpack pack bytes into ``{relative posix path: Markdown text}``.

    Raises :class:`KnowledgePackError` when the bytes are not a pack of a known
    format or the checksum does not match.
    """
    header = len(_MAGIC) + _DIGEST_SIZE
    if len(data) < header or not data.startswith(_MAGIC):
        raise KnowledgePackError("not a knowledge pack")
    expected = data[len(_MAGIC) : header]
    try:
        payload = zlib.decompress(_mask(data[header:]))
    except zlib.error as exc:
        raise KnowledgePackError("knowledge pack is damaged") from exc
    if hashlib.sha256(payload).digest() != expected:
        raise KnowledgePackError("knowledge pack checksum does not match")
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise KnowledgePackError("knowledge pack is damaged") from exc
    if not isinstance(document, dict) or document.get("format") != PACK_FORMAT:
        raise KnowledgePackError("unsupported knowledge pack format")
    files = document.get("files")
    if not isinstance(files, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in files.items()
    ):
        raise KnowledgePackError("knowledge pack is damaged")
    for path in files:
        _check_path(path)
    return dict(files)


def read_pack(path: Path) -> dict[str, str]:
    """Read and unpack the pack file at ``path``."""
    return decode_pack(Path(path).read_bytes())


def write_pack(path: Path, files: Mapping[str, str]) -> bool:
    """Write the pack to ``path``; returns False when the file already holds the same bytes."""
    target = Path(path)
    data = encode_pack(files)
    if target.is_file() and target.read_bytes() == data:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    return True


__all__ = [
    "PACK_FILENAME",
    "PACK_FORMAT",
    "KnowledgePackError",
    "decode_pack",
    "encode_pack",
    "read_pack",
    "write_pack",
]
