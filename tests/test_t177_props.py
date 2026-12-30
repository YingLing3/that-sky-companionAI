"""T177: offline cold binding; run this file with --android for the sibling app."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ANDROID = __name__ == "__main__" and "--android" in sys.argv
if ANDROID:
    sys.argv.remove("--android")
APP = ROOT.parent / "android-app" if ANDROID else ROOT / "app"
sys.path[:0] = [str(p) for p in (APP, APP / "src", APP / "bot", APP / "launcher", ROOT / "tests")]
import experimental_ground_entry as entry
import room_pose
import seat_feedback
import xg_paths
from prop_synthetic_fixtures import write_catalog
from skyterrain import props
from skyterrain.dynamic_props import PlaceableBinding
from xg_gamedata.status import props_status

VERSION = "0.17.1-433999"
HOME = 3526133726
# Only the failed seat numbers, in order, from seat-events.jsonl. The log has
# no table transform or live seat anchors; these four positions are synthetic.
FAILURES = (5547, 5546, 5548, 5548, 5545, 5546, 5545, 5546, 5545, 5545, 5547)
ANCHORS = ((-1., .705, 0.), (-.368, .705, .568), (.368, .705, .568), (1., .705, 0.))


class PropAssetsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="t177-props-"))).resolve()
        self.local = self.root / "game" / VERSION / "props"
        self.bundle = APP / "assets/props" / VERSION
        self.assertEqual(xg_paths.BUNDLED_PROP_ASSETS, self.bundle)
        self.enterContext(patch.object(xg_paths, "DATA", self.root))
        self.enterContext(patch.object(xg_paths, "PROP_ASSETS", self.local))
        self.tracker = room_pose.RoomTracker()
        self.tracker.confirmed_map_id = HOME
        self.tracker.room_generation = 1
        self.tracker.ready = True
        self.events = []

    def bind(self, config=None):
        def capture(*args, **kwargs):
            self.binding = PlaceableBinding(*args, **kwargs)
        entry._bind_placeable_catalog(
            SimpleNamespace(bind_placeables=capture), self.tracker, config or {},
            SimpleNamespace(room_generation=1, scene_hash=HOME),
            lambda event, **fields: self.events.append((event, fields)))
        return self.tracker.props_assets_ready

    def test_new_install_and_table_xmas(self):
        self.assertTrue(self.bind())
        self.assertEqual(self.events, [("props_assets_state", {"status": "ready", "available": True})])
        self.assertFalse(self.binding.allow_observed)
        self.assertTrue(self.binding.enabled)
        self.assertIn("TableXmas", self.tracker.placeables.geometry_names)
        self.assertEqual(self.binding.catalog.cache_info()["preloaded"], 171)
        catalog = props.load_generated_catalog(self.bundle, expected_build=433999)
        self.assertEqual(len(props.known_prop_names(catalog=catalog)), 527)
        table = dict(name="TableXmas", id="table", tag="01000000", position=[0., 0., 0.],
                     rotation=[0., 0., 0., 1.], scale=1.)
        colliders, errors = props.build_colliders([table], catalog=self.binding.catalog)
        self.assertFalse(errors, errors)
        self.assertEqual(len(colliders), 1)
        self.tracker.placeables.props["table"] = table
        controller = room_pose.PoseController.__new__(room_pose.PoseController)
        controller.tracker = self.tracker
        controller.seed = (ROOT / "tests/fixtures/actor_0168_candle.bin").read_bytes()
        self.assertEqual(set(FAILURES), {5545, 5546, 5547, 5548})
        for seat in FAILURES:
            with self.subTest(seat=seat):
                anchor = ANCHORS[seat - 5545]
                info = (anchor, 16, 1.)
                # No terrain adapter or motion worker in this fixture. Exercise
                # both the approach gate and the independent sit preparation.
                stand = (anchor[0], 0., anchor[2])
                self.assertEqual(controller._prop_seat_approach(seat, info, stand, (0., 0., 4.)), stand)
                binding = controller._prop_seat_prepare(seat, info)
                self.assertIsNotNone(binding)
                self.assertEqual(binding["map_id"], HOME)
                self.assertEqual(binding["marker"], seat - 5545)
                self.assertEqual(binding["profile"]["seat"]["seat"], seat)
                self.assertEqual(binding["prop"]["name"], "TableXmas")
        self.assertFalse(self.local.exists())

    def test_valid_local_is_preferred_and_untouched(self):
        write_catalog(self.local, count=3, build=433999)
        before = {f: (f.read_bytes(), f.stat().st_mtime_ns) for f in self.local.rglob("*.json")}
        self.assertTrue(self.bind({"propCatalog": str(self.local / "catalog.json")}))
        self.assertIn("SyntheticProp000", self.tracker.placeables.geometry_names)
        self.assertEqual(self.binding.catalog.cache_info()["preloaded"], 3)
        self.assertEqual(props_status(self.local)["source"], "local")
        self.assertEqual(before, {f: (f.read_bytes(), f.stat().st_mtime_ns)
                                  for f in self.local.rglob("*.json")})

    def test_damaged_partial_and_old_local_use_whole_bundle(self):
        sentinel = self.local.parent / "names/keep"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_bytes(b"user-data")
        for case in ("marker", "index", "shard", "old"):
            with self.subTest(case=case):
                write_catalog(self.local, count=3, build=421589 if case == "old" else 433999)
                if case == "marker":
                    (self.local / "generation.json").unlink()
                elif case == "index":
                    (self.local / "catalog.json").write_bytes(b"{")
                elif case == "shard":
                    (self.local / "runtime/TableXmas.json").unlink()
                before = {f: f.read_bytes() for f in self.local.rglob("*.json")}
                config = entry._expand_runtime_paths({"propCatalog": "data:props/catalog.json"})
                self.assertEqual(config["propCatalog"], str(self.local / "catalog.json"))
                self.assertTrue(self.bind(config))
                self.assertEqual(self.binding.catalog.cache_info()["preloaded"], 171)
                self.assertNotIn("SyntheticProp000", self.tracker.placeables.geometry_names)
                self.assertEqual(before, {f: f.read_bytes() for f in self.local.rglob("*.json")})
                self.assertEqual(sentinel.read_bytes(), b"user-data")
        self.assertEqual(props_status(self.local)["source"], "bundled")

    def test_config_never_authorizes_arbitrary_paths(self):
        for target in (self.root / "somewhere/catalog.json", Path("catalog.json"),
                       self.bundle.parent / "0.16.7-421589/catalog.json"):
            self.assertFalse(self.bind({"propCatalog": str(target)}))
        self.assertTrue(self.bind({"propCatalog": str(self.bundle / "catalog.json")}))

    def test_untrusted_bundle_or_missing_both_sources_disables_binding(self):
        bad = write_catalog(self.root / "bad", count=3, build=433999)
        (bad / "runtime/TableXmas.json").write_bytes(b"{}")
        for root in (bad, self.root / "missing", Path("relative")):
            with patch.object(xg_paths, "BUNDLED_PROP_ASSETS", root):
                self.assertFalse(self.bind())
                self.assertFalse(self.binding.enabled)
                self.assertFalse(props_status(self.local)["ready"])
        with patch.object(Path, "is_symlink", lambda p: p == self.bundle.parent):
            self.assertFalse(self.bind())
        self.assertEqual(len(self.events), 1)
        self.assertNotIn(str(self.root), json.dumps(self.events))
        self.assertIn("重新安装或修复安装", seat_feedback.message("seat_prop_assets_unavailable"))

    def test_install_status_validates_current_build(self):
        result = props_status(self.local, {"build": 433999})
        self.assertTrue(result["ready"])
        self.assertEqual((result["source"], result["count"], result["known"]), ("bundled", 171, 527))
        self.assertFalse(props_status(self.local, {"build": 421589})["ready"])
        self.assertFalse(self.local.exists())

    @unittest.skipUnless(ANDROID, "Android wizard only; run with --android")
    def test_android_setup_and_old_reset_record(self):
        import tasks
        import wizard
        from data_cleanup import CleanupService
        write_catalog(self.local, count=3, build=433999)
        service = CleanupService(self.root, is_online=lambda: False, is_busy=lambda: False)
        plan = service.preview({"props": True})
        self.assertTrue(plan["ok"], plan)
        self.assertTrue(service.execute(plan["plan_id"], True)["ok"])
        self.assertFalse(self.local.exists())
        with patch.object(wizard, "_reset_doc", return_value={"steps": ["props"]}):
            self.assertTrue(wizard._props_status({"build": 433999})["ready"])
        plan = tasks.command_for("data", apk="fixture.apk", resume=True)
        self.assertEqual([cmd[0] for cmd in plan], ["names", "terrain"])
        self.assertIn("--resume", plan[1])
        with patch.object(xg_paths, "BUNDLED_PROP_ASSETS", self.root / "missing"):
            self.assertEqual(tasks.command_for("data", apk="fixture.apk")[-1][0], "props")
        self.assertEqual(tasks.command_for("props", apk="fixture.apk")[0][-1], str(self.local))


if __name__ == "__main__":
    unittest.main()
