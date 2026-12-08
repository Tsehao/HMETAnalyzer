"""Display names of saved custom devices, shared by the UI's device-name lookups.

Built-in devices keep their own name tables in each view model. Custom devices
(adapter ids ``custom_…``) are named by the user, so bootstrap fills this table
at startup and after every save, rename or removal in the import wizard.
"""

from __future__ import annotations

from collections.abc import Mapping

_CUSTOM_NAMES: dict[str, str] = {}


def set_custom_device_names(names: Mapping[str, str]) -> None:
    """Replace the table: adapter id -> display name."""
    _CUSTOM_NAMES.clear()
    _CUSTOM_NAMES.update({str(key).casefold(): str(value) for key, value in names.items() if value})


def custom_device_name(adapter_id: str) -> str | None:
    """Display name of a saved custom device, or None for any other id."""
    return _CUSTOM_NAMES.get(str(adapter_id or "").casefold())


def device_name(adapter_id: str, builtin: Mapping[str, str], fallback: str | None = None) -> str:
    """Name from the caller's built-in table, then the custom table, then ``fallback`` or the id."""
    key = str(adapter_id or "")
    name = builtin.get(key) or builtin.get(key.casefold()) or custom_device_name(key)
    if name:
        return name
    return key if fallback is None else fallback


__all__ = ["custom_device_name", "device_name", "set_custom_device_names"]
