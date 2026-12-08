"""Build the knowledge corpus: schema fields, adapter mappings, docs and device notes.

Schema and mapping chunks are generated from the Core modules at build time, so
they cannot drift from the code. Documents and device notes are read from the
folders passed in; nothing is read from anywhere else.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pyarrow as pa

from headgaze_v01.adapters import ais_class4_mapping, mindlink_mapping, sol_glasses_mapping
from headgaze_v01.application.knowledge.chunking import (
    CHUNK_VERSION,
    KnowledgeChunk,
    build_chunk,
    chunk_markdown,
)
from headgaze_v01.application.knowledge.pack import (
    PACK_FILENAME,
    KnowledgePackError,
    read_pack,
)
from headgaze_v01.domain.event_schema import build_events_schema
from headgaze_v01.domain.gaze_schema import build_gaze_samples_schema

logger = logging.getLogger(__name__)

DEFAULT_DOC_NAMES: tuple[str, ...] = (
    "DATA_FORMAT.md",
    "DATA_FORMAT.zh-CN.md",
    "USER_GUIDE.md",
    "USER_GUIDE.zh-CN.md",
    "CHANGELOG.md",
    "CHANGELOG.zh-CN.md",
)

MAX_COLUMNS_PER_CHUNK: int = 40

# Which module-level spec tuple reads which vendor file. The column lists
# themselves are read from the module objects, never copied here.
_ADAPTER_SOURCE_FILES: tuple[tuple[ModuleType, dict[str, str]], ...] = (
    (
        sol_glasses_mapping,
        {
            "GAZE_COLUMN_SPECS": "gaze_data.csv",
            "VIDEO_TIMESTAMP_COLUMN_SPECS": "video_timestamp.csv",
            "VENDOR_GAZE_COLUMN_SPECS": "rawGazeDataOnScene.csv",
        },
    ),
    (ais_class4_mapping, {"GAZE_COLUMN_SPECS": "gaze.csv"}),
    (mindlink_mapping, {"GAZE_COLUMN_SPECS": mindlink_mapping.MERGED_GAZE_FILENAME}),
)


def _language_from_name(name: str) -> str:
    return "zh" if ".zh-CN." in name else "en"


def _type_label(data_type: pa.DataType) -> str:
    if pa.types.is_dictionary(data_type):
        return f"dictionary<{data_type.value_type}>"
    return str(data_type)


def _schema_chunks(schema: pa.Schema, *, label: str, source_id: str) -> list[KnowledgeChunk]:
    chunks: list[KnowledgeChunk] = []
    for index, field in enumerate(schema):
        meta = {
            key.decode("utf-8"): value.decode("utf-8")
            for key, value in (field.metadata or {}).items()
        }
        facts = [f"type {_type_label(field.type)}"]
        if meta.get("unit"):
            facts.append(f"unit {meta['unit']}")
        if meta.get("coordinate_space"):
            facts.append(f"coordinate space {meta['coordinate_space']}")
        if meta.get("source"):
            facts.append(f"source {meta['source']}")
        facts.append(f"nullable: {'yes' if field.nullable else 'no'}")
        body = f"Standard field {field.name} ({label}): " + ", ".join(facts) + "."
        if meta.get("description"):
            body += f" {meta['description']}"
        chunks.append(
            build_chunk(
                source_id=source_id,
                kind="field",
                title=f"{label} > {field.name}",
                body=body,
                language="en",
                index=index,
            )
        )
    return chunks


def schema_field_chunks() -> list[KnowledgeChunk]:
    """One chunk per field of the gaze samples and events schemas."""
    return _schema_chunks(
        build_gaze_samples_schema(), label="gaze samples", source_id="schema/gaze_samples"
    ) + _schema_chunks(build_events_schema(), label="events", source_id="schema/events")


def _spec_collections(module: ModuleType) -> Iterator[tuple[str, tuple[object, ...]]]:
    """Yield (name, specs) for module tuples of SourceColumnSpec-like objects."""
    for name, value in vars(module).items():
        if not isinstance(value, tuple) or not value:
            continue
        if all(hasattr(item, "source_name") and hasattr(item, "internal_name") for item in value):
            yield name, value


def _module_constant(module: ModuleType, suffix: str) -> str:
    for name in vars(module):
        if name.endswith(suffix):
            return str(getattr(module, name))
    raise AttributeError(f"{module.__name__} has no constant ending in {suffix}")


def _spec_line(spec: object) -> str:
    source_name = getattr(spec, "source_name")
    internal_name = getattr(spec, "internal_name")
    source_type = getattr(spec, "source_type")
    target_type = getattr(spec, "target_type")
    unit = getattr(spec, "unit")
    required = getattr(spec, "required")
    unit_part = f", unit {unit}" if unit else ""
    required_part = "required" if required else "optional"
    return (
        f"`{source_name}` → `{internal_name}`, "
        f"{source_type} → {target_type}{unit_part}, {required_part}"
    )


def adapter_mapping_chunks() -> list[KnowledgeChunk]:
    """One or more chunks per vendor source file, at most 40 columns each."""
    chunks: list[KnowledgeChunk] = []
    for module, source_files in _ADAPTER_SOURCE_FILES:
        adapter_id = _module_constant(module, "_ADAPTER_ID")
        vendor = _module_constant(module, "_VENDOR_NAME")
        display = _module_constant(module, "_DISPLAY_NAME")
        source_id = f"adapter/{adapter_id}"
        for collection_name, specs in _spec_collections(module):
            # A spec tuple without a known file still goes in, under its own name.
            source_file = source_files.get(collection_name, collection_name)
            groups = [
                specs[start : start + MAX_COLUMNS_PER_CHUNK]
                for start in range(0, len(specs), MAX_COLUMNS_PER_CHUNK)
            ]
            for part, group in enumerate(groups, start=1):
                suffix = f" (part {part}/{len(groups)})" if len(groups) > 1 else ""
                title = f"{display} > {source_file}{suffix}"
                header = (
                    f"Vendor {vendor} ({adapter_id}) source file {source_file}: "
                    "source column → standard field"
                )
                body = "\n".join([header, *(_spec_line(spec) for spec in group)])
                chunks.append(
                    build_chunk(
                        source_id=source_id,
                        kind="mapping",
                        title=title,
                        body=body,
                        language="en",
                        index=len(chunks),
                    )
                )
    return chunks


def document_chunks(
    doc_dir: Path, names: tuple[str, ...] = DEFAULT_DOC_NAMES
) -> list[KnowledgeChunk]:
    """Chunk the named Markdown files in ``doc_dir``; missing files are skipped."""
    chunks: list[KnowledgeChunk] = []
    for name in names:
        path = Path(doc_dir) / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8-sig")
        chunks.extend(
            chunk_markdown(
                text,
                f"docs/{name}",
                language=_language_from_name(name),
                kind="changelog" if name.upper().startswith("CHANGELOG") else "doc",
            )
        )
    return chunks


# Folders under the knowledge root, each read recursively, and the chunk kind they give.
# ``eval`` (test questions) and ``device_notes`` (read by device_note_chunks) are not here.
KNOWLEDGE_FOLDERS: tuple[tuple[str, str], ...] = (
    ("software", "guide"),
    ("faq", "faq"),
    ("eye_tracking", "eye_tracking"),
)


def _markdown_files(root: Path) -> list[Path]:
    """``*.md`` under ``root`` in a stable order; README.md files describe folders, not content."""
    return [
        path
        for path in sorted(root.rglob("*.md"), key=lambda p: p.relative_to(root).as_posix())
        if path.is_file() and path.name.lower() != "readme.md"
    ]


NOTES_FOLDER: str = "device_notes"


def _folder_source_files(knowledge_dir: Path | None) -> dict[str, str]:
    """``{"<folder>/<relative path>": text}`` for the Markdown files of each knowledge folder."""
    if knowledge_dir is None:
        return {}
    root = Path(knowledge_dir)
    files: dict[str, str] = {}
    for folder, _kind in KNOWLEDGE_FOLDERS:
        base = root / folder
        if not base.is_dir():
            continue
        for path in _markdown_files(base):
            relative = path.relative_to(base).as_posix()
            files[f"{folder}/{relative}"] = path.read_text(encoding="utf-8-sig")
    return files


def _folder_chunks(files: dict[str, str]) -> list[KnowledgeChunk]:
    """Chunk folder files in :data:`KNOWLEDGE_FOLDERS` order, each folder in path order."""
    chunks: list[KnowledgeChunk] = []
    for folder, kind in KNOWLEDGE_FOLDERS:
        prefix = f"{folder}/"
        for key in sorted(k for k in files if k.startswith(prefix)):
            text = files[key].strip()
            if not text:
                continue
            chunks.extend(
                chunk_markdown(
                    text,
                    f"knowledge/{key}",
                    language=_language_from_name(key.rsplit("/", 1)[-1]),
                    kind=kind,
                )
            )
    return chunks


def knowledge_folder_chunks(knowledge_dir: Path | None) -> list[KnowledgeChunk]:
    """Chunk the Markdown files of each folder in :data:`KNOWLEDGE_FOLDERS`.

    The source id is ``knowledge/<folder>/<relative path>``; the kind comes from the folder.
    A missing root or folder gives no chunks. Reads Markdown files only, never the pack.
    """
    return _folder_chunks(_folder_source_files(knowledge_dir))


def _note_files(root: Path) -> list[Path]:
    """Device note files; the folder's README.md explains the folder and is not a note."""
    return [path for path in sorted(root.glob("*.md")) if path.name.lower() != "readme.md"]


