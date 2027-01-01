# -*- coding: utf-8 -*-
"""T237: terrainfix.41 迁移出的旧 0171 目录（热更 79853 前）原地升级到当前三图证据。

全部使用合成夹具（复用 test_t235_catalog 的真实校验器与 115 图落点策略），不读真实账号数据。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import test_t235_catalog as fx  # noqa: E402

from xg_gamedata import bootstrap as b, catalog_io, catalog_state, upgrade0169 as old, upgrade0171 as new  # noqa: E402
from qfsky.join0167_profile import account_binding  # noqa: E402

UID = fx.UID
sha, canon, put = fx.sha, fx.canon, fx.put

LEGACY_MEMBERS = {
    "CandleSpace": "bb7cc1d7d067acc564a5f1d3cb8776e75a327bdfed5a690044964dea70cce3c9",
    "MainStreet": "496fc9f6ce76ba4854809adbdc46567e8f5e9045372ea75d741aaa30d04b670a",
    "SunsetColosseum": "c0391b7f1b3014012ded581907f30806074a85fe7368c98d9a0ebddab31124a5",
}
LEGACY_INDICES = {
    "CandleSpace": {
        "floaty": [],
        "move_rails": [37, 70, 1441, 1849, 3348, 3566, 3572, 3593, 3913, 6658, 7051, 7420, 7435, 7816, 7938, 8939],
        "rotations": [2706],
    },
    "MainStreet": {
        "floaty": [6653, 12093, 17858, 19178, 22660, 22674],
        "move_rails": [14672, 14734, 15735, 22046],
        "rotations": [],
    },
    "SunsetColosseum": {
        "floaty": [7291],
        "move_rails": [2133, 4019, 4177, 4540, 5273, 5573, 5761, 7099, 7440, 7663, 10653, 11947, 14000],
        "rotations": [3766, 6451, 13987, 15423],
    },
}


def downgrade_to_legacy(cat, pins, binding):
    """把当前 tf42 夹具目录改写成 terrainfix.41 迁移后的旧状态（三图旧标签/旧证据），用于回归。"""
    path = cat / "manifest.json"
    m = b._load(path)
    mark = m["migration_0171"]
    before = [mark["before_manifest_sha256"], mark["before_entries_sha256"]]
    rows = new._load_tags(None)
    scenes = b._load(fx.G / "scene_evidence_433999.json")["scenes"]
    for key, row in sorted(rows.items()):
        if row["new_tag"] == row["old_tag"]:
            continue
        name, mid = row["scene"], int(key)
        entry = m["entries"][key]
        folder = cat / name
        proof_path = folder / "scene-provenance.json"
        legacy_tag = new.LEGACY_0171_TAGS.get(key)
        if legacy_tag is not None:
            old._retag_scene(folder, entry, mid, row["new_tag"], legacy_tag)
            proof = b._load(proof_path)
            proof["static_overlay_0171"] = {
                "build": 433999, "evidence_sha256": new.LEGACY_EVIDENCE_SHA,
                "member_sha256": LEGACY_MEMBERS[name],
                "netversion_u16": [legacy_tag, 10190, 23568, 0, 0, 25536],
                "finite_group_indices": LEGACY_INDICES[name], "runtime_validated": False}
            for group_name, indices in LEGACY_INDICES[name].items():
                group = proof["finite_groups"]["groups"][group_name]
                if group["count"] != len(indices):
                    raise AssertionError("legacy fixture group count")
                group["member_serialized_indices_unordered"] = list(indices)
        else:
            # 其余 12 张 0171 重标图的证据未变，只是 overlay 里记着旧证据文件摘要。
            proof = b._load(proof_path)
            proof["static_overlay_0171"] = dict(proof["static_overlay_0171"],
                                                evidence_sha256=new.LEGACY_EVIDENCE_SHA)
        raw = canon(proof)
        b._write(proof_path, raw)
        entry["scene_provenance_sha256"] = sha(raw)
    m["migration_0171"] = new._marker(*before, tag_entries=new.LEGACY_TAGS_ENTRIES_SHA256,
                                      evidence=new.LEGACY_EVIDENCE_SHA)
    put(path, m)
    registry = b._load(pins)
    registry[binding] = new._pin(m)
    put(pins, registry)
    return m


def tree_bytes(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()}


class Legacy0171Upgrade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name)
        cls.template = cls.base / "template"
        tags, pins = fx.fixture(cls.template)
        cls.enterClassContext(patch.multiple(b, **pins))
        cls.enterClassContext(patch.object(old, "load_tags", return_value=tags))
        cls.src = cls.base / "previous"
        shutil.copytree(cls.template / b.BASE / "__XG_ACCOUNT_ID__", cls.src)
        path = cls.src / "manifest.json"
        manifest = b._load(path)
        manifest["source_account_binding_hash"] = account_binding(UID)
        put(path, manifest)
        cls.reg = cls.base / "pins.json"
        put(cls.reg, {account_binding(UID): new._pin(manifest)})
        if old.ensure_catalog(path, pins_path=cls.reg) != "applied":
            raise AssertionError("0169 fixture")
        cls.binding = account_binding(UID)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.cat = self.data / "cat"
        self.pins = self.data / "pins.json"
        shutil.copytree(self.src, self.cat)
        shutil.copyfile(self.reg, self.pins)
        self.current_res = new.migrate_account(self.cat, pins_path=self.pins)
        self.fresh_manifest = (self.cat / "manifest.json").read_bytes()
        self.legacy_manifest = downgrade_to_legacy(self.cat, self.pins, self.binding)

    def test_legacy_catalog_upgrades_in_place_without_reimport(self):
        m = b._load(self.cat / "manifest.json")
        self.assertFalse(new.current(m))
        self.assertTrue(new.legacy_0171(m))
        self.assertEqual(new.ensure_catalog(self.cat / "manifest.json", pins_path=self.pins), "applied")
        res = new.migrate_account(self.cat, pins_path=self.pins)
        self.assertTrue(res["already_applied"])
        after = b._load(self.cat / "manifest.json")
        self.assertTrue(new.current(after))
        self.assertFalse(new.legacy_0171(after))
        self.assertEqual((self.cat / "manifest.json").read_bytes(), self.fresh_manifest)
        self.assertEqual(b._load(self.pins)[self.binding], new._pin(after))
        for name, tag in (("CandleSpace", 6621), ("MainStreet", 27276), ("SunsetColosseum", 36312)):
            key = str(fx_hot_key(name))
            self.assertEqual(after["entries"][key]["netversion_u16"], [tag, 49307, 23536, 0, 0, 25536])
        self.assertEqual(new.verify_catalog(self.cat / "manifest.json", pins_path=self.pins), after)

    def test_legacy_upgrade_matches_fresh_migration_bytes(self):
        self.assertEqual(new.ensure_catalog(self.cat / "manifest.json", pins_path=self.pins), "applied")
        # 与一份全新迁移的结果逐字节对照：manifest 与全部 115 图文件。
        fresh = self.data / "fresh"
        shutil.copytree(self.src, fresh)
        fresh_pins = self.data / "fresh-pins.json"
        shutil.copyfile(self.reg, fresh_pins)
        new.migrate_account(fresh, pins_path=fresh_pins)
        self.assertEqual(tree_bytes(self.cat), tree_bytes(fresh))

    def test_tampered_legacy_catalog_is_rejected(self):
        path = self.cat / "manifest.json"
        before_manifest = path.read_bytes()
        before_pins = self.pins.read_bytes()
        actor = self.cat / "SunsetColosseum/actor.bin"
        raw = actor.read_bytes()
        actor.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        self.assertEqual(new.ensure_catalog(path, pins_path=self.pins), "failed:legacy_source_pin")
        self.assertEqual(path.read_bytes(), before_manifest)
        self.assertEqual(self.pins.read_bytes(), before_pins)
        actor.write_bytes(raw)
        bad = b._load(path)
        bad["entries"]["3526133726"]["netversion_u16"] = [6621, 49307, 23536, 0, 0, 25536]
        put(path, bad)
        self.assertEqual(new.ensure_catalog(path, pins_path=self.pins), "failed:registry_pin")

    def test_bound_legacy_account_receipt_refreshed_after_runtime_check(self):
        data = self.data / "bound"
        result = b.ensure(data, "alpha", UID, {b.PACKAGE: self.template})
        self.assertEqual(result, {"ok": True, "state": "bound", "maps": 115, "variants": 3})
        cat = data / b.BASE / "alpha"
        pins = data / b.PINS
        downgrade_to_legacy(cat, pins, self.binding)
        put(data / b._INDEX, b'{"fixture":true}')
        pack_gen = b.pack_generation(data)
        self.assertTrue(pack_gen)
        self.assertFalse(b.ready_for_pack(data, "alpha", UID, pack_gen))
        with patch.object(catalog_state, "_runtime_check", return_value={"maps": 115, "variants": 3}) as check:
            self.assertEqual(b.upgrade_legacy_catalogs(data, [("alpha", UID)]), ["alpha"])
            self.assertEqual(check.call_count, 1)
            self.assertTrue(new.current(b._load(cat / "manifest.json")))
            self.assertTrue(b.ready_for_pack(data, "alpha", UID, pack_gen))
            self.assertFalse(b.legacy_upgrade_running())
            self.assertEqual(b.upgrade_legacy_catalogs(data), [])
            self.assertEqual(check.call_count, 1)
        receipt = b._load(data / b.CAPTURES / ("xg-start-" + self.binding) / b.RECEIPT)
        self.assertEqual(receipt["runtime_verified"], {"catalog": b.generation(data, "alpha", UID),
                                                       "packs": pack_gen})

    def test_runtime_check_failure_leaves_receipt_untouched(self):
        data = self.data / "bound-fail"
        b.ensure(data, "alpha", UID, {b.PACKAGE: self.template})
        cat = data / b.BASE / "alpha"
        downgrade_to_legacy(cat, data / b.PINS, self.binding)
        put(data / b._INDEX, b'{"fixture":true}')
        receipt_path = data / b.CAPTURES / ("xg-start-" + self.binding) / b.RECEIPT
        before = receipt_path.read_bytes()
        with patch.object(catalog_state, "_runtime_check", side_effect=ValueError("catalog_runtime_check_failed")):
            self.assertEqual(b.upgrade_legacy_catalogs(data, [("alpha", UID)]), [])
        self.assertEqual(receipt_path.read_bytes(), before)
        self.assertFalse(b.ready_for_pack(data, "alpha", UID, b.pack_generation(data)))


def fx_hot_key(name):
    return {"CandleSpace": 3526133726, "MainStreet": 1509719447, "SunsetColosseum": 263580627}[name]


if __name__ == "__main__":
    unittest.main()
