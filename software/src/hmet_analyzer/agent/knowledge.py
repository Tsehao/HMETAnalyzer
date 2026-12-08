"""Knowledge index service (Bridge): builds, caches and searches the HMET docs index.

The index is built from the shipped Markdown docs, the standard field definitions,
the adapter column mappings and the device notes. When the embedding model is
installed it is embedded through the local embedding server; otherwise, or when
embedding fails, the index is keyword-only. Core is reached only through
``headgaze_v01.api.knowledge``.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from headgaze_v01.api.knowledge import (
    KnowledgeIndex,
    SearchHit,
    build_index,
    build_static_corpus,
    corpus_fingerprint,
    open_index,
)

from .runtime import RuntimeStartError

logger = logging.getLogger(__name__)

EMBEDDING_MODEL_KEY = "embeddinggemma2_q8_0"
KNOWLEDGE_INDEX_FOLDER = "knowledge_index"
_NO_DOCS_NAME = "_no_docs"


def _source_root() -> Path:
    """software/ in the source tree: this file is software/src/hmet_analyzer/agent/knowledge.py."""
    return Path(__file__).resolve().parents[3]


def default_doc_dir() -> Optional[Path]:
    """Folder holding DATA_FORMAT, USER_GUIDE and CHANGELOG Markdown files.

    Frozen app: ``<exe dir>/docs`` (staged by the Windows build). Source tree: the
    repository ``docs/`` folder.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "docs"
    return _source_root().parent / "docs"


def default_knowledge_dir() -> Path:
    """Root of the assistant's own Markdown folders (software, faq, eye_tracking, device_notes)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "assets" / "knowledge"
    return _source_root() / "assets" / "knowledge"


def default_notes_dir() -> Path:
    """Device note Markdown files: ``<exe dir>/assets/knowledge/device_notes`` when frozen."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "assets" / "knowledge" / "device_notes"
    return _source_root() / "assets" / "knowledge" / "device_notes"


@dataclass(frozen=True)
class KnowledgeSearchResult:
    """Hits plus the method used: "hybrid" (vectors and keywords) or "keyword"."""

    method: str
    hits: list[SearchHit]


def _method_of(index: KnowledgeIndex) -> str:
    return "hybrid" if index.has_vectors else "keyword"


