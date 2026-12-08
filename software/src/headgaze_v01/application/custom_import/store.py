"""Saved custom import rules: one ``<adapter_id>.json`` file per rule in a folder.

The caller chooses the folder (the Bridge keeps it inside the workspace).
Deleted rules move to ``<folder>/deleted/`` so recordings imported with them
can still be explained. Registry sync turns saved rules into device adapters.
"""

from __future__ import annotations

import logging
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from headgaze_v01.adapters.custom_spec_adapter import CUSTOM_ADAPTER_PREFIX, CustomSpecAdapter
from headgaze_v01.adapters.registry import (
    BUILTIN_ADAPTER_IDS,
    AdapterRegistry,
    get_global_registry,
)
from headgaze_v01.application.custom_import.errors import CustomImportError
from headgaze_v01.application.custom_import.rule import (
    CustomImportRule,
    dump_rule,
    load_rule,
    parse_rule,
)

logger = logging.getLogger(__name__)

DELETED_DIR_NAME = "deleted"
_ADAPTER_ID_RE = re.compile(r"^custom_[a-z0-9]{8}$")
# Fields that do not count as a content change when deciding on a version bump.
_NON_CONTENT_FIELDS = frozenset({"rule_version", "created_at", "updated_at"})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _content_key(rule: CustomImportRule) -> dict[str, Any]:
    payload = rule.model_dump(mode="json")
    return {key: value for key, value in payload.items() if key not in _NON_CONTENT_FIELDS}


def _checked_path(folder: Path, adapter_id: str) -> Path:
    """Return the rule file path for an id, refusing anything but ``custom_xxxxxxxx``."""
    if not _ADAPTER_ID_RE.match(adapter_id or ""):
        raise CustomImportError(
            "rule_id_invalid",
            f"Invalid custom adapter id '{adapter_id}'.",
            {"adapter_id": adapter_id},
        )
    return Path(folder) / f"{adapter_id}.json"


def _load_required(folder: Path, adapter_id: str) -> CustomImportRule:
    path = _checked_path(folder, adapter_id)
    if not path.is_file():
        raise CustomImportError(
            "rule_not_found",
            f"No saved custom rule '{adapter_id}'.",
            {"adapter_id": adapter_id},
        )
    return load_rule(path)


def _is_custom_id(adapter_id: str) -> bool:
    return adapter_id.startswith(CUSTOM_ADAPTER_PREFIX) and adapter_id not in BUILTIN_ADAPTER_IDS


def list_rules(folder: Path) -> list[CustomImportRule]:
    """Return every readable saved rule, sorted by adapter id.

    Files that fail to parse, or whose name differs from their adapter id,
    are logged and skipped. A missing folder yields an empty list.
    """
    root = Path(folder)
    if not root.is_dir():
        return []
    rules: list[CustomImportRule] = []
    for path in sorted(root.glob("*.json")):
        if not path.is_file():
            continue
        try:
            rule = load_rule(path)
        except CustomImportError as error:
            logger.warning("Skipping unreadable custom import rule %s: %s", path.name, error.message)
            continue
        if path.stem != rule.adapter_id:
            logger.warning(
                "Skipping custom import rule %s: file name does not match adapter id %s",
                path.name,
                rule.adapter_id,
            )
            continue
        rules.append(rule)
    rules.sort(key=lambda item: item.adapter_id)
    return rules


def save_rule(folder: Path, rule: CustomImportRule) -> Path:
    """Write a rule atomically; bump ``rule_version`` when its content changed.

    ``updated_at`` is always refreshed. ``created_at`` and the version of an
    existing rule are kept; a new rule keeps the version it was given.
    """
    root = Path(folder)
    root.mkdir(parents=True, exist_ok=True)
    target = _checked_path(root, rule.adapter_id)

    existing = load_rule(target) if target.exists() else None
    if existing is None:
        version = rule.rule_version
        created_at = rule.created_at
    else:
        changed = _content_key(existing) != _content_key(rule)
        version = existing.rule_version + 1 if changed else existing.rule_version
        created_at = existing.created_at

    stored = parse_rule(
        {
            **rule.model_dump(mode="json"),
            "rule_version": version,
            "created_at": created_at,
            "updated_at": _utc_now_iso(),
        }
    )
    temp = target.with_name(f".{target.stem}.{uuid.uuid4().hex[:8]}.json.tmp")
    try:
        temp.write_text(dump_rule(stored), encoding="utf-8")
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return target


def rename_rule(folder: Path, adapter_id: str, new_name: str) -> CustomImportRule:
    """Change the display name of a saved rule and return the stored result."""
    rule = _load_required(folder, adapter_id)
    payload = rule.model_dump(mode="json")
    payload["display_name"] = new_name
    save_rule(folder, parse_rule(payload))
    return _load_required(folder, adapter_id)


def _unregister_custom(adapter_id: str, registry: AdapterRegistry | None) -> None:
    if not _is_custom_id(adapter_id):
        return
    target = get_global_registry() if registry is None else registry
    target.unregister(adapter_id)


def delete_rule(
    folder: Path,
    adapter_id: str,
    *,
    registry: AdapterRegistry | None = None,
) -> Path:
    """Move a saved rule into ``<folder>/deleted/`` and drop its live adapter.

    The file is kept, not removed, so recordings imported with the rule can
    still be explained. Returns the new location.
    """
    source = _checked_path(folder, adapter_id)
    if not source.is_file():
        raise CustomImportError(
            "rule_not_found",
            f"No saved custom rule '{adapter_id}'.",
            {"adapter_id": adapter_id},
        )
    deleted_dir = Path(folder) / DELETED_DIR_NAME
    deleted_dir.mkdir(parents=True, exist_ok=True)
    target = deleted_dir / source.name
    if target.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = deleted_dir / f"{adapter_id}.{stamp}.{uuid.uuid4().hex[:6]}.json"
    os.replace(source, target)
    _unregister_custom(adapter_id, registry)
    return target


def register_custom_adapters(
    folder: Path,
    registry: AdapterRegistry | None = None,
) -> list[str]:
    """Make the registry match the saved rules in ``folder``.

    Every readable rule is registered or replaced with its current version.
    Custom adapters whose rule no longer exists are unregistered. Built-in
    adapters are never touched. Returns the registered adapter ids, sorted.
    """
    target = get_global_registry() if registry is None else registry
    rules = list_rules(folder)
    wanted = {rule.adapter_id for rule in rules}

    for adapter_id in list(target.adapter_ids()):
        if _is_custom_id(adapter_id) and adapter_id not in wanted:
            target.unregister(adapter_id)

    for rule in rules:
        target.replace(CustomSpecAdapter(rule))
    return sorted(wanted)


def unregister_custom_adapters(registry: AdapterRegistry | None = None) -> list[str]:
    """Remove every custom adapter from the registry; saved rule files stay on disk.

    Built-in adapters are never touched. Returns the removed adapter ids, sorted.
    """
    target = get_global_registry() if registry is None else registry
    removed = [adapter_id for adapter_id in list(target.adapter_ids()) if _is_custom_id(adapter_id)]
    for adapter_id in removed:
        target.unregister(adapter_id)
    return sorted(removed)
