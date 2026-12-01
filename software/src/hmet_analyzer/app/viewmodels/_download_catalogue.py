"""Card text and pure helpers for the batch download dialog.

The dialog lists the same 19 downloadable items as Settings: 10 model
checkpoints and 9 third-party libraries.  Card names and usage lines are short
English labels (translated at runtime in context ``SettingsViewModel``); licence
summaries and link labels come from Core rows and go through ``translate_core``.
XMem is not downloadable and never appears here.

This module imports no Core package, so it stays inside the UI layer rules.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable, Mapping

from PySide6.QtCore import QCoreApplication, QT_TRANSLATE_NOOP

CONTEXT = "SettingsViewModel"
PYTORCH_KEY = "third_party:pytorch"

# item key -> (short name, usage).  A ``None`` name means "use the entry's own
# name" (PyTorch: the build differs per computer).
CARDS: dict[str, tuple[str | None, str]] = {
    "assets:checkpoints/aoi_mapping_v3/dinov2/dinov2_vitb14_pretrain.pth": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "DINOv2 ViT-B/14"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "AOI feature extraction"),
    ),
    "assets:checkpoints/aoi_mapping_v3/sam2/sam2.1_hiera_tiny.pt": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "SAM 2.1 Hiera Tiny"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "AOI segmentation"),
    ),
    "assets:checkpoints/aoi_mapping_v3/yolo/yolo26n-seg.pt": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "YOLO26n-seg"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "AOI instance segmentation"),
    ),
    "assets:checkpoints/aoi_semantic/bdd100k_yolo26s/best.pt": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "BDD100K YOLO26s"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Driving scene detection"),
    ),
    "assets:checkpoints/lightglue/torch_hub/checkpoints/superpoint_lightglue_v0-1_arxiv.pth": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "LightGlue matcher weights"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Feature matching"),
    ),
    "assets:checkpoints/lightglue/torch_hub/checkpoints/superpoint_v1.pth": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "SuperPoint"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Feature point extraction"),
    ),
    "assets:checkpoints/trackers/cutie/cutie-base-mega.pth": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "Cutie Base"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Video object tracking"),
    ),
    "assets:checkpoints/trackers/cutie/cutie-small-mega.pth": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "Cutie Small"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Lightweight video tracking"),
    ),
    "sync_mapping:mast3r/MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "MASt3R ViT-Large"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Video sync"),
    ),
    "sync_mapping:co-tracker/checkpoints/scaled_offline.pth": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "CoTracker3 weights"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Video sync point tracking"),
    ),
    "third_party:sam2": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "SAM 2 source"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "AOI segmentation"),
    ),
    "third_party:dinov2": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "DINOv2 source"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "AOI feature extraction"),
    ),
    "third_party:lightglue": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "LightGlue source"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Feature matching"),
    ),
    "third_party:cutie": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "Cutie source"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Video object tracking"),
    ),
    "third_party:mast3r": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "MASt3R source"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Video sync"),
    ),
    "third_party:co-tracker": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "CoTracker3 source"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Video sync point tracking"),
    ),
    "third_party:ultralytics": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "Ultralytics YOLO"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "YOLO runtime"),
    ),
    "third_party:ffmpeg": (
        QT_TRANSLATE_NOOP("SettingsViewModel", "FFmpeg 7.1.1"),
        QT_TRANSLATE_NOOP("SettingsViewModel", "Video decoding"),
    ),
    PYTORCH_KEY: (
        None,
        QT_TRANSLATE_NOOP("SettingsViewModel", "Deep-learning runtime"),
    ),
}

_METHOD_TEXT: dict[str, str] = {
    "model": QT_TRANSLATE_NOOP(
        "SettingsViewModel", "Official upstream HTTPS URL, checked by size and SHA-256."
    ),
    "source_archive": QT_TRANSLATE_NOOP(
        "SettingsViewModel",
        "Official GitHub archive at a pinned commit (no separate checksum).",
    ),
    "release_build": QT_TRANSLATE_NOOP(
        "SettingsViewModel",
        "Release package from the publisher's GitHub releases (no separate checksum).",
    ),
    "wheel": QT_TRANSLATE_NOOP(
        "SettingsViewModel", "Official PyTorch wheels checked by SHA-256."
    ),
}


_NON_COMMERCIAL = QT_TRANSLATE_NOOP("SettingsViewModel", "Non-commercial")
_NO_REDISTRIBUTION = QT_TRANSLATE_NOOP("SettingsViewModel", "No redistribution")
_ZERO_SIZE = QT_TRANSLATE_NOOP("SettingsViewModel", "0 MB")
_TOTAL_SIZE = QT_TRANSLATE_NOOP("SettingsViewModel", "Total {size}")
_UNKNOWN_ONE = QT_TRANSLATE_NOOP("SettingsViewModel", "{count} item of unknown size")
_UNKNOWN_MANY = QT_TRANSLATE_NOOP("SettingsViewModel", "{count} items of unknown size")
_AT_LEAST_SIZE = QT_TRANSLATE_NOOP("SettingsViewModel", "At least {size}, plus {unknown}")


def translate(text: str) -> str:
    """Translate a card, label or restriction string in context ``SettingsViewModel``."""
    return QCoreApplication.translate(CONTEXT, text)


def card_name(item_key: str, entry_name: str) -> str:
    """English card name; falls back to the entry's own name."""
    name, _ = CARDS.get(item_key, (None, ""))
    return name or entry_name


