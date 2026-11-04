# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). HMET Analyzer is in alpha: interfaces and data formats may change between versions.

## [0.1.4] - 2026-10-31 (alpha)

First public source release.

- Import of AIS Glasses and Sol Glasses recordings into a common data format.
- Gaze event detection (fixation, saccade, blink).
- Synchronisation with an external high-definition camera video.
- AOI definition and mapping: select on the video (SAM 2), match a reference photo, or use pretrained YOLO models.
- Epoch labelling and GPS Epoch with offline maps.
- Fixation-based statistics with CSV/Parquet export, a data dictionary and SPSS syntax.
