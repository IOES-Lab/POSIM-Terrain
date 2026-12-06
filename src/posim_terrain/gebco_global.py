"""Build and read a local GEBCO 2026 ice surface grid, one degree per block."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import tempfile

import numpy as np

DOI = '10.5285/4f68d5c7-45eb-f999-e063-7086abc036fa'
PRODUCT = 'GEBCO_2026, ice surface elevation and type identifier'
TILE = 30
TILES = {(s, w) for s in range(-90, 90, TILE) for w in range(-180, 180, TILE)}
PIXELS = 240


def _covers_world(tiles):
    remaining = TILES.copy()
    for tile in tiles:
        y, x = tile['south'], tile['west']
        side = tile['north'] - y
        if (type(y) is not int or type(x) is not int or type(side) is not int
                or side not in (TILE, 90) or y % side or x % side or tile['east'] != x + side):
            return False
        for s in range(y, y + side, TILE):
            for w in range(x, x + side, TILE):
                if (s, w) not in remaining:
                    return False
                remaining.remove((s, w))
    return not remaining


def _filename(south, west, side):
    y, x = south // side * side, west // side * side
    return f'gebco_2026_n{y+side:.1f}_s{y:.1f}_w{x:.1f}_e{x+side:.1f}.nc'


def _check_origin(origin, south, west):
    if (origin['product'] != PRODUCT or origin['doi'] != DOI
            or origin['file'] not in (_filename(south, west, TILE), _filename(south, west, 90))
            or not origin['source'].startswith('https://download.gebco.net/api/queue/download/GEBCO_')
            or not re.fullmatch('[0-9a-f]{64}', origin['sha256'])
            or not re.fullmatch('[0-9a-f]{64}', origin['archive_sha256'])):
        raise ValueError('invalid_gebco_origin')


def _digest(south, west, origin, data):
    return hashlib.sha256(f'{south},{west},{origin}'.encode() + data).digest()


def _write_tile(db, folder, tile):
    from netCDF4 import Dataset

    south, west = int(tile['south']), int(tile['west'])
    side = tile['north'] - south
    size = side * PIXELS
    info = tile['files']['elevation']
    if (info['file'] != _filename(south, west, side)
            or info['variable'] != 'elevation' or info['dtype'] != 'int16' or info['cells'] != size**2):
        raise ValueError('invalid_gebco_tile')
    origin = dict(product=PRODUCT, doi=DOI, source=tile['source'], archive_sha256=tile['archive_sha256'],
                  file=info['file'], sha256=info['sha256'])
    _check_origin(origin, south, west)
    metadata = json.dumps(origin, sort_keys=True)
    path = folder / info['file']
    before = path.stat()
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() != info['sha256'] or before.st_size != info['size']:
        raise ValueError('gebco_tile_checksum_mismatch')

    with Dataset(path) as ds:
        z = ds['elevation']
        if (ds.id != 'DOI: ' + DOI or not ds.title.startswith('The GEBCO_2026 Grid -')
                or z.dimensions != ('lat', 'lon') or z.shape != (size, size) or z.dtype != np.int16):
            raise ValueError('invalid_gebco_grid')
        centres = (np.arange(size) + .5) / PIXELS
        for axis, start in [('lat', south), ('lon', west)]:
            values = ds[axis][:]
            if (ds[axis].dimensions != (axis,) or np.ma.is_masked(values)
                    or not np.allclose(values, start + centres, rtol=0, atol=1e-7)):
                raise ValueError('invalid_gebco_axis')
        for row in range(0, size, PIXELS):
            strip = z[row:row+PIXELS, :]
            if (np.ma.is_masked(strip) or strip.dtype != np.int16
                    or strip.min() < -12000 or strip.max() > 10000):
                raise ValueError('invalid_elevation_values')
            y = south + row // PIXELS
            for col in range(0, size, PIXELS):
                x = west + col // PIXELS
                data = strip[:, col:col+PIXELS].astype('<i2', copy=False).tobytes()
                db.execute('INSERT INTO blocks VALUES (?, ?, ?, ?, ?)',
                           (y, x, metadata, data, _digest(y, x, metadata, data)))

    after = path.stat()
    if (before.st_ino, before.st_mtime_ns, before.st_size) != (after.st_ino, after.st_mtime_ns, after.st_size):
        raise ValueError('gebco_tile_changed_during_indexing')


def build_index(folder, destination):
    """Publish a complete snapshot after checking the administrator's manifest and all tiles."""
    manifest = json.loads((folder / 'manifest.json').read_text())
    tiles = manifest['tiles']
    if (manifest['product'] != PRODUCT or manifest['doi'] != DOI
            or manifest['rows'] != 43200 or manifest['columns'] != 86400
            or manifest['interval_arcsec'] != 15 or manifest['registration'] != 'pixel-centre'
            or not _covers_world(tiles)):
        raise ValueError('invalid_global_gebco_manifest')
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        path = Path(tmp) / 'elevation.sqlite'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE blocks (south INTEGER, west INTEGER, origin TEXT, '
                       'elevation BLOB, sha256 BLOB, PRIMARY KEY(south, west))')
            for tile in tiles:
                _write_tile(db, folder, tile)
                print('Indexed', tile['files']['elevation']['file'], flush=True)
        path.replace(destination / path.name)


def _window(db, a, b, c, d):
    values = np.empty((b-a+1, d-c+1), dtype='<i2')
    origins = []
    for row in range(a // PIXELS, b // PIXELS + 1):
        for col in range(c // PIXELS, d // PIXELS + 1):
            south, west = row - 90, col - 180
            block = db.execute('SELECT origin, elevation, sha256 FROM blocks WHERE south=? AND west=?',
                               (south, west)).fetchone()
            if not block:
                raise ValueError('missing_gebco_block')
            metadata, data, digest = block
            if _digest(south, west, metadata, data) != digest:
                raise ValueError('gebco_block_checksum_mismatch')
            origin = json.loads(metadata)
            _check_origin(origin, south, west)
            if origin not in origins:
                origins.append(origin)
            z = np.frombuffer(data, dtype='<i2').reshape(PIXELS, PIXELS)
            y, x = row * PIXELS, col * PIXELS
            lo, hi = max(a, y), min(b+1, y+PIXELS)
            left, right = max(c, x), min(d+1, x+PIXELS)
            values[lo-a:hi-a, left-c:right-c] = z[lo-y:hi-y, left-x:right-x]
    if values.min() < -12000 or values.max() > 10000:
        raise ValueError('invalid_elevation_values')
    lat = -90 + (np.arange(a, b+1) + .5) / PIXELS
    lon = -180 + (np.arange(c, d+1) + .5) / PIXELS
    return lat, lon, values, origins


def local_windows(root, a, b, windows):
    """Use one verified snapshot for both sides of a date-line request, or neither."""
    path = root / 'gebco-global-2026' / 'elevation.sqlite'
    try:
        if not path.is_file():
            return None
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
            return [_window(db, a, b, c, d) for c, d in windows]
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('validated', type=Path, help='Directory with manifest.json and global elevation NetCDF tiles')
    parser.add_argument('destination', type=Path, help='Target providers/gebco-global-2026 directory')
    args = parser.parse_args()
    build_index(args.validated, args.destination)
