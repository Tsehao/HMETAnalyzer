"""Public Core surface for the AI assistant knowledge index.

The Bridge imports these names instead of the application modules. The index
is headless: it reads files only from the folders it is given and never starts
a model. Embedding is supplied by the caller as a function.
"""

from __future__ import annotations

from headgaze_v01.application.knowledge import (
    CHUNK_VERSION,
    DEFAULT_DOC_NAMES,
    KnowledgeChunk,
    KnowledgeIndex,
    SearchHit,
    build_index,
    build_static_corpus,
    corpus_fingerprint,
    estimate_tokens,
    open_index,
    tokenize_for_search,
)

__all__ = [
    "CHUNK_VERSION",
    "DEFAULT_DOC_NAMES",
    "KnowledgeChunk",
    "KnowledgeIndex",
    "SearchHit",
    "build_index",
    "build_static_corpus",
    "corpus_fingerprint",
    "estimate_tokens",
    "open_index",
    "tokenize_for_search",
]
