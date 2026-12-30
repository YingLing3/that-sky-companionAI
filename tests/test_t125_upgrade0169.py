# -*- coding: utf-8 -*-
"""T125-3：0.16.8 本机目录 → 0.16.9 tag 的一次性迁移（纯合成数据、离线）。

覆盖：只差 tag 的图改 scene/cache/actor/provenance/manifest；tag 相同的图不动；
场景内容变了的图只标记需重生成；重复执行幂等；registry 摘要更新；
发布后失败整目录回滚；断电残留恢复；遇境组包出站值。
"""
from __future__ import annotations

import json
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

HOME = 3526133726
MAIN = 1509719447
SAME = 817373972
BODY = 1759178769
OLD = {HOME: 63789, MAIN: 31696, SAME: 64828, BODY: 17529}
NEW = {HOME: 21316, MAIN: 37209, SAME: 64828, BODY: 18671}
SCENES = {HOME: "CandleSpace", MAIN: "MainStreet", SAME: "DuskStart", BODY: "SunsetVillage"}
BINDING = "a" * 64


def canon(value):
    import hashlib
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return raw, hashlib.sha256(raw).hexdigest()


def sha(raw):
    import hashlib
    return hashlib.sha256(raw).hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canon(value)[0])


def make_actor(map_id, tag):
    return b"ACTORHEAD" + struct.pack("<II", map_id, tag) + b"TAIL"


