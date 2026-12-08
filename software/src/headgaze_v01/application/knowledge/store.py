"""On-disk knowledge index: ``index.sqlite`` (chunks, meta) and ``vectors.npy``.

An index is a folder. ``vectors.npy`` exists only when the index was built with
an embedding function; without it, search is keyword-only (BM25).

Search is hybrid when a query vector is given and the index has vectors:
cosine similarity and BM25 are each min-max normalised over the candidate
chunks, then combined as ``(1 - keyword_weight) * vector + keyword_weight * keyword``.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import numpy as np

from headgaze_v01.application.knowledge.chunking import CHUNK_VERSION, KnowledgeChunk
from headgaze_v01.application.knowledge.keywords import Bm25Index, tokenize_for_search

INDEX_DB_NAME: str = "index.sqlite"
# Kinds whose language follows the file (the filter applies to these only).
_LANGUAGE_KINDS: frozenset[str] = frozenset(
    {"doc", "changelog", "device_note", "guide", "faq", "eye_tracking"}
)
# Ranking weight per kind. Changelog entries mention features briefly and often,
# so without a lower weight they outrank the guide section that explains them.
KIND_WEIGHTS: dict[str, float] = {"changelog": 0.6}
VECTORS_NAME: str = "vectors.npy"

EmbedFn = Callable[[list[str]], list[list[float]]]
ProgressFn = Callable[[int, int], None]


@dataclass(frozen=True)
class SearchHit:
    """One ranked chunk. ``vector_score`` is None in keyword-only mode."""

    chunk: KnowledgeChunk
    score: float
    vector_score: float | None
    keyword_score: float
    method: Literal["hybrid", "keyword"]


def _minmax(values: np.ndarray) -> np.ndarray:
    if values.size == 0:
        return values
    low, high = float(values.min()), float(values.max())
    if high - low <= 1e-12:
        return np.zeros_like(values, dtype=np.float64)
    return (values - low) / (high - low)


class KnowledgeIndex:
    """A loaded index. Everything is held in memory; the SQLite file is closed."""

    def __init__(
        self,
        *,
        folder: Path,
        chunks: Sequence[KnowledgeChunk],
        vectors: np.ndarray | None,
        meta: Mapping[str, str],
    ) -> None:
        self._folder = Path(folder)
        self._chunks: tuple[KnowledgeChunk, ...] = tuple(chunks)
        self._vectors = vectors
        self._meta: dict[str, str] = dict(meta)
        self._bm25 = Bm25Index(tokenize_for_search(chunk.text) for chunk in self._chunks)

    @property
    def folder(self) -> Path:
        return self._folder

    @property
    def chunks(self) -> tuple[KnowledgeChunk, ...]:
        return self._chunks

    @property
    def fingerprint(self) -> str:
        return self._meta.get("fingerprint", "")

    @property
    def embed_model_id(self) -> str:
        return self._meta.get("embed_model_id", "")

    @property
    def created_at(self) -> str:
        return self._meta.get("created_at", "")

    @property
    def has_vectors(self) -> bool:
        return self._vectors is not None

    @property
    def dim(self) -> int:
        return int(self._meta.get("dim", "0"))

    def __len__(self) -> int:
        return len(self._chunks)

    def needs_rebuild(self, fingerprint: str, embed_model_id: str | None) -> bool:
        """True when the corpus fingerprint or the embedding model differs."""
        return self.fingerprint != fingerprint or self.embed_model_id != (embed_model_id or "")

    def _candidate_indices(
        self, kinds: Iterable[str] | None, language: str | None
    ) -> np.ndarray:
        allowed = None if kinds is None else set(kinds)
        keep: list[int] = []
        for index, chunk in enumerate(self._chunks):
            if allowed is not None and chunk.kind not in allowed:
                continue
            # The language filter applies to text written in one language; field and mapping
            # chunks are language-neutral and always stay in.
            if language is not None and chunk.kind in _LANGUAGE_KINDS and chunk.language != language:
                continue
            keep.append(index)
        return np.asarray(keep, dtype=np.int64)

    def search(
        self,
        query: str,
        *,
        query_vector: Sequence[float] | np.ndarray | None = None,
        top_k: int = 6,
        kinds: Iterable[str] | None = None,
        language: str | None = None,
        keyword_weight: float = 0.35,
    ) -> list[SearchHit]:
        if not 0.0 <= keyword_weight <= 1.0:
            raise ValueError("keyword_weight must be in [0, 1]")
        if top_k <= 0 or not self._chunks:
            return []
        candidates = self._candidate_indices(kinds, language)
        if candidates.size == 0:
            return []

        keyword_all = self._bm25.scores(tokenize_for_search(query))
        keyword = keyword_all[candidates]

        vector_scores: np.ndarray | None = None
        if query_vector is not None and self._vectors is not None:
            query_arr = np.asarray(query_vector, dtype=np.float32).reshape(-1)
            if query_arr.shape[0] != self._vectors.shape[1]:
                raise ValueError(
                    f"query vector has {query_arr.shape[0]} dimensions, "
                    f"index has {self._vectors.shape[1]}"
                )
            norm = float(np.linalg.norm(query_arr))
            if norm > 0.0:
                unit = query_arr / norm
                vector_scores = (self._vectors[candidates] @ unit).astype(np.float64)

        if vector_scores is not None:
            combined = (1.0 - keyword_weight) * _minmax(vector_scores) + keyword_weight * _minmax(
                keyword
            )
            method: Literal["hybrid", "keyword"] = "hybrid"
            keep = np.arange(candidates.size)
        else:
            # Keyword-only: a chunk without any matching term is not a result.
            keep = np.flatnonzero(keyword > 0.0)
            if keep.size == 0:
                return []
            peak = float(keyword[keep].max())
            combined = keyword[keep] / peak if peak > 0.0 else keyword[keep]
            method = "keyword"

        weights = np.asarray(
            [KIND_WEIGHTS.get(self._chunks[int(candidates[int(p)])].kind, 1.0) for p in keep],
            dtype=np.float64,
        )
        combined = combined * weights
        # ``keep`` maps each ranked entry back to a position in ``candidates``.
        order = np.argsort(-combined, kind="stable")[:top_k]
        hits: list[SearchHit] = []
        for entry in order:
            position = int(keep[entry])
            hits.append(
                SearchHit(
                    chunk=self._chunks[int(candidates[position])],
                    score=float(combined[entry]),
                    vector_score=None if vector_scores is None else float(vector_scores[position]),
                    keyword_score=float(keyword[position]),
                    method=method,
                )
            )
        return hits


def _embed_all(
    chunks: Sequence[KnowledgeChunk],
    embed_fn: EmbedFn,
    batch_size: int,
    progress_cb: ProgressFn | None,
) -> np.ndarray:
    total = len(chunks)
    if total == 0:
        return np.zeros((0, 0), dtype=np.float32)
    rows: list[list[float]] = []
    for start in range(0, total, batch_size):
        batch = [chunk.text for chunk in chunks[start : start + batch_size]]
        result = embed_fn(batch)
        if len(result) != len(batch):
            raise ValueError("embed_fn returned a different number of vectors than inputs")
        rows.extend(result)
        if progress_cb is not None:
            progress_cb(len(rows), total)
    matrix = np.asarray(rows, dtype=np.float32)
    if matrix.ndim != 2 or matrix.shape[1] == 0:
        raise ValueError("embed_fn returned empty or ragged vectors")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0.0] = 1.0
    return (matrix / norms).astype(np.float32)


def _write_database(path: Path, chunks: Sequence[KnowledgeChunk], meta: Mapping[str, str]) -> None:
    conn = sqlite3.connect(str(path))
    try:
        with conn:
            conn.execute(
                "CREATE TABLE chunks ("
                "chunk_id TEXT PRIMARY KEY, row INTEGER NOT NULL, source_id TEXT NOT NULL, "
                "kind TEXT NOT NULL, title TEXT NOT NULL, text TEXT NOT NULL, "
                "language TEXT NOT NULL)"
            )
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.executemany(
                "INSERT INTO chunks VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (c.chunk_id, row, c.source_id, c.kind, c.title, c.text, c.language)
                    for row, c in enumerate(chunks)
                ],
            )
            conn.executemany("INSERT INTO meta VALUES (?, ?)", sorted(meta.items()))
    finally:
        conn.close()


def _swap_in(staging: Path, target: Path) -> None:
    """Replace ``target`` with ``staging``. Windows cannot rename over a folder,
    so the old folder is renamed aside first and restored if the swap fails."""
    old: Path | None = None
    if target.exists():
        old = target.with_name(f"{target.name}.old-{uuid.uuid4().hex[:8]}")
        os.rename(target, old)
    try:
        os.rename(staging, target)
    except OSError:
        if old is not None:
            os.rename(old, target)
        raise
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)


def build_index(
    folder: str | os.PathLike[str],
    chunks: Iterable[KnowledgeChunk],
    *,
    embed_fn: EmbedFn | None = None,
    embed_model_id: str | None = None,
    batch_size: int = 16,
    fingerprint: str,
    progress_cb: ProgressFn | None = None,
) -> KnowledgeIndex:
    """Write an index folder atomically and return it opened.

    Without ``embed_fn`` the index is keyword-only and ``embed_model_id`` is
    stored as "". If ``embed_fn`` raises, the exception propagates and the
    existing folder is left untouched; the caller may retry keyword-only.
    """
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    chunk_list = list(chunks)
    ids = [chunk.chunk_id for chunk in chunk_list]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate chunk_id in the corpus")

    target = Path(folder)
    vectors = (
        None
        if embed_fn is None
        else _embed_all(chunk_list, embed_fn, batch_size, progress_cb)
    )
    meta: dict[str, str] = {
        "fingerprint": fingerprint,
        "embed_model_id": (embed_model_id or "") if vectors is not None else "",
        "chunk_version": CHUNK_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": str(len(chunk_list)),
        "dim": str(0 if vectors is None else int(vectors.shape[1])),
    }

    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(f"{target.name}.new-{uuid.uuid4().hex[:8]}")
    try:
        staging.mkdir()
        _write_database(staging / INDEX_DB_NAME, chunk_list, meta)
        if vectors is not None:
            with open(staging / VECTORS_NAME, "wb") as handle:
                np.save(handle, vectors, allow_pickle=False)
        _swap_in(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return KnowledgeIndex(folder=target, chunks=chunk_list, vectors=vectors, meta=meta)


def open_index(folder: str | os.PathLike[str]) -> KnowledgeIndex | None:
    """Open an index folder, or return None when it is missing, unreadable,
    inconsistent, or built with a different CHUNK_VERSION."""
    root = Path(folder)
    database = root / INDEX_DB_NAME
    if not database.is_file():
        return None
    try:
        uri = database.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            rows = conn.execute(
                "SELECT chunk_id, row, source_id, kind, title, text, language "
                "FROM chunks ORDER BY row"
            ).fetchall()
        finally:
            conn.close()

        if meta.get("chunk_version") != CHUNK_VERSION:
            return None
        count = int(meta["count"])
        dim = int(meta["dim"])
        if len(rows) != count:
            return None
        chunks: list[KnowledgeChunk] = []
        for expected, (chunk_id, row, source_id, kind, title, text, language) in enumerate(rows):
            if row != expected:
                return None
            chunks.append(
                KnowledgeChunk(
                    chunk_id=chunk_id,
                    source_id=source_id,
                    kind=kind,
                    title=title,
                    text=text,
                    language=language,
                )
            )

        vectors: np.ndarray | None = None
        vector_path = root / VECTORS_NAME
        if vector_path.is_file():
            vectors = np.load(vector_path, allow_pickle=False)
            if vectors.dtype != np.float32 or vectors.shape != (count, dim):
                return None
        elif meta.get("embed_model_id"):
            return None
        return KnowledgeIndex(folder=root, chunks=chunks, vectors=vectors, meta=meta)
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        return None


__all__ = [
    "EmbedFn",
    "KnowledgeIndex",
    "ProgressFn",
    "SearchHit",
    "build_index",
    "open_index",
]
