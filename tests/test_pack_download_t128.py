"""Offline tests. The disk fixture bytes stay under ref/packs."""
from collections import namedtuple
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit
from uuid import uuid4
from zipfile import ZipFile


APP = Path(__file__).resolve().parents[1] / "app"
WORK = APP.parents[1]
FIXTURES = WORK / "ref" / "packs"
sys.path.insert(0, str(APP))
from xg_gamedata import pack_download as download


def archive(*members):
    bio = BytesIO()
    with ZipFile(bio, "w") as z:
        for name, raw in members:
            z.writestr(name, raw)
    return bio.getvalue()


def meta(raw):
    with ZipFile(BytesIO(raw)) as z:
        files = sum(not entry.is_dir() for entry in z.infolist())
    return {"sha256": sha256(raw).hexdigest(), "size": len(raw), "files": files}


class Reply(BytesIO):
    def __init__(self, data, status=200, headers=None):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Length": str(len(data)), **(headers or {})}


class LocalTransport:
    def __init__(self, fixtures=False):
        self.requests = []
        self.extra = {}
        self.ignore_range = False
        self.fixtures = fixtures
        if fixtures:
            self.manifest = json.loads((FIXTURES / "manifest.json").read_bytes())
            # The published reference declares data-icons but doesn't ship its ZIP.
            # Keep real hashes and all bundled packs, omit only that fixture gap.
            self.missing_icon = self.manifest["packs"]["data-icons"]
            self.manifest["data"].remove("data-icons")
            self.manifest["packs"].pop("data-icons")
        else:
            self.manifest = {"schema": 1, "build": "421629", "packs": {}, "data": [], "maps": {}, "common": []}
            self.add(download.BOOT, archive(("bootstrap/package.json", b"{}"),
                                           ("bootstrap/rebind.json", b"{}")), data=True)

    def add(self, pid, raw, *, data=False):
        self.extra[pid] = raw
        self.manifest["packs"][pid] = meta(raw)
        if data:
            self.manifest["data"].append(pid)

    def open(self, req, timeout):
        path = urlsplit(req.full_url).path
        rng = req.get_header("Range")
        assert req.get_header("Authorization") == "Bearer synthetic-session"
        assert timeout > 0
        self.requests.append((path, rng))
        if path == "/v1/gamedata/manifest":
            return Reply(json.dumps(self.manifest).encode())
        assert path.startswith("/v1/gamedata/pack/")
        pid = path.rsplit("/", 1)[1]
        if pid in self.extra:
            raw = self.extra[pid]
        elif self.fixtures and (FIXTURES / (pid + ".zip")).is_file():
            raw = (FIXTURES / (pid + ".zip")).read_bytes()
        else:
            raise HTTPError(req.full_url, 404, "not found", {}, None)
        if rng and not self.ignore_range:
            offset = int(rng[6:-1])
            return Reply(raw[offset:], 206, {"Content-Range": f"bytes {offset}-{len(raw)-1}/{len(raw)}"})
        return Reply(raw)