def _note_source_files(notes_dir: Path) -> dict[str, str]:
    """``{"device_notes/<name>": text}`` for the device note files in ``notes_dir``."""
    root = Path(notes_dir)
    if not root.is_dir():
        return {}
    return {
        f"{NOTES_FOLDER}/{path.name}": path.read_text(encoding="utf-8-sig")
        for path in _note_files(root)
    }


def _note_chunks(files: dict[str, str]) -> list[KnowledgeChunk]:
    prefix = f"{NOTES_FOLDER}/"
    chunks: list[KnowledgeChunk] = []
    for key in sorted(k for k in files if k.startswith(prefix) and "/" not in k[len(prefix) :]):
        text = files[key].strip()
        if not text:
            continue
        chunks.extend(
            chunk_markdown(
                text,
                key,
                language=_language_from_name(key[len(prefix) :]),
                kind="device_note",
            )
        )
    return chunks


def device_note_chunks(notes_dir: Path) -> list[KnowledgeChunk]:
    """Chunk every device note (``*.md`` except README.md) by its headings.

    Notes describe several export formats per vendor under separate headings,
    so each format becomes its own chunk and a search returns only that part.
    """
    return _note_chunks(_note_source_files(notes_dir))


def collect_knowledge_sources(knowledge_dir: Path) -> dict[str, str]:
    """All Markdown sources that go into the pack: the knowledge folders and device notes.

    Keys are ``<folder>/<relative path>`` (``device_notes/<name>`` for notes). The
    ``eval`` folder and README.md files are left out.
    """
    root = Path(knowledge_dir)
    return {**_folder_source_files(root), **_note_source_files(root / NOTES_FOLDER)}


