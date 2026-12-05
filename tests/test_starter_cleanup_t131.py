"""Offline fixtures: cleanup is tied to use, identity and exact generated paths."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from uuid import uuid4

CLIENT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(CLIENT / "app"), str(CLIENT / "app" / "launcher")]
import starter_cleanup as cleanup
from xg_gamedata.pack_download import BOOT, HOME

ACCOUNT_A = ("alpha", "1" * 32)
ACCOUNT_B = ("beta", "2" * 32)
CAT_A = "a" * 64
CAT_B = "b" * 64
GAME = "0.16.8-421629"
CLOCK = 2_000_000_000
REAL_GENERATION = cleanup._generation


class StarterCleanupTests(unittest.TestCase):
    def setUp(self):
        base = CLIENT.parent / "out"
        fixture = base / ("cleanup-fixture-" + uuid4().hex)
        self.root = fixture / "data"
        self.root.mkdir(parents=True)
        self.outside = fixture / "untouched.bin"
        self.outside.write_bytes(b"fixture")
        approved_base = base.resolve()
        def discard_fixture():
            self.assertEqual(fixture.resolve().parent, approved_base)
            self.assertTrue(fixture.name.startswith("cleanup-fixture-"))
            shutil.rmtree(fixture)
        self.addCleanup(discard_fixture)
        patcher = patch.multiple(cleanup,
                                 _generation=lambda _root, a, _u: {"alpha": CAT_A, "beta": CAT_B}[a],
                                 _binding=lambda uid: sha256(uid.encode("ascii")).hexdigest())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.held = self.pack(1)
        self.old_terrain = self.sample("game/0.16.7-419000/terrain/assets/file.bin", b"old terrain")
        self.old_alpha = self.retired(ACCOUNT_A, CAT_A, "CandleSpace_old_alpha")
        self.old_beta = self.retired(ACCOUNT_B, CAT_B, "CandleSpace_old_beta")

    def sample(self, path, raw=b"fixture"):
        f = self.root / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(raw)
        return f

    def doc(self, path, doc):
        return self.sample(path, json.dumps(doc).encode("ascii"))

    def pack(self, edition):
        blob = "blob-" + f"{edition:032x}"
        digest = f"{edition:064x}"
        p = self.sample(Path("gamedata-packs/packs") / blob / "data.json", str(edition).encode("ascii"))
        self.doc("gamedata-packs/index.json",
                 {"manifest": {"schema": 1, "build": f"{421629 + edition}", "data": [BOOT],
                               "common": [], "maps": {HOME: []},
                               "packs": {BOOT: {"sha256": digest, "size": 128}}},
                  "records": {BOOT: {"blob": blob, "sha256": digest, "size": 128,
                                      "paths": {"data.json": [p.stat().st_size, sha256(p.read_bytes()).hexdigest()]}}}})
        return p.parent

    def retired(self, account, generation, recording):
        aid, uid = account
        old = cleanup.RETIRED / aid / ("1" * 32)
        self.doc(old / "receipt.json", {"schema": 1, "generation": generation, "record_dirs": [recording]})
        self.sample(old / "catalog/manifest.json", b"old catalog")
        captured = cleanup.CAPTURES / recording
        self.doc(captured / "record.json", {"account_binding": {"value": cleanup._binding(uid)}})
        self.sample(captured / "actor.bin", b"old actor")
        return (self.root / old, self.root / captured)

    def use(self, account, catalog, *, packs=None):
        if packs is None:
            packs = cleanup.pack_generation(self.root)
            self.assertIsNotNone(packs)
        return cleanup.record_room_use(self.root, account[0], catalog, packs)

    def run_cleanup(self, busy=lambda: False):
        return cleanup.sweep(self.root, (ACCOUNT_A, ACCOUNT_B), current_game=GAME,
                             busy=busy, now=lambda: CLOCK, throttle=False)

    def test_no_room_proof_and_invalid_generation_never_delete(self):
        self.assertEqual(self.run_cleanup()["freedBytes"], 0)
        self.assertTrue(self.use(ACCOUNT_A, "d" * 64))
        self.assertEqual(self.run_cleanup()["freedBytes"], 0)
        for p in self.old_alpha + self.old_beta + (self.old_terrain,):
            self.assertTrue(p.exists())

    def test_old_starter_without_transactional_verification_cannot_clean(self):
        from xg_gamedata import bootstrap
        with patch.object(cleanup, '_generation', REAL_GENERATION), \
                patch.object(bootstrap, 'pack_generation', return_value='e' * 64), \
                patch.object(bootstrap, 'ready_for_pack', return_value=False) as ready, \
                patch.object(bootstrap, 'generation', return_value=CAT_A):
            self.assertTrue(self.use(ACCOUNT_A, CAT_A))
            self.assertEqual(self.run_cleanup()['freedBytes'], 0)
            ready.assert_any_call(self.root, *ACCOUNT_A, 'e' * 64)
        self.assertTrue(all(p.exists() for p in self.old_alpha))

    def test_only_confirmed_account_retires_while_shared_waits(self):
        self.assertTrue(self.use(ACCOUNT_A, CAT_A))
        self.assertGreater(self.run_cleanup()["freedBytes"], 0)
        self.assertTrue(all(not p.exists() for p in self.old_alpha))
        self.assertTrue(all(p.exists() for p in self.old_beta))
        self.assertTrue(self.old_terrain.exists())

    def test_all_accounts_then_old_data_and_never_keep_list(self):
        keep = [self.sample(x) for x in (
            "config.json", "runtime/private/accounts.json", "control/active_account",
            "runtime/private/service-settings.json", "runtime/private/catalog_sources.json",
            "runtime/private/current_profiles/xg-start-preserve/record.json",
            "bot/owner_uuid", "bot/personas/my.json", "runtime/runtime-data/chat-memory.json",
            "runtime/runtime-data/account-notes.json", "runtime/runtime-data/outfit.json",
            "runtime/runtime-data/seats/123.json", f"game/{GAME}/names/catalog.json",
            f"game/{GAME}/icons/emote/a.webp", f"game/{GAME}/props/all/runtime/Chair.json",
            "game/0.16.7-419000/names/legacy.json", "game/0.16.7-419000/unrecognized.json",
            "runtime/native/other-library.so", "trash/unmanaged/my.json",
        )]
        gone = [self.sample(x) for x in ("game/0.16.7-419000/apk/base.apk",
                                         "game/0.16.7-419000/catalog-inputs/scene.json",
                                         "runtime/native/libBootloader.so",
                                         "captures/gamemsg-exp-0101-1234.jsonl",
                                         "logs/long_runner.out")]
        for item in gone[-2:]:
            os.utime(item, (CLOCK - cleanup.MAX_AGE - 1,) * 2)
        self.assertTrue(self.use(ACCOUNT_A, CAT_A))
        self.assertTrue(self.use(ACCOUNT_B, CAT_B))
        self.assertEqual(self.run_cleanup(busy=lambda: True)["freedBytes"], 0)
        self.assertGreater(self.run_cleanup()["freedBytes"], 0)
        self.assertTrue(all(p.is_file() for p in keep))
        self.assertTrue(self.held.is_dir())
        self.assertFalse(self.old_terrain.exists())
        self.assertTrue(all(not p.exists() for p in gone))
        log = json.loads((self.root / cleanup.STATE).read_text(encoding="ascii"))
        self.assertEqual(set(log), {"freedBytes", "lastBytesByCategory"})
        self.assertIn("expired_captures", log["lastBytesByCategory"])

    def test_new_pack_must_be_used_before_old_pack_and_expired_partial_removed(self):
        self.assertTrue(self.use(ACCOUNT_A, CAT_A))
        self.assertTrue(self.use(ACCOUNT_B, CAT_B))
        newer = self.pack(2)
        old_partial = self.sample("gamedata-packs/partial/" + "1" * 64 + ".part")
        live_partial = self.sample("gamedata-packs/partial/" + "2" * 64 + ".part")
        os.utime(old_partial, (CLOCK - cleanup.MAX_AGE - 1,) * 2)
        os.utime(live_partial, (CLOCK,) * 2)
        self.assertEqual(self.run_cleanup()["freedBytes"], 0)
        self.assertTrue(self.held.is_dir())
        self.assertTrue(old_partial.is_file())
        self.assertTrue(self.use(ACCOUNT_A, CAT_A))
        self.run_cleanup()
        self.assertTrue(self.held.is_dir())
        self.assertTrue(self.use(ACCOUNT_B, CAT_B))
        self.run_cleanup()
        self.assertFalse(self.held.exists())
        self.assertFalse(old_partial.exists())
        self.assertTrue(newer.is_dir())
        self.assertTrue(live_partial.is_file())

    def test_unsafe_names_unknown_children_and_links_are_retained(self):
        protected = self.outside
        old = self.old_alpha[1]
        link = old / "cache.bin"
        try:
            os.link(protected, link)
        except OSError as e:
            self.skipTest(f"hard links unavailable: {type(e).__name__}")
        other_copy = self.sample("game/0.16.9-423000/terrain/unknown.userfile")
        self.assertTrue(self.use(ACCOUNT_A, CAT_A))
        self.assertTrue(self.use(ACCOUNT_B, CAT_B))
        self.run_cleanup()
        self.assertEqual(protected.read_bytes(), b"fixture")
        self.assertTrue(link.exists())
        self.assertTrue((old / "record.json").exists())
        self.assertTrue(other_copy.exists())
        receipt = self.old_beta[0] / "receipt.json"
        self.doc(receipt.relative_to(self.root), {"schema": 1, "generation": CAT_B,
                                                 "record_dirs": ["../other"]})
        before = protected.read_bytes()
        self.run_cleanup()
        self.assertEqual(protected.read_bytes(), before)
        self.assertTrue(receipt.exists())

    def test_reparse_attribute_blocks_generated_directory_without_admin_rights(self):
        known = self.sample("game/0.16.6-417000/terrain/known.bin")
        actual = Path.lstat
        def marked(path, *args, **kwargs):
            info = actual(path, *args, **kwargs)
            if path.name == "terrain" and path.parent.name == "0.16.6-417000":
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
            return info
        self.assertTrue(self.use(ACCOUNT_A, CAT_A))
        self.assertTrue(self.use(ACCOUNT_B, CAT_B))
        with patch.object(Path, "lstat", marked):
            self.run_cleanup()
        self.assertTrue(known.is_file())

    def test_indexed_old_trash_is_purged_only_after_all_accounts_use_current_packs(self):
        from data_cleanup import CleanupService
        service = CleanupService(self.root, is_online=lambda: False, is_busy=lambda: False)
        preview = service.preview({"terrain": True})
        self.assertTrue(preview["ok"], preview)
        moved = service.execute(preview["plan_id"], True)
        self.assertTrue(moved["ok"], moved)
        folder = self.root / "trash" / moved["batch_id"]
        self.assertTrue(folder.is_dir())
        self.assertTrue(self.use(ACCOUNT_A, CAT_A))
        self.run_cleanup()
        self.assertTrue(folder.is_dir())
        self.assertTrue(self.use(ACCOUNT_B, CAT_B))
        self.run_cleanup()
        self.assertFalse(folder.exists())

    def test_windows_junction_not_followed(self):
        directory = self.root / "game" / "0.16.5-416000"
        directory.mkdir(parents=True)
        outside = self.outside
        try:
            (directory / "terrain").symlink_to(outside.parent, target_is_directory=True)
        except OSError as e:
            self.skipTest(f"directory symlinks unavailable: {type(e).__name__}")
        self.assertTrue(self.use(ACCOUNT_A, CAT_A))
        self.assertTrue(self.use(ACCOUNT_B, CAT_B))
        self.run_cleanup()
        self.assertTrue(outside.is_file())
        self.assertTrue((directory / "terrain").is_symlink())

    def test_known_installed_file_missing_after_room_stops_permanent_deletes(self):
        self.assertTrue(self.use(ACCOUNT_A, CAT_A))
        self.assertTrue(self.use(ACCOUNT_B, CAT_B))
        (self.held / "data.json").unlink()
        self.assertEqual(self.run_cleanup()["freedBytes"], 0)
        self.assertTrue(self.old_terrain.is_file())
        self.assertTrue(all(p.exists() for p in self.old_alpha + self.old_beta))

    def test_pending_migration_or_download_aborts_before_deletion(self):
        self.assertTrue(self.use(ACCOUNT_A, CAT_A))
        self.assertTrue(self.use(ACCOUNT_B, CAT_B))
        pending = self.sample(cleanup.MIGRATION / "pending.json")
        self.assertEqual(self.run_cleanup()["freedBytes"], 0)
        pending.unlink()
        self.sample("gamedata-packs/pending.json")
        self.assertEqual(self.run_cleanup()["freedBytes"], 0)
        self.assertTrue(self.old_terrain.exists())


class TerrainDirectoryTests(unittest.TestCase):
    """真实的旧地形目录混着日志、锁和硬链接（2026-12-04 演练时曾因此一点都清不掉）。"""

    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.dir = self.root / "game/0.16.7-421589/terrain"
        (self.dir / "assets.work/AR_Bedroom").mkdir(parents=True)

    def run_target(self):
        sizes = []
        done = cleanup._target(self.root, Path("game/0.16.7-421589/terrain"), "old_terrain",
                               lambda kind, size: sizes.append(size), lambda: False,
                               accept=cleanup._terrain, hardlinks=True)
        return done, sum(sizes)

    def test_logs_locks_and_hardlinks_do_not_block(self):
        (self.dir / "terrain.log").write_bytes(b"l" * 5)
        (self.dir / "build.lock").write_bytes(b"k")
        (self.dir / "assets.work/AR_Bedroom/nav.bin").write_bytes(b"n" * 9)
        other = self.root / "keep.bin"; other.write_bytes(b"shared")
        os.link(other, self.dir / "shared.bin")
        done, freed = self.run_target()
        self.assertTrue(done)
        self.assertEqual(freed, 5 + 1 + 9 + 6)
        self.assertFalse(self.dir.exists())
        self.assertEqual(other.read_bytes(), b"shared")       # 硬链接的另一份不受影响

    def test_protected_names_still_keep_everything(self):
        (self.dir / "terrain.log").write_bytes(b"x")
        (self.dir / "ai-key.json").write_bytes(b"private")
        self.assertFalse(self.run_target()[0])
        self.assertTrue((self.dir / "ai-key.json").is_file() and (self.dir / "terrain.log").is_file())


if __name__ == "__main__":
    unittest.main()
