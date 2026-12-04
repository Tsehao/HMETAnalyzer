"""Service managing project-level AOI Library and references."""

from __future__ import annotations

import json
import hashlib
import io
import os
import re
import shutil
import stat
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from functools import wraps
from typing import Any, ClassVar, Mapping, Optional, Sequence

import numpy as np
from PIL import Image

from headgaze_v01.application.aoi.models import (
    AoiDefinition,
    AoiModelReadiness,
    AoiPhotoAssetProvenance,
    AoiPhotoBackend,
    AoiPhotoReferenceSet,
    AoiRecordingOverride,
    AoiReference,
    AoiScopeMode,
    AoiVariant,
    ReferenceSourceType,
    SemanticAoiBinding,
)
from headgaze_v01.application.aoi.reference_resolution import (
    ResolvedAoiReference,
    normalize_legacy_aoi,
    resolve_reference,
    validate_variant_scopes,
)
from headgaze_v01.application.aoi.rle import decode_mask
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import (
    create_sibling_temp_path,
    ensure_path_budget,
)
from headgaze_v01.application.aoi.library_schema import (
    encode_aoi_library_envelope,
    read_aoi_library_file,
)
from headgaze_v01.application.analysis_source_service import compute_video_identity_key
from headgaze_v01.api.errors import ErrorCode, HeadGazeError


@dataclass(frozen=True)
class PhotoReferenceAssetPayload:
    """One normalized photo and its validated mask assets for a Library commit.

    The adapter supplies encoded, normalized RGB PNG bytes and derived mask / object
    assets.  The Library service owns their durable publication and provenance.
    """

    reference_draft_id: str
    source_image_bytes: bytes
    mask_rle: str
    asset_files: Mapping[str, bytes]
    raw_source_sha256: str
    width_px: int
    height_px: int
    original_file_name: str = ""


def _serialize_library_mutation(method):
    """Hold the service RLock over each complete read-modify-publish operation."""

    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._library_write_lock:
            return method(self, *args, **kwargs)

    return wrapped