def _pack_path(notes_dir: Path, knowledge_dir: Path | None) -> Path | None:
    """The pack to read, or None when Markdown sources are present or there is no pack.

    Markdown sources win, so edits in a source checkout show without rebuilding the pack.
    """
    if knowledge_dir is None:
        return None
    notes = Path(notes_dir)
    if notes.is_dir() and _note_files(notes):
        return None
    root = Path(knowledge_dir)
    for folder, _kind in KNOWLEDGE_FOLDERS:
        if (root / folder).is_dir() and _markdown_files(root / folder):
            return None
    pack = root / PACK_FILENAME
    return pack if pack.is_file() else None


def _read_pack_or_empty(pack: Path) -> dict[str, str]:
    try:
        return read_pack(pack)
    except (OSError, KnowledgePackError) as exc:
        logger.warning("Knowledge pack %s not loaded: %s", pack, exc)
        return {}


def build_static_corpus(
    doc_dir: Path, notes_dir: Path, knowledge_dir: Path | None = None
) -> list[KnowledgeChunk]:
    """Schema, adapter, document, device-note and knowledge-folder chunks, in that order.

    Device notes and knowledge folders come from the Markdown files when they are
    present, otherwise from ``<knowledge_dir>/knowledge.hmetkb``. A damaged pack
    gives no chunks (logged).
    """
    pack = _pack_path(notes_dir, knowledge_dir)
    if pack is None:
        notes = device_note_chunks(notes_dir)
        folders = knowledge_folder_chunks(knowledge_dir)
    else:
        files = _read_pack_or_empty(pack)
        notes = _note_chunks(files)
        folders = _folder_chunks(files)
    return [
        *schema_field_chunks(),
        *adapter_mapping_chunks(),
        *document_chunks(doc_dir),
        *notes,
        *folders,
    ]


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def corpus_fingerprint(doc_dir: Path, notes_dir: Path, knowledge_dir: Path | None = None) -> str:
    """Hash of CHUNK_VERSION, the doc, note and knowledge-folder file bytes, and generated texts.

    Changes to the chunking code itself are not detected; bump CHUNK_VERSION.
    """
    digest = hashlib.sha256()
    digest.update(f"chunk_version={CHUNK_VERSION}\n".encode("utf-8"))
    docs = Path(doc_dir)
    for name in DEFAULT_DOC_NAMES:
        path = docs / name
        if path.is_file():
            digest.update(f"doc:{name}:{_sha256_file(path)}\n".encode("utf-8"))
    pack = _pack_path(notes_dir, knowledge_dir)
    if pack is not None:
        digest.update(f"pack:{_sha256_file(pack)}\n".encode("utf-8"))
    notes = Path(notes_dir)
    if pack is None and notes.is_dir():
        for path in _note_files(notes):
            digest.update(f"note:{path.name}:{_sha256_file(path)}\n".encode("utf-8"))
    if pack is None and knowledge_dir is not None:
        root = Path(knowledge_dir)
        for folder, _kind in KNOWLEDGE_FOLDERS:
            base = root / folder
            if not base.is_dir():
                continue
            for path in _markdown_files(base):
                relative = path.relative_to(base).as_posix()
                digest.update(f"knowledge:{folder}/{relative}:{_sha256_file(path)}\n".encode("utf-8"))
    for chunk in (*schema_field_chunks(), *adapter_mapping_chunks()):
        digest.update(f"generated:{chunk.chunk_id}\n{chunk.text}\n".encode("utf-8"))
    return digest.hexdigest()


__all__ = [
    "DEFAULT_DOC_NAMES",
    "KNOWLEDGE_FOLDERS",
    "adapter_mapping_chunks",
    "NOTES_FOLDER",
    "build_static_corpus",
    "collect_knowledge_sources",
    "corpus_fingerprint",
    "device_note_chunks",
    "document_chunks",
    "knowledge_folder_chunks",
    "schema_field_chunks",
]