class KnowledgeService:
    """Caches one open index and rebuilds it when the corpus or embedding model changes.

    The providers are plain callables so tests can supply fakes:
    * ``doc_dir_provider`` returns the docs folder, or None when there is none.
    * ``embed_model_provider`` returns the installed embedding GGUF path, or None.
    * ``embed_model_id_provider`` returns the catalogue key of that model.
    * ``cap_provider`` returns the VRAM cap in MiB shared with the chat model.
    ``manager`` is a LocalModelManager (or None, which means keyword-only).
    """

    def __init__(
        self,
        *,
        index_dir: Path,
        doc_dir_provider: Callable[[], Optional[Path]],
        notes_dir: Path,
        embed_model_provider: Callable[[], Optional[Path]],
        cap_provider: Callable[[], int],
        manager: Any,
        embed_model_id_provider: Callable[[], Optional[str]],
        knowledge_dir: Optional[Path] = None,
    ) -> None:
        self._index_dir = Path(index_dir)
        self._doc_dir_provider = doc_dir_provider
        self._notes_dir = Path(notes_dir)
        self._knowledge_dir = Path(knowledge_dir) if knowledge_dir is not None else None
        self._embed_model_provider = embed_model_provider
        self._cap_provider = cap_provider
        self._manager = manager
        self._embed_model_id_provider = embed_model_id_provider
        self._lock = threading.RLock()
        self._index: Optional[KnowledgeIndex] = None
        self._query_warned = False

    # --- index ----------------------------------------------------------------------

    def ensure_index(self, progress_cb: Optional[Callable[[int, int], None]] = None) -> str:
        """Open the index, or rebuild it when missing or stale. Returns "hybrid" or "keyword"."""
        with self._lock:
            doc_dir = self._doc_dir_provider()
            docs = Path(doc_dir) if doc_dir is not None else self._index_dir / _NO_DOCS_NAME
            fingerprint = corpus_fingerprint(docs, self._notes_dir, self._knowledge_dir)
            model_path, model_id = self._embedding_target()

            existing = open_index(self._index_dir)
            if existing is not None and not existing.needs_rebuild(fingerprint, model_id):
                self._index = existing
                return _method_of(existing)

            chunks = build_static_corpus(docs, self._notes_dir, self._knowledge_dir)
            index: Optional[KnowledgeIndex] = None
            if model_path is not None and model_id is not None:
                try:
                    self._manager.ensure_embedding(model_path, self._cap_provider())
                    index = build_index(
                        self._index_dir,
                        chunks,
                        embed_fn=self._manager.embed,
                        embed_model_id=model_id,
                        fingerprint=fingerprint,
                        progress_cb=progress_cb,
                    )
                except Exception as exc:  # noqa: BLE001 - keyword index is the fallback
                    logger.warning("Knowledge index embedding failed, building keyword-only: %s", exc)
            if index is None:
                index = build_index(
                    self._index_dir, chunks, fingerprint=fingerprint, progress_cb=progress_cb
                )
            self._index = index
            return _method_of(index)

    def _embedding_target(self) -> tuple[Optional[Path], Optional[str]]:
        if self._manager is None:
            return None, None
        model_path = self._embed_model_provider()
        if model_path is None:
            return None, None
        model_id = str(self._embed_model_id_provider() or "").strip() or None
        return Path(model_path), model_id

    # --- search ---------------------------------------------------------------------

    def search(
        self,
        query: str,
        *,
        top_k: int = 6,
        kinds: Optional[Sequence[str]] = None,
        language: Optional[str] = None,
    ) -> list[SearchHit]:
        return self.search_detailed(query, top_k=top_k, kinds=kinds, language=language).hits

    def search_detailed(
        self,
        query: str,
        *,
        top_k: int = 6,
        kinds: Optional[Sequence[str]] = None,
        language: Optional[str] = None,
    ) -> KnowledgeSearchResult:
        """Search the index. A failed query embedding makes this call keyword-only."""
        with self._lock:
            if self._index is None:
                self.ensure_index()
            index = self._index
            if index is None:  # pragma: no cover - ensure_index always sets the index
                raise RuntimeError("knowledge index is not available")
            query_vector: Optional[list[float]] = None
            if index.has_vectors and self._manager is not None:
                query_vector = self._query_vector(query)
            hits = index.search(
                query,
                query_vector=query_vector,
                top_k=top_k,
                kinds=None if kinds is None else list(kinds),
                language=language,
            )
        if hits:
            method = hits[0].method
        else:
            method = "hybrid" if query_vector is not None else "keyword"
        return KnowledgeSearchResult(method=method, hits=hits)

    def _query_vector(self, query: str) -> Optional[list[float]]:
        try:
            return self._embed_query(query)
        except Exception as exc:  # noqa: BLE001 - any embedding problem means keyword search
            if not self._query_warned:
                logger.warning("Query embedding failed, using keyword search: %s", exc)
                self._query_warned = True
            return None

    def _embed_query(self, query: str) -> list[float]:
        try:
            vectors = self._manager.embed([query])
        except RuntimeStartError as exc:
            # The embedding server idles out between sessions. A GPU workload also stops it,
            # and then it must stay stopped until the chat model is used again.
            if exc.reason != "not_running" or self._manager.paused_for_gpu is not None:
                raise
            model_path, _ = self._embedding_target()
            if model_path is None:
                raise
            self._manager.ensure_embedding(model_path, self._cap_provider())
            vectors = self._manager.embed([query])
        self._query_warned = False
        return list(vectors[0])


__all__ = [
    "EMBEDDING_MODEL_KEY",
    "KNOWLEDGE_INDEX_FOLDER",
    "KnowledgeSearchResult",
    "KnowledgeService",
    "default_doc_dir",
    "default_knowledge_dir",
    "default_notes_dir",
]