def make_catalog(root):
    account = Path(root) / "acct"
    account.mkdir()
    entries, variants = {}, {}
    for map_id, scene in SCENES.items():
        old = OLD[map_id]
        scene_body = struct.pack("<I", old) + (scene.encode() + b"\0") * 32
        actor = make_actor(map_id, old)
        cache = bytearray(8208)
        cache[:14] = bytes.fromhex("c063000000000000000005007d00")
        cache[14:14 + len(scene_body)] = scene_body
        struct.pack_into("<H", cache, 0x200E, len(scene_body))
        cache = bytes(cache)
        prov = {"netversion_u16": [old, 49307, 23536, 0, 0, 25536],
                "artifacts": {"wire": {"sha256": sha(scene_body), "bytes": len(scene_body)},
                              "cache": {"sha256": sha(cache), "bytes": len(cache)}}}
        folder = account / scene
        folder.mkdir()
        (folder / "scene.bin").write_bytes(scene_body)
        (folder / "cache.bin").write_bytes(cache)
        (folder / "actor.bin").write_bytes(actor)
        write_json(folder / "scene-provenance.json", prov)
        write_json(folder / "placement.json", {"scene": scene, "map_id": map_id})
        entries[str(map_id)] = {
            "scene": scene, "level_id": map_id,
            "netversion_u16": [old, 49307, 23536, 0, 0, 25536],
            "scene_sha256": sha(scene_body), "cache_sha256": sha(cache),
            "actor_sha256": sha(actor), "scene_provenance_sha256": sha(canon(prov)[0]),
            "placement_sha256": sha(canon({"scene": scene, "map_id": map_id})[0]),
        }
        if map_id == BODY:
            vactor = make_actor(map_id, old)
            vdir = folder / "variants" / "alt"
            vdir.mkdir(parents=True)
            (vdir / "actor.bin").write_bytes(vactor)
            variants[str(map_id)] = {"alt": {"scene": scene, "label": "alt",
                                             "actor_sha256": sha(vactor),
                                             "placement_sha256": "b" * 64,
                                             "annotation_sha256": "c" * 64}}
    manifest = {"schema": "sky-asset-catalog-trial-v32c", "kind": "asset-bootstrap-experimental",
                "classification": "asset-bootstrap-experimental", "enabled": True,
                "apk_build": 421629, "native_sha256": "0" * 64,
                "source_actor_sha256": "1" * 64, "source_metadata_sha256": "2" * 64,
                "source_account_binding_hash": BINDING, "source_capture_record_sha256": "3" * 64,
                "entries": entries, "variants": variants}
    write_json(account / "manifest.json", manifest)
    pins = Path(root) / "catalog_account_pins.json"
    write_json(pins, {BINDING: {"source_actor_sha256": "1" * 64,
                                "source_metadata_sha256": "2" * 64,
                                "entries_sha256": "0" * 64,
                                "variants": {}}})
    return account, pins


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xg-upgrade-")
        self.addCleanup(self.tmp.cleanup)
        self.account, self.pins = make_catalog(self.tmp.name)

    def _manifest(self):
        return json.loads((self.account / "manifest.json").read_text(encoding="utf-8"))

    def test_tag_only_migration_updates_everything_and_marks_body_change(self):
        from xg_gamedata import upgrade0169
        report = upgrade0169.migrate_catalog(self.account, pins_path=self.pins,
                                             now="2026-12-03T00:00:00Z")
        self.assertTrue(report["ok"])
        self.assertTrue(report["home_retagged"])
        manifest = self._manifest()
        home = manifest["entries"][str(HOME)]
        self.assertEqual(home["netversion_u16"][0], NEW[HOME])
        self.assertEqual((self.account / "CandleSpace/scene.bin").read_bytes()[:4],
                         struct.pack("<I", NEW[HOME]))
        cache = (self.account / "CandleSpace/cache.bin").read_bytes()
        self.assertEqual(struct.unpack_from("<I", cache, 14)[0], NEW[HOME])
        self.assertIn(struct.pack("<II", HOME, NEW[HOME]),
                      (self.account / "CandleSpace/actor.bin").read_bytes())
        self.assertNotIn(struct.pack("<II", HOME, OLD[HOME]),
                         (self.account / "CandleSpace/actor.bin").read_bytes())
        prov = json.loads((self.account / "CandleSpace/scene-provenance.json").read_text(encoding="utf-8"))
        self.assertEqual(prov["netversion_u16"][0], NEW[HOME])
        self.assertEqual(prov["artifacts"]["wire"]["sha256"],
                         sha((self.account / "CandleSpace/scene.bin").read_bytes()))
        self.assertEqual(manifest["entries"][str(MAIN)]["netversion_u16"][0], NEW[MAIN])
        self.assertEqual(manifest["entries"][str(SAME)]["netversion_u16"][0], OLD[SAME])
        self.assertFalse((self.account / "DuskStart/variants").exists())
        needs = manifest["migration_0169"]["needs_regeneration"]
        self.assertEqual([row["map_id"] for row in needs], [str(BODY)])
        self.assertEqual(manifest["entries"][str(BODY)]["netversion_u16"][0], OLD[BODY])
        self.assertEqual((self.account / "SunsetVillage/scene.bin").read_bytes()[:4],
                         struct.pack("<I", OLD[BODY]))
        pins = json.loads(self.pins.read_text(encoding="utf-8"))[BINDING]
        self.assertEqual(pins["entries_sha256"], sha(canon(manifest["entries"])[0]))
        self.assertTrue((Path(self.tmp.name) / (".catalog-0169-acct.backup")).is_dir())

    def test_repeat_is_idempotent(self):
        from xg_gamedata import upgrade0169
        first = upgrade0169.migrate_catalog(self.account, pins_path=self.pins)
        home_actor = (self.account / "CandleSpace/actor.bin").read_bytes()
        second = upgrade0169.migrate_catalog(self.account, pins_path=self.pins)
        self.assertTrue(first["ok"])
        self.assertTrue(second["already_applied"])
        self.assertEqual((self.account / "CandleSpace/actor.bin").read_bytes(), home_actor)
        self.assertEqual(len(self._manifest()["migration_0169"]["applied"]), 2)

    def test_failure_after_publish_rolls_back(self):
        from xg_gamedata import upgrade0169
        old_scene = (self.account / "CandleSpace/scene.bin").read_bytes()
        old_pins = self.pins.read_bytes()
        with patch.object(upgrade0169, "_update_registry", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                upgrade0169.migrate_catalog(self.account, pins_path=self.pins)
        self.assertEqual((self.account / "CandleSpace/scene.bin").read_bytes(), old_scene)
        self.assertEqual(self.pins.read_bytes(), old_pins)
        self.assertEqual(self._manifest()["entries"][str(HOME)]["netversion_u16"][0], OLD[HOME])

    def test_recover_prepared_swap_and_staging(self):
        from xg_gamedata import upgrade0169
        parent = self.account.parent
        backup = parent / ".catalog-0169-acct.backup"
        staging = parent / ".catalog-0169-acct.staging"
        journal = parent / ".catalog-0169-acct.journal.json"
        self.account.rename(backup)
        staging.mkdir()
        journal.write_text(json.dumps({"phase": "prepared"}), encoding="utf-8")
        action = upgrade0169.recover_incomplete(self.account)
        self.assertEqual(action, "restored_backup")
        self.assertTrue(self.account.is_dir())
        self.assertFalse(staging.exists())
        self.assertFalse(journal.exists())
        self.assertFalse(backup.exists())

    def test_recover_prepared_but_published_rewrites_registry(self):
        from xg_gamedata import upgrade0169
        report = upgrade0169.migrate_catalog(self.account, pins_path=self.pins)
        self.assertEqual(report["entries_sha256"],
                         json.loads(self.pins.read_text(encoding="utf-8"))[BINDING]["entries_sha256"])
        # 模拟“两次 rename 已完成、published journal 还没写”的断电窗口。
        pins = json.loads(self.pins.read_text(encoding="utf-8"))
        pins[BINDING]["entries_sha256"] = "0" * 64
        write_json(self.pins, pins)
        journal = self.account.parent / ".catalog-0169-acct.journal.json"
        journal.write_text(json.dumps({"phase": "prepared", "pins_path": str(self.pins),
                                       "binding": BINDING,
                                       "entries_sha256": report["entries_sha256"],
                                       "variants": report["variants_sha256"] and
                                       json.loads((self.account / "manifest.json").read_text(encoding="utf-8"))["variants"]}),
                           encoding="utf-8")
        action = upgrade0169.recover_incomplete(self.account)
        self.assertEqual(action, "finished_published")
        self.assertFalse(journal.exists())
        self.assertEqual(json.loads(self.pins.read_text(encoding="utf-8"))[BINDING]["entries_sha256"],
                         report["entries_sha256"])

    def test_home_registration_wire_after_migration(self):
        from xg_gamedata import upgrade0169
        from qfsky import register0167_codec
        upgrade0169.migrate_catalog(self.account, pins_path=self.pins)
        nv = self._manifest()["entries"][str(HOME)]["netversion_u16"]
        # Keep the 0169 regression on that explicit fallback, without reloading global modules.
        import os
        import runpy
        from types import SimpleNamespace
        from qfsky import wire0169
        with patch.dict(os.environ, SKY_WIRE_BUILD="431979"):
            fallback = SimpleNamespace(**runpy.run_path(wire0169.__file__))
        with patch.object(register0167_codec, "_wire", fallback):
            body = register0167_codec.encode(build=421629, field00=1, netversion=nv,
                                             level_flag=0, level_id=HOME, matrix=bytes(64),
                                             tail_flag=False)
        self.assertEqual(struct.unpack_from("<3H", body, 1)[1:3], (22993, 23568))
        self.assertEqual(struct.unpack_from("<H", body, 1)[0], NEW[HOME])
        scene = (self.account / "CandleSpace/scene.bin").read_bytes()
        self.assertEqual(struct.unpack_from("<I", scene)[0], NEW[HOME])
        self.assertEqual((fallback.out(442), fallback.out(5127), fallback.out(421629)),
                         (443, 5131, 431979))


class ProfileApkIdentityTests(unittest.TestCase):
    def test_431979_member_manifest_matches_profile_pins(self):
        from qfsky.version_profile import profile_for_build
        from xg_gamedata import apk_identity
        profile = profile_for_build(431979)
        self.assertIsNotNone(profile)
        self.assertTrue(profile["generation_supported"])
        manifest = apk_identity._load_manifest(431979)
        self.assertEqual(manifest["build"], 431979)
        for consumer in apk_identity.CONSUMERS:
            self.assertEqual(apk_identity.consumer_digest(manifest, consumer),
                             profile["resource_identity_sha256"][consumer])

    def test_431979_scene_evidence_has_all_spawn_scenes(self):
        from xg_gamedata import scene_inputs_build, spawn_loader
        evidence = scene_inputs_build.load_evidence(431979)
        self.assertEqual(evidence["apk_build"], 431979)
        self.assertEqual(evidence["native_sha256"],
                         "55437dfa2c01320b9783445e0c002b0698b9878d01506f13afdbc6c6cd0a6aa8")
        self.assertEqual(set(spawn_loader.load(build=431979)["placements"]) - set(evidence["scenes"]), set())
        self.assertEqual(evidence["scenes"]["CandleSpace"]["netversion_u16"][0], NEW[HOME])


class EnsureBeforeOnlineTests(unittest.TestCase):
    """上线前自动迁移：不该动的不动，失败不抛错、不破坏旧目录。"""

    def _catalog(self, doc):
        import tempfile
        root = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, root, True)
        path = root / "acct" / "manifest.json"; path.parent.mkdir(); path.write_text(json.dumps(doc), encoding="utf-8")
        return root, path

    def test_skips_old_and_already_migrated(self):
        from xg_gamedata import upgrade0169 as u
        for doc, want in (({"apk_build": 421589}, "not_0168_catalog"),
                          ({"apk_build": 421629, "migration_0169": {"status": "applied"}}, "already_applied")):
            root, path = self._catalog(doc); before = path.read_bytes()
            self.assertEqual(u.ensure_catalog(path, pins_path=root / "pins.json"), want)
            self.assertEqual(path.read_bytes(), before)

    def test_failure_keeps_old_catalog(self):
        from xg_gamedata import upgrade0169 as u
        root, path = self._catalog({"apk_build": 421629, "entries": {}})   # 缺账号绑定
        before = path.read_bytes()
        self.assertTrue(u.ensure_catalog(path, pins_path=root / "pins.json").startswith("failed:"))
        self.assertEqual(path.read_bytes(), before)

    def test_missing_registry_row_rolls_back(self):
        from xg_gamedata import upgrade0169 as u
        root, path = self._catalog({"apk_build": 421629, "entries": {}, "source_account_binding_hash": "a" * 64})
        before = path.read_bytes()
        self.assertEqual(u.ensure_catalog(path, pins_path=root / "pins.json"), "registry_missing")
        self.assertEqual(path.read_bytes(), before)


