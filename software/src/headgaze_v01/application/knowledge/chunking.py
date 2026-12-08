"""Split Markdown and generated text into knowledge chunks.

Each chunk's ``text`` starts with its heading path (``title``), so a search hit
can be read without the rest of the document. Token counts from
:func:`estimate_tokens` only size the chunks; they are not the counts of any
model tokenizer.

Bump :data:`CHUNK_VERSION` whenever the splitting rules change, so that stored
indexes built with the old rules are rebuilt.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass

from headgaze_v01.application.knowledge.keywords import CJK_CHAR_RE

CHUNK_VERSION: str = "1"
MIN_SECTION_TOKENS: int = 40

_WORD_RE = re.compile(r"\w+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)(?:\s+#+)?\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")


@dataclass(frozen=True)
class KnowledgeChunk:
    """One searchable piece of text.

    ``chunk_id`` is stable for the same source, heading path and position.
    ``kind`` is one of ``doc``, ``field``, ``mapping`` or ``device_note``.
    ``language`` is ``zh`` or ``en``.
    """

    chunk_id: str
    source_id: str
    kind: str
    title: str
    text: str
    language: str


def estimate_tokens(text: str) -> int:
    """Estimate tokens: one per CJK character, 1.3 per other word, rounded up."""
    cjk = len(CJK_CHAR_RE.findall(text))
    words = len(_WORD_RE.findall(CJK_CHAR_RE.sub(" ", text)))
    return math.ceil(cjk + 1.3 * words)


def make_chunk_id(source_id: str, title: str, index: int) -> str:
    """Return the first 16 hex digits of sha1(source_id, title, index)."""
    raw = f"{source_id}\x1f{title}\x1f{index}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def build_chunk(
    *,
    source_id: str,
    kind: str,
    title: str,
    body: str,
    language: str,
    index: int,
) -> KnowledgeChunk:
    """Create a chunk whose text is the title line followed by ``body``."""
    text = f"{title}\n\n{body}" if title else body
    return KnowledgeChunk(
        chunk_id=make_chunk_id(source_id, title, index),
        source_id=source_id,
        kind=kind,
        title=title,
        text=text,
        language=language,
    )


@dataclass
class _Section:
    path: tuple[str, ...]
    own_title: str
    lines: list[str]


@dataclass(frozen=True)
class _Block:
    kind: str  # "text", "table" or "code"
    lines: tuple[str, ...]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def _join(lines: list[str]) -> str:
    return "\n".join(lines).strip()


def _parse_sections(text: str) -> list[_Section]:
    """Split on Markdown headings. ``#`` lines inside code fences are text."""
    sections = [_Section(path=(), own_title="", lines=[])]
    stack: list[tuple[int, str]] = []
    in_fence = False
    for raw in text.replace("\r\n", "\n").split("\n"):
        if _FENCE_RE.match(raw):
            in_fence = not in_fence
            sections[-1].lines.append(raw)
            continue
        match = None if in_fence else _HEADING_RE.match(raw)
        title = match.group(2).strip() if match else ""
        if match and title:
            level = len(match.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            sections.append(
                _Section(path=tuple(name for _, name in stack), own_title=title, lines=[])
            )
        else:
            sections[-1].lines.append(raw)
    return sections


def _merge_small_sections(sections: list[_Section]) -> list[_Section]:
    """Fold sections under MIN_SECTION_TOKENS into the next sibling section.

    The folded section's own heading stays in the text as a plain line. Empty
    headings are skipped without consuming a pending small section.
    """
    merged: list[_Section] = []
    carry: _Section | None = None
    for section in sections:
        body = _join(section.lines)
        if not body:
            continue
        if carry is not None:
            if carry.path[:-1] == section.path[:-1]:
                parts = []
                if carry.own_title:
                    parts.append(carry.own_title)
                parts.append(_join(carry.lines))
                parts.append(body)
                section = _Section(
                    path=section.path,
                    own_title=section.own_title,
                    lines="\n\n".join(parts).split("\n"),
                )
                body = _join(section.lines)
            else:
                merged.append(carry)
            carry = None
        if estimate_tokens(body) < MIN_SECTION_TOKENS:
            carry = section
        else:
            merged.append(section)
    if carry is not None:
        merged.append(carry)
    return merged


def _blocks(lines: list[str]) -> list[_Block]:
    """Group lines into paragraphs, Markdown tables and fenced code blocks."""
    blocks: list[_Block] = []
    count = len(lines)
    i = 0
    while i < count:
        line = lines[i]
        if _FENCE_RE.match(line):
            j = i + 1
            while j < count and not _FENCE_RE.match(lines[j]):
                j += 1
            end = min(j + 1, count)
            blocks.append(_Block("code", tuple(lines[i:end])))
            i = end
        elif not line.strip():
            i += 1
        elif line.lstrip().startswith("|"):
            j = i
            while j < count and lines[j].lstrip().startswith("|"):
                j += 1
            blocks.append(_Block("table", tuple(lines[i:j])))
            i = j
        else:
            j = i
            while (
                j < count
                and lines[j].strip()
                and not _FENCE_RE.match(lines[j])
                and not lines[j].lstrip().startswith("|")
            ):
                j += 1
            blocks.append(_Block("text", tuple(lines[i:j])))
            i = j
    return blocks


def _group_lines(lines: list[str], budget: int) -> list[list[str]]:
    groups: list[list[str]] = []
    current: list[str] = []
    used = 0
    for line in lines:
        cost = estimate_tokens(line)
        if current and used + cost > budget:
            groups.append(current)
            current, used = [], 0
        current.append(line)
        used += cost
    if current:
        groups.append(current)
    return groups


def _split_table(block: _Block, target: int) -> list[_Block]:
    lines = list(block.lines)
    header: list[str] = []
    rows = lines
    if len(lines) >= 2 and _TABLE_SEPARATOR_RE.match(lines[1]):
        header, rows = lines[:2], lines[2:]
    if not rows:
        return [block]
    budget = max(target - estimate_tokens("\n".join(header)), 1)
    return [_Block("table", tuple(header + group)) for group in _group_lines(rows, budget)]


def _split_code(block: _Block, target: int) -> list[_Block]:
    lines = list(block.lines)
    opener = lines[0]
    closed = len(lines) > 1 and _FENCE_RE.match(lines[-1]) is not None
    closer = lines[-1] if closed else opener.lstrip()[:3]
    inner = lines[1:-1] if closed else lines[1:]
    if not inner:
        return [block]
    budget = max(target - estimate_tokens(opener + closer), 1)
    return [
        _Block("code", tuple([opener, *group, closer]))
        for group in _group_lines(inner, budget)
    ]


def _split_oversized(block: _Block, target: int, max_tokens: int) -> list[_Block]:
    """Tables stay whole up to max_tokens; other blocks are cut near target."""
    limit = max_tokens if block.kind == "table" else target
    if estimate_tokens(block.text) <= limit:
        return [block]
    if block.kind == "table":
        return _split_table(block, target)
    if block.kind == "code":
        return _split_code(block, target)
    return [_Block("text", tuple(group)) for group in _group_lines(list(block.lines), target)]


def _tail_fragment(line: str, budget: int) -> str:
    """Trailing words of ``line`` that fit ``budget`` (characters for CJK text)."""
    spaced = " " in line.strip()
    units = line.strip().split(" ") if spaced else list(line.strip())
    picked: list[str] = []
    used = 0
    for unit in reversed(units):
        cost = max(1, estimate_tokens(unit))
        if used + cost > budget:
            break
        picked.insert(0, unit)
        used += cost
    return (" " if spaced else "").join(picked).strip()


def _overlap_blocks(piece: list[_Block], budget: int, room: int) -> list[_Block]:
    """Tail of the last text block, carried into the next piece (text only).

    Whole trailing lines are taken first; when the next line is too long for
    the remaining budget, its trailing words are taken instead.
    """
    if budget <= 0 or not piece or piece[-1].kind != "text":
        return []
    tail: list[str] = []
    used = 0
    for line in reversed(piece[-1].lines):
        cost = estimate_tokens(line)
        if used + cost <= budget:
            tail.insert(0, line)
            used += cost
            continue
        fragment = _tail_fragment(line, budget - used)
        if fragment:
            tail.insert(0, fragment)
        break
    text = "\n".join(tail).strip()
    if not text or estimate_tokens(text) > room:
        return []
    return [_Block("text", (text,))]


def _pack(
    blocks: list[_Block], target: int, max_tokens: int, overlap_ratio: float
) -> list[list[_Block]]:
    overlap_budget = int(target * overlap_ratio)
    pieces: list[list[_Block]] = []
    current: list[_Block] = []
    used = 0
    new_blocks = 0
    for block in blocks:
        cost = estimate_tokens(block.text)
        if new_blocks and used + cost > target:
            pieces.append(current)
            current = _overlap_blocks(current, overlap_budget, max_tokens - cost)
            used = sum(estimate_tokens(item.text) for item in current)
            new_blocks = 0
        current.append(block)
        used += cost
        new_blocks += 1
    if new_blocks:
        pieces.append(current)
    return pieces


def _section_bodies(
    lines: list[str], *, target: int, max_tokens: int, overlap_ratio: float
) -> list[str]:
    body = _join(lines)
    if not body:
        return []
    if estimate_tokens(body) <= max_tokens:
        return [body]
    blocks: list[_Block] = []
    for block in _blocks(lines):
        blocks.extend(_split_oversized(block, target, max_tokens))
    return [
        "\n\n".join(item.text for item in piece)
        for piece in _pack(blocks, target, max_tokens, overlap_ratio)
    ]


def chunk_markdown(
    text: str,
    source_id: str,
    *,
    language: str,
    kind: str = "doc",
    target_tokens: int = 450,
    max_tokens: int = 600,
    overlap_ratio: float = 0.15,
) -> list[KnowledgeChunk]:
    """Split Markdown ``text`` into chunks, one heading section at a time.

    A section longer than ``max_tokens`` is cut on paragraph boundaries, then on
    lines, into pieces of about ``target_tokens``; each piece after the first
    repeats the tail of the previous text piece (``overlap_ratio``). Tables that
    fit in ``max_tokens`` are never cut; larger tables are cut by row with the
    header and separator repeated. Sections without a heading use ``source_id``
    as their title.
    """
    if target_tokens <= 0 or max_tokens < target_tokens:
        raise ValueError("need 0 < target_tokens <= max_tokens")
    if not 0.0 <= overlap_ratio < 0.5:
        raise ValueError("overlap_ratio must be in [0, 0.5)")
    chunks: list[KnowledgeChunk] = []
    for section in _merge_small_sections(_parse_sections(text)):
        title = " > ".join(section.path) if section.path else source_id
        bodies = _section_bodies(
            section.lines,
            target=target_tokens,
            max_tokens=max_tokens,
            overlap_ratio=overlap_ratio,
        )
        for body in bodies:
            chunks.append(
                build_chunk(
                    source_id=source_id,
                    kind=kind,
                    title=title,
                    body=body,
                    language=language,
                    index=len(chunks),
                )
            )
    return chunks


__all__ = [
    "CHUNK_VERSION",
    "KnowledgeChunk",
    "build_chunk",
    "chunk_markdown",
    "estimate_tokens",
    "make_chunk_id",
]