def card_usage(item_key: str) -> str:
    """English usage line for one card."""
    _, usage = CARDS.get(item_key, (None, ""))
    return usage


def method_key(group: str, delivery: str) -> str:
    """Which delivery method text applies to a batch item."""
    if group == "model":
        return "model"
    return str(delivery or "source_archive")


def method_text(group: str, delivery: str) -> str:
    """Translated method line for one item."""
    return translate(_METHOD_TEXT.get(method_key(group, delivery), _METHOD_TEXT["source_archive"]))


def restriction_labels(commercial_ok: bool, redistribution_ok: bool) -> list[str]:
    """English restriction labels from the two policy flags only."""
    labels: list[str] = []
    if not commercial_ok:
        labels.append(_NON_COMMERCIAL)
    if not redistribution_ok:
        labels.append(_NO_REDISTRIBUTION)
    return labels


def format_size(size_bytes: int) -> str:
    """``0 MB`` / ``330.3 MB`` / ``1.20 GB``."""
    size = int(size_bytes or 0)
    if size <= 0:
        return "0 MB"
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.2f} GB"
    return f"{size / 1024 ** 2:.1f} MB"


def terms_sha256(
    *,
    license_name: str,
    summary: str,
    commercial_ok: bool,
    redistribution_ok: bool,
    links: Iterable[tuple[str, str]],
) -> str:
    """SHA-256 of the canonical English licence terms (independent of UI language)."""
    payload = {
        "license": str(license_name),
        "summary": str(summary),
        "commercial_use_allowed": bool(commercial_ok),
        "redistribution_allowed": bool(redistribution_ok),
        "links": [[str(label), str(url)] for label, url in links],
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def strip_scheme(url: str) -> str:
    """Display form of a URL without ``https://``."""
    text = str(url or "")
    return text[len("https://"):] if text.startswith("https://") else text


def size_text(known_bytes: int, unknown_count: int) -> str:
    """Summary line for a selection with some sizes unknown.

    ``0 MB`` / ``2 items of unknown size`` / ``Total 1.20 GB`` /
    ``At least 1.20 GB, plus 2 items of unknown size``.
    """
    if known_bytes <= 0 and unknown_count <= 0:
        return translate(_ZERO_SIZE)
    if unknown_count <= 0:
        return translate(_TOTAL_SIZE).format(size=format_size(known_bytes))
    unknown_text = (
        translate(_UNKNOWN_ONE)
        if unknown_count == 1
        else translate(_UNKNOWN_MANY)
    ).format(count=unknown_count)
    if known_bytes <= 0:
        return unknown_text
    return translate(_AT_LEAST_SIZE).format(
        size=format_size(known_bytes), unknown=unknown_text
    )


def fingerprint_links(labels_and_urls: Iterable[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """``[{"label", "url"}]`` dicts to ``(label, url)`` tuples."""
    return [(str(item.get("label", "")), str(item.get("url", ""))) for item in labels_and_urls]
