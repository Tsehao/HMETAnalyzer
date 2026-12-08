"""Knowledge (RAG) index for the AI assistant: chunking, keyword and vector search,
and the static corpus built from schemas, adapter mappings, docs and device notes."""

from __future__ import annotations

from headgaze_v01.application.knowledge.chunking import (
    CHUNK_VERSION,
    KnowledgeChunk,
    estimate_tokens,
)
from headgaze_v01.application.knowledge.corpus import (
    DEFAULT_DOC_NAMES,
    build_static_corpus,
    collect_knowledge_sources,
    corpus_fingerprint,
)
from headgaze_v01.application.knowledge.keywords import tokenize_for_search
from headgaze_v01.application.knowledge.pack import (
    PACK_FILENAME,
    KnowledgePackError,
    read_pack,
    write_pack,
)
from headgaze_v01.application.knowledge.store import (
    KnowledgeIndex,
    SearchHit,
    build_index,
    open_index,
)

__all__ = [
    "CHUNK_VERSION",
    "DEFAULT_DOC_NAMES",
    "KnowledgeChunk",
    "KnowledgeIndex",
    "KnowledgePackError",
    "PACK_FILENAME",
    "SearchHit",
    "build_index",
    "build_static_corpus",
    "collect_knowledge_sources",
    "corpus_fingerprint",
    "read_pack",
    "write_pack",
    "estimate_tokens",
    "open_index",
    "tokenize_for_search",
]
