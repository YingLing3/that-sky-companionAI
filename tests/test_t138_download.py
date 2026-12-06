"""Loopback only; no application, credentials service, or GUI is launched."""
import hashlib
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import xg_gamedata
if str(APP / "xg_gamedata") not in xg_gamedata.__path__:
    xg_gamedata.__path__.insert(0, str(APP / "xg_gamedata"))
from xg_gamedata import pack_download as d


class Network(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_STORED) as z:
            z.writestr("bootstrap/package.json", b"{}")
            z.writestr("bootstrap/rebind.json", b"{}")
            z.writestr("sample.bin", bytes(range(256)) * 2048)
        raw = self.raw = stream.getvalue()
        self.meta = {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "files": 3}
        doc = {"schema": 1, "build": "unit", "data": [d.BOOT], "common": [], "maps": {},
               "packs": {d.BOOT: self.meta}}
        self.requests = []
        self.behavior = []
        self.supports_range = True
        self.release = threading.Event()
        self.manifest_drip = False
        ctx = self

        class Server(BaseHTTPRequestHandler):
            def log_message(self, *unused):
                pass

            def do_GET(self):
                if self.path.endswith("/manifest"):
                    payload = json.dumps(doc).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    try:
                        if ctx.manifest_drip:
                            for b in payload:
                                self.wfile.write(bytes([b]))
                                if ctx.release.wait(.018):
                                    break
                        else:
                            self.wfile.write(payload)
                    except OSError:
                        pass
                    return
                if self.path != "/v1/gamedata/pack/data-bootstrap":
                    self.send_error(404)
                    return
                header = self.headers.get("Range")
                ctx.requests.append(header)
                action = ctx.behavior.pop(0) if ctx.behavior else "ok"
                if isinstance(action, int):
                    self.send_error(action)
                    return
                offset = int(header[6:-1]) if header and ctx.supports_range else 0
                self.send_response(206 if offset else 200)
                if offset:
                    self.send_header("Content-Range", f"bytes {offset}-{len(raw)-1}/{len(raw)}")
                self.send_header("Content-Length", str(len(raw)-offset))
                self.end_headers()
                end = (offset + 1024 if action == "drop_early" else offset + 131072
                       if action in ("stall", "drop") else len(raw))
                try:
                    self.wfile.write(raw[offset:end])
                    if action == "stall":
                        ctx.release.wait(5)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.release.set)
        self.url = "http://127.0.0.1:%d" % self.server.server_port

    def store(self):
        return d.PackStore(self.data / "gamedata-packs", self.url, "unit-secret-123")

    def finish(self, store):
        self.assertEqual((store.installed(purpose="data")[d.BOOT] / "sample.bin").read_bytes(),
                         bytes(range(256))*2048)

    def test_disconnect_then_resume_206_and_log(self):
        self.behavior = ["drop", "ok"]
        st = self.store()
        events = []
        with patch.object(d, "_BACKOFF", (.005,)):
            st.execute(st.plan("data")["key"], purpose="data", transfer_event=events.append)
        self.assertEqual(self.requests, [None, "bytes=131072-"])
        self.finish(st)
        self.assertEqual(events[-1]["wireBytes"], len(self.raw))
        log = (self.data / "logs" / "gamedata-download.log").read_text()
        self.assertNotIn("unit-secret", log)
        self.assertNotIn(self.url, log)
        rows = list(map(json.loads, log.splitlines()))
        self.assertEqual([r["event"] for r in rows], ["start", "retry", "finish"])
        self.assertGreater(rows[-1]["bytesPerSec"], 0)

    def test_new_store_restart_and_legacy_200_preserves_longest_prefix(self):
        self.behavior = ["drop", "drop_early", "ok"]
        self.supports_range = False
        for _ in range(2):
            st = self.store()
            with patch.object(d, "_BACKOFF", ()), self.assertRaisesRegex(d.PackDownloadError, "gamedata_network"):
                st.execute(st.plan("data")["key"], purpose="data")
            self.assertEqual(st._partial(self.meta).read_bytes(), self.raw[:131072])
        final = self.store()
        final.execute(final.plan("data")["key"], purpose="data")
        self.assertEqual(self.requests, [None, "bytes=131072-", "bytes=131072-"])
        self.finish(final)

    def test_new_store_restart_and_206(self):
        self.behavior = ["drop"]
        st = self.store()
        with patch.object(d, "_BACKOFF", ()), self.assertRaises(d.PackDownloadError):
            st.execute(st.plan("data")["key"], purpose="data")
        second = self.store()
        second.execute(second.plan("data")["key"], purpose="data")
        self.assertEqual(self.requests[-1], "bytes=131072-")
        self.finish(second)

    def test_existing_tf30_zip_prefix_beats_alternative_and_rebinds_consent(self):
        self.meta["xz"] = {"format": "xg-files-v1", "size": 65536, "sha256": "a" * 64,
                           "expandedSize": 524292}
        st = self.store()
        prior = st.plan("data")
        self.assertEqual(prior["packs"][0]["format"], "xz")
        archive = st._partial(self.meta)
        archive.parent.mkdir(parents=True)
        archive.write_bytes(self.raw[:-8192])
        now = st.plan("data")
        self.assertEqual(now["packs"][0]["format"], "zip")
        self.assertNotEqual(now["key"], prior["key"])
        with self.assertRaisesRegex(d.PackDownloadError, "gamedata_plan_changed"):
            st.execute(prior["key"], purpose="data")
        self.assertEqual(self.requests, [])
        st.execute(now["key"], purpose="data")
        self.assertEqual(self.requests, [f"bytes={len(self.raw) - 8192}-"])
        self.finish(st)

    def test_real_socket_idle_watchdog_reconnects(self):
        self.behavior = ["stall", "ok"]
        st = self.store()
        events = []
        with patch.object(d, "_IDLE", .27), patch.object(d, "_BACKOFF", (.005,)):
            before = time.monotonic()
            st.execute(st.plan("data")["key"], purpose="data", transfer_event=events.append)
            self.assertLess(time.monotonic()-before, 3)
        self.assertFalse(self.release.is_set())   # server still deliberately withholding its suffix
        self.assertEqual(self.requests[1], "bytes=131072-")
        self.assertIn("stall", [e["reason"] for e in events])
        self.finish(st)

    def test_persistent_stall_terminates_with_saved_error(self):
        self.behavior = ["stall", "stall"]
        st = self.store()
        with patch.object(d, "_IDLE", .22), patch.object(d, "_BACKOFF", (.002,)):
            with self.assertRaisesRegex(d.PackDownloadError, "gamedata_download_stalled"):
                st.execute(st.plan("data")["key"], purpose="data")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(st._partial(self.meta).stat().st_size, 262144)
        rows = (self.data / "logs/gamedata-download.log").read_text().splitlines()
        self.assertEqual(json.loads(rows[-1])["code"], "gamedata_download_stalled")

    def test_pack_http_errors_are_not_reported_as_disconnects(self):
        st = self.store()
        for status, code in ((404, "gamedata_pack_missing"), (429, "gamedata_rate_limited"),
                             (503, "gamedata_service_unavailable")):
            with self.subTest(status=status):
                self.behavior = [status, status]
                with patch.object(d, "_BACKOFF", (.001,)), self.assertRaisesRegex(d.PackDownloadError, code):
                    st.execute(st.plan("data")["key"], purpose="data")
                self.assertEqual(self.behavior, [404] if status == 404 else [])
                rows = (self.data / "logs/gamedata-download.log").read_text().splitlines()
                self.assertEqual(json.loads(rows[-1])["reason"], f"http_{status}")
                self.assertEqual(json.loads(rows[-1])["code"], code)

    def test_outer_rollback_then_restart_without_pack_get(self):
        st = self.store()
        receipt = st.execute(st.plan("data")["key"], purpose="data", defer_cleanup=True)
        part = st._partial(self.meta)
        self.assertEqual(part.read_bytes(), self.raw)
        self.finish(st)
        # Same index restoration as bootstrap._recover_locked(index_existed=False).
        # The opaque first receipt is stale and must never discard saved bytes.
        (st.root / "index.json").unlink()
        st.cleanup_downloads(receipt)
        self.assertTrue(part.is_file())
        fresh = self.store()
        second = fresh.execute(fresh.plan("data")["key"], purpose="data", defer_cleanup=True)
        self.assertEqual(self.requests, [None])  # Only the *first* run fetched the pack.
        self.finish(fresh)
        st.cleanup_downloads(receipt)
        self.assertTrue(part.is_file())  # Same SHA but a distinct committed blob.
        with patch.object(d, "_unlink", side_effect=PermissionError("busy")):
            fresh.cleanup_downloads(second)
        self.assertTrue(part.is_file())  # Post-commit sharing violations are best effort.
        fresh.cleanup_downloads(second)
        self.assertFalse(part.exists())
        self.finish(fresh)

    def test_slow_trickle_manifest_has_absolute_deadline(self):
        self.manifest_drip = True
        st = self.store()
        with patch.object(d, "_LIVE", .16), self.assertRaisesRegex(d.PackDownloadError, "gamedata_manifest_timeout"):
            st.plan("data")


if __name__ == "__main__":
    unittest.main(verbosity=2)
