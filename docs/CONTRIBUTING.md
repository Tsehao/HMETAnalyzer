**English** · [简体中文](CONTRIBUTING.zh-CN.md)

# Contributing

HMET Analyzer (`v0.1.7-beta`) is a research tool maintained independently. Bug reports, device recording format specifications, and improvement suggestions are very welcome.

## Reporting a problem

Open an [issue](https://github.com/Tsehao/HMETAnalyzer/issues/new/choose) and pick the matching form. Include the HMET version, your Windows and GPU details, steps to reproduce, and what happened. Logs are especially helpful: see [docs/architecture/LOGGING.md](architecture/LOGGING.md) for log paths.

**Do not attach recordings that show people, faces, licence plates, or private GPS tracks.** A short text description or a cropped screenshot is sufficient.

## Support for another eye tracker

Open a "New eye tracker support" issue. The canonical format expected by HMET is documented in [docs/DATA_FORMAT.md](DATA_FORMAT.md); sharing your device's exported file names and sample column headers is the best starting point.

## Pull requests

Please open an issue first for anything beyond a small fix so we can align on the approach. In your pull request, describe what changed and how you verified it (for example, `software\scripts\dev_env.bat pytest` and `software\scripts\dev_env.bat app --check`).

By submitting a contribution you agree that it may be distributed under the project's license ([PolyForm Noncommercial 1.0.0](../LICENSE)).

## Third-party code

Do not commit third-party source trees or model weights directly to git. Add or update entries in `software/scripts/fetch_third_party.py` or the `MODEL_ASSETS_MANIFEST.json` manifests and document licensing terms in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
