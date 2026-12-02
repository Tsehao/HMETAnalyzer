"""Data model for the Add Photo AOI editing session (Phase 2).

Pure dataclasses and enums with JSON checkpoint serialization — no Qt, no
engine imports.  One photo group AOI is one edit session; each photo is an
independent reference draft with its own prompt points, candidate mask,
confirmed mask, revision counter, and processing state.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import (
    Any,
    Optional,
)

import numpy as np
from PySide6.QtCore import QCoreApplication

# Decode caps shared by the service and the UI (explicit, explainable limits —
# oversized images fail with a clear reason instead of silent downsampling).
PHOTO_MAX_IMAGE_SIDE_PX = 12_000
PHOTO_MAX_IMAGE_PIXELS = 48_000_000
PHOTO_CHECKPOINT_VERSION = 1
# Turns photo YOLO matching on or off in the Photo window. Saving an AOI does not
# train anything; the AOI page offers training when mapping needs a model.
PHOTO_YOLO_AVAILABLE = True


class PhotoMatchMode(str, Enum):
    """§5.4: exactly two matching modes exist for a photo AOI."""

    EXISTING_REFERENCE = "EXISTING_REFERENCE"
    YOLO_MODEL = "YOLO_MODEL"


class PhotoSessionState(str, Enum):
    DEFINING = "DEFINING"
    EDITING = "EDITING"
    ALL_CONFIRMED = "ALL_CONFIRMED"
    SAVING = "SAVING"
    SAVED = "SAVED"


class PhotoReferenceState(str, Enum):
    UNEDITED = "UNEDITED"
    DIRTY = "DIRTY"
    SEGMENTING = "SEGMENTING"
    CANDIDATE = "CANDIDATE"
    VALIDATING = "VALIDATING"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"


@dataclass
class PhotoPoint:
    x_px: float
    y_px: float
    label: int = 1  # SAM convention: 1 positive, 0 negative.


@dataclass
class PhotoCandidate:
    """An unconfirmed SAM segmentation result for one reference draft."""

    mask_rle: str
    mask_width: int
    mask_height: int
    area: int
    bbox: Optional[tuple[int, int, int, int]] = None
    centroid: Optional[tuple[float, float]] = None
    model_name: str = "SAM2"
    model_version: str = ""
    checkpoint: str = ""
    backend: str = ""
    created_revision: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "mask_rle": self.mask_rle,
            "mask_width": self.mask_width,
            "mask_height": self.mask_height,
            "area": self.area,
            "bbox": list(self.bbox) if self.bbox else None,
            "centroid": list(self.centroid) if self.centroid else None,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "checkpoint": self.checkpoint,
            "backend": self.backend,
            "created_revision": self.created_revision,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "PhotoCandidate":
        return cls(
            mask_rle=str(data["mask_rle"]),
            mask_width=int(data["mask_width"]),
            mask_height=int(data["mask_height"]),
            area=int(data["area"]),
            bbox=tuple(int(v) for v in data["bbox"]) if data.get("bbox") else None,
            centroid=tuple(float(v) for v in data["centroid"]) if data.get("centroid") else None,
            model_name=str(data.get("model_name", "SAM2")),
            model_version=str(data.get("model_version", "")),
            checkpoint=str(data.get("checkpoint", "")),
            backend=str(data.get("backend", "")),
            created_revision=int(data.get("created_revision", 0)),
        )


@dataclass
class PhotoReferenceDraft:
    reference_draft_id: str
    original_file_name: str
    source_path: str
    source_sha256: str
    width_px: int
    height_px: int
    points: list[PhotoPoint] = field(default_factory=list)
    candidate: Optional[PhotoCandidate] = None
    confirmed_mask_rle: Optional[str] = None
    # (x, y, SAM point label), with labels 1=positive and 0=negative.
    confirmed_points: tuple[tuple[float, float, int], ...] = ()
    confirmed_model: str = ""
    revision: int = 0
    state: PhotoReferenceState = PhotoReferenceState.UNEDITED
    error: Optional[str] = None
    # Transient marker set only when recovery rejects a purported confirmed
    # mask.  It is intentionally not serialized; restore revalidates the mask.
    recovered_confirmed_mask_invalid: bool = field(default=False, repr=False, compare=False)
    # Runtime-only decoded pixels; never serialized into checkpoints (photos
    # are re-read from their source path and re-verified by sha256 on load).
    image: Optional[np.ndarray] = field(default=None, repr=False, compare=False)

    def to_json(self) -> dict[str, Any]:
        return {
            "reference_draft_id": self.reference_draft_id,
            "original_file_name": self.original_file_name,
            "source_path": self.source_path,
            "source_sha256": self.source_sha256,
            "width_px": self.width_px,
            "height_px": self.height_px,
            "points": [
                {"x_px": float(p.x_px), "y_px": float(p.y_px), "label": int(p.label)}
                for p in self.points
            ],
            "candidate": self.candidate.to_json() if self.candidate else None,
            "confirmed_mask_rle": self.confirmed_mask_rle,
            "confirmed_points": [list(p) for p in self.confirmed_points],
            "confirmed_model": self.confirmed_model,
            "revision": self.revision,
            "state": self.state.value,
            "error": self.error,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "PhotoReferenceDraft":
        return cls(
            reference_draft_id=str(data["reference_draft_id"]),
            original_file_name=str(data["original_file_name"]),
            source_path=str(data["source_path"]),
            source_sha256=str(data["source_sha256"]),
            width_px=int(data["width_px"]),
            height_px=int(data["height_px"]),
            points=[
                PhotoPoint(x_px=float(p["x_px"]), y_px=float(p["y_px"]), label=int(p.get("label", 1)))
                for p in data.get("points", [])
            ],
            candidate=PhotoCandidate.from_json(data["candidate"]) if data.get("candidate") else None,
            confirmed_mask_rle=data.get("confirmed_mask_rle"),
            confirmed_points=tuple(
                (
                    float(item[0]),
                    float(item[1]),
                    int(item[2]) if len(item) > 2 else 1,
                )
                for item in data.get("confirmed_points", [])
                if len(item) >= 2
            ),
            confirmed_model=str(data.get("confirmed_model", "")),
            revision=int(data.get("revision", 0)),
            state=PhotoReferenceState(data.get("state", PhotoReferenceState.UNEDITED.value)),
            error=data.get("error"),
        )


@dataclass
class PhotoEditSession:
    draft_id: str
    project_id: str
    analysis_source_id: str
    scope_mode: str
    recording_ids: tuple[str, ...]
    canonical_recording_id: str
    name: str
    description: str = ""
    color_hex: str = "#3B82F6"
    photos: list[PhotoReferenceDraft] = field(default_factory=list)
    active_reference_id: Optional[str] = None
    state: PhotoSessionState = PhotoSessionState.DEFINING
    match_mode: Optional[PhotoMatchMode] = None
    # For EXISTING_REFERENCE mode with >1 confirmed photo: the single photo
    # whose mask actually feeds matching (§5.4 “必须指定唯一生效图片”).
    primary_reference_id: Optional[str] = None
    created_utc: str = ""
    updated_utc: str = ""

    def photo(self, reference_id: str) -> Optional[PhotoReferenceDraft]:
        return next(
            (item for item in self.photos if item.reference_draft_id == reference_id), None
        )

    def confirmed_count(self) -> int:
        return sum(1 for item in self.photos if item.state == PhotoReferenceState.CONFIRMED)

    def all_confirmed(self) -> bool:
        return bool(self.photos) and all(
            item.state == PhotoReferenceState.CONFIRMED for item in self.photos
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "checkpoint_version": PHOTO_CHECKPOINT_VERSION,
            "draft_id": self.draft_id,
            "project_id": self.project_id,
            "analysis_source_id": self.analysis_source_id,
            "scope_mode": self.scope_mode,
            "recording_ids": list(self.recording_ids),
            "canonical_recording_id": self.canonical_recording_id,
            "name": self.name,
            "description": self.description,
            "color_hex": self.color_hex,
            "photos": [photo.to_json() for photo in self.photos],
            "active_reference_id": self.active_reference_id,
            "state": self.state.value,
            "match_mode": self.match_mode.value if self.match_mode else None,
            "primary_reference_id": self.primary_reference_id,
            "created_utc": self.created_utc,
            "updated_utc": self.updated_utc,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "PhotoEditSession":
        if int(data.get("checkpoint_version", 0)) != PHOTO_CHECKPOINT_VERSION:
            raise ValueError(QCoreApplication.translate("PhotoMatchMode", "Unsupported photo AOI checkpoint version."))
        return cls(
            draft_id=str(data["draft_id"]),
            project_id=str(data["project_id"]),
            analysis_source_id=str(data.get("analysis_source_id", "original_scene")),
            scope_mode=str(data.get("scope_mode", "ALL")),
            recording_ids=tuple(str(item) for item in data.get("recording_ids", ())),
            canonical_recording_id=str(data.get("canonical_recording_id", "")),
            name=str(data["name"]),
            description=str(data.get("description", "")),
            color_hex=str(data.get("color_hex", "#3B82F6")),
            photos=[PhotoReferenceDraft.from_json(item) for item in data.get("photos", [])],
            active_reference_id=data.get("active_reference_id"),
            state=PhotoSessionState(data.get("state", PhotoSessionState.DEFINING.value)),
            match_mode=PhotoMatchMode(data["match_mode"]) if data.get("match_mode") else None,
            primary_reference_id=data.get("primary_reference_id"),
            created_utc=str(data.get("created_utc", "")),
            updated_utc=str(data.get("updated_utc", "")),
        )


def new_reference_draft_id() -> str:
    return f"photo_ref_{uuid.uuid4().hex[:8].upper()}"


def new_draft_id() -> str:
    return f"photo_draft_{uuid.uuid4().hex[:8].upper()}"


def save_checkpoint(session: PhotoEditSession, directory: str | Path) -> Path:
    """Atomically write the session checkpoint (tmp file + fsync + replace)."""
    return save_checkpoint_payload(session.to_json(), directory)


def save_checkpoint_payload(payload: dict[str, Any], directory: str | Path) -> Path:
    """Atomically write an already captured checkpoint snapshot.

    Controllers can capture the small metadata snapshot on the UI thread and
    serialize/fsync it in a worker, keeping file I/O away from interaction.
    """
    draft_id = payload.get("draft_id")
    if not isinstance(draft_id, str) or re.fullmatch(r"photo_draft_[A-Fa-f0-9]{8}", draft_id) is None:
        raise ValueError(QCoreApplication.translate("PhotoMatchMode", "Invalid photo AOI draft ID."))
    target_dir = Path(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    root = target_dir.resolve()
    path = root / f"{draft_id}.json"
    if path.resolve().parent != root:
        raise ValueError(QCoreApplication.translate("PhotoMatchMode", "Photo AOI checkpoint path escapes its draft directory."))
    tmp_path = root / f".{draft_id}.{uuid.uuid4().hex}.json.tmp"
    serialized = json.dumps(payload, indent=2, ensure_ascii=False)
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        # Windows can temporarily refuse replacement while a recovery scan
        # or another short-lived reader has the old checkpoint open. Retry
        # only that sharing/access failure for a bounded period; if it remains
        # blocked, propagate the error so the UI keeps the prior snapshot and
        # lets the user retry explicitly.
        for attempt in range(5):
            try:
                os.replace(tmp_path, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.025 * (attempt + 1))
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def load_checkpoint(path: str | Path) -> PhotoEditSession:
    with open(path, "r", encoding="utf-8") as handle:
        session = PhotoEditSession.from_json(json.load(handle))
    if re.fullmatch(r"photo_draft_[A-Fa-f0-9]{8}", session.draft_id) is None:
        raise ValueError(QCoreApplication.translate("PhotoMatchMode", "Invalid photo AOI draft ID in checkpoint."))
    if Path(path).stem != session.draft_id:
        raise ValueError(QCoreApplication.translate("PhotoMatchMode", "Photo AOI checkpoint filename does not match its draft ID."))
    return session


def list_checkpoints(directory: str | Path) -> list[Path]:
    root = Path(directory)
    if not root.is_dir():
        return []
    return sorted(
        (item for item in root.glob("photo_draft_*.json") if item.is_file()),
        key=lambda item: item.stat().st_mtime,
    )


def delete_checkpoint(path: str | Path) -> None:
    Path(path).unlink(missing_ok=True)


def default_match_mode(confirmed_count: int) -> PhotoMatchMode:
    """Mode of a session that has not chosen one: photo-trained YOLO when the photos allow it."""
    if match_mode_rules(confirmed_count)["allow_yolo_training"]:
        return PhotoMatchMode.YOLO_MODEL
    return PhotoMatchMode.EXISTING_REFERENCE


def match_mode_rules(confirmed_count: int) -> dict[str, Any]:
    """§5.4 selection rules for the confirmed-photo count (no count gating)."""
    return {
        "confirmed_count": int(confirmed_count),
        "allow_existing_reference": True,
        "existing_requires_primary": confirmed_count > 1,
        "allow_yolo_training": PHOTO_YOLO_AVAILABLE and confirmed_count >= 2,
        # A single photo keeps the original single-reference strategy; this
        # iteration does not extend training to one image.
        "allow_yolo_single_photo": False,
    }
