"""Local, append-only record of the download terms a user agreed to.

Each batch agreement adds one JSON line to ``download_consents.jsonl``.  The file
is written under the per-user log root (next to ``logs``), never sent anywhere.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from hmet_analyzer.infrastructure.logging import default_log_dir

CONSENT_FILE_NAME = "download_consents.jsonl"


def default_consent_dir() -> Path:
    """Return ``<log root>/../consents``, so dev runs stay under the project TMP."""
    return default_log_dir().parent / "consents"


class DownloadConsentLog:
    """Append-only JSON Lines writer for download consent records."""

    def __init__(self, directory: Path | None = None) -> None:
        self._directory = Path(directory) if directory is not None else default_consent_dir()

    @property
    def path(self) -> Path:
        return self._directory / CONSENT_FILE_NAME

    def append(self, record: dict[str, Any]) -> None:
        """Write one record as a UTF-8 line, flushed and fsynced.

        Raises ``OSError`` when the directory or file cannot be written.
        """
        line = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self._directory.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
