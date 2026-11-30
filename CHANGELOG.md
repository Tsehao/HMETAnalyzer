**English** · [简体中文](CHANGELOG.zh-CN.md)

# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). HMET Analyzer is currently in beta: interfaces and data formats may still adjust between releases.

## [0.1.5-beta] - 2026-11-29

### Added

- **Interactive onboarding guide**: Per-page spotlight walkthroughs (`GuideOverlay` / `GuideController`) with step navigation, keyboard shortcuts (`Left`/`Right`/`Esc`, `F1` to replay), and per-page "don't show again" or global "skip all tips" controls.
- **Rust native compute kernels (`hmet_native`)**: Ported performance-critical numeric steps (I-VT spatial and angular classification, windowed smoothing, gap interpolation, AOI mask RLE encode/decode, bounding box/area, and mask IoU) to an optional Rust PyO3 extension with automatic NumPy fallback.
- **Data Management lineage tree**: Interactive causal lineage tree (`Recording → Sync → Events → AOI → Epochs → Statistics`) in the Overview drawer for inspecting derived runs and safely deleting selected versions into `.trash`, while protecting original recordings and vendor native events. Backed by a project-level metadata cache (`derived/data_management_index.json`) for fast loading.
- **In-app dependency downloads and Windows installer (`.exe`)**: Download model checkpoints and third-party source dependencies directly in **Settings → Model checkpoints** with explicit source URL, license disclosure, and SHA-256 verification, plus a packaged Windows 64-bit `.exe` installer built with PyInstaller and Inno Setup.

### Changed

- **Full UI upgrade (PySide6 / QML)**: Redesigned every page on a unified Graphite/Slate design system with collapsible left navigation, synchronized dark/light visual hierarchy, GPS Epoch geofence editing, and runtime English / Simplified Chinese switching.
- **Unified version single source of truth**: Centralized the application version (`0.1.5 beta`) across the splash screen, sidebar badge, welcome page, settings citation metadata, and Windows installer.

## [0.1.4] - 2026-10-31 (alpha)

First public source release.

- Import of AIS Glasses and Sol Glasses recordings into a common data format.
- Gaze event detection (fixation, saccade, blink).
- Synchronisation with an external high-definition camera video.
- AOI definition and mapping: select on the video (SAM 2), match a reference photo, or use pretrained YOLO models.
- Epoch labelling and GPS Epoch with offline maps.
- Fixation-based statistics with CSV/Parquet export, a data dictionary and SPSS syntax.
