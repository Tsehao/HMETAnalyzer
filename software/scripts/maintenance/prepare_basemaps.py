"""Build an offline basemap (.mbtiles) for a region and install it in software/basemaps.

--satellite   downloads EOX Sentinel-2 cloudless 2025 tiles (CC BY-NC-SA 4.0,
              non-commercial) for --bounds.
--road-zip    converts an offline XYZ ZIP of PNG tiles (z/x/y.png) that covers
              --bounds into a road map.

Examples (from the repository root):
  python software/scripts/maintenance/prepare_basemaps.py --satellite \
      --bounds 119.8,30.1,120.4,30.5 --name myregion --plan
  python software/scripts/maintenance/prepare_basemaps.py --road-zip tiles.zip \
      --bounds 119.8,30.1,120.4,30.5 --name myregion

No existing map is overwritten. Incomplete maps are never installed.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import urllib.request
import zipfile
from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
URL = 'https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2025_3857/default/g/{z}/{y}/{x}.jpg'

def tile_keys(bounds, maxzoom):
    west, south, east, north = bounds
    for z in range(8, maxzoom + 1):
        n = 2 ** z
        def row(lat):
            return int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
        for x in range(int((west + 180) / 360 * n), int((east + 180) / 360 * n) + 1):
            for y in range(row(north), row(south) + 1):
                yield z, x, y

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--satellite', action='store_true')
    group.add_argument('--road-zip', type=Path)
    parser.add_argument('--bounds', required=True, help='west,south,east,north in WGS84 degrees')
    parser.add_argument('--name', default='region', help='file name prefix, letters, digits, - and _ only')
    parser.add_argument('--maxzoom', type=int, choices=range(13, 17))
    parser.add_argument('--budget-mb', type=float, default=25)
    parser.add_argument('--task-dir', type=Path, default=ROOT / 'TMP' / 'basemaps', help='work directory for build files and the manifest')
    parser.add_argument('--plan', action='store_true')
    args = parser.parse_args()
    task = args.task_dir.resolve()
    if not re.fullmatch(r'[A-Za-z0-9_-]+', args.name):
        parser.error('--name may only contain letters, digits, - and _')
    try:
        BOUNDS = tuple(float(v) for v in args.bounds.split(','))
        west, south, east, north = BOUNDS
    except ValueError:
        parser.error('--bounds must be four numbers: west,south,east,north')
    if not (-180 <= west < east <= 180 and -85 <= south < north <= 85):
        parser.error('--bounds out of range (longitude -180..180, latitude -85..85, west < east, south < north)')
    mode = 'satellite' if args.satellite else 'road'
    maxzoom = args.maxzoom or (14 if args.satellite else 15)
    planned = list(tile_keys(BOUNDS, maxzoom))
    print(json.dumps({'bounds_wgs84': BOUNDS, 'tiles': len(planned), 'maxzoom': maxzoom, 'mode': mode, 'budget_mb': args.budget_mb}))
    if args.plan:
        return 0
    if args.budget_mb <= 0:
        parser.error('budget must be positive')
    archive = zipfile.ZipFile(args.road_zip) if args.road_zip else None
    lookup = {}
    if archive:
        for info in archive.infolist():
            match = re.search(r'(?:^|/)(\d+)/(\d+)/(\d+)\.png$', info.filename)
            if match:
                key = tuple(map(int, match.groups()))
                if key in lookup or info.file_size > 2000000:
                    raise ValueError('Ambiguous styles or oversized tile in ZIP')
                lookup[key] = info
        if set(planned) - lookup.keys():
            raise ValueError('ZIP does not completely cover the requested bounds and zooms')
    task.mkdir(parents=True, exist_ok=True)
    stage = task / datetime.now(timezone.utc).strftime('build-%Y%m%dT%H%M%S%f')
    stage.mkdir()
    name = f"{args.name}_{'satellite_2025' if args.satellite else 'roads'}_z8-{maxzoom}.mbtiles"
    target = stage / name
    destination = ROOT / 'software' / 'basemaps' / name
    if destination.exists():
        raise FileExistsError(destination)
    credit = ('EOxCloudless https://cloudless.eox.at by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2025) | CC BY-NC-SA 4.0' if args.satellite else '© OpenStreetMap contributors https://www.openstreetmap.org/copyright | ODbL | coalition.space')
    with closing(sqlite3.connect(target)) as connection:
        connection.execute('CREATE TABLE metadata (name TEXT PRIMARY KEY, value TEXT)')
        connection.execute('CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB, PRIMARY KEY(zoom_level,tile_column,tile_row))')
        for index, (z, x, y) in enumerate(planned, 1):
            if archive:
                data = archive.read(lookup[z, x, y])
            else:
                time.sleep(0.2)
                request = urllib.request.Request(URL.format(z=z,x=x,y=y), headers={'User-Agent':'HMET-offline-map-preparation/1.0'})
                with urllib.request.urlopen(request, timeout=30) as response:
                    data = response.read(2000001)
                if len(data) > 2000000:
                    raise ValueError('Oversized tile response')
            with Image.open(io.BytesIO(data)) as image:
                image.load()
                if image.size != (256,256):
                    raise ValueError(f'Unexpected tile dimensions: {image.size}')
                output = io.BytesIO()
                if archive:
                    image.convert('RGB').quantize(colors=128).save(output,format='PNG',optimize=True)
                else:
                    image.convert('RGB').save(output,format='JPEG',quality=88)
            connection.execute('INSERT INTO tiles VALUES (?,?,?,?)',(z,x,2**z-1-y,output.getvalue()))
            if index % 25 == 0:
                connection.commit()
                print(f'{index}/{len(planned)}',flush=True)
            if target.stat().st_size > args.budget_mb * 1000000:
                raise ValueError('Budget exceeded; incomplete map will not be installed')
        metadata = {'name':f'{args.name} {mode}', 'hmet_map_type':mode,'format':'jpg' if args.satellite else 'png','minzoom':'8','maxzoom':str(maxzoom),'bounds':','.join(map(str,BOUNDS)),'attribution':credit,'type':'baselayer','version':'1.3','created_at':datetime.now(timezone.utc).isoformat()}
        connection.executemany('INSERT INTO metadata VALUES (?,?)',metadata.items())
        connection.commit()
        if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('SQLite integrity check failed')
        if connection.execute('SELECT COUNT(*) FROM tiles').fetchone()[0] != len(planned):
            raise ValueError('Incomplete tile set')
    if archive:
        archive.close()
    if target.stat().st_size > args.budget_mb * 1000000:
        raise ValueError('Final database exceeds budget')
    manifest = dict(metadata,bytes=target.stat().st_size,sha256=hashlib.sha256(target.read_bytes()).hexdigest(),tile_count=len(planned),coverage=f'bounds {args.bounds}',source=URL if args.satellite else 'https://download.tiles.coalition.space/')
    (stage / 'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    target.rename(destination)
    print(f'Installed verified map: {destination}')
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
