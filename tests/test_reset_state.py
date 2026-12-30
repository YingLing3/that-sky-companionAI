"""Offline reset/state certification regressions. Only disposable fixture data."""
from __future__ import annotations
import ast
import copy
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
for p in (APP, APP / "bot", APP / "escort-v31-server"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from qfsky.version_profile import CURRENT_BUILD, profile_for_build
from qfsky.join0167_profile import account_binding
from xg_gamedata import catalog_state
import install_support
from test_catalog_async14 import settled, wait_idle

PROFILE = profile_for_build(CURRENT_BUILD)
UUID = "11111111-1111-4111-8111-111111111111"


def write_json(path, doc, **kwargs):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path, default=None):
    try: return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError): return default


def source_subset(path, env, constants=()):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))
             or isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in constants for t in n.targets)]
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])), str(path), "exec"), env)
    return types.SimpleNamespace(**env)


class FixtureCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="reset-state-fixture-", dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name)
        self.writes = []
        def recording_write(path, value, **kwargs):
            self.writes.append((Path(path), copy.deepcopy(value)))
            write_json(path, value)
        self.xg = types.SimpleNamespace(DATA=self.data, APP=APP, ROOT=ROOT, INSTALL_ROOT=ROOT,
            CONTROL=self.data / "control", LOGS=self.data / "logs",
            WIZARD_TASK=self.data / "control/wizard_task.json",
            CURRENT_PROFILES=self.data / "runtime/private/current_profiles",
            CAPTURE_STATUS=self.data / "control/capture.json",
            ASSET_RELEASE=self.data / "runtime/terrain-experimental-20261104/release-v20-hop-trial",
            ACCOUNTS_JSON=self.data / "runtime/runtime-data/accounts.json",
            read_json=read_json, write_json=recording_write, ensure_dirs=lambda: None,
            python_exe=lambda: sys.executable,
            props_dir=lambda: self.data / "game/fixture-version/props")

    def capture(self, name="home-current", **updates):
        record = dict(apk_build=PROFILE["build"], native_sha256=PROFILE["native_sha256"],
            resource_revision=PROFILE["resource_revision"], scene="CandleSpace", level_id=PROFILE["home_level_id"],
            netversion_u16=list(PROFILE["home_netversion"]),
            account_binding={"value": account_binding(UUID)}, captured_utc="2026-11-14T00:00:00Z")
        record.update(updates)
        path = self.xg.CURRENT_PROFILES / name
        write_json(path / "record.json", record)
        return path


