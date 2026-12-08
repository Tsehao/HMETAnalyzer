"""Local LLM model catalogue, hardware-based recommendation and asset mapping.

The catalogue file ``assets/LLM_MODEL_CATALOG.json`` lists the GGUF chat and
embedding models that the app may offer for local use. This module reads and
validates that file, turns each entry into a ``ModelAssetEntry`` so the existing
model download queue can fetch it, and recommends a model tier from the
hardware the caller reports. It is headless: it does not probe hardware itself
and does not start any model.

Recommendation is a pure function. The caller supplies ``LlmHardware`` values
(CUDA availability, VRAM, RAM and free disk) so that tests can cover every case.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from headgaze_v01.application.asset_paths import software_root
from headgaze_v01.application.model_asset_import_service import ModelAssetEntry

__all__ = [
    "DEFAULT_LLM_VRAM_CAP_MIB",
    "LLM_SOURCES",
    "LLM_TIERS",
    "LLM_VRAM_CAP_MAX_RATIO",
    "LlmHardware",
    "LlmModelEntry",
    "LlmRecommendation",
    "choose_llm_source",
    "effective_llm_source",
    "effective_vram_cap_mib",
    "load_llm_catalog",
    "llm_asset_entry",
    "recommend_llm",
]

logger = logging.getLogger(__name__)

LLM_SOURCES: tuple[str, ...] = ("huggingface", "modelscope")
LLM_TIERS: tuple[str, ...] = ("light", "standard", "advanced")
DEFAULT_LLM_VRAM_CAP_MIB = 3072
LLM_VRAM_CAP_MAX_RATIO = 0.30

_CATALOG_SCHEMA = "hmet-llm-catalog/1"
_CATALOG_FILE = "LLM_MODEL_CATALOG.json"
_ROLES: tuple[str, ...] = ("chat", "embedding")
_KEY_PATTERN = re.compile(r"^[a-z0-9_]+$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
# A card with less VRAM than this is reported as 6 GB, so its VRAM is treated as usable.
_MIN_VRAM_FOR_CAP_MIB = 5800
_LIGHT_CEILING_MIB = 7600
_ADVANCED_FLOOR_MIB = 15500
_ADVANCED_CAP_FLOOR_MIB = 6000
_NOT_RECOMMENDED_RAM_GIB = 11.0
_LOW_RAM_WARNING_GIB = 15.0
_DISK_MARGIN_BYTES = 1024 ** 3


@dataclass(frozen=True)
class LlmModelEntry:
    """One catalogue entry. ``urls`` holds the resolved (source, https URL) pairs."""

    key: str
    role: str  # "chat" | "embedding"
    family: str
    display_name: str
    params_b: float
    quant: str
    repo: str
    file: str
    size_bytes: int
    sha256: str
    license: str
    license_url: str
    tool_calls: bool
    context_tokens: int
    vram_full_mib: int
    tiers: tuple[str, ...]
    recommended_for: str | None
    urls: tuple[tuple[str, str], ...] = ()

    def download_url(self, source: str) -> str:
        """Return the download URL for *source*. Raises ValueError for an unknown source."""
        if source not in LLM_SOURCES:
            raise ValueError(f"Unknown LLM model source: {source!r}")
        for url_source, url in self.urls:
            if url_source == source:
                return url
        raise ValueError(f"No download URL for source {source!r} in model {self.key!r}")

    @property
    def available_sources(self) -> tuple[str, ...]:
        """Sources this model can be downloaded from, in catalogue order."""
        return tuple(url_source for url_source, _ in self.urls)


@dataclass(frozen=True)
class LlmHardware:
    """Hardware facts the caller reports. Unknown values are None."""

    cuda_available: bool
    vram_total_mib: int | None
    ram_total_gib: float | None
    free_disk_bytes: int | None


@dataclass(frozen=True)
class LlmRecommendation:
    """Recommended tier and models for the reported hardware."""

    tier: str  # "light" | "standard" | "advanced" | "not_recommended"
    chat_model_key: str | None
    embedding_model_key: str | None
    vram_cap_mib: int
    placement: str  # "cpu" | "gpu_partial" | "gpu_full"
    reasons: tuple[str, ...]


def _require_str(raw: Mapping[str, object], name: str) -> str:
    value = raw.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"field '{name}' must be a non-empty string")
    return value


def _require_int(raw: Mapping[str, object], name: str, minimum: int = 0) -> int:
    value = raw.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"field '{name}' must be an integer")
    if value < minimum:
        raise ValueError(f"field '{name}' must be >= {minimum}")
    return value


def _require_https(url: str, label: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"{label} must be an https URL: {url!r}")


def _parse_entry(raw: object, sources: Mapping[str, str]) -> LlmModelEntry:
    """Validate one raw catalogue object. Raises ValueError with the reason."""
    if not isinstance(raw, dict):
        raise ValueError("entry is not an object")
    key = _require_str(raw, "key")
    if not _KEY_PATTERN.match(key):
        raise ValueError(f"key {key!r} must match ^[a-z0-9_]+$")
    role = _require_str(raw, "role")
    if role not in _ROLES:
        raise ValueError(f"role {role!r} is not one of {_ROLES}")
    sha256 = _require_str(raw, "sha256")
    if not _SHA256_PATTERN.match(sha256):
        raise ValueError("sha256 must be 64 lowercase hex characters")
    size_bytes = _require_int(raw, "size_bytes", minimum=1)
    tiers_raw = raw.get("tiers")
    if not isinstance(tiers_raw, list) or not tiers_raw:
        raise ValueError("field 'tiers' must be a non-empty list")
    for tier in tiers_raw:
        if tier not in LLM_TIERS:
            raise ValueError(f"tier {tier!r} is not one of {LLM_TIERS}")
    recommended = raw.get("recommended_for")
    if recommended is not None and recommended not in LLM_TIERS:
        raise ValueError(f"recommended_for {recommended!r} is not a tier or null")
    repo = _require_str(raw, "repo")
    file_name = _require_str(raw, "file")
    license_url = _require_str(raw, "license_url")
    _require_https(license_url, "license_url")

    sources_raw = raw.get("sources", list(LLM_SOURCES))
    if not isinstance(sources_raw, list) or not sources_raw:
        raise ValueError("field 'sources' must be a non-empty list when present")
    for source_name in sources_raw:
        if source_name not in LLM_SOURCES:
            raise ValueError(f"source {source_name!r} is not one of {LLM_SOURCES}")
    listed = [source for source in LLM_SOURCES if source in sources_raw]

    urls: list[tuple[str, str]] = []
    for source in listed:
        template = sources.get(source)
        if not isinstance(template, str):
            raise ValueError(f"source template for {source!r} is missing")
        try:
            url = template.format(repo=repo, file=file_name)
        except (KeyError, IndexError, ValueError) as error:
            raise ValueError(f"source template for {source!r} is invalid: {error}") from error
        _require_https(url, f"{source} URL")
        urls.append((source, url))

    params = raw.get("params_b")
    if isinstance(params, bool) or not isinstance(params, (int, float)):
        raise ValueError("field 'params_b' must be a number")
    tool_calls = raw.get("tool_calls")
    if not isinstance(tool_calls, bool):
        raise ValueError("field 'tool_calls' must be a boolean")

    return LlmModelEntry(
        key=key,
        role=role,
        family=_require_str(raw, "family"),
        display_name=_require_str(raw, "display_name"),
        params_b=float(params),
        quant=_require_str(raw, "quant"),
        repo=repo,
        file=file_name,
        size_bytes=size_bytes,
        sha256=sha256,
        license=_require_str(raw, "license"),
        license_url=license_url,
        tool_calls=tool_calls,
        context_tokens=_require_int(raw, "context_tokens"),
        vram_full_mib=_require_int(raw, "vram_full_mib"),
        tiers=tuple(tiers_raw),
        recommended_for=recommended,
        urls=tuple(urls),
    )


def load_llm_catalog(path: Path | None = None) -> tuple[LlmModelEntry, ...]:
    """Load and validate the catalogue. Never raises.

    Invalid entries are skipped with a warning. A missing, unreadable or
    wrong-schema file gives an empty tuple.
    """
    catalog_path = Path(path) if path is not None else software_root() / "assets" / _CATALOG_FILE
    try:
        data = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        logger.warning("LLM catalogue unavailable at %s: %s", catalog_path, error)
        return ()
    if not isinstance(data, dict) or data.get("schema_version") != _CATALOG_SCHEMA:
        logger.warning("LLM catalogue %s has an unsupported schema", catalog_path)
        return ()
    sources = data.get("sources")
    models = data.get("models")
    if not isinstance(sources, dict) or not isinstance(models, list):
        logger.warning("LLM catalogue %s is missing 'sources' or 'models'", catalog_path)
        return ()

    entries: list[LlmModelEntry] = []
    seen_keys: set[str] = set()
    for index, raw in enumerate(models):
        try:
            entry = _parse_entry(raw, sources)
        except ValueError as error:
            label = raw.get("key", index) if isinstance(raw, dict) else index
            logger.warning("Skipping LLM catalogue entry %r: %s", label, error)
            continue
        if entry.key in seen_keys:
            logger.warning("Skipping LLM catalogue entry %r: duplicate key", entry.key)
            continue
        seen_keys.add(entry.key)
        entries.append(entry)
    return tuple(entries)


def effective_llm_source(entry: LlmModelEntry, source: str) -> str:
    """The source a download really uses: *source* when the entry has it, else its first source."""
    available = entry.available_sources
    return source if source in available else available[0]


def llm_asset_entry(entry: LlmModelEntry, source: str) -> ModelAssetEntry:
    """Map a catalogue entry to the model-asset shape used by the download queue.

    A source the entry does not have falls back to its first available source.
    """
    effective = effective_llm_source(entry, source)
    if effective == "modelscope":
        upstream_repo_url = f"https://modelscope.cn/models/{entry.repo}"
    else:
        upstream_repo_url = f"https://huggingface.co/{entry.repo}"
    return ModelAssetEntry(
        asset_key=f"llm:{entry.key}",
        manifest_name=entry.file,
        relative_path=f"llm/models/{entry.file}",
        component=entry.display_name,
        size_bytes=entry.size_bytes,
        sha256=entry.sha256,
        license=entry.license,
        download_url=entry.download_url(effective),
        default_root="assets",
        upstream_repo_url=upstream_repo_url,
        commercial_use_allowed=True,
        redistribution_allowed=True,
        license_summary=entry.license,
        license_links=((entry.license, entry.license_url),),
        optional=True,
        downloadable=True,
    )


def effective_vram_cap_mib(
    vram_total_mib: int | None,
    cap_mib: int = DEFAULT_LLM_VRAM_CAP_MIB,
) -> int:
    """Return the VRAM budget for a local model, in MiB. 0 means CPU only."""
    if vram_total_mib is None or vram_total_mib < _MIN_VRAM_FOR_CAP_MIB:
        return 0
    return max(0, min(int(cap_mib), int(vram_total_mib * LLM_VRAM_CAP_MAX_RATIO)))


def _pick_chat(catalog: Sequence[LlmModelEntry], tier: str) -> LlmModelEntry | None:
    chats = [entry for entry in catalog if entry.role == "chat"]
    for entry in chats:
        if entry.recommended_for == tier:
            return entry
    for entry in chats:
        if tier in entry.tiers:
            return entry
    return None


def _pick_embedding(catalog: Sequence[LlmModelEntry]) -> LlmModelEntry | None:
    for entry in catalog:
        if entry.role == "embedding":
            return entry
    return None


def recommend_llm(
    hw: LlmHardware,
    catalog: Sequence[LlmModelEntry],
    *,
    cap_mib: int = DEFAULT_LLM_VRAM_CAP_MIB,
) -> LlmRecommendation:
    """Recommend a tier and models for *hw*. Pure; never raises on missing values."""
    if hw.ram_total_gib is not None and hw.ram_total_gib < _NOT_RECOMMENDED_RAM_GIB:
        return LlmRecommendation(
            tier="not_recommended",
            chat_model_key=None,
            embedding_model_key=None,
            vram_cap_mib=0,
            placement="cpu",
            reasons=("low_ram",),
        )

    cap = effective_vram_cap_mib(
        hw.vram_total_mib if hw.cuda_available else None,
        cap_mib,
    )
    vram = hw.vram_total_mib
    if not hw.cuda_available or vram is None or vram < _LIGHT_CEILING_MIB:
        tier = "light"
    elif vram >= _ADVANCED_FLOOR_MIB and cap >= _ADVANCED_CAP_FLOOR_MIB:
        tier = "advanced"
    else:
        tier = "standard"

    chat = _pick_chat(catalog, tier)
    embedding = _pick_embedding(catalog)

    reasons: list[str] = []
    if cap == 0:
        reasons.append("no_gpu")
    if tier == "light" and hw.ram_total_gib is not None and hw.ram_total_gib < _LOW_RAM_WARNING_GIB:
        reasons.append("ram_below_16gb")
    if hw.free_disk_bytes is not None:
        needed = sum(
            entry.size_bytes for entry in (chat, embedding) if entry is not None
        ) + _DISK_MARGIN_BYTES
        if hw.free_disk_bytes < needed:
            reasons.append("low_disk")

    if cap == 0 or chat is None:
        placement = "cpu"
    elif chat.vram_full_mib <= cap:
        placement = "gpu_full"
    else:
        placement = "gpu_partial"

    return LlmRecommendation(
        tier=tier,
        chat_model_key=chat.key if chat is not None else None,
        embedding_model_key=embedding.key if embedding is not None else None,
        vram_cap_mib=cap,
        placement=placement,
        reasons=tuple(reasons),
    )


def choose_llm_source(reachable: Mapping[str, bool]) -> str:
    """Pick the download source. HuggingFace wins when reachable, then ModelScope."""
    if reachable.get("huggingface"):
        return "huggingface"
    if reachable.get("modelscope"):
        return "modelscope"
    return "huggingface"
