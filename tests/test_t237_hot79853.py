# -*- coding: utf-8 -*-
"""T237: 光遇国服 0.17.1 热更 79853（2027-01-01）三图标签/成员/证据固定点。

只读仓库内的静态证据，不联网、不读真实账号数据。
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path[:0] = [str(APP / "escort-v31-server"), str(APP), str(APP / "bot")]

from qfsky import version_profile as vp, wire0169  # noqa: E402
from xg_gamedata import scene_inputs_build, spawn_loader, upgrade0171  # noqa: E402

G = APP / "xg_gamedata"

HOT = {
    "CandleSpace": {
        "level_id": 3526133726, "old_tag": 21316, "tag": 6621, "prev_tag": 32702,
        "member_sha256": "25dc63736bf844bf80eb06b5a413a6756569474bce011476a47431e23af5fca7",
        "member_bytes": 1694755, "objects": 12828,
        "indices": {
            "floaty": [],
            "move_rails": [37, 70, 1441, 1849, 3348, 3566, 3572, 3593, 3913, 6658, 7051, 7420, 7435, 7816, 7938, 8939],
            "rotations": [2706],
        },
        "wire_position": [1.1072568893432617, 1.1517828702926636, -0.3887230455875397],
    },
    "MainStreet": {
        "level_id": 1509719447, "old_tag": 37209, "tag": 27276, "prev_tag": 12677,
        "member_sha256": "d444e976cb0553888ab4e6c0a93488952f984b186abd228d0889041dac0d6d7e",
        "member_bytes": 3642097, "objects": 30053,
        "indices": {
            "floaty": [6653, 12093, 17858, 19178, 22660, 22674],
            "move_rails": [14672, 14734, 15735, 22046],
            "rotations": [],
        },
        "wire_position": [69.78988647460938, 217.96286010742188, -135.61891174316406],
    },
    "SunsetColosseum": {
        "level_id": 263580627, "old_tag": 28151, "tag": 36312, "prev_tag": 26652,
        "member_sha256": "a4c0b2ae6c04a637d22fe2e7bc9942ae4636b71c8de9658a5d8591a695a6d84a",
        "member_bytes": 2351099, "objects": 20821,
        "indices": {
            "floaty": [7294],
            "move_rails": [2135, 4022, 4180, 4543, 5276, 5576, 5764, 7102, 7443, 7666, 10661, 11955, 14008],
            "rotations": [3769, 6454, 13995, 15431],
        },
        "wire_position": [60.3303108215332, 130.40823880399597, -218.35060119628906],
    },
}
EVIDENCE_SHA = "d46ea1205e11251ae22743a00c2f8e994ee95ddf23546899c0a79e150f25c786"
TAGS_ENTRIES_SHA = "5a20e2f67d0fa6c7ad79fbf8f6579596ab564e5097d809847b6942e69827d56f"
SPAWN_PACK_SHA = "7effae79a3e8a060118e60fffa341a245276f9abf7846e0bb9f6d9a66f61825c"


def canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


class Hot79853HomeProfile(unittest.TestCase):
    def test_home_tag_is_hot_79853(self):
        self.assertEqual(vp.HOME_TAG_0171, 6621)
        self.assertEqual(vp.CURRENT_HOME_RESOURCE_TAG, 6621)
        self.assertEqual(vp.home_netversion(), (6621, 10190, 23568, 0, 0, 25536))
        self.assertEqual(vp.ARCHIVE_HOME_NETVERSION, (6621, 49307, 23536, 0, 0, 25536))
        self.assertEqual(vp.profile_for_build(433999)["home_resource_tag"], 6621)
        self.assertEqual(wire0169.nv_out((6621, 49307, 23536, 0, 0, 25536)), [6621, 10190, 23568, 0, 0, 25536])
        self.assertEqual(wire0169.nv_back((6621, 10190, 23568, 0, 0, 25536)), [6621, 49307, 23536, 0, 0, 25536])
        self.assertTrue(vp.is_known_home_netversion((6621, 10190, 23568, 0, 0, 25536)))
        self.assertTrue(vp.is_known_home_netversion((6621, 49307, 23536, 0, 0, 25536)))
        self.assertFalse(vp.is_known_home_netversion((32702, 10190, 23568, 0, 0, 25536)))
        self.assertFalse(vp.is_known_home_netversion((6621, 10190, 23568, 0, 0, 25536), 421629))

    def test_legacy_tags_unchanged(self):
        self.assertEqual(vp.HOME_TAG_0169, 21316)
        self.assertEqual(vp.profile_for_build(431979)["home_resource_tag"], 21316)
        self.assertEqual(vp.profile_for_build(421629)["home_resource_tag"], 63789)
        tags = vp.home_resource_tags(vp.CURRENT_BUILD)
        self.assertEqual(tags[0], 6621)
        self.assertIn(vp.HOME_TAG_0169, tags)


class Hot79853TagsAndEvidence(unittest.TestCase):
    def test_map_tags_table_and_pin(self):
        raw = (G / "map_tags_0171.json").read_bytes()
        doc = json.loads(raw.decode("utf-8"))
        self.assertEqual(doc["schema"], "xg-map-tags-0171-v1")
        self.assertEqual(hashlib.sha256(canon(doc["entries"])).hexdigest(), TAGS_ENTRIES_SHA)
        self.assertEqual(upgrade0171.TAGS_ENTRIES_SHA256, TAGS_ENTRIES_SHA)
        self.assertEqual(len(doc["entries"]), 115)
        for name, row in HOT.items():
            entry = doc["entries"][str(row["level_id"])]
            with self.subTest(scene=name):
                self.assertEqual(entry["scene"], name)
                self.assertEqual(entry["old_tag"], row["old_tag"])
                self.assertEqual(entry["new_tag"], row["tag"])
                self.assertIs(entry["body_changed"], False)
                hot = doc["hot_update_79853"]["entries"][str(row["level_id"])]
                self.assertEqual((hot["scene"], hot["previous_new_tag"], hot["new_tag"]), (name, row["prev_tag"], row["tag"]))
                self.assertEqual(hot["member_sha256"], row["member_sha256"])
        self.assertEqual(upgrade0171._load_tags(None), doc["entries"])

    def test_evidence_pin_and_hot_scenes(self):
        raw = (G / "scene_evidence_433999.json").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), EVIDENCE_SHA)
        self.assertEqual(upgrade0171.EVIDENCE_SHA, EVIDENCE_SHA)
        self.assertEqual(scene_inputs_build.EVIDENCE_433999_SHA, EVIDENCE_SHA)
        scanner = ROOT / "tools/scan_release.py"
        if scanner.is_file():
            spec = importlib.util.spec_from_file_location("release_scan_t237", scanner)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.assertEqual(module.EVIDENCE_0171_SHA, EVIDENCE_SHA)
        doc = json.loads(raw.decode("utf-8"))
        self.assertEqual(len(doc["scenes"]), 115)
        self.assertEqual(doc["hot_update_79853"]["client_version_svn"], "79853")
        for name, row in HOT.items():
            item = doc["scenes"][name]
            with self.subTest(scene=name):
                self.assertEqual(item["map_id"], row["level_id"])
                self.assertEqual(item["catalog_level_id"], row["level_id"])
                self.assertEqual(item["member"], "assets/Data/Levels/%s/Objects.level.bin" % name)
                self.assertEqual(item["member_sha256"], row["member_sha256"])
                self.assertEqual(item["member_bytes"], row["member_bytes"])
                self.assertEqual(item["object_count"], row["objects"])
                self.assertEqual(item["netversion_u16"], [row["tag"], 10190, 23568, 0, 0, 25536])
                self.assertEqual(item["finite_group_indices"], row["indices"])
                self.assertEqual({k: len(v) for k, v in item["finite_group_indices"].items()},
                                 item["finite_group_counts"])
                hot = doc["hot_update_79853"]["scenes"][name]
                self.assertEqual((hot["old_tag"], hot["new_tag"]), (row["prev_tag"], row["tag"]))
                self.assertEqual(hot["member_sha256"], row["member_sha256"])
        evidence = scene_inputs_build.load_evidence(433999)
        self.assertEqual(evidence["scenes"]["CandleSpace"]["netversion_u16"], list(vp.home_netversion()))
        self.assertEqual(evidence["native_sha256"], vp.CURRENT_NATIVE_SHA256)
        self.assertEqual(evidence["resource_revision"], vp.CURRENT_APK_RESOURCE_REVISION)

    def test_reference_inputs_cross_consistent(self):
        rows, scenes, pack = upgrade0171._inputs()
        self.assertEqual(len(rows), 115)
        self.assertEqual(len(scenes), 115)
        self.assertEqual(set(rows), {str(item["map_id"]) for item in scenes.values()})
        self.assertEqual(set(scenes), set(pack["placements"]))
        for name, row in HOT.items():
            with self.subTest(scene=name):
                key = str(row["level_id"])
                self.assertEqual(rows[key]["new_tag"], row["tag"])
                self.assertEqual(scenes[name]["member_sha256"], row["member_sha256"])
                self.assertEqual(scenes[name]["netversion_u16"], [row["tag"], 10190, 23568, 0, 0, 25536])
                self.assertEqual(pack["placements"][name]["provenance"]["source_member_sha256"], row["member_sha256"])
        overlay = upgrade0171._overlay(scenes["SunsetColosseum"])
        self.assertEqual(overlay["netversion_u16"], [36312, 10190, 23568, 0, 0, 25536])
        self.assertEqual(overlay["finite_group_indices"]["move_rails"], HOT["SunsetColosseum"]["indices"]["move_rails"])
        self.assertEqual(overlay["evidence_sha256"], EVIDENCE_SHA)
        self.assertIs(overlay["runtime_validated"], False)


class Hot79853SpawnPack(unittest.TestCase):
    def test_spawn_pack_member_pins_and_positions(self):
        raw = spawn_loader.pack_path(433999).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), SPAWN_PACK_SHA)
        self.assertEqual(spawn_loader.PACK_0171_SHA256, SPAWN_PACK_SHA)
        pack = spawn_loader.load(build=433999)
        evidence = json.loads((G / "scene_evidence_433999.json").read_text(encoding="utf-8"))["scenes"]
        self.assertEqual(len(pack["placements"]), 115)
        for name, row in HOT.items():
            placement = pack["placements"][name]
            with self.subTest(scene=name):
                self.assertEqual(placement["map_id"], row["level_id"])
                self.assertEqual(placement["wire_position"], row["wire_position"])
                prov = placement["provenance"]
                self.assertEqual(prov["source_member_sha256"], row["member_sha256"])
                self.assertEqual(prov["source_member_sha256"], evidence[name]["member_sha256"])
                self.assertEqual(prov["live_placement_sha256"], "dfb5802d71d1f7607cecf3bce2b69c83104ec3aefe91dfeef7429bd565311d69"
                                 if name == "CandleSpace" else
                                 "31944d55316d6c39faf8250f6409ea28ad9edc0126052887f2d310a38113f761"
                                 if name == "MainStreet" else
                                 "cad0314e1678db859a045d7ba726b9d2ae4d40245744d5634c5fc8a4c3cfc437")
        for name, placement in pack["placements"].items():
            self.assertEqual(placement["provenance"]["source_member_sha256"], evidence[name]["member_sha256"])
        self.assertEqual({k: sorted(v) for k, v in pack["variants"].items()},
                         {"DayHubCave": ["oreo", "rainbowday"], "SunsetEnd2": ["qianniaocheng"]})


if __name__ == "__main__":
    unittest.main()