class AoiLibraryService:
    _workspace_lock_registry_guard: ClassVar[threading.Lock] = threading.Lock()
    _workspace_lock_registry: ClassVar[dict[str, Any]] = {}

    def __init__(self, store: FilesystemStore) -> None:
        self._store = store
        ws_root = getattr(store, "workspace_root", None)
        if ws_root is not None and hasattr(ws_root, "resolve"):
            lock_key = os.path.normcase(str(ws_root.resolve()))
        else:
            lock_key = f"store_{id(store)}"
        with self._workspace_lock_registry_guard:
            self._library_write_lock = self._workspace_lock_registry.setdefault(
                lock_key, threading.RLock()
            )

    @staticmethod
    def _safe_path_component(value: str, label: str) -> str:
        component = str(value)
        reserved_name = component.rstrip(" .").split(".", 1)[0].upper()
        if (
            not component
            or component in {".", ".."}
            or component != component.rstrip(" .")
            or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in component)
            or reserved_name in {
                "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                *(f"COM{index}" for index in range(1, 10)),
                *(f"LPT{index}" for index in range(1, 10)),
            }
        ):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"{label} cannot be used as a filesystem path component.",
            )
        return component

    def _preflight_library_paths(
        self,
        project_id: str,
        *,
        aoi_id: str | None = None,
        reference_id: str | None = None,
        asset_names: Sequence[str] = (),
    ) -> None:
        valid_project_id = self._store._validated_project_id(project_id)
        project_dir = self._store.workspace_root / "projects" / valid_project_id
        library_dir = project_dir / "derived" / "aoi_library"
        library_file = library_dir / "library.json"
        paths = [project_dir, library_dir, library_file, library_dir / "library.json.tmp"]
        if aoi_id is not None:
            safe_aoi_id = self._safe_path_component(aoi_id, "AOI ID")
            aoi_dir = library_dir / safe_aoi_id
            paths.extend((aoi_dir, aoi_dir / "references"))
            if reference_id is not None:
                safe_reference_id = self._safe_path_component(
                    reference_id, "AOI reference ID"
                )
                reference_dir = aoi_dir / "references" / safe_reference_id
                paths.append(reference_dir)
                for asset_name in asset_names:
                    safe_asset_name = self._safe_path_component(
                        asset_name, "AOI reference asset name"
                    )
                    paths.append(reference_dir / safe_asset_name)
        ensure_path_budget(paths, operation="write AOI library artifacts")

    def _assert_photo_paths_contained(
        self, project_id: str, paths: Sequence[Path]
    ) -> None:
        """Reject AOI photo output paths that escape or cross a reparse point."""

        project_dir = self._store.project_path(project_id)
        workspace_root = self._store.workspace_root
        for path in paths:
            candidate = Path(os.path.abspath(path))
            try:
                candidate.relative_to(project_dir)
            except ValueError as error:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"AOI photo output path '{candidate}' escapes its project.",
                ) from error
            try:
                relative = candidate.relative_to(workspace_root)
            except ValueError as error:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"AOI photo output path '{candidate}' escapes the workspace.",
                ) from error
            current = workspace_root
            for part in relative.parts:
                current = current / part
                try:
                    info = current.lstat()
                except FileNotFoundError:
                    continue
                attributes = getattr(info, "st_file_attributes", 0)
                reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                if stat.S_ISLNK(info.st_mode) or attributes & reparse_flag:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"AOI photo output path '{candidate}' crosses a symlink or junction.",
                    )
            resolved = candidate.resolve(strict=False)
            try:
                resolved.relative_to(project_dir.resolve())
            except ValueError as error:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"AOI photo output path '{resolved}' escapes its project after resolution.",
                ) from error
            ensure_path_budget((candidate,), operation="write AOI photo assets")

    @staticmethod
    def _photo_png_facts(data: bytes, label: str) -> tuple[int, int, int]:
        if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, f"{label} must be a valid PNG asset.")
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        color_type = data[25]
        if width <= 0 or height <= 0:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, f"{label} has invalid dimensions.")
        return width, height, color_type

    @staticmethod
    def _decode_photo_png(data: bytes, label: str, expected_mode: str) -> np.ndarray:
        """Decode and fully validate an 8-bit PNG, with a bounded pixel count."""
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.format != "PNG" or image.mode != expected_mode:
                    raise ValueError(f"{label} must be PNG mode {expected_mode}.")
                width, height = image.size
                if width <= 0 or height <= 0 or width * height > 48_000_000:
                    raise ValueError(f"{label} dimensions are outside the supported bounds.")
                image.verify()
            with Image.open(io.BytesIO(data)) as image:
                image.load()
                return np.asarray(image).copy()
        except Exception as error:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"{label} is not a complete, decodable PNG: {error}.",
            ) from error

    @staticmethod
    def _photo_mask_area(mask_rle: str, width: int, height: int) -> int:
        if not isinstance(mask_rle, str) or ":" not in mask_rle:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Photo AOI mask RLE is malformed.")
        dimensions, counts_text = mask_rle.split(":", 1)
        try:
            rle_height, rle_width = (int(value.strip()) for value in dimensions.split(","))
            if rle_width != width or rle_height != height:
                raise ValueError("mask dimensions do not match source image")
            raw_counts = counts_text.split(",")
            if not raw_counts or any(not value.strip() for value in raw_counts):
                raise ValueError("empty run")
            counts = [int(value.strip()) for value in raw_counts]
        except (TypeError, ValueError) as error:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Photo AOI mask RLE is malformed: {error}.",
            ) from error
        if any(value < 0 for value in counts) or sum(counts) != width * height:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Photo AOI mask RLE runs do not exactly cover the source image.",
            )
        foreground_area = sum(counts[1::2])
        coverage = foreground_area / float(width * height)
        if foreground_area <= 0:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Photo AOI mask is empty.")
        if coverage >= 0.98:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Photo AOI mask covers almost the full image and cannot be saved as an object.",
            )
        return foreground_area

    def _photo_transaction_paths(
        self, project_id: str, operation_token: str
    ) -> tuple[Path, Path, Path]:
        project_dir = self._store.project_path(project_id)
        library_dir = project_dir / "derived" / "aoi_library"
        transaction_root = library_dir / ".photo_transactions"
        transaction_dir = transaction_root / operation_token
        paths = (library_dir, transaction_root, transaction_dir, library_dir / "library.json")
        self._assert_photo_paths_contained(project_id, paths)
        return library_dir, transaction_root, transaction_dir

    @staticmethod
    def _photo_file_hash(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def _write_photo_stage_file(
        self, project_id: str, transaction_dir: Path, path: Path, data: bytes
    ) -> None:
        """Atomically write one operation-owned file while retaining failed staging."""

        self._assert_photo_paths_contained(project_id, (transaction_dir, path))
        path.parent.mkdir(parents=True, exist_ok=True)
        self._assert_photo_paths_contained(project_id, (transaction_dir, path.parent, path))
        # Keep the sibling temp basename short so deep user workspaces still
        # fit the portable path budget enforced by FilesystemStore.
        tmp_path = path.with_name(f".{uuid.uuid4().hex[:12]}.tmp")
        self._assert_photo_paths_contained(project_id, (tmp_path,))
        ensure_path_budget((tmp_path,), operation="stage AOI photo asset")
        with open(tmp_path, "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        self._assert_photo_paths_contained(project_id, (tmp_path, path))
        os.replace(tmp_path, path)

    def _write_photo_manifest(
        self, project_id: str, transaction_dir: Path, payload: dict[str, Any]
    ) -> None:
        manifest = transaction_dir / "manifest.json"
        self._write_photo_stage_file(
            project_id,
            transaction_dir,
            manifest,
            json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"),
        )

    @staticmethod
    def _photo_reference_id(operation_token: str, draft_id: str) -> str:
        item_token = hashlib.sha256(str(draft_id).encode("utf-8")).hexdigest()[:10].upper()
        return f"REF_PHOTO_{operation_token}_{item_token}"

    def _photo_transaction_fingerprint(
        self,
        *,
        operation_id: str,
        name: str,
        description: str,
        color_hex: str,
        scope_mode: AoiScopeMode,
        recording_ids: Sequence[str],
        canonical_recording_id: str,
        analysis_source_id: str,
        analysis_source_kind: str,
        backend: AoiPhotoBackend,
        canonical_reference_draft_id: str,
        photo_facts: Sequence[dict[str, Any]],
    ) -> str:
        payload = {
            "operation_id": operation_id,
            "name": name,
            "description": description,
            "color_hex": color_hex,
            "scope_mode": scope_mode.value,
            "recording_ids": list(recording_ids),
            "canonical_recording_id": canonical_recording_id,
            "analysis_source_id": analysis_source_id,
            "analysis_source_kind": analysis_source_kind,
            "backend": backend.value,
            "canonical_reference_draft_id": canonical_reference_draft_id,
            "photos": [
                {
                    "reference_draft_id": item["reference_draft_id"],
                    "raw_source_sha256": item["raw_source_sha256"],
                    "normalized_source_sha256": item["normalized_source_sha256"],
                    "mask_sha256": item["mask_sha256"],
                    "object_sha256": item["object_sha256"],
                    "mask_rle": item["mask_rle"],
                    "width_px": item["width_px"],
                    "height_px": item["height_px"],
                    "original_file_name": item["original_file_name"],
                }
                for item in photo_facts
            ],
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def _verify_published_photo_reference(
        self,
        project_id: str,
        reference_dir: Path,
        photo_fact: dict[str, Any],
    ) -> None:
        expected = {
            "source.png": photo_fact["source_bytes"],
            **dict(photo_fact["asset_files"]),
        }
        self._assert_photo_paths_contained(
            project_id,
            tuple(reference_dir / name for name in expected),
        )
        for name, data in expected.items():
            path = reference_dir / name
            try:
                existing_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError as error:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_READABLE,
                    f"Previously staged AOI photo asset '{path}' cannot be read: {error}.",
                    recoverable=True,
                ) from error
            if existing_hash != self._photo_file_hash(data):
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Staged AOI photo asset '{path}' differs from the retry payload.",
                )

    def _existing_photo_commit(
        self,
        project_id: str,
        aois: Sequence[AoiDefinition],
        *,
        aoi_id: str,
        reference_set_id: str,
        fingerprint: str,
        photo_facts: Sequence[dict[str, Any]],
    ) -> AoiDefinition | None:
        existing = next((item for item in aois if item.aoi_id == aoi_id), None)
        if existing is None:
            return None
        reference_sets = [
            variant.photo_reference_set
            for variant in existing.variants
            if variant.photo_reference_set is not None
            and variant.photo_reference_set.reference_set_id == reference_set_id
        ]
        committed_fingerprints = {
            str(reference.metadata.get("photo_save_fingerprint", ""))
            for reference in existing.references
            if reference.reference_id in {
                reference_id
                for photo_set in reference_sets
                for reference_id in photo_set.reference_ids
            }
        }
        if len(reference_sets) == 1 and committed_fingerprints == {fingerprint}:
            project_dir = self._store.project_path(project_id)
            for fact in photo_facts:
                reference_dir = (
                    project_dir
                    / "derived"
                    / "aoi_library"
                    / aoi_id
                    / "references"
                    / fact["reference_id"]
                )
                self._verify_published_photo_reference(project_id, reference_dir, fact)
            return existing
        raise HeadGazeError(
            ErrorCode.INVALID_ARGUMENT,
            "This photo save operation ID was already used with different content.",
        )

    @_serialize_library_mutation
    def save_photo_aoi(
        self,
        *,
        project_id: str,
        operation_id: str,
        name: str,
        description: str,
        color_hex: str,
        scope_mode: AoiScopeMode,
        recording_ids: Sequence[str],
        canonical_recording_id: str,
        analysis_source_id: str,
        analysis_source_kind: str,
        backend: AoiPhotoBackend,
        canonical_reference_draft_id: str | None,
        photos: Sequence[PhotoReferenceAssetPayload],
    ) -> AoiDefinition:
        """Persist one complete photo AOI and its reference set atomically.

        Every asset is first written under a transaction-specific staging
        directory. Reference directories are then published before the single
        atomic library pointer update. Failed transactions retain their stage
        manifest and assets for retry/recovery; no prior Library JSON is
        rewritten on failure. ``operation_id`` makes retries idempotent.
        """

        operation_id = str(operation_id or "").strip()
        if not operation_id:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Photo save operation ID is required.")
        operation_token = hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:16].upper()
        aoi_id = self._safe_path_component(f"AOI_PHOTO_{operation_token}", "AOI ID")
        variant_id = self._safe_path_component(f"VAR_PHOTO_{operation_token}", "AOI variant ID")
        reference_set_id = self._safe_path_component(f"PHOTOSET_{operation_token}", "Photo reference-set ID")
        if not photos:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "At least one confirmed photo is required.")
        if not str(name).strip():
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Photo AOI name is required.")
        try:
            scope_mode = AoiScopeMode(scope_mode)
            backend = AoiPhotoBackend(backend)
        except ValueError as error:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, f"Unsupported photo AOI option: {error}.") from error
        if backend is AoiPhotoBackend.CUSTOM_YOLO_SEG and len(photos) < 2:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Custom YOLO photo training requires at least two confirmed photos.",
            )
        analysis_source_id = str(analysis_source_id or "original_scene")
        analysis_source_kind = str(analysis_source_kind or "original_scene")
        recording_ids = tuple(str(item) for item in recording_ids)
        canonical_recording_id = str(canonical_recording_id or "").strip()
        if not canonical_recording_id:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "A canonical recording is required for the AOI scope.")

        draft_ids = [str(photo.reference_draft_id) for photo in photos]
        if any(not item for item in draft_ids) or len(set(draft_ids)) != len(draft_ids):
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Photo reference draft IDs must be present and unique.")
        canonical_draft_id = str(canonical_reference_draft_id or "").strip()
        if not canonical_draft_id:
            if backend is AoiPhotoBackend.REFERENCE_V3 or len(photos) == 1:
                canonical_draft_id = draft_ids[0]
            else:
                # YOLO uses one explicit representative reference for Library
                # display; the ordered full set remains training material only.
                canonical_draft_id = draft_ids[0]
        if canonical_draft_id not in draft_ids:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Canonical photo must belong to the saved photo set.")
        if backend is AoiPhotoBackend.REFERENCE_V3 and len(photos) > 1 and not canonical_reference_draft_id:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Existing-reference mode requires an explicit canonical photo when several photos are saved.",
            )
        if scope_mode is AoiScopeMode.EXPLICIT and canonical_recording_id not in recording_ids:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Canonical recording must belong to an explicit photo AOI scope.",
            )

        photo_facts: list[dict[str, Any]] = []
        for photo in photos:
            if not re.fullmatch(r"[0-9a-f]{64}", str(photo.raw_source_sha256 or "")):
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Raw source photo SHA-256 is invalid.")
            if int(photo.width_px) <= 0 or int(photo.height_px) <= 0:
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Photo source dimensions must be positive.")
            source_width, source_height, source_color_type = self._photo_png_facts(
                bytes(photo.source_image_bytes), "Normalized photo source"
            )
            if (source_width, source_height, source_color_type) != (
                int(photo.width_px), int(photo.height_px), 2
            ):
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Normalized source must be an RGB PNG with the declared photo dimensions.",
                )
            if not isinstance(photo.asset_files, Mapping) or set(photo.asset_files) != {"mask.png", "object.png"}:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Photo reference requires exactly mask.png and object.png companion assets.",
                )
            area = self._photo_mask_area(str(photo.mask_rle), int(photo.width_px), int(photo.height_px))
            mask_width, mask_height, mask_color_type = self._photo_png_facts(
                bytes(photo.asset_files["mask.png"]), "Photo mask"
            )
            if (mask_width, mask_height, mask_color_type) != (
                int(photo.width_px), int(photo.height_px), 0
            ):
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Photo mask must be a same-size grayscale PNG.")
            object_width, object_height, object_color_type = self._photo_png_facts(
                bytes(photo.asset_files["object.png"]), "Photo object crop"
            )
            if (
                object_color_type != 6
                or object_width > int(photo.width_px)
                or object_height > int(photo.height_px)
            ):
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Photo object crop must be a bounded RGBA PNG.")
            source_bytes = bytes(photo.source_image_bytes)
            asset_files = {key: bytes(value) for key, value in photo.asset_files.items()}
            try:
                source_pixels = self._decode_photo_png(
                    source_bytes, "Normalized photo source", "RGB"
                )
                mask_pixels = self._decode_photo_png(
                    asset_files["mask.png"], "Photo mask", "L"
                )
                object_pixels = self._decode_photo_png(
                    asset_files["object.png"], "Photo object crop", "RGBA"
                )
                binary_mask = decode_mask(str(photo.mask_rle))
            except (ValueError, TypeError) as error:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Photo AOI assets do not contain a valid mask: {error}.",
                ) from error
            if source_pixels.shape != (int(photo.height_px), int(photo.width_px), 3):
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Normalized source PNG has unexpected pixel dimensions.")
            if binary_mask.shape != (int(photo.height_px), int(photo.width_px)):
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Photo mask RLE has unexpected pixel dimensions.")
            expected_mask = (binary_mask > 0).astype(np.uint8) * 255
            if not np.array_equal(mask_pixels, expected_mask):
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Photo mask PNG pixels do not match the confirmed RLE mask.",
                )
            positive_y, positive_x = np.where(binary_mask > 0)
            x_min, x_max = int(positive_x.min()), int(positive_x.max()) + 1
            y_min, y_max = int(positive_y.min()), int(positive_y.max()) + 1
            expected_object = np.empty((y_max - y_min, x_max - x_min, 4), dtype=np.uint8)
            expected_object[..., :3] = source_pixels[y_min:y_max, x_min:x_max]
            expected_object[..., 3] = expected_mask[y_min:y_max, x_min:x_max]
            if not np.array_equal(object_pixels, expected_object):
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Photo object crop pixels or bounds do not match the confirmed source mask.",
                )
            photo_facts.append(
                {
                    "reference_draft_id": str(photo.reference_draft_id),
                    "reference_id": self._safe_path_component(
                        self._photo_reference_id(operation_token, str(photo.reference_draft_id)),
                        "AOI reference ID",
                    ),
                    "source_bytes": source_bytes,
                    "asset_files": asset_files,
                    "mask_rle": str(photo.mask_rle),
                    "raw_source_sha256": str(photo.raw_source_sha256),
                    "normalized_source_sha256": self._photo_file_hash(source_bytes),
                    "mask_sha256": self._photo_file_hash(asset_files["mask.png"]),
                    "object_sha256": self._photo_file_hash(asset_files["object.png"]),
                    "width_px": int(photo.width_px),
                    "height_px": int(photo.height_px),
                    "mask_area_px": area,
                    "original_file_name": Path(str(photo.original_file_name or "")).name,
                }
            )
        fingerprint = self._photo_transaction_fingerprint(
            operation_id=operation_id,
            name=str(name).strip(),
            description=str(description or ""),
            color_hex=str(color_hex or "#3B82F6"),
            scope_mode=scope_mode,
            recording_ids=recording_ids,
            canonical_recording_id=canonical_recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            backend=backend,
            canonical_reference_draft_id=canonical_draft_id,
            photo_facts=photo_facts,
        )

        project_dir = self._store.project_path(project_id)
        library_dir = project_dir / "derived" / "aoi_library"
        library_file = library_dir / "library.json"
        self._assert_photo_paths_contained(project_id, (library_dir, library_file))
        previous_library_bytes: bytes | None = None
        if library_file.is_file():
            previous_library_bytes = library_file.read_bytes()
        previous_library_hash = (
            hashlib.sha256(previous_library_bytes).hexdigest()
            if previous_library_bytes is not None
            else "MISSING"
        )
        aois = self._load_aois_for_update(project_id)
        existing_commit = self._existing_photo_commit(
            project_id,
            aois,
            aoi_id=aoi_id,
            reference_set_id=reference_set_id,
            fingerprint=fingerprint,
            photo_facts=photo_facts,
        )
        if existing_commit is not None:
            return existing_commit
        if any(
            variant.photo_reference_set is not None
            and variant.photo_reference_set.reference_set_id == reference_set_id
            for aoi in aois
            for variant in aoi.variants
        ):
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Photo reference-set ID is already bound to another AOI.")

        library_dir, transaction_root, transaction_dir = self._photo_transaction_paths(
            project_id, operation_token
        )
        self._preflight_library_paths(project_id, aoi_id=aoi_id)
        self._assert_photo_paths_contained(
            project_id,
            (library_dir, transaction_root, transaction_dir, library_file),
        )
        library_dir.mkdir(parents=True, exist_ok=True)
        transaction_root.mkdir(parents=True, exist_ok=True)
        transaction_dir.mkdir(parents=True, exist_ok=True)
        self._assert_photo_paths_contained(
            project_id,
            (library_dir, transaction_root, transaction_dir, library_file),
        )

        manifest_path = transaction_dir / "manifest.json"
        manifest_payload = {
            "schema_version": 1,
            "operation_id": operation_id,
            "operation_token": operation_token,
            "fingerprint": fingerprint,
            "aoi_id": aoi_id,
            "variant_id": variant_id,
            "reference_set_id": reference_set_id,
            "state": "STAGING",
            "reference_ids": [item["reference_id"] for item in photo_facts],
            "asset_hashes": [
                {
                    "reference_id": item["reference_id"],
                    "source_sha256": item["normalized_source_sha256"],
                    "mask_sha256": item["mask_sha256"],
                    "object_sha256": item["object_sha256"],
                }
                for item in photo_facts
            ],
        }
        if manifest_path.exists():
            try:
                prior_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as error:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_READABLE,
                    f"Photo transaction staging manifest is unreadable: {error}.",
                    recoverable=True,
                ) from error
            if prior_manifest.get("fingerprint") != fingerprint:
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Photo save operation ID was reused with different staged data.")
        else:
            self._write_photo_manifest(project_id, transaction_dir, manifest_payload)

        now = datetime.now(timezone.utc).isoformat()
        reference_ids = tuple(item["reference_id"] for item in photo_facts)
        reference_id_by_draft = {
            item["reference_draft_id"]: item["reference_id"] for item in photo_facts
        }
        canonical_reference_id = reference_id_by_draft[canonical_draft_id]
        photo_set = AoiPhotoReferenceSet(
            reference_set_id=reference_set_id,
            revision=1,
            reference_ids=reference_ids,
            canonical_reference_id=canonical_reference_id,
            backend=backend,
            backend_revision=(
                "weighted-v3-single-reference-v1"
                if backend is AoiPhotoBackend.REFERENCE_V3
                else "custom-yolo-seg-v1"
            ),
            model_revision_id=None,
            model_status=(
                AoiModelReadiness.READY
                if backend is AoiPhotoBackend.REFERENCE_V3
                else AoiModelReadiness.UNTRAINED
            ),
            model_sha256=None,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            training_image_count=len(reference_ids),
        )
        variant = AoiVariant(
            variant_id=variant_id,
            scope_mode=scope_mode,
            recording_ids=(list(recording_ids) if scope_mode is AoiScopeMode.EXPLICIT else []),
            canonical_recording_id=canonical_recording_id,
            canonical_reference_id=canonical_reference_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            photo_reference_set=photo_set,
        )
        references: list[AoiReference] = []

        for photo_fact in photo_facts:
            reference_id = photo_fact["reference_id"]
            staged_dir = transaction_dir / "references" / reference_id
            final_dir = library_dir / aoi_id / "references" / reference_id
            self._assert_photo_paths_contained(project_id, (staged_dir, final_dir))
            if final_dir.exists():
                self._verify_published_photo_reference(project_id, final_dir, photo_fact)
            else:
                expected_assets = {
                    "source.png": photo_fact["source_bytes"],
                    **dict(photo_fact["asset_files"]),
                }
                staged_dir.mkdir(parents=True, exist_ok=True)
                for asset_name, asset_bytes in expected_assets.items():
                    staged_path = staged_dir / asset_name
                    staged_hash = None
                    try:
                        staged_hash = hashlib.sha256(staged_path.read_bytes()).hexdigest()
                    except FileNotFoundError:
                        pass
                    if staged_hash != self._photo_file_hash(asset_bytes):
                        # This path is inside the matching operation's staged
                        # reference directory; replace only the expected file
                        # so an interrupted write can be retried safely.
                        self._write_photo_stage_file(
                            project_id,
                            transaction_dir,
                            staged_path,
                            asset_bytes,
                        )
            project_relative = lambda asset_path: asset_path.relative_to(project_dir).as_posix()
            metadata = {
                # Persist final project-relative paths even while the immutable
                # assets are still under the transaction staging directory.
                "source_image_rel_path": project_relative(final_dir / "source.png"),
                "mask_image_rel_path": project_relative(final_dir / "mask.png"),
                "object_image_rel_path": project_relative(final_dir / "object.png"),
                "photo_role": (
                    "CANONICAL"
                    if reference_id == canonical_reference_id
                    else "TRAINING_SET"
                ),
                "photo_save_operation_id": operation_id,
                "photo_save_fingerprint": fingerprint,
                "original_file_name": photo_fact["original_file_name"],
                "mask_area_px": photo_fact["mask_area_px"],
            }
            references.append(
                AoiReference(
                    reference_id=reference_id,
                    source_type=ReferenceSourceType.IMAGE,
                    image_rel_path=f"{aoi_id}/references/{reference_id}/source.png",
                    mask_rle=photo_fact["mask_rle"],
                    created_at_utc=now,
                    analysis_source_id=analysis_source_id,
                    analysis_source_kind=analysis_source_kind,
                    metadata=metadata,
                    photo_asset=AoiPhotoAssetProvenance(
                        raw_source_sha256=photo_fact["raw_source_sha256"],
                        normalized_source_sha256=photo_fact["normalized_source_sha256"],
                        mask_sha256=photo_fact["mask_sha256"],
                        object_sha256=photo_fact["object_sha256"],
                        width_px=photo_fact["width_px"],
                        height_px=photo_fact["height_px"],
                    ),
                )
            )

        # Make complete, immutable reference directories visible before the
        # library pointer. They remain harmless if publication later fails.
        for photo_fact in photo_facts:
            reference_id = photo_fact["reference_id"]
            staged_dir = transaction_dir / "references" / reference_id
            final_dir = library_dir / aoi_id / "references" / reference_id
            if final_dir.exists():
                continue
            self._assert_photo_paths_contained(project_id, (staged_dir, final_dir))
            final_dir.parent.mkdir(parents=True, exist_ok=True)
            self._assert_photo_paths_contained(project_id, (final_dir.parent, staged_dir, final_dir))
            os.replace(staged_dir, final_dir)

        manifest_payload["state"] = "ASSETS_PUBLISHED"
        self._write_photo_manifest(project_id, transaction_dir, manifest_payload)
        new_aoi = AoiDefinition(
            aoi_id=aoi_id,
            name=str(name).strip(),
            description=str(description or ""),
            color_hex=str(color_hex or "#3B82F6"),
            references=references,
            variants=[variant],
            created_at_utc=now,
            updated_at_utc=now,
        )
        validate_variant_scopes(new_aoi)
        aois.append(new_aoi)
        self._save_library(
            project_id,
            aois,
            expected_library_sha256=previous_library_hash,
        )
        manifest_payload["state"] = "PUBLISHED"
        try:
            self._write_photo_manifest(project_id, transaction_dir, manifest_payload)
            # Remove only this successful transaction's now-empty journal.
            manifest_path.unlink(missing_ok=True)
            (transaction_dir / "references").rmdir()
            transaction_dir.rmdir()
        except OSError:
            # The Library pointer is already committed; an exact transaction
            # receipt is safe to retain and the idempotent retry will return it.
            pass
        return new_aoi

    def _library_dir(self, project_id: str) -> Path:
        self._preflight_library_paths(project_id)
        p = self._store.project_path(project_id) / "derived" / "aoi_library"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def _library_json(self, project_id: str) -> Path:
        return self._library_dir(project_id) / "library.json"

    def _read_aois(self, project_id: str) -> list[AoiDefinition]:
        snapshot = read_aoi_library_file(self._library_json(project_id))
        return list(snapshot.aois)

    def _load_aois_for_update(self, project_id: str) -> list[AoiDefinition]:
        return [normalize_legacy_aoi(aoi) for aoi in self._read_aois(project_id)]

    def list_aois(self, project_id: str) -> list[AoiDefinition]:
        return [normalize_legacy_aoi(aoi) for aoi in self._read_aois(project_id)]

    def get_aoi(self, project_id: str, aoi_id: str) -> AoiDefinition:
        aois = self.list_aois(project_id)
        for item in aois:
            if item.aoi_id == aoi_id:
                return item
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_FOUND,
            f"AOI '{aoi_id}' not found in project '{project_id}'.",
        )

    @_serialize_library_mutation
    def create_aoi(
        self,
        project_id: str,
        name: str,
        description: str = "",
        color_hex: str = "#3B82F6",
        aoi_id: Optional[str] = None,
        semantic_label: Optional[str] = None,
    ) -> AoiDefinition:
        new_id = aoi_id or f"AOI_{uuid.uuid4().hex[:6].upper()}"
        new_id = self._safe_path_component(new_id, "AOI ID")
        self._preflight_library_paths(project_id, aoi_id=new_id)
        aois = self.list_aois(project_id)

        if any(a.aoi_id == new_id for a in aois):
            raise HeadGazeError(
                ErrorCode.ALREADY_EXISTS,
                f"AOI with ID '{new_id}' already exists.",
            )

        now = datetime.now(timezone.utc).isoformat()
        aoi = AoiDefinition(
            aoi_id=new_id,
            name=name,
            description=description,
            color_hex=color_hex,
            semantic_label=(semantic_label.strip() or None) if semantic_label else None,
            references=[],
            created_at_utc=now,
            updated_at_utc=now,
        )
        aois.append(aoi)
        self._save_library(project_id, aois)

        # Create AOI subfolder
        aoi_folder = self._library_dir(project_id) / new_id
        aoi_folder.mkdir(parents=True, exist_ok=True)
        (aoi_folder / "references").mkdir(parents=True, exist_ok=True)

        return aoi

    @_serialize_library_mutation
    def update_aoi(
        self,
        project_id: str,
        aoi_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        color_hex: Optional[str] = None,
        parent_aoi_id: Optional[str] = None,
        enabled: Optional[bool] = None,
    ) -> AoiDefinition:
        aois = self._load_aois_for_update(project_id)
        found = False
        target_aoi = None

        for idx, a in enumerate(aois):
            if a.aoi_id == aoi_id:
                updated_name = name if name is not None else a.name
                updated_desc = description if description is not None else a.description
                updated_col = color_hex if color_hex is not None else a.color_hex
                updated_parent = parent_aoi_id if parent_aoi_id is not None else a.parent_aoi_id
                updated_enabled = enabled if enabled is not None else a.enabled
                target_aoi = a.model_copy(
                    update={
                        "name": updated_name,
                        "description": updated_desc,
                        "color_hex": updated_col,
                        "parent_aoi_id": updated_parent,
                        "enabled": updated_enabled,
                        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
                    }
                )
                aois[idx] = target_aoi
                found = True
                break

        if not found or target_aoi is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"AOI '{aoi_id}' not found.",
            )

        self._save_library(project_id, aois)
        return target_aoi

    @_serialize_library_mutation
    def save_semantic_aoi(
        self,
        project_id: str,
        name: str,
        canonical_semantic_key: str,
        *,
        model_asset_id: str = "bdd100k_yolo26s_det",
        model_revision: str = "main",
        raw_class_names: Sequence[str] = (),
        scope_mode: AoiScopeMode = AoiScopeMode.ALL,
        recording_ids: Sequence[str] = (),
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
        description: str = "",
        color_hex: str = "#0E7490",
        aoi_id: Optional[str] = None,
        parent_aoi_id: Optional[str] = None,
        enabled: bool = True,
        status: str = "READY",
    ) -> AoiDefinition:
        new_id = aoi_id or f"AOI_{uuid.uuid4().hex[:6].upper()}"
        new_id = self._safe_path_component(new_id, "AOI ID")
        self._preflight_library_paths(project_id, aoi_id=new_id)
        aois = self._load_aois_for_update(project_id)

        if any(a.aoi_id == new_id for a in aois):
            raise HeadGazeError(
                ErrorCode.ALREADY_EXISTS,
                f"AOI with ID '{new_id}' already exists.",
            )

        binding = SemanticAoiBinding(
            binding_id=f"bind_{uuid.uuid4().hex[:8]}",
            model_asset_id=model_asset_id,
            model_revision=model_revision,
            canonical_semantic_key=canonical_semantic_key,
            raw_class_names=tuple(raw_class_names),
            mapping_version="v1",
            status=status,
        )
        variant = AoiVariant(
            variant_id=f"{new_id}_SEMANTIC",
            scope_mode=scope_mode,
            recording_ids=list(recording_ids),
            active=True,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            semantic_binding=binding,
        )
        now = datetime.now(timezone.utc).isoformat()
        aoi = AoiDefinition(
            aoi_id=new_id,
            name=name,
            description=description,
            color_hex=color_hex,
            enabled=enabled,
            parent_aoi_id=parent_aoi_id,
            semantic_label=canonical_semantic_key,
            references=[],
            variants=[variant],
            created_at_utc=now,
            updated_at_utc=now,
        )
        validate_variant_scopes(aoi)
        aois.append(aoi)
        self._save_library(project_id, aois)

        # Create AOI subfolder without visual reference requirements
        aoi_folder = self._library_dir(project_id) / new_id
        aoi_folder.mkdir(parents=True, exist_ok=True)
        return aoi

    @_serialize_library_mutation
    def set_aoi_enabled(
        self,
        project_id: str,
        aoi_id: str,
        enabled: bool,
    ) -> AoiDefinition:
        aois = self._load_aois_for_update(project_id)
        found = False
        target_aoi = None
        for idx, a in enumerate(aois):
            if a.aoi_id == aoi_id:
                target_aoi = a.model_copy(
                    update={
                        "enabled": bool(enabled),
                        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
                    }
                )
                aois[idx] = target_aoi
                found = True
                break
        if not found or target_aoi is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"AOI '{aoi_id}' not found.")
        self._save_library(project_id, aois)
        return target_aoi

    @_serialize_library_mutation
    def delete_aoi(self, project_id: str, aoi_id: str) -> None:
        aoi_id = self._safe_path_component(aoi_id, "AOI ID")
        self._preflight_library_paths(project_id, aoi_id=aoi_id)
        aois = self.list_aois(project_id)
        filtered = [a for a in aois if a.aoi_id != aoi_id]
        if len(filtered) == len(aois):
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"AOI '{aoi_id}' not found.",
            )

        self._save_library(project_id, filtered)

        # Remove subfolder if present
        aoi_folder = self._library_dir(project_id) / aoi_id
        if aoi_folder.exists():
            shutil.rmtree(aoi_folder, ignore_errors=True)

    @_serialize_library_mutation
    def add_reference(
        self,
        project_id: str,
        aoi_id: str,
        source_type: ReferenceSourceType,
        source_image_bytes: bytes,
        mask_rle: Optional[str] = None,
        metadata: Optional[dict] = None,
        asset_files: Optional[dict[str, bytes]] = None,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
        source_video_sha256: Optional[str] = None,
        transfer_run_id: Optional[str] = None,
        alignment_id: Optional[str] = None,
        event_projection_id: Optional[str] = None,
        video_identity_key: Optional[str] = None,
    ) -> AoiReference:
        aoi_id = self._safe_path_component(aoi_id, "AOI ID")
        ref_id = f"REF_{uuid.uuid4().hex[:6].upper()}"
        asset_entries: list[tuple[str, bytes]] = []
        for asset_name, asset_bytes in (asset_files or {}).items():
            safe_name = self._safe_path_component(
                asset_name, "AOI reference asset name"
            )
            asset_entries.append((safe_name, asset_bytes))
        self._preflight_library_paths(
            project_id,
            aoi_id=aoi_id,
            reference_id=ref_id,
            asset_names=[name for name, _ in asset_entries] + ["source.png"],
        )
        aoi = self.get_aoi(project_id, aoi_id)

        ref_folder = self._library_dir(project_id) / aoi_id / "references" / ref_id
        ref_folder.mkdir(parents=True, exist_ok=True)

        img_filename = "source.png"
        img_path = ref_folder / img_filename
        with open(img_path, "wb") as f:
            f.write(source_image_bytes)

        rel_path = f"{aoi_id}/references/{ref_id}/{img_filename}"
        project_path = self._store.project_path(project_id)

        def project_relative(asset_path: Path) -> str:
            return asset_path.relative_to(project_path).as_posix()

        reference_metadata = dict(metadata or {})
        reference_metadata["source_image_rel_path"] = project_relative(img_path)
        for safe_name, asset_bytes in asset_entries:
            # Asset names are produced by the adapter and are deliberately
            # restricted to one file name so a malformed caller cannot write
            # outside the reference folder.
            asset_path = ref_folder / safe_name
            with open(asset_path, "wb") as f:
                f.write(asset_bytes)
            if safe_name == "object.png":
                reference_metadata["object_image_rel_path"] = (
                    project_relative(asset_path)
                )
            elif safe_name == "mask.png":
                reference_metadata["mask_image_rel_path"] = (
                    project_relative(asset_path)
                )
        now = datetime.now(timezone.utc).isoformat()

        ref = AoiReference(
            reference_id=ref_id,
            source_type=source_type,
            image_rel_path=rel_path,
            mask_rle=mask_rle,
            created_at_utc=now,
            analysis_source_id=str(analysis_source_id or "original_scene"),
            analysis_source_kind=str(analysis_source_kind or "original_scene"),
            source_video_sha256=source_video_sha256,
            transfer_run_id=transfer_run_id,
            alignment_id=alignment_id,
            event_projection_id=event_projection_id,
            video_identity_key=video_identity_key,
            metadata=reference_metadata,
        )

        aoi.references.append(ref)
        self.update_aoi(project_id, aoi_id)

        # Update library.json
        aois = self.list_aois(project_id)
        for idx, a in enumerate(aois):
            if a.aoi_id == aoi_id:
                aois[idx] = aoi
                break
        self._save_library(project_id, aois)
        return ref

    @_serialize_library_mutation
    def create_variant(
        self,
        project_id: str,
        aoi_id: str,
        scope_mode: AoiScopeMode,
        recording_ids: Sequence[str],
        canonical_recording_id: str,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
    ) -> AoiVariant:
        """Create an active recording group after validating its scope."""
        aois = self._read_aois(project_id)
        target = next((aoi for aoi in aois if aoi.aoi_id == aoi_id), None)
        if target is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"AOI '{aoi_id}' not found.")

        variant = AoiVariant(
            variant_id=f"VAR_{uuid.uuid4().hex[:6].upper()}",
            scope_mode=scope_mode,
            recording_ids=(list(recording_ids) if scope_mode is AoiScopeMode.EXPLICIT else []),
            canonical_recording_id=canonical_recording_id,
            analysis_source_id=str(analysis_source_id or "original_scene"),
            analysis_source_kind=str(analysis_source_kind or "original_scene"),
        )
        normalized = normalize_legacy_aoi(target) if target.variants else target
        if target.variants:
            normalized.variants.append(variant)
        else:
            normalized.variants = [variant]
        validate_variant_scopes(normalized)

        for idx, aoi in enumerate(aois):
            if aoi.aoi_id == aoi_id:
                aois[idx] = normalized
                break
        self._save_library(project_id, aois)
        return variant

    @_serialize_library_mutation
    def update_variant_scope(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
        scope_mode: AoiScopeMode,
        recording_ids: Sequence[str],
        analysis_source_id: str | None = None,
        analysis_source_kind: str | None = None,
        video_identity_key: str | None = None,
    ) -> AoiVariant:
        aois = self._load_aois_for_update(project_id)
        target = next((aoi for aoi in aois if aoi.aoi_id == aoi_id), None)
        if target is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"AOI '{aoi_id}' not found.")
        for idx, variant in enumerate(target.variants):
            if variant.variant_id == variant_id:
                photo_set = variant.photo_reference_set
                if photo_set is not None:
                    requested_source_id = (
                        str(analysis_source_id or "original_scene")
                        if analysis_source_id is not None
                        else variant.analysis_source_id
                    )
                    requested_source_kind = (
                        str(analysis_source_kind or "original_scene")
                        if analysis_source_kind is not None
                        else variant.analysis_source_kind
                    )
                    if (
                        requested_source_id != photo_set.analysis_source_id
                        or requested_source_kind != photo_set.analysis_source_kind
                    ):
                        raise HeadGazeError(
                            ErrorCode.INVALID_ARGUMENT,
                            "A photo AOI cannot be rebound to another analysis source; create a new source-specific photo AOI instead.",
                        )
                    # Scope edits do not change the immutable photo set or its
                    # one canonical runtime reference. Source rebinding would
                    # require separate Photo assets and is rejected above.
                    updated = variant.model_copy(
                        update={
                            "scope_mode": scope_mode,
                            "recording_ids": (
                                list(recording_ids)
                                if scope_mode is AoiScopeMode.EXPLICIT
                                else []
                            ),
                        }
                    )
                    target.variants[idx] = updated
                    validate_variant_scopes(target)
                    self._save_library(project_id, aois)
                    return updated
                update_values = {
                    "scope_mode": scope_mode,
                    "recording_ids": (
                        list(recording_ids)
                        if scope_mode is AoiScopeMode.EXPLICIT
                        else []
                    ),
                }
                if analysis_source_id is not None:
                    source_id = str(analysis_source_id or "original_scene")
                    compatible_reference_ids = tuple(
                        str(reference.reference_id)
                        for reference in target.references
                        if str(
                            getattr(reference, "analysis_source_id", "original_scene")
                            or "original_scene"
                        )
                        == source_id
                        and str(
                            getattr(
                                getattr(reference, "source_type", None),
                                "value",
                                getattr(reference, "source_type", ""),
                            )
                            or ""
                        )
                        == ReferenceSourceType.VIDEO_FRAME.value
                        and str(
                            (getattr(reference, "metadata", {}) or {}).get(
                                "reference_role", "CANONICAL"
                            )
                            or "CANONICAL"
                        ).upper()
                        != "OVERRIDE"
                    )
                    current_reference_id = str(
                        getattr(variant, "canonical_reference_id", "") or ""
                    )
                    if current_reference_id not in compatible_reference_ids:
                        if compatible_reference_ids:
                            current_reference_id = compatible_reference_ids[0]
                        else:
                            current_reference_id = ""
                            # Cross-source reuse check:
                            # If no reference exists for target source_id, check if there is an existing
                            # canonical VIDEO_FRAME reference whose video_identity_key matches the target source.
                            target_identity = (
                                video_identity_key
                                or compute_video_identity_key(
                                    analysis_source_kind or ("synced_external" if source_id != "original_scene" else "original_scene"),
                                    "action_scene",
                                    None,
                                )
                            )
                            # Look for candidate reference across target.references
                            candidate_ref = None
                            if current_reference_id_old := str(getattr(variant, "canonical_reference_id", "") or ""):
                                candidate_ref = next(
                                    (r for r in target.references if r.reference_id == current_reference_id_old),
                                    None,
                                )
                            if candidate_ref is None:
                                candidate_ref = next(
                                    (
                                        r for r in target.references
                                        if str(getattr(getattr(r, "source_type", None), "value", getattr(r, "source_type", "")) or "")
                                        == ReferenceSourceType.VIDEO_FRAME.value
                                        and str((getattr(r, "metadata", {}) or {}).get("reference_role", "CANONICAL") or "CANONICAL").upper() != "OVERRIDE"
                                        and r.mask_rle
                                    ),
                                    None,
                                )
                            if candidate_ref is not None and candidate_ref.mask_rle:
                                cand_identity = (
                                    getattr(candidate_ref, "video_identity_key", None)
                                    or compute_video_identity_key(
                                        getattr(candidate_ref, "analysis_source_kind", "original_scene"),
                                        "action_scene",
                                        None,
                                    )
                                )
                                # Both external sources share the same video identity
                                if (
                                    source_id != "original_scene"
                                    and getattr(candidate_ref, "analysis_source_id", "original_scene") != "original_scene"
                                    and cand_identity
                                    and target_identity
                                    and cand_identity == target_identity
                                ):
                                    now = datetime.now(timezone.utc).isoformat()
                                    new_ref_id = f"REF_{uuid.uuid4().hex[:6].upper()}"
                                    rebound_ref = AoiReference(
                                        reference_id=new_ref_id,
                                        source_type=candidate_ref.source_type,
                                        image_rel_path=candidate_ref.image_rel_path,
                                        mask_rle=candidate_ref.mask_rle,
                                        created_at_utc=now,
                                        analysis_source_id=source_id,
                                        analysis_source_kind=str(analysis_source_kind or "synced_external"),
                                        source_video_sha256=getattr(candidate_ref, "source_video_sha256", None),
                                        transfer_run_id=getattr(candidate_ref, "transfer_run_id", None),
                                        alignment_id=getattr(candidate_ref, "alignment_id", None),
                                        event_projection_id=getattr(candidate_ref, "event_projection_id", None),
                                        video_identity_key=target_identity,
                                        derived_from_reference_id=candidate_ref.reference_id,
                                        reference_origin_source_id=candidate_ref.analysis_source_id,
                                        reuse_reason="同一外部视频",
                                        rebound_at_utc=now,
                                        rebound_frame_method="canonical_asset_reuse",
                                        metadata=dict(candidate_ref.metadata or {}),
                                    )
                                    target.references.append(rebound_ref)
                                    current_reference_id = new_ref_id
                    update_values.update(
                        {
                            "analysis_source_id": source_id,
                            "analysis_source_kind": str(
                                analysis_source_kind
                                or (
                                    "synced_external"
                                    if source_id != "original_scene"
                                    else "original_scene"
                                )
                            ),
                            "canonical_reference_id": current_reference_id or None,
                            # Overrides are source-scoped.  Keeping an old
                            # source override after a source switch would make
                            # the next mapping run read a mask from the wrong
                            # pixel space, so deactivate them explicitly.
                            "overrides": [
                                item.model_copy(update={"active": False})
                                if item.active
                                and str(
                                    getattr(
                                        next(
                                            (
                                                reference
                                                for reference in target.references
                                                if reference.reference_id == item.reference_id
                                            ),
                                            None,
                                        ),
                                        "analysis_source_id",
                                        "original_scene",
                                    )
                                    or "original_scene"
                                )
                                != source_id
                                else item
                                for item in variant.overrides
                            ],
                        }
                    )
                updated = variant.model_copy(
                    update=update_values
                )
                target.variants[idx] = updated
                validate_variant_scopes(target)
                self._save_library(project_id, aois)
                return updated
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_FOUND,
            f"Variant '{variant_id}' not found in AOI '{aoi_id}'.",
        )

    @_serialize_library_mutation
    def set_canonical_reference(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
        reference_id: str,
        analysis_source_id: str = "original_scene",
    ) -> AoiVariant:
        aois = self._load_aois_for_update(project_id)
        target = next((aoi for aoi in aois if aoi.aoi_id == aoi_id), None)
        if target is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"AOI '{aoi_id}' not found.")
        source_id = str(analysis_source_id or "original_scene")
        matching_reference = next(
            (ref for ref in target.references if ref.reference_id == reference_id),
            None,
        )
        if matching_reference is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Reference '{reference_id}' not found.")
        for idx, variant in enumerate(target.variants):
            if variant.variant_id == variant_id:
                if variant.photo_reference_set is not None:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        "Photo reference selection is immutable through the video-frame API; use a photo-set update operation.",
                    )
                if str(getattr(variant, "analysis_source_id", "original_scene") or "original_scene") != source_id:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        "Canonical reference and AOI variant belong to different analysis sources.",
                    )
                if str(getattr(matching_reference, "analysis_source_id", "original_scene") or "original_scene") != source_id:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        "Canonical reference belongs to a different analysis source.",
                    )
                updated = variant.model_copy(update={"canonical_reference_id": reference_id})
                target.variants[idx] = updated
                self._save_library(project_id, aois)
                return updated
        raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Variant '{variant_id}' not found.")

    @_serialize_library_mutation
    def create_override(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
        recording_id: str,
        reference_id: str,
        frame_idx: int,
        anchor_id: Optional[str] = None,
        analysis_source_id: str = "original_scene",
    ) -> AoiRecordingOverride:
        aois = self._load_aois_for_update(project_id)
        target = next((aoi for aoi in aois if aoi.aoi_id == aoi_id), None)
        if target is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"AOI '{aoi_id}' not found.")
        source_id = str(analysis_source_id or "original_scene")
        matching_reference = next(
            (ref for ref in target.references if ref.reference_id == reference_id),
            None,
        )
        if matching_reference is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Reference '{reference_id}' not found.")
        for variant_index, variant in enumerate(target.variants):
            if variant.variant_id != variant_id:
                continue
            if variant.scope_mode is AoiScopeMode.EXPLICIT and recording_id not in variant.recording_ids:
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Override recording is outside group scope.")
            if str(getattr(variant, "analysis_source_id", "original_scene") or "original_scene") != source_id:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Override variant belongs to a different analysis source.",
                )
            if str(getattr(matching_reference, "analysis_source_id", "original_scene") or "original_scene") != source_id:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Override reference belongs to a different analysis source.",
                )
            overrides = [
                item.model_copy(update={"active": False})
                if item.recording_id == recording_id and item.active
                else item
                for item in variant.overrides
            ]
            override = AoiRecordingOverride(
                recording_id=recording_id,
                reference_id=reference_id,
                anchor_id=anchor_id,
                frame_idx=frame_idx,
                parent_reference_id=variant.canonical_reference_id,
            )
            overrides.append(override)
            target.variants[variant_index] = variant.model_copy(update={"overrides": overrides})
            self._save_library(project_id, aois)
            return override
        raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Variant '{variant_id}' not found.")

    @_serialize_library_mutation
    def delete_override(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
        recording_id: str,
    ) -> None:
        aois = self._load_aois_for_update(project_id)
        target = next((aoi for aoi in aois if aoi.aoi_id == aoi_id), None)
        if target is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"AOI '{aoi_id}' not found.")
        for variant_index, variant in enumerate(target.variants):
            if variant.variant_id != variant_id:
                continue
            target.variants[variant_index] = variant.model_copy(
                update={
                    "overrides": [
                        item.model_copy(update={"active": False})
                        if item.recording_id == recording_id and item.active
                        else item
                        for item in variant.overrides
                    ]
                }
            )
            self._save_library(project_id, aois)
            return
        raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Variant '{variant_id}' not found.")

    def resolve_reference(
        self,
        project_id: str,
        aoi_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
        *,
        cross_source: bool = False,
        source_video_sha256: str | None = None,
        model_photo_as_none: bool = False,
    ) -> Optional[ResolvedAoiReference]:
        aoi = self.get_aoi(project_id, aoi_id)
        resolved = resolve_reference(
            aoi,
            recording_id,
            analysis_source_id,
            cross_source=cross_source,
            source_video_sha256=source_video_sha256,
            model_photo_as_none=model_photo_as_none,
        )
        if resolved is None:
            return None
        if resolved.frame_idx is None:
            reference = next(
                (item for item in aoi.references if item.reference_id == resolved.reference_id),
                None,
            )
            if reference is not None and isinstance(reference.metadata.get("frame_idx"), int):
                resolved = resolved.model_copy(update={"frame_idx": reference.metadata["frame_idx"]})
        return resolved

    @_serialize_library_mutation
    def delete_reference(self, project_id: str, aoi_id: str, reference_id: str) -> None:
        aoi_id = self._safe_path_component(aoi_id, "AOI ID")
        reference_id = self._safe_path_component(
            reference_id, "AOI reference ID"
        )
        self._preflight_library_paths(
            project_id,
            aoi_id=aoi_id,
            reference_id=reference_id,
        )
        aoi = self.get_aoi(project_id, aoi_id)
        photo_reference_ids = {
            reference_id
            for variant in aoi.variants
            if variant.photo_reference_set is not None
            for reference_id in variant.photo_reference_set.reference_ids
        }
        if reference_id in photo_reference_ids:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Photo-set references are immutable through the video-frame delete API.",
            )
        initial_count = len(aoi.references)
        aoi.references = [r for r in aoi.references if r.reference_id != reference_id]
        if len(aoi.references) == initial_count:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Reference '{reference_id}' not found in AOI '{aoi_id}'.",
            )

        ref_folder = self._library_dir(project_id) / aoi_id / "references" / reference_id
        if ref_folder.exists():
            shutil.rmtree(ref_folder, ignore_errors=True)

        aois = self.list_aois(project_id)
        for idx, a in enumerate(aois):
            if a.aoi_id == aoi_id:
                aois[idx] = aoi
                break
        self._save_library(project_id, aois)

    @_serialize_library_mutation
    def update_photo_model_status(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
        model_revision_id: Optional[str],
        model_status: AoiModelReadiness,
        model_sha256: Optional[str] = None,
    ) -> AoiPhotoReferenceSet:
        aois = self._load_aois_for_update(project_id)
        target = next((aoi for aoi in aois if aoi.aoi_id == aoi_id), None)
        if target is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"AOI '{aoi_id}' not found.")
        variant = next((v for v in target.variants if v.variant_id == variant_id), None)
        if variant is None or variant.photo_reference_set is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Variant '{variant_id}' has no photo reference set in AOI '{aoi_id}'.",
            )

        curr_set = variant.photo_reference_set
        updated_set = curr_set.model_copy(
            update={
                "model_revision_id": model_revision_id,
                "model_status": model_status,
                "model_sha256": model_sha256,
            }
        )
        variant.photo_reference_set = updated_set
        for idx, a in enumerate(aois):
            if a.aoi_id == aoi_id:
                aois[idx] = target
                break
        self._save_library(project_id, aois)
        return updated_set

    @_serialize_library_mutation
    def invalidate_photo_model(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
    ) -> AoiPhotoReferenceSet:
        """Mark an active model as STALE when references or masks change."""
        return self.update_photo_model_status(
            project_id=project_id,
            aoi_id=aoi_id,
            variant_id=variant_id,
            model_revision_id=None,
            model_status=AoiModelReadiness.STALE,
            model_sha256=None,
        )

    def _save_library(
        self,
        project_id: str,
        aois: list[AoiDefinition],
        *,
        expected_library_sha256: str | None = None,
    ) -> None:
        self._preflight_library_paths(project_id)
        with self._library_write_lock:
            lib_dir = self._library_dir(project_id)
            lib_file = self._library_json(project_id)
            if expected_library_sha256 is not None:
                current_hash = (
                    hashlib.sha256(lib_file.read_bytes()).hexdigest()
                    if lib_file.is_file()
                    else "MISSING"
                )
                if current_hash != expected_library_sha256:
                    raise HeadGazeError(
                        ErrorCode.ALREADY_EXISTS,
                        "AOI Library changed during the photo save; retry the save to preserve the newer Library contents.",
                        recoverable=True,
                        suggested_action="Retry the photo save. The staged photo assets are retained.",
                    )
            previous = read_aoi_library_file(lib_file)
            payload = encode_aoi_library_envelope(aois, previous)
            tmp_file = create_sibling_temp_path(
                lib_file,
                suffix=".json",
                operation="write AOI library",
            )
            backup_file: Path | None = None
            try:
                with open(tmp_file, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())

                # Keep the last published pointer recoverable before replacing
                # it. The backup remains even if the atomic replace fails.
                if lib_file.is_file():
                    backup_file = lib_dir / f"library.backup-{uuid.uuid4().hex[:12]}.json"
                    ensure_path_budget(
                        (backup_file,), operation="backup AOI library"
                    )
                    shutil.copy2(lib_file, backup_file)
                if expected_library_sha256 is not None:
                    current_hash = (
                        hashlib.sha256(lib_file.read_bytes()).hexdigest()
                        if lib_file.is_file()
                        else "MISSING"
                    )
                    if current_hash != expected_library_sha256:
                        raise HeadGazeError(
                            ErrorCode.ALREADY_EXISTS,
                            "AOI Library changed while the photo save was being staged; retry to preserve the newer Library contents.",
                            recoverable=True,
                            suggested_action="Retry the photo save. The staged photo assets are retained.",
                        )
                os.replace(tmp_file, lib_file)
            finally:
                try:
                    tmp_file.unlink(missing_ok=True)
                except OSError:
                    pass
