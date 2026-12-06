"""Verified GEBCO 2026 blocks supply terrain when CEDA is unavailable."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from netCDF4 import Dataset
import numpy as np

from posim_terrain import gebco_global
from posim_terrain.terrain import DOI, build, gebco_grid


class GlobalTerrainTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, WWOS_ASSETS_DIR=temp.name)
        env.start()
        self.addCleanup(env.stop)
        outage = patch('posim_terrain.terrain_sources.cached_download',
                       side_effect=HTTPError('CEDA', 500, 'Server Error', {}, None))
        self.download = outage.start()
        self.addCleanup(outage.stop)
        self.db = self.root / 'providers' / 'gebco-global-2026' / 'elevation.sqlite'
        self.db.parent.mkdir(parents=True)

    def add_block(self, south, west, elevation, doi=DOI):
        y, x = south // 90 * 90, west // 90 * 90
        origin = json.dumps(dict(product='GEBCO_2026, ice surface elevation and type identifier',
                                 doi=doi, source='https://download.gebco.net/api/queue/download/GEBCO_test',
                                 file=f'gebco_2026_n{y+90:.1f}_s{y:.1f}_w{x:.1f}_e{x+90:.1f}.nc',
                                 sha256='a' * 64, archive_sha256='b' * 64))
        raw = np.broadcast_to(elevation, (240, 240)).astype('<i2').tobytes()
        digest = hashlib.sha256(f'{south},{west},{origin}'.encode() + raw).digest()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS blocks '
                       '(south, west, origin, elevation, sha256, PRIMARY KEY(south, west))')
            db.execute('INSERT INTO blocks VALUES (?, ?, ?, ?, ?)', (south, west, origin, raw, digest))

    def test_outage_at_voyage_seed_uses_verified_local_grid(self):
        self.add_block(40, 22, -73)
        spec = dict(latitude=40.59038912096543, longitude=22.871264145381197,
                    width_m=1000, height_m=1000, samples=33, source_policy='gebco')
        meta = build(spec, self.root, engine_world=False, validate_sdf=False, numeric_only=True)
        self.download.assert_not_called()
        self.assertAlmostEqual(meta['centre_elevation_m'], -73)
        subset, = meta['baseline_status']['subsets']
        self.assertEqual(subset['origins'][0]['sha256'], 'a' * 64)
        self.assertFalse((self.root / 'source.ascii').exists())
        with np.load(self.root / 'source.npz') as grid:
            np.testing.assert_array_equal(grid['elevation'], -73)
        self.assertEqual(meta['source_url'], 'https://doi.org/' + DOI)
        self.assertEqual(meta['source_sha256'], hashlib.sha256((self.root / 'source.npz').read_bytes()).hexdigest())

    def test_equator_and_prime_meridian_use_all_four_tiles(self):
        for south in (-1, 0):
            for west in (-1, 0):
                self.add_block(south, west, -100 + 20*south + 10*west)
        lon, lat = np.meshgrid(np.array([-1., 0., 1.]) / 480, np.array([-1., 0., 1.]) / 480)
        heights, _, _, _, records, _ = gebco_grid(lon, lat, self.root)
        np.testing.assert_allclose(heights, [[-130, -125, -120], [-120, -115, -110], [-110, -105, -100]])
        self.assertEqual(len(records[0]['origins']), 4)
        self.download.assert_not_called()

    def test_date_line_requires_both_edge_blocks(self):
        self.add_block(10, 179, -10)
        lon = np.array([[179.999, -180., -179.999]])
        lat = np.full(lon.shape, 10.5)
        with self.assertRaises(HTTPError):
            gebco_grid(lon, lat, self.root)
        self.assertFalse((self.root / 'source-0.npz').exists())
        self.download.reset_mock()
        self.add_block(10, -180, -30)
        heights, _, axis, _, records, _ = gebco_grid(lon, lat, self.root)
        np.testing.assert_allclose(heights, [[-15.2, -20., -24.8]])
        self.assertTrue(np.all(np.diff(axis) > 0))
        self.assertEqual([r['file'] for r in records], ['source-0.npz', 'source-1.npz'])
        self.download.assert_not_called()

    def test_invalid_blocks_preserve_ceda_retry(self):
        self.add_block(40, 22, -18, doi='other-edition')
        self.add_block(40, 23, -20)
        self.add_block(40, 24, -21)
        self.add_block(40, 26, -32767)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('UPDATE blocks SET elevation=zeroblob(115200) WHERE west=23')
            db.execute('UPDATE blocks SET west=25 WHERE west=24')
        for west in (22, 23, 24, 25, 26):
            with self.subTest(west=west), self.assertRaises(HTTPError):
                gebco_grid(np.array([west + .5]), np.array([40.5]), self.root)
            self.assertEqual(self.download.call_count, 2)
            self.download.reset_mock()

    def test_builder_rejects_missing_tiles(self):
        manifest = dict(product=gebco_global.PRODUCT, doi=DOI, rows=43200, columns=86400,
                        interval_arcsec=15, registration='pixel-centre', tiles=[])
        (self.root / 'manifest.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'invalid_global_gebco_manifest'):
            gebco_global.build_index(self.root, self.db.parent)
        self.assertFalse(self.db.exists())

    @patch.object(gebco_global, 'TILES', {(0, 0)})
    @patch.object(gebco_global, 'TILE', 1)
    def test_index_checks_original_bytes_and_axes_before_replacing_snapshot(self):
        path = self.root / 'gebco_2026_n1.0_s0.0_w0.0_e1.0.nc'
        with Dataset(path, 'w') as ds:
            ds.id = 'DOI: ' + DOI
            ds.title = 'The GEBCO_2026 Grid - fixture'
            for axis in ('lat', 'lon'):
                ds.createDimension(axis, 240)
                ds.createVariable(axis, 'f8', (axis,))[:] = (np.arange(240) + .5) / 240
            ds.createVariable('elevation', 'i2', ('lat', 'lon'))[:] = (
                np.arange(240)[:, None] * 10 + np.arange(240)[None, :])
        info = dict(file=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    size=path.stat().st_size, variable='elevation', dtype='int16', cells=240**2)
        tile = dict(south=0, west=0, north=1, east=1, files=dict(elevation=info),
                    source='https://download.gebco.net/api/queue/download/GEBCO_test', archive_sha256='a'*64)
        manifest = dict(product=gebco_global.PRODUCT, doi=DOI, rows=43200, columns=86400,
                        interval_arcsec=15, registration='pixel-centre', tiles=[tile])
        index = self.root / 'manifest.json'
        index.write_text(json.dumps(manifest))
        gebco_global.build_index(self.root, self.db.parent)
        with Dataset(path, 'r+') as ds:
            ds['lat'][0] = 0
        with self.assertRaisesRegex(ValueError, 'checksum_mismatch'):
            gebco_global.build_index(self.root, self.db.parent)
        info.update(sha256=hashlib.sha256(path.read_bytes()).hexdigest(), size=path.stat().st_size)
        index.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'invalid_gebco_axis'):
            gebco_global.build_index(self.root, self.db.parent)
        heights, *_ = gebco_grid(np.array([30.5/240]), np.array([10.5/240]), self.root)
        np.testing.assert_allclose(heights, [130])
        self.download.assert_not_called()

    def test_global_coverage_allows_subdivisions_but_no_holes_or_overlap(self):
        tiles = [dict(south=s, west=w, north=s+90, east=w+90)
                 for s in (-90, 0) for w in (-180, -90, 0, 90)]
        self.assertTrue(gebco_global._covers_world(tiles))
        last = tiles.pop()
        tiles.extend(dict(south=s, west=w, north=s+30, east=w+30)
                     for s in (0, 30, 60) for w in (90, 120, 150))
        self.assertTrue(gebco_global._covers_world(tiles))
        self.assertFalse(gebco_global._covers_world(tiles + [last]))
        self.assertFalse(gebco_global._covers_world(tiles[:-1]))
        self.assertFalse(gebco_global._covers_world(tiles[:-1] + [tiles[7]]))
        self.assertFalse(gebco_global._covers_world(tiles[:-1] + [dict(tiles[-1], east=179)]))

    def test_rejects_a_misplaced_subtile_even_with_a_valid_digest(self):
        tile = dict(product=gebco_global.PRODUCT, doi=DOI, sha256='a'*64, archive_sha256='b'*64,
                    source='https://download.gebco.net/api/queue/download/GEBCO_test',
                    file='gebco_2026_n30.0_s0.0_w-90.0_e-60.0.nc')
        gebco_global._check_origin(tile, 29, -61)
        with self.assertRaisesRegex(ValueError, 'invalid_gebco_origin'):
            gebco_global._check_origin(tile, 29, -60)
