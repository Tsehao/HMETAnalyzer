"""Read the header of a GGUF model file without loading its tensors.

The reader walks the key/value metadata and the tensor info table, then
derives the byte size of every layer from the tensor data offsets. Tensor
data itself is never read, so a multi-gigabyte model is inspected in a few
milliseconds. Tensor sizes come from the offset table (each size is the gap
to the next offset, the last one runs to the end of the file), so no
ggml type-size table is needed.

Metadata arrays can be very large (the tokenizer vocabulary is about 150k
strings). Strings and float arrays are skipped with ``seek``; integer arrays
are read because the per-layer attention head counts are stored that way.

Only the fields needed for GPU layer planning are returned. Anything else in
the file is skipped.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

__all__ = ["GgufFormatError", "GgufSummary", "read_gguf_summary"]

_MAGIC = b"GGUF"
_SUPPORTED_VERSIONS = (2, 3)
_DEFAULT_ALIGNMENT = 32
# Integer arrays larger than this are skipped rather than materialised.
_MAX_MATERIALISED_ARRAY = 1 << 20
_MAX_BLOCK_COUNT = 100_000

_T_UINT8, _T_INT8, _T_UINT16, _T_INT16 = 0, 1, 2, 3
_T_UINT32, _T_INT32, _T_FLOAT32, _T_BOOL = 4, 5, 6, 7
_T_STRING, _T_ARRAY, _T_UINT64, _T_INT64, _T_FLOAT64 = 8, 9, 10, 11, 12

# Struct codes for fixed-size scalar types (little-endian).
_SCALAR_CODES: dict[int, str] = {
    _T_UINT8: "B",
    _T_INT8: "b",
    _T_UINT16: "H",
    _T_INT16: "h",
    _T_UINT32: "I",
    _T_INT32: "i",
    _T_FLOAT32: "f",
    _T_BOOL: "B",
    _T_UINT64: "Q",
    _T_INT64: "q",
    _T_FLOAT64: "d",
}
_INT_ARRAY_TYPES = frozenset(
    {_T_UINT8, _T_INT8, _T_UINT16, _T_INT16, _T_UINT32, _T_INT32, _T_UINT64, _T_INT64}
)


class GgufFormatError(ValueError):
    """The file is not a readable GGUF v2/v3 model."""


@dataclass(frozen=True)
class GgufSummary:
    """Layer and attention facts needed to plan GPU offload.

    ``layer_bytes`` has one entry per block (``blk.<i>.*`` tensors).
    ``output_bytes`` covers ``output.weight`` and ``output_norm.weight``. When
    the file has no ``output.weight`` (tied embeddings, as in Gemma), llama.cpp
    copies ``token_embd.weight`` to the output device, so its size is added
    here too (it also stays in ``other_bytes``, because the CPU copy remains).
    ``other_bytes`` covers everything else, such as ``token_embd``.
    Attention fields are ``None`` when the file does not state them.
    """

    architecture: str
    block_count: int
    context_length: int | None
    head_count_kv: int | None
    key_length: int | None
    value_length: int | None
    embedding_length: int | None
    head_count: int | None
    full_attention_interval: int | None
    sliding_window: int | None
    layer_bytes: tuple[int, ...]
    output_bytes: int
    other_bytes: int
    file_bytes: int
    # Per-layer attention layout (Gemma 3/4 style). ``None`` when not stated.
    sliding_window_pattern: tuple[bool, ...] | None = None
    shared_kv_layers: int | None = None
    key_length_swa: int | None = None
    value_length_swa: int | None = None


class _Reader:
    """Bounds-checked little-endian reader over a buffered binary file."""

    def __init__(self, handle: BinaryIO, file_size: int) -> None:
        self._f = handle
        self._size = file_size

    def tell(self) -> int:
        return self._f.tell()

    def read(self, count: int) -> bytes:
        if count < 0 or self._f.tell() + count > self._size:
            raise GgufFormatError("GGUF file is truncated")
        data = self._f.read(count)
        if len(data) != count:
            raise GgufFormatError("GGUF file is truncated")
        return data

    def skip(self, count: int) -> None:
        if count < 0 or self._f.tell() + count > self._size:
            raise GgufFormatError("GGUF file is truncated")
        self._f.seek(count, os.SEEK_CUR)

    def unpack(self, code: str) -> Any:
        fmt = "<" + code
        return struct.unpack(fmt, self.read(struct.calcsize(fmt)))[0]

    def string(self) -> str:
        length = self.unpack("Q")
        raw = self.read(length)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GgufFormatError("GGUF string is not valid UTF-8") from exc

    def skip_string(self) -> None:
        self.skip(self.unpack("Q"))


def _read_array_body(reader: _Reader, elem_type: int, count: int, keep: bool) -> Any:
    """Return an integer array's values, or ``None`` after skipping its bytes."""
    if elem_type == _T_STRING:
        for _ in range(count):
            reader.skip_string()
        return None
    if elem_type == _T_ARRAY:
        for _ in range(count):
            inner_type = reader.unpack("I")
            inner_count = reader.unpack("Q")
            _read_array_body(reader, inner_type, inner_count, keep=False)
        return None
    code = _SCALAR_CODES.get(elem_type)
    if code is None:
        raise GgufFormatError(f"Unsupported GGUF array element type {elem_type}")
    item_size = struct.calcsize("<" + code)
    if keep and (elem_type in _INT_ARRAY_TYPES or elem_type == _T_BOOL) and count <= _MAX_MATERIALISED_ARRAY:
        data = reader.read(count * item_size)
        values = list(struct.unpack("<" + code * count, data))
        if elem_type == _T_BOOL:
            return [bool(value) for value in values]
        return values
    reader.skip(count * item_size)
    return None


