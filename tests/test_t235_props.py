"""T235: verify the entire reviewed export, not just marker presence."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import xg_paths
from skyterrain import props as runtime
from xg_gamedata import props
from xg_gamedata.status import props_status

PIN = "1741619557bc57ff44bd006c26087089f486dc2c763914054de012dfad982a2d"


class Props0171Tests(unittest.TestCase):
    def setUp(self):
        self.bundle = xg_paths.BUNDLED_PROP_ASSETS
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local = Path(tmp.name).resolve() / "props"

    def test_exact_export_and_restrictions(self):
        self.assertEqual(self.bundle, xg_paths.APP / "assets/props/0.17.1-433999")
        self.assertEqual((props.BUILD, props.VERSION), (433999, "0.17.1"))
        marker = json.loads((self.bundle / "generation.json").read_bytes())
        self.assertEqual((marker["build"], marker["version"]), (433999, "0.17.1"))
        self.assertEqual(marker["counts"], {"known": 527, "ready": 171})
        self.assertEqual(marker["catalog_sha256"], PIN)
        raw = (self.bundle / "catalog.json").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), PIN)
        rows = json.loads(raw)["props"]
        import placeable
        self.assertEqual(placeable.KNOWN_PROP_STATUS, {k: v["status"] for k, v in rows.items()})
        self.assertEqual(len(placeable.KNOWN_GEOMETRY_NAMES), 171)
        for name in ("PersonalityCakePlate", "PersonalitySofa", "PianoUpright",
                     "AP23PlaceablePianoBasic", "AP23PlaceablePianoUpright"):
            self.assertNotIn(name, placeable.KNOWN_GEOMETRY_NAMES)
        expected = {"catalog.json", "generation.json"}
        for name, row in rows.items():
            if row["status"] != "ready":
                self.assertFalse(row.get("shard"), name)
                continue
            rel = "all/runtime/" + name + ".json"
            expected.add(rel)
            self.assertEqual(rel, row["shard"])
            self.assertEqual(hashlib.sha256((self.bundle / rel).read_bytes()).hexdigest(), row["sha256"])
        self.assertEqual(len(expected), 173)
        self.assertEqual({f.relative_to(self.bundle).as_posix()
                          for f in self.bundle.rglob("*") if f.is_file()}, expected)
        source, catalog = props.load_runtime_catalog(self.local)
        self.assertEqual(source, self.bundle)
        names = runtime.available_prop_names(catalog=catalog)
        self.assertIn("TableXmas", names)
        self.assertEqual(len(names), 171)
        self.assertEqual(len(runtime.known_prop_names(catalog=catalog)), 527)
        for name in ("PersonalityCakePlate", "PersonalitySofa"):
            self.assertNotIn(name, names)
        self.assertFalse(self.local.exists())

    def test_complete_local_then_fallback(self):
        shutil.copytree(self.bundle, self.local)
        self.assertEqual(props_status(self.local)["source"], "local")
        (self.local / "all/runtime/TableXmas.json").write_bytes(b"{}")
        self.assertEqual(props_status(self.local)["source"], "bundled")
        self.assertFalse(props.validate_generated(self.local)["ready"])
        self.assertFalse(props_status(self.local, {"build": 431979})["ready"])

    def test_unreviewed_marker_rejected_even_with_matching_catalog(self):
        shutil.copytree(self.bundle, self.local)
        marker = self.local / "generation.json"
        marker.write_bytes(marker.read_bytes() + b" ")
        with patch.object(xg_paths, "BUNDLED_PROP_ASSETS", self.local):
            with self.assertRaisesRegex(ValueError, "props_bundle_pin"):
                props.load_runtime_catalog(self.local.parent / "missing")

    def test_restore_requires_current_member_attestation(self):
        # The small archive tests post-validation staging only; no real APK.
        apk = self.local.parent / "test.apk"
        with zipfile.ZipFile(apk, "w") as archive:
            archive.writestr("fixture", b"test")
        reference = json.loads((self.bundle / "catalog.json").read_bytes())["apk"]
        from xg_gamedata.apk_identity import consumer_digest
        manifest = json.loads((xg_paths.APP / "xg_gamedata/apk_members_433999.json").read_bytes())
        digest = consumer_digest(manifest, "props")
        validated = dict(reference, resource_identity_sha256=digest, consumer_sha256={"props": digest})
        with patch("xg_gamedata.apk_identity.validate_apk_members", return_value=validated) as validate:
            index, identity = props._build(apk, self.local, lambda event: None)
            validate.assert_called_once_with(apk, consumers=("props",), expected_build=433999)
            self.assertEqual(identity["reviewed_catalog_sha256"], PIN)
            self.assertEqual(len(index["props"]), 527)
            self.assertEqual(len(list((self.local / "all/runtime").iterdir())), 171)
            validated["resource_identity_sha256"] = "0" * 64
            with self.assertRaisesRegex(props.PropGenerationError, "unsupported_apk_geometry_policy"):
                props._build(apk, self.local, lambda event: None)


if __name__ == "__main__":
    unittest.main()
