"""T235: version-bound offline transfer, staging, verification and cleanup."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

CLIENT = Path(__file__).resolve().parents[1]
APP = CLIENT / "app"
sys.path[:0] = [str(APP), str(APP / "src"), str(APP / "launcher"), str(APP / "bot")]

import data_cleanup
import starter_cleanup
import starter_setup
import xg_paths
from bot import experimental_ground_entry as ground
from xg_gamedata import pack_download as packs, terrain_packs as terrain

VERSION = "0.17.1-433999"
BUILD = "433999"
PIN = "d3d1925ffec436a4c76b61c7a3929e299aee9c491cf88cdace99fadc8a4311a8"
REF = CLIENT.parents[1] / "input"
MANIFEST = REF / "ref/server-gamedata-433999-manifest.json"
ZIP = REF / "t233/terrain-catalog/data-terrain-catalog.zip"


def archive(members):
    output = BytesIO()
    with ZipFile(output, "w") as z:
        for rel, data in members.items():
            z.writestr(rel, data)
    return output.getvalue()


class PackTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = packs.PackStore(self.root / "gamedata-packs", "https://local.invalid", "fixture", opener=self)
        self.key = "all-scenes-v1/CandleSpace/static-world/runtime-manifest.json"
        row = dict(scene_name="CandleSpace", asset_relpath=self.key, asset_manifest_sha256=sha256(b"scene").hexdigest())
        self.catalog = packs._encode(dict(entries=[row]))
        self.data = {
            "data-bootstrap": archive({"bootstrap/package.json": b"{}", "bootstrap/rebind.json": b"{}"}),
            "data-icons": archive({"game/0.16.8-421629/icons/emote/GroundSit.webp": b"icon"}),
            "common": archive({}),
            "data-terrain-catalog": archive({"multimap-catalog.json": self.catalog}),
            "map-CandleSpace": archive({self.key: b"scene"}),
        }
        self.doc = dict(schema=1, build=BUILD, common=["common", "data-terrain-catalog"],
                        data=["data-bootstrap", "data-icons"], maps={"CandleSpace": ["map-CandleSpace"]}, packs={})
        for name, data in self.data.items():
            with ZipFile(BytesIO(data)) as z:
                self.doc["packs"][name] = dict(sha256=sha256(data).hexdigest(), size=len(data), files=len(z.infolist()))

    def open(self, request, timeout):
        # A BytesIO response, no socket, service, account or loopback HTTP server.
        key = request.selector.split("/")[-1]
        data = packs._encode(self.doc) if key == "manifest" else self.data[key]
        response = BytesIO(data)
        response.status = 200
        response.headers = {"Content-Length": str(len(data))}
        return response

    def install(self):
        plan = self.store.plan(expected_build=self.doc["build"])
        self.store.execute(plan["key"], expected_build=self.doc["build"])
        return self.store.installed(expected_build=self.doc["build"])

    def test_old_build_cannot_satisfy_online_or_mix_terrain(self):
        self.doc["build"] = "421629"
        old = self.install()
        self.assertTrue(self.store.present())
        self.assertFalse(self.store.present(expected_build=BUILD))
        self.assertFalse(self.store.installed(expected_build=BUILD))
        with patch.object(xg_paths, "DATA", self.root):
            self.assertFalse(starter_setup.terrain_complete())
        with self.assertRaisesRegex(packs.PackDownloadError, "plan_changed"):
            self.store.plan(expected_build=BUILD)
        self.doc["build"] = BUILD
        for purpose in ("map", "common"):
            with self.assertRaisesRegex(packs.PackDownloadError, "plan_changed"):
                self.store.plan(purpose, scene="CandleSpace", expected_build=BUILD)
        full = self.store.plan(expected_build=BUILD)
        self.assertEqual({p["id"] for p in full["packs"]}, {"common", "data-terrain-catalog", "map-CandleSpace"})
        current = self.install()
        self.assertNotEqual(current["map-CandleSpace"], old["map-CandleSpace"])
        self.assertEqual(current["data-bootstrap"], old["data-bootstrap"])  # same approved ZIP
        self.assertEqual(list(current["common"].iterdir()), [])
        self.assertEqual(self.store.plan(expected_build=BUILD)["count"], 0)
        (current["map-CandleSpace"] / self.key).write_bytes(b"other")
        self.assertFalse(self.store.installed(expected_build=BUILD))
        self.assertEqual([p["id"] for p in self.store.plan()["packs"]], ["map-CandleSpace"])

    def test_valid_previous_receipt_cannot_authorize_retirement(self):
        self.doc["build"] = "421629"
        self.install()
        with patch.object(starter_setup.bootstrap, "ready_for_pack", return_value=True), \
                patch.object(starter_setup.bootstrap, "generation", return_value="a" * 64):
            self.assertIsNone(starter_cleanup._generation(self.root, "sample", "synthetic"))
            self.doc["build"] = BUILD
            self.install()
            self.assertEqual(starter_cleanup._generation(self.root, "sample", "synthetic"), "a" * 64)

    def test_unverified_transfer_keeps_previous_index(self):
        self.doc["build"] = "421629"
        self.install()
        self.doc["build"] = BUILD
        plan = self.store.plan(expected_build=BUILD)
        self.data["map-CandleSpace"] = b"x" * len(self.data["map-CandleSpace"])
        with self.assertRaisesRegex(packs.PackDownloadError, "integrity"):
            self.store.execute(plan["key"], expected_build=BUILD)
        self.assertTrue(self.store.installed(expected_build="421629"))
        self.assertFalse(self.store.present(expected_build=BUILD))

    def test_unreviewed_template_rolls_back_pack_index_and_staged_trees(self):
        self.doc["build"] = "421629"
        self.install()
        index = self.root / "gamedata-packs/index.json"
        previous = index.read_bytes()
        self.doc["build"] = BUILD
        target = self.root / "game" / VERSION
        (target / "terrain").mkdir(parents=True)  # empty root from xg_paths.ensure_dirs
        bootstrap = starter_setup.bootstrap
        with patch.object(terrain, "CATALOG_SHA256", sha256(self.catalog).hexdigest()):
            with self.assertRaisesRegex(bootstrap.BootstrapError, "bootstrap_package_unreviewed"):
                bootstrap.migrate_all(self.root, (("fixture", "a" * 32),), prepare=self.install)
        self.assertEqual(index.read_bytes(), previous)
        self.assertTrue(self.store.installed(expected_build="421629"))
        self.assertEqual(list((target / "terrain").iterdir()), [])
        self.assertFalse((target / "icons").exists())
        self.assertFalse((self.root / bootstrap.MIGRATION / "pending.json").exists())

    def test_stage_with_isolated_catalog_and_legacy_icon(self):
        current = self.install()
        stage = self.root / "stage"
        with self.assertRaisesRegex(packs.PackDownloadError, "integrity"):
            self.store.stage_terrain(self.root / "bad", current)  # fixture is not the T233 pin
        with patch.object(terrain, "CATALOG_SHA256", sha256(self.catalog).hexdigest()):
            self.store.stage_terrain(stage, current)
            starter = terrain.StarterTerrain(self.root, "sample", "sample", store=self.store)
            row = json.loads(self.catalog)["entries"][0]
            self.assertEqual(starter.scene_root(row, ("sample",)), current["map-CandleSpace"])
            (current["map-CandleSpace"] / self.key).write_bytes(b"other")
            with self.assertRaisesRegex(packs.PackDownloadError, "integrity"):
                self.store.stage_terrain(self.root / "corrupt", current)
        self.store.stage_icons(stage, current)
        game = stage / "game" / VERSION
        self.assertEqual((game / "terrain/assets" / self.key).read_bytes(), b"scene")
        self.assertEqual((game / "terrain/multimap-catalog.json").read_bytes(), self.catalog)
        self.assertEqual((game / "icons/emote/GroundSit.webp").read_bytes(), b"icon")
        self.assertFalse((stage / "game/0.16.8-421629").exists())

    def test_local_paths_and_configuration_never_adopt_a_foreign_pin(self):
        config = json.loads((APP / "config/experimental-hop-trial.runtime.json").read_bytes())
        self.assertEqual(terrain.SOURCE_BUILD, BUILD)
        self.assertEqual((config["catalogSHA256"], terrain.CATALOG_SHA256), (PIN, PIN))
        self.assertEqual((config["assetRoot"], config["catalogPath"]), ("data:terrain", "data:multimap-catalog.json"))
        for parent in (self.root, self.root / "game/9.9.9-999999", self.root / "game/0.16.8-421629"):
            (parent / "terrain/assets").mkdir(parents=True)
            (parent / "multimap-catalog.json").write_bytes(b"wrong")
        target = self.root / "game" / VERSION / "terrain"
        with patch.object(xg_paths, "DATA", self.root):
            self.assertEqual(ground._data_candidates("terrain"), target)
            (target / "assets").mkdir(parents=True)
            (target / "multimap-catalog.json").write_bytes(b"changed")
            resolved = ground._expand_runtime_paths({k: config[k] for k in ("assetRoot", "catalogPath", "catalogSHA256")})
            self.assertEqual(Path(resolved["assetRoot"]), target / "assets")
            self.assertEqual(Path(resolved["catalogPath"]), target / "multimap-catalog.json")
            self.assertEqual(resolved["catalogSHA256"], PIN)
            with patch.object(xg_paths, "GAME_VERSION", "0.16.8-421629"):
                with self.assertRaisesRegex(packs.PackDownloadError, "gamedata_version"):
                    starter_setup._store()

    def test_retirement_protects_current_and_blocks_during_migration(self):
        for game in (VERSION, "0.16.8-421629"):
            for item in ("terrain", "props", "icons", "names"):
                (self.root / "game" / game / item).mkdir(parents=True)
        targets = {p for p, *_ in starter_cleanup._shared_targets(self.root, VERSION, set(), 0, lambda: None)}
        self.assertNotIn(Path("game") / VERSION / "terrain", targets)
        self.assertIn(Path("game/0.16.8-421629/terrain"), targets)
        self.assertFalse({p.name for p in targets} & {"props", "icons", "names"})
        pending = self.root / "control/starter-migration/pending.json"
        pending.parent.mkdir(parents=True)
        pending.write_bytes(b"{}")
        cleanup = data_cleanup.CleanupService(self.root, is_online=lambda: False, is_busy=lambda: False)
        preview = cleanup.preview({"terrain": True})
        self.assertTrue(preview["ok"])
        self.assertEqual(cleanup.execute(preview["plan_id"], True)["error_code"], "task_running")
        self.assertTrue((self.root / "game" / VERSION / "terrain").is_dir())

    @unittest.skipUnless(MANIFEST.is_file() and ZIP.is_file(), "T233 and server reference files not distributed")
    def test_release_manifest_and_real_catalog(self):
        doc = packs._manifest(packs._decode(MANIFEST.read_bytes()))
        self.assertEqual(doc["build"], BUILD)
        self.assertEqual((len(doc["maps"]), len(doc["data"])), (117, 5))
        self.assertEqual(set(packs._selection(doc, "online", None)), set(doc["packs"]))
        self.assertEqual(len(doc["packs"]), 124)
        self.assertEqual(set(packs._selection(doc, "map", "Rain")), {"common", "data-terrain-catalog", "map-Rain"})
        self.assertEqual(doc["packs"]["common"], self.doc["packs"]["common"])
        meta = doc["packs"][terrain.CATALOG_ID]
        self.assertEqual((ZIP.stat().st_size, sha256(ZIP.read_bytes()).hexdigest()), (meta["size"], meta["sha256"]))
        self.store.root.mkdir(parents=True)
        dest = self.root / "catalog"
        members = self.store._unpack(ZIP, dest, meta, packs._noop)
        self.assertEqual(set(members), {"multimap-catalog.json"})
        path, pin = terrain._catalog({terrain.CATALOG_ID: dest})
        self.assertEqual(pin, PIN)
        rows = ground._load_scene_catalog(path, pin)
        self.assertEqual(len(rows), 119)
        self.assertEqual({r["scene_name"] for r in rows.values() if r.get("asset_relpath")}, set(doc["maps"]))


if __name__ == "__main__":
    unittest.main()
