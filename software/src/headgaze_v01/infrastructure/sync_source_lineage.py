"""Match a full synced source to the transfer source it was built from.

One Sync run publishes two sources: the transfer source (``sync:<transfer run>``)
and the full source built from it.  Both describe the same frames of the same
video, so Epoch intervals saved on the first are valid on the second.  The
catalog and the Epoch store share this check: a source must not be hidden unless
its Epochs stay readable.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class FullSourceLineage:
    source_id: str
    transfer_source_id: str
    alignment_id: str
    video_sha256: str
    total_frames: int
    event_projection_id: str | None

    def matches_epoch(self, manifest: Any) -> bool:
        """Whether an Epoch revision manifest was saved on the transfer source."""

        return (
            isinstance(manifest, dict)
            and manifest.get("analysis_source_id") == self.transfer_source_id
            and manifest.get("video_sha256") == self.video_sha256
            and manifest.get("total_frames") == self.total_frames
        )


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def read_full_source_lineage(
    recording_dir: Path, project_id: str, recording_id: str, source_id: str
) -> FullSourceLineage | None:
    """Return the verified lineage of one full source, or ``None``.

    Reads the bundle's own manifest and its copy of the transfer manifest, so
    the result does not depend on the transfer source still being available.
    """

    prefix, _, revision = str(source_id or "").partition(":")
    if prefix != "sync" or not revision or Path(revision).name != revision:
        return None
    root = Path(recording_dir) / "derived" / "analysis_sources" / revision
    try:
        if not (root / "READY").is_file():
            return None
        full = _object(json.loads((root / "manifest.json").read_text(encoding="utf-8")))
        transfer_bytes = (root / "transfer_manifest.json").read_bytes()
        transfer = _object(json.loads(transfer_bytes.decode("utf-8")))
    except (OSError, ValueError):
        return None

    lineage = _object(full.get("lineage"))
    run_id = str(lineage.get("transfer_run_id") or "")
    alignment_id = str(lineage.get("alignment_id") or "")
    video = _object(full.get("video"))
    transfer_video = _object(transfer.get("video"))
    video_sha256 = str(video.get("sha256") or "")
    total_frames = video.get("total_frames")
    owner = (str(project_id), str(recording_id))
    if not (
        full.get("schema_version") == "analysis-source/v2"
        and full.get("status") == "READY"
        and full.get("source_id") == source_id
        and (full.get("project_id"), full.get("recording_id")) == owner
        and (transfer.get("project_id"), transfer.get("recording_id")) == owner
        and run_id
        and transfer.get("transfer_run_id") == run_id
        and transfer.get("source_id") == f"sync:{run_id}"
        and transfer.get("source_id") != source_id
        and alignment_id
        and transfer.get("alignment_id") == alignment_id
        and video_sha256
        and transfer_video.get("sha256") == video_sha256
        and isinstance(total_frames, int)
        and total_frames > 0
        and transfer_video.get("total_frames") == total_frames
        and int(video.get("frame_index_base") or 0)
        == int(transfer_video.get("frame_index_base") or 0)
        and hashlib.sha256(transfer_bytes).hexdigest()
        == lineage.get("transfer_manifest_sha256")
    ):
        return None
    return FullSourceLineage(
        source_id=source_id,
        transfer_source_id=f"sync:{run_id}",
        alignment_id=alignment_id,
        video_sha256=video_sha256,
        total_frames=total_frames,
        event_projection_id=str(_object(full.get("event")).get("event_projection_id") or "") or None,
    )
