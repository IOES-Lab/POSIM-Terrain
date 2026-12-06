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

import numpy as np

from posim_terrain.terrain import DOI, build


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

    def add_block(self, south, west, elevation):
        origin = json.dumps(dict(product='GEBCO_2026, ice surface elevation and type identifier',
                                 doi=DOI, source='https://download.gebco.net/api/queue/download/GEBCO_test',
                                 file='gebco_2026_n90.0_s0.0_w0.0_e90.0.nc',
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