class ScenePatchTests(unittest.TestCase):
    """内容变了的图：旧内容完全一致才打补丁，结果必须与登记摘要一致。"""

    def _row(self, old, new, ops):
        import hashlib
        h = lambda b: hashlib.sha256(b).hexdigest()
        return {"scene": "S", "scene_patch": {"old_sha256": h(old), "new_sha256": h(new), "ops": ops}}

    def test_exact_old_content_only(self):
        from xg_gamedata import upgrade0169 as u
        folder = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, folder, True)
        old, new = b"ABCDEFGH", b"XBCDzzEH"
        row = self._row(old, new, [[0, 1, "58"], [4, 4, "7a7a"], [5, 7, ""]])
        (folder / "scene.bin").write_bytes(old); self.assertEqual(u._patched_scene(folder, row), new)
        (folder / "scene.bin").write_bytes(old + b"!"); self.assertIsNone(u._patched_scene(folder, row))
        bad = self._row(old, b"other", [[0, 1, "58"]]); (folder / "scene.bin").write_bytes(old)
        self.assertIsNone(u._patched_scene(folder, bad))

    def test_table_has_patch_for_every_changed_body(self):
        from xg_gamedata import upgrade0169 as u
        rows = [r for r in u.load_tags()["entries"].values() if r["body_changed"]]
        self.assertEqual({r["scene"] for r in rows}, {"SunsetVillage", "Dusk_CrabField"})
        self.assertTrue(all(r["scene_patch"]["ops"] for r in rows))


class SpawnPack0169Tests(unittest.TestCase):
    def test_pack_identity_and_coordinates(self):
        from xg_gamedata import spawn_loader
        new = spawn_loader.load(build=431979)
        old = spawn_loader.load(build=421629)
        self.assertEqual(new["apk_build"], 431979)
        self.assertEqual(new["native_sha256"],
                         "55437dfa2c01320b9783445e0c002b0698b9878d01506f13afdbc6c6cd0a6aa8")
        self.assertEqual(spawn_loader.pack_path(431979).name, "spawn_pack_0169.json")
        self.assertEqual(sorted(new["placements"]), sorted(old["placements"]))
        for scene in sorted(old["placements"]):
            a, b = old["placements"][scene], new["placements"][scene]
            for key in ("map_id", "wire_position", "wire_position_float32",
                        "feet_position", "heading"):
                self.assertEqual(a.get(key), b.get(key), (scene, key))
        spawn_loader.require_apk_evidence(
            new, native_sha256=new["native_sha256"],
            apk_archive_directory_sha256=new["apk_archive_directory_sha256"],
            build=431979)


if __name__ == "__main__":
    unittest.main()
