from __future__ import annotations

# Core engine version, shown on the Settings About page.
# 1.1.0 (2026-12-03): faster sync gaze mapping (each frame decoded once,
# MASt3R FP16 at 384 px) and AOI reference matching (DINO FP16, batches of 8,
# identical crops computed once).
# 1.2.0 (2026-12-04): Epoch intervals of different factors may overlap (frame
# and GPS Epochs together); intervals of one factor still may not. Statistics
# assigns each fixation to one level per factor. AOI tables: frames outside
# every AOI form an Outside_AOI row, unseen AOIs get 0 rows, saccade and blink
# counts are per condition, and the CSV puts them on one "All" row.
PACKAGE_VERSION: str = "1.2.0"
API_VERSION: str = "v1"

__all__: list[str] = ["API_VERSION", "PACKAGE_VERSION"]
