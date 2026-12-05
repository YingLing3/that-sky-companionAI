"""Offline T128 tests; read only the external reviewed fixture, never ship it."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest import mock
import uuid
import zipfile

CLIENT = Path(__file__).resolve().parents[1]
ROOT = CLIENT.parent
FIXTURE = ROOT / "ref/packs/data-bootstrap.zip"
sys.path.insert(0, str(CLIENT / "app"))
from xg_gamedata import bootstrap, catalog_state

FIRST = "01234567-1234-4000-8000-000000000001"
SECOND = "01234567-1234-4000-8000-000000000002"


@unittest.skipUnless(FIXTURE.is_file(), "external T128 fixture not distributed with client")
class Bootstrap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = ROOT / (".t128-bootstrap-test-" + uuid.uuid4().hex[:10])
        cls.work.mkdir()
        cls.addClassCleanup(shutil.rmtree, bootstrap.long_path(cls.work, force=True))
        cls.template = cls.work / "pack"
        with zipfile.ZipFile(FIXTURE) as zf:
            for item in zf.infolist():
                dest = cls.template / item.filename
                if not dest.resolve().is_relative_to(cls.template.resolve()):
                    raise AssertionError("fixture scope")
                os.makedirs(bootstrap.long_path(dest.parent), exist_ok=True)
                with open(bootstrap.long_path(dest), "xb") as stream:
                    stream.write(zf.read(item))
        cls.packs = {"data-bootstrap": cls.template}

    def setUp(self):
        self.data = self.work / ("data-" + uuid.uuid4().hex[:8])
        self.data.mkdir()

    def install(self, account, account_uuid):
        return bootstrap.ensure(self.data, account, account_uuid, self.packs)

    def test_multi_account_upgrade_all_maps_and_remove(self):
        archive = self.template / bootstrap.BASE / "__XG_ACCOUNT_ID__/manifest.json"
        before = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.assertEqual(self.install("alpha", FIRST), {"ok": True, "state": "bound", "maps": 115, "variants": 3})
        self.assertEqual(self.install("beta", SECOND)["state"], "bound")
        self.assertEqual(self.install("alpha", FIRST)["state"], "already_bound")
        self.assertFalse(bootstrap.is_bound(self.data, "alpha", SECOND))
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), before)
        with mock.patch.dict(os.environ, {"XG_DATA_DIR": str(self.data)}):
            for account, account_uuid in (("alpha", FIRST), ("beta", SECOND)):
                self.assertEqual(catalog_state._verify_request({"data": str(self.data), "account": account,
                    "uuid": account_uuid, "build": 421629}), {"maps": 115, "variants": 3})
        self.assertTrue(bootstrap.remove(self.data, "alpha", FIRST))
        self.assertFalse(bootstrap.remove(self.data, "alpha", FIRST))
        root, folder, record, binding = bootstrap._paths(self.data, "alpha", FIRST)
        self.assertFalse(folder.exists())
        self.assertFalse(record.exists())
        self.assertNotIn(binding, json.loads((root / bootstrap.PINS).read_bytes()))
        self.assertNotIn(FIRST, json.loads((root / bootstrap.SOURCES).read_bytes()))
        own = json.loads((root / bootstrap.PROFILES).read_bytes())["maps"][bootstrap.HOME]["current_capture"]["by_account"]
        self.assertEqual(list(own), [SECOND])
        self.assertTrue(bootstrap.is_bound(self.data, "beta", SECOND))
        self.assertTrue(archive.exists())

    def seed_legacy_migration(self):
        root, folder, _record, _binding = bootstrap._paths(self.data, "alpha", FIRST)
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_bytes(b'{"old":true}')
        (root / bootstrap.PROFILES).parent.mkdir(parents=True)
        (root / bootstrap.PROFILES).write_text(json.dumps({"apk_build": 36851, "maps": {
            bootstrap.HOME: {"current_capture": {"by_account": {
                FIRST: {"record_dir": "old-owned-capture"}}}}}}), encoding="utf-8")
        old = root / bootstrap.CAPTURES / "old-owned-capture"
        old.mkdir(parents=True)
        (old / "kept.txt").write_bytes(b"unchanged")
        return root, folder, old

    def test_migration_verifies_all_accounts_before_switching(self):
        root, folder, old = self.seed_legacy_migration()
        index = root / "gamedata-packs/index.json"
        index.parent.mkdir()
        index.write_bytes(b"fixture generation 1")
        runtime_check = catalog_state._runtime_check
        verified = []
        def verify(req):
            self.assertEqual((folder / "manifest.json").read_bytes(), b'{"old":true}')
            verified.append(req["account"])
            return runtime_check(req)
        with mock.patch.object(catalog_state, "_runtime_check", side_effect=verify):
            out = bootstrap.migrate_all(root, (("alpha", FIRST), ("beta", SECOND)), self.packs)
        self.assertEqual(out["accountCount"], 2)
        self.assertEqual(verified, ["alpha", "beta"])
        self.assertEqual((old / "kept.txt").read_bytes(), b"unchanged")
        self.assertTrue(bootstrap.is_bound(root, "alpha", FIRST))
        self.assertTrue(bootstrap.is_bound(root, "beta", SECOND))
        retired = list((root / bootstrap.RETIRED / "alpha").glob("*/receipt.json"))
        self.assertEqual(len(retired), 1)
        note = json.loads(retired[0].read_bytes())
        self.assertEqual(note["record_dirs"], ["old-owned-capture"])
        self.assertEqual(note["generation"], bootstrap.generation(root, "alpha", FIRST))
        self.assertEqual((retired[0].parent / "catalog/manifest.json").read_bytes(), b'{"old":true}')
        self.assertFalse((root / bootstrap.MIGRATION / "pending.json").exists())
        identity = bootstrap.pack_generation(root)
        self.assertTrue(bootstrap.ready_for_pack(root, "alpha", FIRST, identity))
        self.assertTrue(bootstrap.ready_for_pack(root, "beta", SECOND, identity))
        index.write_bytes(b"fixture generation 2 changed")
        self.assertFalse(bootstrap.ready_for_pack(root, "alpha", FIRST, bootstrap.pack_generation(root)))

    def test_failed_publish_restores_old_catalog_registry_and_index(self):
        root, folder, old = self.seed_legacy_migration()
        before = (root / bootstrap.PROFILES).read_bytes()
        index = root / "gamedata-packs/index.json"
        index.parent.mkdir()
        index.write_bytes(b"old-index")
        beta = root / bootstrap.BASE / "beta"
        replace = bootstrap._replace
        def fail(source, dest, **kwargs):
            if Path(dest) == beta:
                raise OSError("fixture publish denied")
            return replace(source, dest, **kwargs)
        def prepare():
            index.write_bytes(b"new-index")
            return self.packs
        with mock.patch.object(bootstrap, "_replace", side_effect=fail), mock.patch.object(
                catalog_state, "_runtime_check", return_value={"maps": 115, "variants": 3}):
            with self.assertRaisesRegex(OSError, "fixture publish denied"):
                bootstrap.migrate_all(root, (("alpha", FIRST), ("beta", SECOND)), prepare=prepare)
        self.assertEqual((root / bootstrap.PROFILES).read_bytes(), before)
        self.assertEqual((folder / "manifest.json").read_bytes(), b'{"old":true}')
        self.assertEqual((old / "kept.txt").read_bytes(), b"unchanged")
        self.assertEqual(index.read_bytes(), b"old-index")
        self.assertFalse(beta.exists())
        self.assertFalse((root / bootstrap.MIGRATION / "pending.json").exists())

    def test_interrupted_download_restores_previous_index_at_startup(self):
        root, folder, _old = self.seed_legacy_migration()
        index = root / "gamedata-packs/index.json"
        index.parent.mkdir()
        index.write_bytes(b"new-index")
        token = "0" * 32
        work = root / bootstrap.MIGRATION / ("work-" + token)
        work.mkdir(parents=True)
        (work / "pack-index.before").write_bytes(b"old-index")
        pending = root / bootstrap.MIGRATION / "pending.json"
        pending.write_bytes(bootstrap._canon({"schema": 1, "transaction": token,
            "accounts": [["alpha", FIRST]], "committed": False, "index_existed": True}))
        self.assertTrue(bootstrap.recover_migration(root))
        self.assertFalse(bootstrap.recover_migration(root))
        self.assertEqual(index.read_bytes(), b"old-index")
        self.assertEqual((folder / "manifest.json").read_bytes(), b'{"old":true}')

    def test_scope_and_native_loader_unchanged(self):
        self.install("alpha", FIRST)
        root, folder, record, binding = bootstrap._paths(self.data, "alpha", FIRST)
        manifest = folder / "manifest.json"
        target = record / "record.json"
        original = target.read_bytes()
        from qfsky.map_long0167.load_current_capture import load_current_capture
        with self.assertRaisesRegex(ValueError, "stored_capture_incomplete_record"):
            load_current_capture(root / bootstrap.CAPTURES, record.name, expected_account_binding=binding,
                                 expected_scene="CandleSpace", expected_resource_revision="V76318",
                                 expected_level_id=int(bootstrap.HOME), expected_netversion=bootstrap._NV)
        with self.assertRaisesRegex(ValueError, "bootstrap_manifest_scope"):
            bootstrap.catalog_input(root, manifest, SECOND)
        (record / bootstrap.RECEIPT).rename(record / "receipt.removed")
        with self.assertRaisesRegex(ValueError, "bootstrap_manifest_scope"):
            bootstrap.catalog_input(root, manifest, FIRST)
        (record / "receipt.removed").rename(record / bootstrap.RECEIPT)
        fake = json.loads(original)
        fake["capture_variant"] = "current-profile-player-pair-v1"
        target.write_bytes(json.dumps(fake).encode())
        self.assertFalse(bootstrap.is_bound(root, "alpha", FIRST))

    def test_existing_record_kept_even_when_no_packs(self):
        data = self.data
        path = data / bootstrap.PROFILES
        path.parent.mkdir(parents=True)
        original = b'{"maps":{"3526133726":{"current_capture":{"by_account":{"' + FIRST.encode() + b'":{"record_dir":"native"}}}}}}'
        path.write_bytes(original)
        self.assertEqual(bootstrap.existing(data, "alpha", FIRST), "existing_recording")
        self.assertEqual(bootstrap.ensure(data, "alpha", FIRST, {}), {"ok":True,"state":"existing_recording"})
        self.assertEqual(path.read_bytes(), original)

    def test_remove_preserves_replacement_real_catalog(self):
        self.install("alpha", FIRST)
        root, folder, record, _binding = bootstrap._paths(self.data, "alpha", FIRST)
        native_manifest = b'{"kind":"asset-bootstrap-experimental","source_kind":"existing_native_capture_not_live_current"}'
        (folder / "manifest.json").write_bytes(native_manifest)
        self.assertFalse(bootstrap.is_bound(root, "alpha", FIRST))
        self.assertTrue(bootstrap.remove(root, "alpha", FIRST))
        self.assertFalse(record.exists())
        self.assertEqual((folder / "manifest.json").read_bytes(), native_manifest)

    def test_install_rolls_back_profile_and_private_dirs_on_publish_failure(self):
        root, folder, record, _binding = bootstrap._paths(self.data, "alpha", FIRST)
        replace = bootstrap._replace

        def fail_last(source, dest, **kwargs):
            if Path(dest) == folder:
                raise OSError("fixture publish denied")
            return replace(source, dest, **kwargs)

        with mock.patch.object(bootstrap, "_replace", side_effect=fail_last):
            with self.assertRaisesRegex(OSError, "fixture publish denied"):
                self.install("alpha", FIRST)
        self.assertFalse(folder.exists())
        self.assertFalse(record.exists())
        self.assertFalse((root / bootstrap.PROFILES).exists())
        self.assertFalse((root / bootstrap.SOURCES).exists())
        self.assertFalse((root / bootstrap.PINS).exists())
        self.assertEqual(self.install("alpha", FIRST)["state"], "bound")

    def test_runtime_preparation_selects_starter_and_keeps_native_auth_check(self):
        self.install("alpha", FIRST)
        xg = catalog_state._paths(self.data)
        catalog_state._ensure_qfsky_paths(xg)
        root, folder, _record, _binding = bootstrap._paths(self.data, "alpha", FIRST)
        module_name = "qfsky._test_desktop_connection_t128"
        path = xg.OVERLAY / "qfsky/connection0167.py"
        spec = importlib.util.spec_from_file_location(module_name, path)
        entry = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {module_name: entry}):
            spec.loader.exec_module(entry)
        manifest = folder / "manifest.json"
        profile = root / bootstrap.PROFILES
        saved = {"XG_DATA_DIR": str(root), "QFLY_JOIN_MODE": "current", "QFLY_JOIN_CONFIG": str(profile),
                 "QFLY_RESOURCE_REVISION": "V76318", "QFSKY_ASSET_CATALOG_TRIAL": "1",
                 "QFSKY_ASSET_CATALOG_MANIFEST": str(manifest),
                 "QFSKY_ASSET_CATALOG_MANIFEST_SHA256": hashlib.sha256(manifest.read_bytes()).hexdigest()}
        synthetic_account = {"id": "alpha", "user_uuid": FIRST}
        with mock.patch.dict(os.environ, saved), mock.patch.object(entry.fp, "device") as device:
            with self.assertRaisesRegex(ValueError, "缺少账号归属信息"):
                entry.prepare_current_long(synthetic_account, map_id=int(bootstrap.HOME))
            device.assert_not_called()
            with mock.patch.object(entry, "_validate_account") as checked:
                value = entry.prepare_current_long(synthetic_account, map_id=int(bootstrap.HOME))
            checked.assert_called_once_with(synthetic_account, 421629)
            device.assert_called_once_with(FIRST)
            self.assertEqual(value.current_inputs.metadata()["source_kind"], bootstrap.KIND)


if __name__ == "__main__":
    unittest.main()
