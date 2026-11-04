from __future__ import annotations

import hashlib
import json
from typing import Any, Union
from pydantic import BaseModel

def to_canonical_dict(data: Union[BaseModel, dict[str, Any], Any]) -> Any:
    """Recursively convert model or mapping to canonical primitive dictionary representation."""
    if isinstance(data, BaseModel):
        return data.model_dump(mode="json", exclude_none=False)
    elif isinstance(data, dict):
        return {
            k: to_canonical_dict(v)
            for k, v in data.items()
        }
    elif isinstance(data, (list, tuple)):
        return [to_canonical_dict(item) for item in data]
    return data

def to_canonical_json_bytes(data: Union[BaseModel, dict[str, Any], Any]) -> bytes:
    """Serialize configuration/payload to canonical UTF-8 JSON bytes with stable key ordering."""
    payload = to_canonical_dict(data)
    json_str = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return json_str.encode("utf-8")

def compute_config_sha256(data: Union[BaseModel, dict[str, Any], Any]) -> str:
    """Compute deterministic SHA-256 hash string for the canonical JSON representation of configuration."""
    raw_bytes = to_canonical_json_bytes(data)
    return hashlib.sha256(raw_bytes).hexdigest()