class RuntimeCatalogueStateTests(FixtureCase):
    def setUp(self):
        super().setUp()
        wait_idle()
        catalog_state._CACHE.clear()
        self.folder = self.xg.ASSET_RELEASE / "asset-catalog-acct/fixture-a"
        self.manifest = self.folder / "manifest.json"
        write_json(self.manifest, {"apk_build": PROFILE["build"], "native_sha256": PROFILE["native_sha256"]})

    def test_presence_without_runtime_validation_is_not_certified(self):
        with mock.patch.object(catalog_state, "_runtime_check", side_effect=ValueError("fixture_invalid")):
            row = settled(self.data, "fixture-a", UUID)
        self.assertFalse(row["certified"]); self.assertEqual(row["message"], catalog_state.REBUILD_MESSAGE)

    def test_old_catalog_build_rejected_without_loader(self):
        write_json(self.manifest, {"apk_build": 421589, "native_sha256": "legacy"})
        with mock.patch.object(catalog_state, "_runtime_check") as runtime:
            row = settled(self.data, "fixture-a", UUID)
        self.assertFalse(row["certified"]); self.assertEqual(row["state"], "stale"); runtime.assert_not_called()

    def test_real_child_process_rejects_legacy_manifest(self):
        write_json(self.manifest, {"apk_build": 421589, "native_sha256": "legacy"})
        request = {"data": str(self.data), "account": "fixture-a", "uuid": UUID, "build": CURRENT_BUILD}
        with self.assertRaisesRegex(ValueError, "catalog_version_stale"):
            catalog_state._runtime_check(request)

    def test_real_child_rejects_36851_current_build_capture(self):
        from xg_gamedata import upgrade0171
        archive = profile_for_build(421629)
        write_json(self.manifest, {"apk_build": 421629, "native_sha256": archive["native_sha256"],
                                   "migration_0171": upgrade0171._marker("a"*64, "b"*64)})
        self.capture(apk_build=421629, native_sha256=archive["native_sha256"],
                     resource_revision=archive["resource_revision"],
                     netversion_u16=[36851, 49307, 23536, 0, 0, 25536])
        profiles = {"apk_build": 421629, "resource_revision": archive["resource_revision"],
                    "maps": {str(PROFILE["home_level_id"]): {"scene": "CandleSpace",
                        "current_capture": {"by_account": {UUID: {"record_dir": "home-current"}}}}}}
        write_json(self.data / "runtime/private/connection0167_profiles.local.json", profiles)
        request = {"data": str(self.data), "account": "fixture-a", "uuid": UUID, "build": CURRENT_BUILD}
        with self.assertRaisesRegex(ValueError, "donor_version"):
            catalog_state._runtime_check(request)

    def test_status_does_not_certify_directory_presence_or_another_account(self):
        from xg_gamedata import status
        write_json(self.folder.parent / "fixture-other/manifest.json", {"entries": {"1": {}}})
        with mock.patch.object(catalog_state, "certify", return_value={"certified": False, "state": "invalid", "account": "fixture-a"}) as check:
            result = status.collect(self.data, account="fixture-a", account_uuid=UUID, profile=PROFILE)
        self.assertFalse(result["done"]["catalog"])
        self.assertEqual(len(result["catalogs"]), 2)
        self.assertEqual(check.call_count, 1)
        other = next(r for r in result["catalogs"] if r["account"] == "fixture-other")
        self.assertFalse(other["certified"]); self.assertEqual(other["state"], "not_current_account")

    def test_success_cached_only_until_any_output_changes(self):
        with mock.patch.object(catalog_state, "_runtime_check", return_value={"maps": 115, "variants": 2}) as runtime:
            self.assertTrue(settled(self.data, "fixture-a", UUID)["certified"])
            self.assertTrue(settled(self.data, "fixture-a", UUID)["certified"])
            self.assertEqual(runtime.call_count, 1)
            (self.folder / "changed.bin").write_bytes(b"changed")
            self.assertTrue(settled(self.data, "fixture-a", UUID)["certified"])
            self.assertEqual(runtime.call_count, 2)

    def test_change_during_validation_is_not_certified(self):
        def mutate(request):
            (self.folder / "new.bin").write_bytes(b"changed")
            return {"maps": 115, "variants": 2}
        with mock.patch.object(catalog_state, "_runtime_check", side_effect=mutate):
            first = catalog_state.certify(self.data, "fixture-a", UUID, PROFILE)
            self.assertEqual(first["state"], "checking")
            wait_idle()
        # The changed fingerprint must not receive the old job's certificate.
        with catalog_state._LOCK:
            row = next(r for r in catalog_state._CACHE.values() if r["code"] == "catalog_changed_during_validation")
        self.assertFalse(row["certified"]); self.assertEqual(row["code"], "catalog_changed_during_validation")

    def test_subprocess_environment_does_not_mutate_parent(self):
        prior = os.environ.get("QFLY_RESOURCE_REVISION")
        captured = []
        def run(argv, **kwargs):
            captured.append((argv, kwargs))
            return types.SimpleNamespace(returncode=0, stdout='{"ok":true,"checked":{"maps":1,"variants":0}}')
        request = {"data": str(self.data), "account": "fixture-a", "uuid": UUID, "build": CURRENT_BUILD}
        with mock.patch.object(catalog_state.xg_exec, "run", side_effect=run):
            self.assertEqual(catalog_state._runtime_check(request)["maps"], 1)
        self.assertEqual(os.environ.get("QFLY_RESOURCE_REVISION"), prior)
        self.assertEqual(captured[0][1]["env"]["XG_DATA_DIR"], str(self.data))
        self.assertNotIn(UUID, " ".join(captured[0][0]))

    def test_real_verify_all_installs_current_resource_env_and_restores_it(self):
        from xg_gamedata import catalog
        import hashlib as h
        raw = b"fixture"
        digest = h.sha256(raw).hexdigest()
        entry = {"actor_sha256": digest, "cache_sha256": digest, "scene_sha256": digest}
        manifest = {"entries": {"1": entry}, "variants": {}}
        fake_profile = types.SimpleNamespace(binding="binding", record={"actor_sha256": digest}, cache=raw, blob=raw)
        seen = []
        def loader(uuid, map_id, **kwargs):
            seen.append(dict(os.environ))
            return None, fake_profile, entry
        xg = catalog_state._paths(self.data)
        previous = {k: os.environ.get(k) for k in ("QFLY_RESOURCE_REVISION", "QFLY_JOIN_CONFIG", "QFSKY_ASSET_CATALOG_MANIFEST")}
        with mock.patch.dict(sys.modules, {"qfsky.asset_catalog_runtime_v32c": types.SimpleNamespace(load_catalog_trial=loader)}):
            checked = catalog._verify_all(xg, UUID, "binding", manifest, self.manifest, PROFILE["resource_revision"], None)
        self.assertEqual(checked, {"maps": 1, "variants": 0})
        self.assertEqual(seen[0]["QFLY_RESOURCE_REVISION"], PROFILE["resource_revision"])
        self.assertEqual(seen[0]["QFLY_JOIN_CONFIG"], str(xg.PROFILES_JSON))
        self.assertEqual(seen[0]["QFLY_JOIN_MODE"], "current")
        self.assertEqual(previous, {k: os.environ.get(k) for k in previous})


if __name__ == "__main__":
    unittest.main(verbosity=2)
