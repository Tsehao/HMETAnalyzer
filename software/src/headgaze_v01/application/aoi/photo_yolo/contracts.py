"""Constants and persisted models for photo-trained YOLO (no torch, no ultralytics)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

METHOD_VERSION = "photo-yolo-1"
SUPPORTED_ULTRALYTICS = "8.4.193"
BASE_WEIGHTS_SHA256 = "361fbfabab285c3237700b6bb91d7ecfa602cd945fffda8dbe1242829b71e73f"
IMAGE_SIZE = 640
EPOCHS = 100
BATCH = 8
SEED = 0

# YOLO-seg state values for one AOI in one photo.  Nothing is ever ABSENT.
UNKNOWN, ABSENT, COMPLETE = -1, 0, 1

REVISION_ID_PATTERN = r"^pym_[0-9a-f]{12}$"
SHA256_PATTERN = r"^[0-9a-f]{64}$"

PhotoModelState = Literal["NONE", "UNTRAINED", "STALE", "NEEDS_REVIEW", "READY"]
PhotoModelAoiState = Literal["READY", "NEEDS_REVIEW", "STALE", "UNTRAINED"]


class TrainingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    image_size: int = Field(default=IMAGE_SIZE, gt=0)
    epochs: int = Field(default=EPOCHS, ge=1)
    batch: int = Field(default=BATCH, ge=1)
    seed: int = Field(default=SEED, ge=0)


class PhotoModelClass(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    class_id: int = Field(ge=0)
    aoi_id: str = Field(min_length=1)
    aoi_name: str
    content_sha256: str = Field(pattern=SHA256_PATTERN)
    photo_count: int = Field(ge=1)


class PhotoModelManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    revision_id: str = Field(pattern=REVISION_ID_PATTERN)
    method_version: str
    project_id: str = Field(min_length=1)
    created_at_utc: str
    base_weights_sha256: str = Field(pattern=SHA256_PATTERN)
    ultralytics_version: str
    settings: TrainingSettings
    classes: tuple[PhotoModelClass, ...]
    disjoint_pairs: tuple[tuple[str, str], ...] = ()
    image_count: int = Field(ge=1)
    train_seconds: float = Field(ge=0)
    device: str
    weights_sha256: str = Field(pattern=SHA256_PATTERN)

    @model_validator(mode="after")
    def validate_classes_and_pairs(self) -> "PhotoModelManifest":
        if not self.classes:
            raise ValueError("A photo model must contain at least one class.")
        if [item.class_id for item in self.classes] != list(range(len(self.classes))):
            raise ValueError("Photo model class ids must be 0..n-1 in order.")
        aoi_ids = [item.aoi_id for item in self.classes]
        if len(set(aoi_ids)) != len(aoi_ids):
            raise ValueError("Photo model AOI ids must be unique.")
        known = set(aoi_ids)
        for first, second in self.disjoint_pairs:
            if not first < second or first not in known or second not in known:
                raise ValueError("Disjoint pairs must be two known, different AOI ids, sorted.")
        return self


class PhotoModelAoiStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    aoi_id: str
    name: str
    photo_count: int = Field(ge=0)
    state: PhotoModelAoiState


class PhotoModelStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    state: PhotoModelState
    aois: tuple[PhotoModelAoiStatus, ...] = ()
    active_revision_id: str | None = None
    pending_revision_id: str | None = None
    photo_count: int = Field(ge=0)
    estimated_seconds_min: int = Field(ge=0)
    estimated_seconds_max: int = Field(ge=0)


class PhotoModelRef(BaseModel):
    """The READY part of the active model, bound to one revision for a mapping plan."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision_id: str = Field(pattern=REVISION_ID_PATTERN)
    weights_sha256: str = Field(pattern=SHA256_PATTERN)
    method_version: str
    class_ids: dict[str, int]
