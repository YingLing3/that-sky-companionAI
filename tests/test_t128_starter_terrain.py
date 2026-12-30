"""Offline Windows terrain checks, using read-only ref archives and synthetic IDs."""
from pathlib import Path
import hashlib
import json
import os
import sys
import time
import tempfile
import threading
import unittest
from zipfile import ZipFile
from unittest.mock import patch

CLIENT = Path(__file__).resolve().parents[1]
APP = CLIENT / 'app'
REF = CLIENT.parent / 'ref' / 'packs'
sys.path[:0] = [str(APP), str(APP / 'src'), str(APP / 'bot')]

from bot.experimental_ground_entry import _load_scene_catalog
from skyterrain.bound_factory import BoundBackendFactory
from skyterrain.session import SceneScope
from xg_gamedata.terrain_packs import MapDownloads, StarterTerrain, pending_request


@unittest.skipUnless((REF / "manifest.json").is_file(), "external T128 fixtures not distributed with client")
class TerrainFixtures(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.data = Path(self.folder.name)
        self.manifest = json.loads((REF / 'manifest.json').read_bytes())
        self.roots = {}
        for ident in ('common', 'data-terrain-catalog', 'map-CandleSpace'):
            self.install(ident)
        # Replay T128 under its own manifest-verified catalog rather than the current 433999 pin.
        catalog = self.roots["data-terrain-catalog"] / "multimap-catalog.json"
        self.enterContext(patch.multiple("xg_gamedata.terrain_packs", SOURCE_BUILD="421629",
                                        CATALOG_SHA256=hashlib.sha256(catalog.read_bytes()).hexdigest()))
        self.download_called = threading.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.terrain = StarterTerrain(self.data, 'sample-account', 'sample-uuid', store=self)
        self.rows = {row['scene_name']: row for row in _load_scene_catalog(
            self.terrain.catalog, self.terrain.sha).values()}

    def install(self, ident):
        archive = REF / (ident + '.zip')
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.assertEqual(digest, self.manifest['packs'][ident]['sha256'])
        root = self.data / ident
        with ZipFile(archive) as files:
            files.extractall(root)
        self.roots[ident] = root

    def installed(self, *, purpose, scene=None, expected_build):
        self.assertEqual(expected_build, '421629')
        self.assertIn(purpose, ('common', 'map'))
        packs = ('common', 'data-terrain-catalog')
        if purpose == 'map':
            packs += ('map-' + scene,)
        return {name: self.roots[name] for name in packs} if all(n in self.roots for n in packs) else {}

    def plan(self, *, purpose, scene, expected_build):
        self.assertEqual((purpose, expected_build), ('map', '421629'))
        self.assertIn(scene, ('CandleSpace', 'MainStreet'))
        return {'key': 'offline-plan', 'total': self.manifest['packs']['map-' + scene]['size']}

    def execute(self, key, *, purpose, scene, expected_build, progress, cancelled):
        plan = self.plan(purpose=purpose, scene=scene, expected_build=expected_build)
        self.assertEqual(key, plan['key'])
        progress('test', plan['total'] // 2, plan['total'])
        self.download_called.set()
        self.release.wait(3)
        if cancelled():
            raise RuntimeError('cancelled')
        self.install('map-' + scene)

    def test_starter_catalog_maps_bind_to_actual_windows_engine(self):
        self.install('map-MainStreet')
        engine = APP / 'engine'
        node = CLIENT / 'runtime' / 'node' / ('node.exe' if os.name == 'nt' else 'node')
        for name in ('CandleSpace', 'MainStreet'):
            with self.subTest(scene=name):
                row = self.rows[name]
                root = self.terrain.scene_root(row, ('room', name))
                self.assertEqual(root, self.roots['map-' + name])
                backend = BoundBackendFactory(root, engine_root=engine, node_executable=node,
                    foot_offset=(0, 0, 0), navigation_window=row['navigation_window'],
                    worker_profile='preserving_imported_nav')(row, SceneScope(row['scene_hash'], name, 1))
                try:
                    backend.configure_map_cold_timeout()
                    prepared = backend.prepare()
                    self.assertEqual(prepared.status, 'ready', prepared)
                    self.assertIsNotNone(backend._ground_surface)
                    self.assertEqual(backend.binding_snapshot()['scene_name'], name)
                finally:
                    backend.close()

    def test_missing_map_requests_only_current_synthetic_account_and_needs_confirmation(self):
        row = self.rows['MainStreet']
        self.assertIsNone(self.terrain.scene_root(row, ('room', 1), stopped=lambda: True))
        self.assertIsNone(pending_request(self.data, 'sample-account'))
        self.assertIsNone(self.terrain.scene_root(row, ('room', 1)))
        req = pending_request(self.data, 'sample-account')
        self.assertEqual(req['scene'], 'MainStreet')
        self.assertIsNone(pending_request(self.data, 'other-account'))
        self.assertIsNone(pending_request(self.data, 'sample-account', now=lambda: req['at'] + 21))
        jobs = MapDownloads(self.data, lambda: ('sample-account', 'sample-uuid'), service=lambda: self,
                            verifier=lambda _, acc, user: (acc, user) == ('sample-account', 'sample-uuid'))
        self.assertEqual(jobs.act('start', {'id': req['id'], 'confirm': True})[0], 409)
        self.assertFalse(self.download_called.is_set())
        self.assertEqual(jobs.act('plan', {'id': req['id']})[0], 200)
        self.assertEqual(jobs.act('start', {'id': req['id'], 'key': 'offline-plan', 'confirm': False})[0], 409)
        self.assertEqual(jobs.act('start', {'id': req['id'], 'key': 'offline-plan', 'confirm': True})[0], 202)
        self.assertTrue(self.download_called.wait(3))
        self.assertGreater(jobs.status()['job']['done'], 0)
        self.assertEqual(jobs.act('cancel', {'id': req['id']})[0], 200)
        self.release.set()
        limit = time.monotonic() + 3
        while jobs.status()['job']['state'] == 'running' and time.monotonic() < limit:
            time.sleep(.01)
        self.assertEqual(jobs.status()['job']['state'], 'cancelled')
        self.assertNotIn('map-MainStreet', self.roots)

        # Cancellation consumes the approval; retry requires a fresh quote.
        approval = {'id': req['id'], 'key': 'offline-plan', 'confirm': True}
        self.assertEqual(jobs.act('start', approval)[0], 409)
        self.assertEqual(jobs.act('plan', {'id': req['id']})[0], 200)
        self.assertEqual(jobs.act('start', approval)[0], 202)
        limit = time.monotonic() + 3
        while jobs.status()['job']['state'] == 'running' and time.monotonic() < limit:
            time.sleep(.01)
        self.assertEqual(jobs.status()['job']['state'], 'done')
        self.assertEqual(self.terrain.scene_root(row, ('room', 1)), self.roots['map-MainStreet'])

    def test_failed_initial_home_pack_can_be_retried_from_confirmed_home(self):
        self.roots.pop('map-CandleSpace')
        terrain = StarterTerrain(self.data, 'sample-account', 'sample-uuid', store=self)
        row = self.rows['CandleSpace']
        self.assertIsNone(terrain.scene_root(row, ('room', 1)))
        req = pending_request(self.data, 'sample-account')
        self.assertEqual(req['scene'], 'CandleSpace')
        jobs = MapDownloads(self.data, lambda: ('sample-account', 'sample-uuid'), service=lambda: self,
                            verifier=lambda _, acc, user: (acc, user) == ('sample-account', 'sample-uuid'))
        code, result = jobs.act('plan', {'id': req['id']})
        self.assertEqual(code, 200)
        self.assertEqual(result['plan']['total'], self.manifest['packs']['map-CandleSpace']['size'])
        self.release.set()
        self.assertEqual(jobs.act('start', {'id': req['id'], 'key': result['plan']['key'], 'confirm': True})[0], 202)
        limit = time.monotonic() + 3
        while jobs.status()['job']['state'] == 'running' and time.monotonic() < limit:
            time.sleep(.01)
        self.assertEqual(jobs.status()['job']['state'], 'done')
        self.assertEqual(terrain.scene_root(row, ('room', 1)), self.roots['map-CandleSpace'])


if __name__ == '__main__':
    unittest.main()