@unittest.skipUnless((FIXTURES / "manifest.json").is_file(), "external T128 fixtures not distributed with client")
class DownloadTests(unittest.TestCase):
    def setUp(self):
        # Use a normal workspace directory rather than Windows tempfile ACLs.
        self.scratch = WORK / (".t128-pack-test-" + uuid4().hex)
        self.scratch.mkdir()
        self.addCleanup(shutil.rmtree, download._long_path(self.scratch))

    def store(self, transport, suffix="store"):
        return download.PackStore(self.scratch / suffix, "https://service.invalid", "synthetic-session",
                                  opener=transport)

    def all_maps(self):
        """线上清单里有 116 张图，样例只带两张；清单裁到这两张，代表“全部地图”。"""
        transport = LocalTransport(fixtures=True)
        transport.manifest["maps"] = {k: transport.manifest["maps"][k] for k in ("CandleSpace", "MainStreet")}
        return transport

    def test_online_downloads_every_map_before_start(self):
        transport = self.all_maps()
        store = self.store(transport)
        self.assertFalse(store.present())
        plan = store.plan()
        ids = {pack["id"] for pack in plan["packs"]}
        self.assertTrue({"data-bootstrap", "common", "data-terrain-catalog", "map-CandleSpace", "map-MainStreet"} <= ids)
        self.assertEqual(plan["total"], sum(transport.manifest["packs"][pid]["size"] for pid in ids))
        self.assertEqual(transport.requests, [("/v1/gamedata/manifest", None)])
        with self.assertRaisesRegex(download.PackDownloadError, "gamedata_consent_required"):
            store.execute(None)
        steps = []
        store.execute(plan["key"], progress=lambda *step: steps.append(step))
        self.assertEqual(steps[-1][1:], (plan["total"], plan["total"]))
        self.assertTrue(store.present())
        self.assertEqual(store.plan()["total"], 0)
        for scene in ("CandleSpace", "MainStreet"):
            paths = store.installed(purpose="map", scene=scene, expected_build=421629, target="map")
            self.assertEqual(set(paths), {"map-" + scene})
        self.assertTrue((store.installed(purpose="data")["data-bootstrap"] / "bootstrap" / "rebind.json").is_file())

    def test_cancel_resume_and_range_ignored(self):
        for ignore in (False, True):
            with self.subTest(ignore=ignore):
                transport = LocalTransport()
                transport.ignore_range = ignore
                transport.add("data-large", archive(("content", b"!" * (download._CHUNK * 3))), data=True)
                store = self.store(transport, "ignore" if ignore else "resume")
                plan = store.plan(purpose="data")
                cancelled = False

                def progress(name, amount, _):
                    nonlocal cancelled
                    if name == "data-large" and amount > download._CHUNK:
                        cancelled = True

                with self.assertRaisesRegex(download.PackDownloadError, "gamedata_cancelled"):
                    store.execute(plan["key"], purpose="data", progress=progress, cancelled=lambda: cancelled)
                self.assertEqual(store.installed(purpose="data"), {})
                self.assertFalse(list(store.root.glob("stage-*")))
                store.execute(plan["key"], purpose="data")
                req = [rng for path, rng in transport.requests if path.endswith("/data-large")]
                self.assertEqual(req, [None, f"bytes={download._CHUNK}-"])
                installed = store.installed(purpose="data")
                self.assertEqual((installed["data-large"] / "content").stat().st_size, download._CHUNK * 3)

    def test_invalid_required_sha_leaves_existing_index(self):
        transport = LocalTransport()
        store = self.store(transport)
        store.execute(store.plan(purpose="data")["key"], purpose="data")
        before = (store.root / "index.json").read_bytes()
        earlier = store.installed(purpose="data")
        raw = archive(("settings", b"verified"))
        transport.add("data-new", raw, data=True)
        transport.extra["data-new"] = b"\x00" + raw[1:]
        with self.assertRaisesRegex(download.PackDownloadError, "gamedata_integrity"):
            store.execute(store.plan(purpose="data")["key"], purpose="data")
        self.assertEqual((store.root / "index.json").read_bytes(), before)
        self.assertEqual(store.installed(purpose="data"), earlier)
        self.assertFalse(list(store.root.glob("stage-*")))

    def test_commit_failure_rolls_back_published_directories(self):
        transport = LocalTransport()
        transport.add("data-second", archive(("settings", b"verified")), data=True)
        store = self.store(transport)
        plan = store.plan(purpose="data")
        real_replace = download.os.replace
        moved = 0

        def fail_second(src, dst):
            nonlocal moved
            if Path(dst).name.startswith("blob-"):
                moved += 1
                if moved == 2:
                    raise PermissionError("synthetic replacement failure")
            return real_replace(src, dst)

        with patch.object(download.os, "replace", fail_second):
            with self.assertRaisesRegex(download.PackDownloadError, "gamedata_storage"):
                store.execute(plan["key"], purpose="data")
        self.assertEqual(moved, 2)
        self.assertFalse(list((store.root / "packs").iterdir()))
        self.assertFalse((store.root / "pending.json").exists())
        self.assertEqual(store.installed(purpose="data"), {})
        store.execute(plan["key"], purpose="data")
        self.assertEqual(set(store.installed(purpose="data")), {"data-bootstrap", "data-second"})

    def test_one_bad_map_blocks_everything_then_resumes(self):
        transport = self.all_maps()
        raw = (FIXTURES / "map-MainStreet.zip").read_bytes()
        transport.extra["map-MainStreet"] = bytes([0]) + raw[1:]
        store = self.store(transport)
        with self.assertRaisesRegex(download.PackDownloadError, "gamedata_integrity"):
            store.execute(store.plan()["key"])
        self.assertFalse(store.present())
        self.assertEqual(store.installed(purpose="data"), {})
        transport.extra["map-MainStreet"] = raw
        transport.requests.clear()
        store.execute(store.plan()["key"])
        self.assertTrue(store.present())
        packs = [path for path, _ in transport.requests if "/pack/" in path]
        self.assertEqual(packs, ["/v1/gamedata/pack/map-MainStreet"])   # 已下好的不重下

    def test_manifest_without_home_is_refused(self):
        transport = self.all_maps()
        transport.manifest["maps"].pop("CandleSpace")
        with self.assertRaisesRegex(download.PackDownloadError, "gamedata_map_missing"):
            self.store(transport).plan()

    def test_bad_zip_paths_and_low_disk(self):
        for paths in (("../escape", "ok"), ("A/File", "a/other"), ("resource:ads", "ok"), ("AUX.txt", "ok")):
            with self.subTest(paths=paths):
                transport = LocalTransport()
                transport.add("bad-archive", archive(*[(name, b"test") for name in paths]), data=True)
                store = self.store(transport)
                with self.assertRaisesRegex(download.PackDownloadError, "gamedata_archive"):
                    store.execute(store.plan(purpose="data")["key"], purpose="data")
                self.assertEqual(store.installed(purpose="data"), {})
        transport = LocalTransport()
        store = self.store(transport)
        plan = store.plan(purpose="data")
        usage = namedtuple("Usage", "total used free")(10, 10, 0)
        with patch.object(download.shutil, "disk_usage", return_value=usage):
            with self.assertRaisesRegex(download.PackDownloadError, "gamedata_space"):
                store.execute(plan["key"], purpose="data")
        self.assertTrue(all(path.endswith("/manifest") for path, _ in transport.requests))

    def test_stale_approval_and_long_paths(self):
        transport = LocalTransport()
        store = self.store(transport, "/".join(["long" * 12] * 5))
        plan = store.plan(purpose="data")
        transport.manifest["revision"] = "new"
        with self.assertRaisesRegex(download.PackDownloadError, "gamedata_plan_changed"):
            store.execute(plan["key"], purpose="data")
        self.assertTrue(all(path.endswith("/manifest") for path, _ in transport.requests))
        store.execute(store.plan(purpose="data")["key"], purpose="data")
        data = store.installed(purpose="data")
        self.assertGreater(len(str(data[download.BOOT])), 260)
        self.assertTrue((data[download.BOOT] / "bootstrap" / "package.json").is_file())


if __name__ == "__main__":
    unittest.main()
