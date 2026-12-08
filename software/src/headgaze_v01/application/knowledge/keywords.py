"""Keyword tokenisation and a small BM25 ranker for the knowledge index.

Tokenisation rules (kept deliberately simple, see ``tokenize_for_search``):

* CJK runs become overlapping character bigrams ("注视点" -> "注视", "视点");
  a single CJK character stays as one token.
* Other words are lowercased. An identifier (``gaze_pos_x`` or ``gazePosX``)
  is also split into its parts (``gaze``, ``pos``, ``x``); the whole identifier
  is kept too (``gaze_pos_x``, or ``gazeposx`` for camelCase).
* One-character plain words are dropped ("a", "I"). One-character parts from an
  identifier split and single digits are kept, because names such as ``x`` and
  ``y`` carry meaning.

BM25 is implemented with numpy and the standard library only.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence

import numpy as np

# Unified Ideograph, extension A, compatibility ideographs, Hiragana/Katakana,
# and Hangul syllables. Kept as one class so runs are detected the same way
# everywhere.
# Kana, CJK Extension A, CJK Unified, CJK Compatibility and Hangul code point
# ranges, built from numbers so the source holds no CJK literals.
_CJK_CODE_RANGES: tuple[tuple[int, int], ...] = (
    (0x3040, 0x30FF),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0xAC00, 0xD7AF),
)
CJK_RANGES: str = "".join(f"{chr(low)}-{chr(high)}" for low, high in _CJK_CODE_RANGES)
CJK_CHAR_RE = re.compile(f"[{CJK_RANGES}]")
CJK_RUN_RE = re.compile(f"[{CJK_RANGES}]+")
_TOKEN_RE = re.compile(rf"{CJK_RUN_RE.pattern}|(?:(?![{CJK_RANGES}])\w)+")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _cjk_tokens(run: str) -> list[str]:
    if len(run) == 1:
        return [run]
    return [run[i : i + 2] for i in range(len(run) - 1)]


def _word_tokens(word: str) -> list[str]:
    lowered = word.lower()
    parts: list[str] = []
    for chunk in (piece for piece in word.split("_") if piece):
        parts.extend(
            piece.lower() for piece in _CAMEL_BOUNDARY_RE.split(chunk) if piece
        )
    if len(parts) <= 1:
        if len(lowered) == 1 and not lowered.isdigit():
            return []
        return [lowered]
    tokens = list(parts)
    if "_" in word:
        tokens.append(lowered)
    else:
        tokens.append("".join(parts))
    return tokens


def tokenize_for_search(text: str) -> list[str]:
    """Split ``text`` into lowercase search tokens (see module docstring)."""
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(text):
        raw = match.group(0)
        if CJK_CHAR_RE.match(raw[0]):
            tokens.extend(_cjk_tokens(raw))
        else:
            tokens.extend(_word_tokens(raw))
    return tokens


class Bm25Index:
    """BM25 ranking over pre-tokenised documents (k1=1.5, b=0.75 by default)."""

    def __init__(
        self,
        documents: Iterable[Sequence[str]],
        *,
        k1: float = 1.5,
        b: float = 0.75,
    ) -> None:
        docs = [list(doc) for doc in documents]
        self._k1 = float(k1)
        self._b = float(b)
        self._size = len(docs)
        self._doc_len = np.array([len(doc) for doc in docs], dtype=np.float64)
        self._avgdl = float(self._doc_len.mean()) if self._size else 0.0
        postings: dict[str, tuple[list[int], list[float]]] = {}
        for doc_index, doc in enumerate(docs):
            for token, tf in Counter(doc).items():
                ids, freqs = postings.setdefault(token, ([], []))
                ids.append(doc_index)
                freqs.append(float(tf))
        self._postings: dict[str, tuple[np.ndarray, np.ndarray]] = {
            token: (np.asarray(ids, dtype=np.int64), np.asarray(freqs, dtype=np.float64))
            for token, (ids, freqs) in postings.items()
        }

    def __len__(self) -> int:
        return self._size

    def scores(self, query_tokens: Iterable[str]) -> np.ndarray:
        """Return one BM25 score per document (zeros when nothing matches)."""
        scores = np.zeros(self._size, dtype=np.float64)
        if self._size == 0 or self._avgdl <= 0.0:
            return scores
        for token in set(query_tokens):
            posting = self._postings.get(token)
            if posting is None:
                continue
            ids, tf = posting
            df = float(len(ids))
            idf = math.log(1.0 + (self._size - df + 0.5) / (df + 0.5))
            dl = self._doc_len[ids]
            norm = tf + self._k1 * (1.0 - self._b + self._b * dl / self._avgdl)
            scores[ids] += idf * tf * (self._k1 + 1.0) / norm
        return scores


__all__ = ["CJK_CHAR_RE", "CJK_RUN_RE", "Bm25Index", "tokenize_for_search"]
