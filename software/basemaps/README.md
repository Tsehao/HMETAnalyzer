**English** · [简体中文](README.zh-CN.md)

# Offline Basemaps (MBTiles)

The GPS Epoch page renders GPS trajectories over local `.mbtiles` map packages without fetching map tiles from the internet during analysis. No map tiles are bundled in the repository; prepare a regional package covering your driving route.

## Package requirements

| Field | Requirement |
| --- | --- |
| Format | MBTiles (SQLite), raster tiles, `256 × 256 px`, JPEG or PNG, TMS y-row scheme per MBTiles spec |
| `metadata` table | `minzoom` and `maxzoom` required; `bounds` (`west,south,east,north` in WGS84 degrees) recommended so HMET can verify track coverage |
| Map type | `hmet_map_type` in `metadata`: `satellite` (default) or `road` |
| Zoom levels | `z8–z14` recommended (higher zoom / larger regions produce larger files) |
| Filename | Any filename ending with `.mbtiles` |

## Where to place packages

Copy `.mbtiles` files into `software/basemaps/` (or `data/basemaps/` at the repository root). No manual import dialog is required: reopening the GPS Epoch page selects the package covering the active track with the highest `maxzoom` and renders it under **Satellite** (or **Road**). If no matching basemap covers the track, the page reports a missing basemap notice while leaving all other features functional.

## Preparing map packages

Recommended sources:

- **Satellite imagery:** [EOX Sentinel-2 cloudless](https://cloudless.eox.at) (preview at [s2maps.eu](https://s2maps.eu)), global coverage under CC BY-NC-SA 4.0 (non-commercial research, attribution required; see [EOX Non-Commercial License](https://cloudless.eox.at/license-non-commercial)). Download only the bounding box needed for your study.
- **Custom export:** Use QGIS **Generate XYZ tiles (MBTiles)** to export any raster layer you are licensed to use, ensuring the required `metadata` fields exist.

You can also use the repository helper script to fetch satellite tiles from EOX and assemble a compliant `.mbtiles` file:

```powershell
python software\scripts\maintenance\prepare_basemaps.py --satellite --bounds west,south,east,north --name region_name --plan
python software\scripts\maintenance\prepare_basemaps.py --satellite --bounds west,south,east,north --name region_name
```

- `--bounds`: WGS84 bounding box, e.g. `--bounds 139.60,35.60,139.80,35.75`.
- `--name`: Output prefix (`letters`, `digits`, `-`, `_` only).
- `--plan`: Estimate tile count without downloading.
- `--maxzoom`: Maximum zoom (`13–16`, default `14`).
- `--budget-mb`: Size cap (default `25 MB`); aborts cleanly if exceeded or if tiles are missing, without overwriting existing maps.

Successful builds are written to `software/basemaps/` with a `manifest.json` summary stored under `TMP/basemaps/`.

## Road maps (optional)

Set `hmet_map_type = road` in `metadata` and place the `.mbtiles` file in the same folder to enable **Road** view. Pre-packaged regional OSM exports (such as [download.tiles.coalition.space](https://download.tiles.coalition.space)) in XYZ PNG ZIP (`z/x/y.png`) layout can be converted via:

```powershell
python software\scripts\maintenance\prepare_basemaps.py --road-zip tiles.zip --bounds west,south,east,north --name region_name
```

Do not bulk-scrape tiles from `tile.openstreetmap.org`. If no road package matches the active track, the page displays a missing-basemap notice rather than substituting satellite tiles.

## Licenses and attribution

- Satellite imagery (EOX): CC BY-NC-SA 4.0, non-commercial only, credit `"EOxCloudless, EOX IT Services GmbH (Contains modified Copernicus Sentinel data)"`.
- Road data (OpenStreetMap): ODbL 1.0, credit `"© OpenStreetMap contributors"`.

See [THIRD_PARTY_NOTICES.md](../../docs/THIRD_PARTY_NOTICES.md) for the full notice table.