def _read_value(reader: _Reader, value_type: int, keep: bool) -> Any:
    """Read one metadata value. Returns ``None`` when the value was skipped."""
    code = _SCALAR_CODES.get(value_type)
    if code is not None:
        value = reader.unpack(code)
        return bool(value) if value_type == _T_BOOL else value
    if value_type == _T_STRING:
        if keep:
            return reader.string()
        reader.skip_string()
        return None
    if value_type == _T_ARRAY:
        elem_type = reader.unpack("I")
        count = reader.unpack("Q")
        return _read_array_body(reader, elem_type, count, keep)
    raise GgufFormatError(f"Unsupported GGUF value type {value_type}")


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, list) and value and all(isinstance(v, int) for v in value):
        return max(value)
    return None


def _align_up(value: int, alignment: int) -> int:
    return (value + alignment - 1) // alignment * alignment


def read_gguf_summary(path: str | Path) -> GgufSummary:
    """Read GGUF metadata and per-layer byte sizes from ``path``.

    Raises ``GgufFormatError`` for a bad magic, an unsupported version, a
    file that ends inside the header or the metadata, or missing
    ``general.architecture`` / ``<arch>.block_count``.

    A file cut off inside the tensor data is not detected: the last tensor
    simply appears smaller, because the expected total size is not stored in
    the header.
    """
    file_path = Path(path)
    file_size = file_path.stat().st_size
    with file_path.open("rb") as handle:
        reader = _Reader(handle, file_size)
        if reader.read(4) != _MAGIC:
            raise GgufFormatError("Not a GGUF file (bad magic)")
        version = reader.unpack("I")
        if version not in _SUPPORTED_VERSIONS:
            raise GgufFormatError(f"Unsupported GGUF version {version}")
        tensor_count = reader.unpack("Q")
        kv_count = reader.unpack("Q")

        metadata: dict[str, Any] = {}
        for _ in range(kv_count):
            key = reader.string()
            value_type = reader.unpack("I")
            # Keep scalars, strings are skipped unless they are needed
            # (architecture name only), and integer arrays of sane size.
            keep = key == "general.architecture" or value_type != _T_STRING
            value = _read_value(reader, value_type, keep)
            if value is not None:
                metadata[key] = value

        tensors: list[tuple[str, int]] = []
        for _ in range(tensor_count):
            name = reader.string()
            n_dims = reader.unpack("I")
            reader.skip(8 * n_dims)
            reader.unpack("I")  # ggml type; sizes come from offsets instead
            offset = reader.unpack("Q")
            tensors.append((name, offset))

        alignment = _as_int(metadata.get("general.alignment")) or _DEFAULT_ALIGNMENT
        data_start = _align_up(reader.tell(), alignment)

    if data_start > file_size:
        raise GgufFormatError("GGUF file is truncated before the tensor data")
    data_length = file_size - data_start

    architecture = metadata.get("general.architecture")
    if not isinstance(architecture, str) or not architecture:
        raise GgufFormatError("GGUF file has no general.architecture")
    block_count = _as_int(metadata.get(f"{architecture}.block_count"))
    if block_count is None or not (0 < block_count <= _MAX_BLOCK_COUNT):
        raise GgufFormatError(f"GGUF file has no valid {architecture}.block_count")

    def arch_int(suffix: str) -> int | None:
        return _as_int(metadata.get(f"{architecture}.{suffix}"))

    embedding_length = arch_int("embedding_length")
    head_count = arch_int("attention.head_count")
    head_count_kv = arch_int("attention.head_count_kv")
    key_length = arch_int("attention.key_length")
    value_length = arch_int("attention.value_length")
    if key_length is None and embedding_length and head_count:
        key_length = embedding_length // head_count
    if value_length is None:
        # llama.cpp defaults the value head size to the key head size.
        value_length = key_length

    # Sizes from offsets: sort by offset, each tensor runs to the next offset.
    tensors.sort(key=lambda item: item[1])
    layer_bytes = [0] * block_count
    output_bytes = 0
    other_bytes = 0
    token_embd_bytes = 0
    has_output_weight = False
    for index, (name, offset) in enumerate(tensors):
        if index + 1 < len(tensors):
            end = tensors[index + 1][1]
        else:
            end = data_length
        size = end - offset
        if size < 0 or offset < 0:
            raise GgufFormatError("GGUF tensor offsets run past the end of the file")
        if name.startswith("blk."):
            layer_text = name[4:].split(".", 1)[0]
            if layer_text.isdigit() and int(layer_text) < block_count:
                layer_bytes[int(layer_text)] += size
            else:
                other_bytes += size
        elif name in ("output.weight", "output_norm.weight"):
            output_bytes += size
            has_output_weight = has_output_weight or name == "output.weight"
        else:
            other_bytes += size
            if name == "token_embd.weight":
                token_embd_bytes = size
    if not has_output_weight:
        output_bytes += token_embd_bytes

    pattern_raw = metadata.get(f"{architecture}.attention.sliding_window_pattern")
    sliding_window_pattern: tuple[bool, ...] | None = None
    if isinstance(pattern_raw, list) and len(pattern_raw) == block_count:
        sliding_window_pattern = tuple(bool(value) for value in pattern_raw)

    return GgufSummary(
        architecture=architecture,
        block_count=block_count,
        context_length=arch_int("context_length"),
        head_count_kv=head_count_kv,
        key_length=key_length,
        value_length=value_length,
        embedding_length=embedding_length,
        head_count=head_count,
        full_attention_interval=arch_int("full_attention_interval"),
        sliding_window=arch_int("attention.sliding_window"),
        layer_bytes=tuple(layer_bytes),
        output_bytes=output_bytes,
        other_bytes=other_bytes,
        file_bytes=file_size,
        sliding_window_pattern=sliding_window_pattern,
        shared_kv_layers=arch_int("attention.shared_kv_layers"),
        key_length_swa=arch_int("attention.key_length_swa"),
        value_length_swa=arch_int("attention.value_length_swa"),
    )
