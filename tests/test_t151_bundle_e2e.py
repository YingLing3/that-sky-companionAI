"""Offline full-bundle migration. Set XG_TEST_ONLINE_BUNDLE to the reviewed ZIP."""
from hashlib import sha256
import io
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch
import uuid
import zipfile

CLIENT = Path(__file__).resolve().parents[1]
BUNDLE = os.environ.get("XG_TEST_ONLINE_BUNDLE")
ACCOUNTS = (("alpha", "a" * 32), ("beta", "b" * 32))


@unittest.skipUnless(BUNDLE, "set XG_TEST_ONLINE_BUNDLE to run full offline migration")
class BundleMigration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = CLIENT / (".t151-" + uuid.uuid4().hex[:10])
        cls.enterClassContext(patch.dict(os.environ, XG_DATA_DIR=str(cls.work / "data"),
                                        SKY_AI_ROOT=str(CLIENT), XG_PYTHON=sys.executable))
        cls.enterClassContext(patch.object(sys, "path", [str(CLIENT / "app"), *sys.path]))
        from xg_gamedata import bootstrap, catalog_state, pack_download

        catalog_state._ensure_qfsky_paths()
        cls.bootstrap = bootstrap
        cls.work.mkdir()
        cls.addClassCleanup(shutil.rmtree, bootstrap.long_path(cls.work, force=True))
        store = pack_download.PackStore(cls.work / "packs")
        store.root.mkdir()
        cls.packs = {}
        with zipfile.ZipFile(BUNDLE) as bundle:
            doc = pack_download._manifest(pack_download._decode(bundle.read("manifest.json")))
            # Include every common and map pack, not only the starter's data subset.
            for pid, meta in doc["packs"].items():
                raw = bundle.read(f"packs/{pid}.zip")
                if len(raw) != meta["size"] or sha256(raw).hexdigest() != meta["sha256"]:
                    raise AssertionError(f"bundle integrity: {pid}")
                dest = store.root / pid
                store._unpack(io.BytesIO(raw), dest, meta, pack_download._noop)
                cls.packs[pid] = pack_download._public_path(dest)

    def check_migration(self, data, accounts):
        b = self.bootstrap
        data.mkdir()
        with patch.dict(os.environ, XG_DATA_DIR=str(data)):
            result = b.migrate_all(data, accounts, self.packs)
            self.assertEqual(result, {"ok": True, "state": "bound", "accountCount": len(accounts)})
            for account, uid in accounts:
                self.assertTrue(b.is_bound(data, account, uid))
        self.assertFalse((data / b.MIGRATION / "pending.json").exists())
        for filename in ("catalog.json", "destination-records-v25.json", "emotes.json",
                         "gift_names.json", "outfit_names_zh.json", "scene_names.json"):
            rel = b.GAME / "names" / filename
            source = self.packs["data-names"] / rel
            if not source.is_file():
                source = self.packs[b.PACKAGE] / b._TEMPLATE_GAME / "names" / filename
            self.assertEqual((data / rel).read_bytes(), source.read_bytes(), filename)

    def test_single_account(self):
        # Reproduce the 152-unit Windows data root; keep running on longer checkouts too.
        units = len(str(self.work).encode("utf-16-le")) // 2
        data = self.work / ("d" * max(1, 152 - units - 1))
        self.check_migration(data, ACCOUNTS[:1])

    def test_two_accounts(self):
        self.check_migration(self.work / "data", ACCOUNTS)


if __name__ == "__main__":
    unittest.main()
