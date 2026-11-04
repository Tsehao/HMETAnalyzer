# Contributing

HMET Analyzer is an alpha research tool maintained by one person. Bug reports, device recordings formats and ideas are very welcome.

## Reporting a problem

Open an [issue](../../issues/new/choose) and pick the matching form. Please include the HMET version, your Windows and GPU details, what you did and what happened. Logs help most: see [docs/architecture/LOGGING.md](docs/architecture/LOGGING.md) for where they are written.

**Do not attach recordings that show people, faces, number plates or private GPS tracks.** A short description or a cropped screenshot is enough.

## Support for another eye tracker

Open a "New eye tracker support" issue. The format that HMET expects is described in [docs/DATA_FORMAT.md](docs/DATA_FORMAT.md); a short description of what your device exports (file names and columns) is the best starting point.

## Pull requests

Please open an issue first for anything beyond a small fix, so we can agree on the approach. In the pull request, describe what changed and how you checked it. The repository does not ship an automated test suite, so say which pages or workflows you tried.

By submitting a contribution you agree that it may be distributed under the project's license ([PolyForm Noncommercial 1.0.0](LICENSE)).

## Third-party code

Do not add third-party source or model weights to the repository. Add or update a fetch entry in `software/scripts/fetch_third_party.py` and describe the component in `THIRD_PARTY_NOTICES.md`.
