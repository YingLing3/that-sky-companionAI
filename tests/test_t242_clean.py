"""Compare the two reviewed archives; neither archive is written by these tests."""
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_STORED

APP = Path(__file__).resolve().parents[1] / "app"
OLD = os.environ.get("XG_T242_ORIGINAL")
NEW = os.environ.get("XG_TEST_ONLINE_BUNDLE")
TEMP = os.environ.get("XG_T242_TMP")
BOOT = "packs/data-bootstrap.zip"
REGISTRY = "game/0.16.8-421629/names/destination-records-v25.json"


@unittest.skipUnless(OLD and NEW and TEMP, "requires both reviewed 433999 archives")
class CleanStarter(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(APP), str(APP / "bot"), *sys.path]))
        self.src = self.enterContext(ZipFile(OLD))
        self.dst = self.enterContext(ZipFile(NEW))

    def test_provenance_only_and_resolution(self):
        from destination_resolver_v25 import DestinationResolver
        from xg_gamedata.captures import _names_maps

        def get(z):
            return self.enterContext(ZipFile(io.BytesIO(z.read(BOOT))))

        a, b = get(self.src), get(self.dst)
        self.assertEqual(a.namelist(), b.namelist())
        self.assertEqual(len(b.namelist()), 775)
        for name in a.namelist():
            if name != REGISTRY:
                self.assertEqual(a.read(name), b.read(name), name)
        before = json.loads(a.read(REGISTRY))
        after = json.loads(b.read(REGISTRY))
        self.assertEqual(len(before["records"]), 120)
        count = 0
        for row in before["records"]:
            self.assertTrue(row["provenance"])
            for origin in row["provenance"]:
                if "path" in origin:
                    self.assertEqual(origin["kind"], "local_apk_scene_list")
                    self.assertTrue(origin["path"].endswith("\\game\\apk\\base.apk"))
                    origin["path"] = "<local-source>/base.apk"
                    count += 1
        self.assertEqual(count, 118)
        self.assertTrue(before == after, "non-path fields changed")
        with tempfile.TemporaryDirectory(dir=TEMP) as tmp:
            f = Path(tmp) / Path(REGISTRY).name
            f.write_bytes(a.read(REGISTRY))
            maps = _names_maps(tmp)
            first = DestinationResolver.from_file(f)
            f.write_bytes(b.read(REGISTRY))
            self.assertEqual(maps, _names_maps(tmp))
            second = DestinationResolver.from_file(f)
            for row in after["records"]:
                for alias in row["aliases"]:
                    def result(obj):
                        r = obj.resolve(alias)
                        return r["status"], (r["destination"] or {}).get("id"), [
                            item["id"] for item in r.get("candidates", [])]
                    self.assertEqual(result(first), result(second))

    def test_manifest_notice_and_server(self):
        from xg_gamedata.bundle_network import validate_notice
        from xg_gamedata.pack_download import _decode, _manifest
        from xg_gamedata import bundle_location as loc
        root = Path(NEW).parent
        wire = self.dst.read("manifest.json")
        disk = (root / "manifest.disk.json").read_bytes()
        self.assertEqual((root / "manifest.json").read_bytes(), wire)
        self.assertEqual((root / "server/manifest.json").read_bytes(), disk)
        self.assertEqual((root / "server" / BOOT).read_bytes(), self.dst.read(BOOT))
        self.assertEqual(len(wire), 21436)
        m = _manifest(_decode(wire))
        self.assertEqual(m, _manifest(_decode(disk)))
        self.assertEqual(json.dumps(m, ensure_ascii=False, indent=1).encode(), disk)
        self.assertEqual(json.dumps(m, ensure_ascii=False).encode(), wire)
        old = json.loads(self.src.read("manifest.json"))
        old["packs"]["data-bootstrap"].update(
            sha256=sha256(self.dst.read(BOOT)).hexdigest(), size=self.dst.getinfo(BOOT).file_size)
        self.assertEqual(m, old)
        self.assertEqual(self.src.namelist(), self.dst.namelist())
        for i in self.dst.infolist():
            self.assertEqual(i.compress_type, ZIP_STORED)
            if i.filename not in ("manifest.json", BOOT):
                with self.src.open(i.filename) as a, self.dst.open(i) as b:
                    while True:
                        block = a.read(1024 * 1024)
                        self.assertTrue(block == b.read(1024 * 1024), i.filename)
                        if not block:
                            break
        notice = validate_notice(json.loads((root / "notice-draft.json").read_bytes()))
        self.assertEqual(notice["manifestSha256"], sha256(wire).hexdigest())
        self.assertEqual(notice["fileName"], loc.BUNDLED_NAME)
        self.assertEqual(notice["size"], loc.BUNDLED_SIZE)
        self.assertEqual(notice["sha256"], loc.BUNDLED_SHA256)
