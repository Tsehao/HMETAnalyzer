# scripts

Command-line entry points. Application, algorithm and storage code lives in `src/`, not here.

| Path | Purpose |
| --- | --- |
| `fetch_third_party.py` | Downloads the third-party source trees at pinned revisions (see [docs/INSTALL.md](../../docs/INSTALL.md)) |
| `dev_env.bat`, `dev_env.py`, `dev_env_preflight.ps1` | Source launcher: sets up cache, log and temp paths, then runs a command (`app`, `run`, `show`) |
| `app/` | Application entry points (`run_app.py` from source, `run_app_frozen.py` for packaged builds) |
| `maintenance/prepare_basemaps.py` | Builds an offline map pack (.mbtiles) for a region (see [basemaps/README.md](../basemaps/README.md)) |
| `packaging/` | Windows bundle and installer build (developers only) |
| `aoi/`, `analysis/`, `diagnostics/`, `ui/` | Developer checks, previews and screenshot helpers; not needed for normal use |

Start the application with `software\run_hmet.bat` from the repository root.
