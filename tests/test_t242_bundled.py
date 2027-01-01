"""Local step four; set XG_TEST_ONLINE_BUNDLE and XG_T242_TMP for the real-data case."""
from hashlib import sha256
import importlib.util
import io
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

TREE = Path(__file__).resolve().parents[1]
APP = TREE / "app"
OLD = "XiaoGuang-gamedata-421629-0123abcd.zip"
REAL = os.environ.get("XG_TEST_ONLINE_BUNDLE")
TMP = os.environ.get("XG_T242_TMP")
ORIGINAL = os.environ.get("XG_T242_ORIGINAL")


def load(name):
    spec = importlib.util.spec_from_file_location("_t242_" + name, APP / "launcher" / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Bundled(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(APP), *sys.path]))
        import xg_paths, xg_gamedata.bundle_location  # share paths across isolated imports
        self.root = Path(tempfile.mkdtemp(dir=TMP)).resolve()
        self.addCleanup(shutil.rmtree, xg_paths.long_path(self.root, force=True))
        self.data = self.root / "data"
        self.data.mkdir()
        self.enterContext(patch.dict(os.environ, XG_DATA_DIR=str(self.data), XG_PYTHON=sys.executable,
                                     SKY_AI_ROOT=str(TREE)))
        with patch.dict(sys.modules, {"xg_account": Mock()}):
            self.setup = load("starter_setup")
        with patch.dict(sys.modules, {"starter_setup": self.setup}):
            self.sb = load("starter_bundle")
        self.loc = self.sb.location
        self.enterContext(patch.object(self.setup.xg_paths, "DATA", self.data))
        self.enterContext(patch.object(self.setup.xg_paths, "INSTALL_ROOT", self.root))
        self.enterContext(patch.object(self.loc, "_downloads", return_value=None))
        self.path = self.loc.inbox() / self.loc.BUNDLED_NAME
        self.blocked = Mock(side_effect=AssertionError("network or browser"))
        for obj, attr in ((socket.socket, "connect"), (self.sb.network, "download_github"),
                          (self.loc, "open_quark"), (self.sb.network, "fetch_notice")):
            self.enterContext(patch.object(obj, attr, self.blocked))
        self.addCleanup(self.blocked.assert_not_called)
        self.accounts = (("alpha", "a"*32), ("beta", "b"*32))
        self.setup._account = lambda: self.accounts[0]
        self.setup.account_snapshot = lambda: self.accounts
        self.jobs = []
        self.sb._start_bg = lambda f, tag, *args: self.jobs.append((f, args))
        self.store = self.sb.pd.PackStore(self.data / "gamedata-packs")
        self.setup._store = lambda: self.store

    def click(self):
        state = self.sb.action("import", {"confirm": True, "bundled": True})
        self.assertTrue(state.get("running"), state)
        f, args = self.jobs.pop()
        f(*args)
        return self.setup.state()

    def test_no_notice_stale_notice_and_later_release(self):
        self.path.write_bytes(b"fixture")
        old = self.path.with_name(OLD)
        old.write_bytes(b"legacy")
        self.assertEqual(self.loc.detect(OLD)["path"], str(old))
        with patch.object(self.loc, "BUNDLED_SIZE", 7):
            for name in (None, OLD, "XiaoGuang-gamedata-433999-0244a289.zip", self.path.name):
                probe = self.loc.detect(name)
                self.assertTrue(probe["bundled"])
                self.assertEqual(probe["path"], str(self.path))
                self.assertEqual(probe["isCurrent"], name == self.path.name)
            future = self.path.with_name(OLD.replace("421629", "500000"))
            future.write_bytes(b"newer")
            self.assertEqual(self.loc.detect(future.name)["path"], str(future))
        self.assertFalse(self.sb.action("import", {"bundled": True})["ok"])
        self.assertFalse(self.jobs)

    def test_swapped_or_removed_file_never_installs(self):
        self.path.write_bytes(b"corrupt")
        self.store.seed_bundle = Mock(side_effect=AssertionError())
        with patch.object(self.loc, "BUNDLED_SIZE", 7):
            self.assertEqual(self.click()["code"], "bundle_local_digest")
            self.path.unlink()
            self.path.with_name(OLD).write_bytes(b"old")
            self.assertEqual(self.click()["code"], "gamedata_plan_changed")
        self.store.seed_bundle.assert_not_called()

    def test_local_file_does_not_replace_login(self):
        self.path.write_bytes(b"test")
        with patch.object(self.loc, "BUNDLED_SIZE", 4), patch.object(
                self.loc, "BUNDLED_SHA256", sha256(b"test").hexdigest()):
            self.assertEqual(self.click()["code"], "gamedata_auth")
        self.assertFalse(self.store.present())

    @unittest.skipUnless(ORIGINAL and TMP, "requires unmodified pre-cleanup bundle")
    def test_old_bundle_is_never_bundled_even_after_rename(self):
        old = self.path.with_name(Path(ORIGINAL).name)
        shutil.copyfile(ORIGINAL, old)
        self.store.seed_bundle = Mock(side_effect=AssertionError("unexpected import"))
        for name in (None, old.name, self.path.name):
            self.assertFalse(self.loc.detect(name).get("bundled"))
        old.rename(self.path)
        self.assertFalse(self.loc.detect().get("bundled"))
        self.assertEqual(self.click()["code"], "gamedata_plan_changed")
        self.store.seed_bundle.assert_not_called()

    @unittest.skipUnless(REAL and TMP, "requires 433999 and private temp directory")
    def test_433999_two_accounts_no_transfer(self):
        from xg_gamedata import catalog_state
        catalog_state._ensure_qfsky_paths()
        raw = Path(REAL).with_name("manifest.json").read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),
                         "71eede48e71eabe58093ce8b64fd40ac064664697b50c7dac14b644e26750c97")
        shutil.copyfile(REAL, self.path)
        self.path.with_name(OLD).write_bytes(b"stale")
        self.sb._probe(OLD)
        self.sb._catalog.update(notice={"fileName": OLD, "build": "421629", "size": 5, "sha256": "0"*64},
                                noticeAt=time.monotonic())
        self.assertTrue(self.sb.catalog()["probe"]["bundled"])
        calls = []
        def get(session, endpoint, *args):
            calls.append(endpoint)
            self.assertEqual(endpoint, "/v1/gamedata/manifest")
            response = io.BytesIO(raw)
            response.status, response.headers = 200, {}
            return response
        self.store._session = lambda: ("https://fixture.invalid", "fixture")
        self.store._get = get
        marks = {}
        def sample(label):
            root = Path(self.setup.xg_paths.long_path(self.data, force=True))
            parts = root / "gamedata-packs"
            def size(p):
                return sum(x.stat().st_size for x in p.rglob("*") if x.is_file())
            if label == "done":
                files = [x.stat() for x in root.rglob("*") if x.is_file()]
                print("T242 files, unique bytes, game, runtime:", len(files),
                      sum({(s.st_dev,s.st_ino):s.st_size for s in files}.values()),
                      size(root/"game"), size(root/"runtime"), flush=True)
            marks[label] = (round(time.perf_counter()-start, 3), size(root), size(parts), size(parts/"partial"))
        cleanup = self.store.cleanup_downloads
        def finish(receipt):
            sample("before_cleanup")
            cleanup(receipt)
        self.store.cleanup_downloads = finish
        seed = self.store.seed_bundle
        def record(*a, **kw):
            result = seed(*a, **kw)
            self.assertFalse(result["missing"] or result["stale"] or result["missingBytes"])
            self.assertEqual(len(result["imported"])+len(result["reused"]), 124)
            sample("after_seed")
            return result
        self.store.seed_bundle = record
        start = time.perf_counter()
        done = self.click()
        sample("done")
        print("T242 (seconds,data,store,partial)", marks, "manifest reads", len(calls), flush=True)
        self.assertTrue(done.get("ok"), done)
        self.assertEqual(done["stage"], "done")
        self.assertEqual(calls, ["/v1/gamedata/manifest"]*2)
        self.assertEqual(len(self.store.installed(purpose="online", expected_build="433999")), 124)
        self.assertTrue(self.setup.all_ready())
        self.assertEqual(marks["done"][-1], 0)
        # The source tree uses the archive version, not the current runtime version.
        import zipfile
        b = self.setup.bootstrap
        with zipfile.ZipFile(REAL) as archive:
            with zipfile.ZipFile(io.BytesIO(archive.read("packs/data-names.zip"))) as names, \
                    zipfile.ZipFile(io.BytesIO(archive.read("packs/data-bootstrap.zip"))) as boot:
                for rel in b._NAMES:
                    key = (b._TEMPLATE_GAME / rel.relative_to(b.GAME)).as_posix()
                    expected = (names if key in names.namelist() else boot).read(key)
                    self.assertEqual((self.data / rel).read_bytes(), expected, key)
        self.assertTrue(self.path.is_file())
        self.assertEqual(done["deleteBytes"], self.loc.BUNDLED_SIZE)
        self.assertFalse((self.data/self.setup.bootstrap.MIGRATION/"pending.json").exists())
        self.assertTrue(self.sb.action("delete", {"ticket": done["deleteId"], "confirm": True})["ok"])
        self.assertFalse(self.path.exists())
        self.assertTrue(self.setup.all_ready())
