# -*- coding: utf-8 -*-
"""T235：纯离线验证 433999 资源档、归档分界、原始证据与落点包。"""
import copy
import hashlib
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from qfsky import version_profile as vp, wire0169
from qfsky.long0167.codec import scene_wire
from xg_gamedata import apk_identity, common, scene_inputs_build, spawn_loader


APP = Path(common.APP_ROOT)
WIRE = APP / "qfsky/wire0169.py"


class ProfileTests(unittest.TestCase):
    def test_default_and_internal_archive(self):
        from qfsky import version
        import xg_paths
        self.assertEqual((wire0169.SERVER_VERSION, wire0169.CLIENT_VERSION, wire0169.BUILD),
                         (443, 5131, 433999))
        self.assertEqual(WIRE.read_bytes(), (APP / "escort-v31-server/qfsky/wire0169.py").read_bytes())
        self.assertEqual((version.cn_version(), version.mpay_gv(), version.mpay_gvn(), version.cn_build()),
                         ("0.17.1.433999", "433999", "0.17.1", 421629))
        self.assertEqual(vp.ARCHIVE_BUILD, 421629)
        self.assertEqual((vp.CURRENT_BUILD, vp.CURRENT_VERSION, vp.CURRENT_GAME_VERSION),
                         (433999, "0.17.1", "0.17.1-433999"))
        self.assertEqual((common.APK_BUILD, common.APK_VERSION, common.GAME_VERSION),
                         (433999, "0.17.1", "0.17.1-433999"))
        self.assertEqual(xg_paths.GAME_VERSION, vp.CURRENT_GAME_VERSION)
        self.assertEqual(vp.home_netversion(), (32702, 10190, 23568, 0, 0, 25536))
        self.assertEqual(vp.ARCHIVE_HOME_NETVERSION, (32702, 49307, 23536, 0, 0, 25536))
        self.assertTrue(vp.is_known_home_netversion(vp.ARCHIVE_HOME_NETVERSION, 421629))
        self.assertFalse(vp.is_known_home_netversion(vp.CURRENT_HOME_NETVERSION, 421629))
        self.assertFalse(vp.is_known_home_netversion((32702, 10190, 23536, 0, 0, 25536), 421629))

    def test_wire_selection_roundtrip_and_unknown(self):
        cases = (("433999", 32702, (443, 5131, 433999), (10190, 23568)),
                 ("431979", 21316, (443, 5131, 431979), (22993, 23568)),
                 ("421629", 63789, (442, 5127, 421629), (49307, 23536)))
        for build, tag, online, tail in cases:
            with self.subTest(build=build), patch.dict(os.environ, SKY_WIRE_BUILD=build):
                w = runpy.run_path(str(WIRE))
                self.assertEqual(tuple(w["out"](v) for v in (442, 5127, 421629)), online)
                self.assertEqual(tuple(w["back"](v) for v in online), (442, 5127, 421629))
                archive = [tag, 49307, 23536, 0, 0, 25536]
                self.assertEqual(w["nv_out"](archive), [tag, *tail, 0, 0, 25536])
                self.assertEqual(w["nv_back"](w["nv_out"](archive)), archive)
        with patch.dict(os.environ, SKY_WIRE_BUILD="000000"):
            with self.assertRaisesRegex(ValueError, "unsupported_wire_build"):
                runpy.run_path(str(WIRE))

    def test_manifest_and_static_evidence(self):
        current = vp.profile_for_build(433999)
        self.assertEqual(current["apk_resource_revision"], "apk-v79436-433999")
        self.assertEqual(current["runtime_resource_revision"], vp.CURRENT_RESOURCE_REVISION)
        self.assertEqual(current["unconfirmed_nv_indices"], (2, 3, 4))
        self.assertFalse(current["runtime_verified"])
        self.assertFalse(current["legacy"] or current["candidate_only"])
        self.assertTrue(current["resource_manifest"] and current["generation_supported"])
        self.assertEqual(scene_wire.PUBLIC_ELF_SHA256_0171, current["native_sha256"])
        for build in (421629, 431979, 433999):
            with self.subTest(build=build):
                profile = vp.profile_for_build(build)
                self.assertEqual(vp.profile_for_native_sha256(profile["native_sha256"]), profile)
                manifest = apk_identity._load_manifest(build)
                self.assertEqual(manifest["build"], build)
                for name in apk_identity.CONSUMERS:
                    self.assertEqual(apk_identity.consumer_digest(manifest, name),
                                     profile["resource_identity_sha256"][name])
        evidence = scene_inputs_build.load_evidence()
        self.assertEqual(evidence["version_name"], "0.17.1")
        self.assertEqual(evidence["native_sha256"], current["native_sha256"])
        self.assertEqual(evidence["apk_archive_directory_sha256"], current["apk_directory_sha256"])
        self.assertEqual(evidence["runtime_resource_revision"], vp.CURRENT_RESOURCE_REVISION)
        self.assertEqual(evidence["scenes"]["CandleSpace"]["netversion_u16"], list(vp.home_netversion()))

    def test_placement_pin_and_scope(self):
        pack = spawn_loader.load()
        self.assertEqual(pack["apk_build"], 433999)
        self.assertTrue(pack["release_ready"])
        self.assertFalse(pack["runtime_verified"])
        self.assertEqual(len(pack["placements"]), 115)
        self.assertNotIn("SunsetVillage_Feast", pack["placements"])
        self.assertEqual({k: sorted(v) for k, v in pack["variants"].items()},
                         {"DayHubCave": ["oreo", "rainbowday"], "SunsetEnd2": ["qianniaocheng"]})
        raw = spawn_loader.pack_path(433999).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), spawn_loader.PACK_0171_SHA256)
        kwargs = dict(native_sha256=vp.CURRENT_NATIVE_SHA256, build=433999,
                      apk_archive_directory_sha256=vp.CURRENT_APK_DIRECTORY_SHA256)
        spawn_loader.require_apk_evidence(pack, **kwargs)
        with self.assertRaises(common.GameDataError):
            spawn_loader.require_apk_evidence(pack, **dict(kwargs, native_sha256="0" * 64))
        bogus = copy.deepcopy(pack)
        del bogus["placements"]["SunsetEnd2"]
        with self.assertRaises(common.GameDataError):
            spawn_loader.require_apk_evidence(bogus, **kwargs)
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            path = Path(tmp.name)
            self.addCleanup(path.unlink)
            tmp.write(raw)
        spawn_loader.load(path, build=433999)
        path.write_bytes(raw + b" ")
        with self.assertRaises(common.GameDataError) as exc:
            spawn_loader.load(path, build=433999)
        self.assertEqual(exc.exception.code, "spawn_pack_0171")

    def test_member_provenance_and_preserved_positions(self):
        new = spawn_loader.load(build=433999)
        src = spawn_loader.load(build=431979)
        scenes = scene_inputs_build.load_evidence(433999)["scenes"]
        self.assertEqual(set(new["placements"]), set(scenes))
        self.assertEqual(scenes["SunsetEnd2"]["netversion_u16"][0], 17803)
        pairs = [(row, src["placements"][key]) for key, row in new["placements"].items()]
        pairs += [(row, src["variants"][key][name])
                  for key, variants in new["variants"].items() for name, row in variants.items()]
        self.assertEqual(len(pairs), 118)
        for row, old in pairs:
            scene = row["scene"]
            prov = row["provenance"]
            with self.subTest(scene=scene):
                self.assertEqual(prov["source_member_sha256"], scenes[scene]["member_sha256"])
                self.assertEqual(prov["source_member"], scenes[scene]["member"])
                self.assertEqual(prov["native_sha256"], vp.CURRENT_NATIVE_SHA256)
                self.assertEqual(prov["source_build"], 431979)
                self.assertFalse(prov["source_geometry_revalidated"])
                if scene == "SunsetEnd2":
                    self.assertEqual(prov["source_placement_sha256"],
                                     common.sha256_bytes(common.canonical_json(old)))
                    self.assertEqual({k: v for k, v in old.items() if k != "provenance"},
                                     {k: v for k, v in row.items() if k != "provenance"})


if __name__ == "__main__":
    unittest.main()
