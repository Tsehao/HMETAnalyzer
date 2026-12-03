from __future__ import annotations

# Core engine version, shown on the Settings About page.
# 1.1.0 (2026-12-03): faster sync gaze mapping (each frame decoded once,
# MASt3R FP16 at 384 px) and AOI reference matching (DINO FP16, batches of 8,
# identical crops computed once).
PACKAGE_VERSION: str = "1.1.0"
API_VERSION: str = "v1"

__all__: list[str] = ["API_VERSION", "PACKAGE_VERSION"]
