"""XZ format boundary tests; invoke with the patched app (merged or package overlay)."""
import hashlib
import lzma
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "app"))
from xg_gamedata import pack_download as dl, pack_xz as xz


def record(name, raw, *, size=None, digest=None):
    key = name.encode()
    return (struct.pack(">HQ", len(key), len(raw) if size is None else size) + key + raw
            + (hashlib.sha256(raw).digest() if digest is None else digest))


class XZTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=HERE.parent)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.i = 0

    def unpack(self, payload, n, expanded):
        self.i += 1
        path = self.root / ("data%d.xz" % self.i)
        path.write_bytes(payload)
        stage = self.root / ("stage%d" % self.i)
        stage.mkdir()
        return xz.unpack_xz(path, stage, {"files": n, "expandedSize": expanded}, lambda: None), stage

    def test_regular_files_include_sha_empty_and_nested(self):
        plain = b"data" * 85_000
        stream = b"XGFILES1" + record("maps/a.bin", plain) + record("maps/b", b"")
        meta, stage = self.unpack(lzma.compress(stream), 2, len(plain))
        self.assertEqual(meta["maps/a.bin"], [len(plain), hashlib.sha256(plain).hexdigest()])
        self.assertEqual((stage / "maps/a.bin").read_bytes(), plain)
        self.assertEqual((stage / "maps/b").stat().st_size, 0)

    def test_member_sha_and_count(self):
        for frame, n in [(record("bad", b"x", digest=b"\x00"*32), 1),
                         (record("a", b"x") + record("b", b""), 1),
                         (record("a", b"x"), 2)]:
            with self.subTest(n=n, length=len(frame)), self.assertRaisesRegex(dl.PackDownloadError, "integrity"):
                self.unpack(lzma.compress(b"XGFILES1" + frame), n, 1)

    def test_traversal_alias_conflict(self):
        for names in [("../x",), ("D:/x",), ("NUL.txt",), ("map/a", "MAP/b"), ("x", "x"),
                      ("map/a", "map"), ("map", "map/a"), ("A~1.cfg",)]:
            with self.subTest(names=names), self.assertRaisesRegex(dl.PackDownloadError, "archive"):
                self.unpack(lzma.compress(b"XGFILES1" + b"".join(record(s, b"") for s in names)),
                            len(names), 0)
        self.assertFalse((self.root / "x").exists())

    def test_expansion_limit_reject_before_file_write_and_without_unbounded_output(self):
        # A tiny XZ claims a 3 MiB file, but manifest only permits one byte.
        bomb = lzma.compress(b"XGFILES1" + record("x", b"z" * (3 * 1024**2)))
        self.assertLess(len(bomb), 1024)
        with self.assertRaisesRegex(dl.PackDownloadError, "integrity"):
            self.unpack(bomb, 1, 1)
        self.assertFalse((self.root / "stage1/x").exists())
        # A small legal file followed by a very large plaintext tail must not be expanded to disk.
        trailing = lzma.compress(b"XGFILES1" + record("x", b"q") + b"y" * (3 * 1024**2))
        with self.assertRaisesRegex(dl.PackDownloadError, "integrity"):
            self.unpack(trailing, 1, 1)
        self.assertEqual((self.root / "stage2/x").stat().st_size, 1)
        with patch.object(dl, "_COUNT", 1), self.assertRaisesRegex(dl.PackDownloadError, "integrity"):
            self.unpack(bomb, 2, 1)

    def test_decoder_memory_limit_truncation_and_no_concatenation(self):
        data = lzma.compress(b"XGFILES1" + record("z", b"1"))
        with patch.object(xz, "_MEMLIMIT", 1 << 20), self.assertRaisesRegex(dl.PackDownloadError, "integrity"):
            self.unpack(data, 1, 1)
        for invalid in [data[:-1], data + lzma.compress(b""), data + b"extra"]:
            with self.subTest(n=len(invalid)), self.assertRaisesRegex(dl.PackDownloadError, "integrity"):
                self.unpack(invalid, 1, 1)

    def test_legacy_zip_is_identity_and_optional_wire_meta_is_validated(self):
        legacy = {"size": 512, "sha256": "a" * 64, "files": 2}
        self.assertEqual(xz.wire_meta(dict(legacy, _xz=True)), legacy)
        alt = {"format": "xg-files-v1", "size": 500, "sha256": "b" * 64, "expandedSize": 15}
        self.assertEqual(xz.wire_meta(dict(legacy, xz=alt)),
                         {"size": 500, "sha256": "b"*64, "files": 2, "expandedSize": 15, "_xz": True})
        self.assertEqual(xz.wire_meta(dict(legacy, xz=dict(alt, size=600))), legacy)
        for bad in [dict(size=True), dict(expandedSize=2**31 + 1), dict(sha256="123"),
                    dict(format="tar"), dict(expandedSize=-1)]:
            with self.assertRaisesRegex(dl.PackDownloadError, "manifest"):
                xz.wire_meta(dict(legacy, xz=dict(alt, **bad)))

    def test_new_wire_installs_under_legacy_identity_without_redownload_in_either_direction(self):
        from io import BytesIO
        import json
        from zipfile import ZipFile
        data = b"xyz" * 8000
        raw = BytesIO()
        with ZipFile(raw, "w") as z:
            z.writestr("terrain/a", data)
        zipped = raw.getvalue()
        stream = lzma.compress(b"XGFILES1" + record("terrain/a", data))
        legacy = {"size": len(zipped), "files": 1, "sha256": hashlib.sha256(zipped).hexdigest()}
        alt = {"size": len(stream), "sha256": hashlib.sha256(stream).hexdigest(),
               "expandedSize": len(data), "format": "xg-files-v1"}
        doc = {"schema": 1, "build": "1", "packs": {"map-a": dict(legacy)}, "maps": {}, "common": ["map-a"]}
        class Body(BytesIO):
            status = 200
            headers = {}
        calls = []
        class Opener:
            def open(self, req, timeout):
                p = req.full_url.rsplit("/gamedata/", 1)[-1]
                calls.append(p)
                if p == "manifest":
                    return Body(json.dumps(doc).encode())
                return Body({"pack/map-a": zipped, "pack/map-a/xz": stream}[p])
        for first_xz in (True, False):
            calls.clear()
            doc["packs"]["map-a"] = dict(legacy, xz=alt) if first_xz else dict(legacy)
            store = dl.PackStore(self.root / str(first_xz), "http://127.0.0.1", "test", opener=Opener())
            plan = store.plan("common")
            self.assertEqual(plan["total"], len(stream) if first_xz else len(zipped))
            store.execute(plan["key"], purpose="common")
            self.assertEqual([p for p in calls if p != "manifest"], ["pack/map-a/xz" if first_xz else "pack/map-a"])
            self.assertEqual((store.installed("common")["map-a"] / "terrain/a").read_bytes(), data)
            doc["packs"]["map-a"] = dict(legacy) if first_xz else dict(legacy, xz=alt)
            calls.clear()
            self.assertEqual(store.plan("common")["total"], 0)
            self.assertEqual(calls, ["manifest"])
