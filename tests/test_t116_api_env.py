"""Exercise T116 through the desktop HTTP handler and launcher, without opening sockets."""
from contextlib import ExitStack
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
API = "/api/special-actions"
FLAGS = ("CLAUDEWORK_MINIGAME", "CLAUDEWORK_MINIGAME_SEEK_FIND", "CLAUDEWORK_GROUND_SIT")
AUTO = "CLAUDEWORK_MINIGAME_AUTOJOIN"
RANGES = [(1, 2), (2, 4), (4, 6), (5, 8), (15, 20)]


class SpecialActionApiTests(unittest.TestCase):
    def setUp(self):
        import control_api
        self.api = control_api
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        self.data = Path(ctx.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        self.control = self.data / "control"
        self.pose = self.control / "pose.json"
        self.speed = self.control / "minigame_speed.json"
        ctx.enter_context(patch.object(self.api.xg_paths, "DATA", self.data))
        ctx.enter_context(patch.object(self.api.xg_paths, "CONTROL", self.control))
        ctx.enter_context(patch.dict(os.environ))
        for key in (*FLAGS, AUTO):
            os.environ.pop(key, None)

    def request(self, method, path, payload=None, *, cookie="test-cookie", origin=None, raw=None):
        # Real cookie, origin, JSON, write lock, dispatch, reply()/reply_file() and body;
        # only the HTTP transport is replaced. Never call Handler.__init__ or listen().
        api = self.api
        h = object.__new__(api.Handler)
        h.path = path
        h.server_token = "test-cookie"
        body = raw if raw is not None else (b"" if payload is None else json.dumps(payload).encode())
        h.headers = {"Cookie": api.COOKIE + "=" + cookie, "Host": "localhost",
                     "Content-Length": str(len(body))}
        if origin:
            h.headers["Origin"] = origin
        h.rfile, h.wfile = BytesIO(body), BytesIO()
        headers = {}
        codes = []
        h.send_response, h.send_header, h.end_headers = codes.append, headers.__setitem__, lambda: None
        getattr(h, "do_" + method)()
        self.assertEqual(len(codes), 1)
        content = h.wfile.getvalue()
        self.assertEqual(int(headers["Content-Length"]), len(content))
        if headers.get("Content-Type", "").startswith("application/json"):
            content = json.loads(content)
        return codes[0], content

    def test_menu_page_and_icon_use_installed_groundsit_row(self):
        import motion_catalog
        code, menu = self.request("GET", API)
        self.assertEqual(code, 200)
        self.assertEqual([r["en"] for r in menu["items"]], ["GroundSit", "Seek", "ArmWrestle"])
        self.assertTrue(all(r["app_enabled"] for r in menu["items"]))
        self.assertTrue(menu["queued_is_not_executed"])
        ground = motion_catalog.ground_sit_menu_entry()
        row = menu["items"][0]
        self.assertEqual((row["name"], row["en"], row["kind"], row["icon_key"]),
                         ("坐姿", ground["en"], "emote", "GroundSit"))
        self.assertEqual(row["level_list"], [1, 2, 3])
        self.assertEqual(row["level_list"], motion_catalog.emote_ui_levels(ground))
        self.assertEqual(row["icon"], API + "/icon/GroundSit")
        # Use synthetic local files; do not imply the downloaded icon pack was tested.
        for item in menu["items"]:
            path = self.data / "game/0.16.8-421629/icons/emote" / (item["en"] + ".webp")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(item["en"].encode())
            self.assertEqual(self.request("GET", item["icon"]), (200, path.read_bytes()))
        self.assertEqual(self.request("GET", "/special-actions"),
                         (200, (ROOT / "app/bot/special_actions.html").read_bytes()))
        self.assertFalse(self.control.exists())

    def test_ground_play_and_both_game_intents_queue_to_runner_file(self):
        for en in ("Seek", "ArmWrestle"):
            for action, payload, verb in (("play", {"name": en}, "host"),
                                          ("join", {"game": en}, "join"),
                                          ("leave", {"game": en}, "leave")):
                with self.subTest(en=en, action=action):
                    code, out = self.request("POST", API + "/" + action, payload)
                    self.assertEqual((code, out.get("status")), (202, "queued"))
                    self.assertEqual(json.loads(self.pose.read_bytes()),
                                     {"pose": "minigame", "action": verb, "game": en})
        self.assertEqual(self.request("POST", API + "/play", {"name": "GroundSit", "ui_level": 3})[0], 202)
        self.assertEqual(json.loads(self.pose.read_bytes()), {"pose": "ground_sit", "ui_level": 3})
        original = self.pose.read_bytes()
        with patch.dict(os.environ, CLAUDEWORK_MINIGAME="0", CLAUDEWORK_GROUND_SIT="0"):
            self.assertFalse(any(r["app_enabled"] for r in self.request("GET", API)[1]["items"]))
            for name in ("GroundSit", "ArmWrestle"):
                self.assertEqual(self.request("POST", API + "/play", {"name": name})[0], 409)
        self.assertEqual(self.pose.read_bytes(), original)

    def test_speed_read_write_reset_roundtrips_to_runner(self):
        import minigame_speed
        path = API + "/speed"
        code, doc = self.request("GET", path)
        self.assertEqual((code, doc["file_state"], doc["setting"]), (200, "missing", None))
        self.assertFalse(self.control.exists())
        for i, expected in enumerate(RANGES, 1):
            with self.subTest(level=i):
                code, saved = self.request("POST", path, {"level": i})
                self.assertEqual(code, 200)
                self.assertEqual(saved["applies"], "next_arm_game")
                self.assertEqual((saved["hz_min"], saved["hz_max"]), expected)
                self.assertEqual(self.request("GET", path), (200, saved))
                self.assertEqual(minigame_speed.resolve(self.pose), expected)
        self.assertEqual(self.request("POST", path, {"hz": 20})[1]["setting"], {"hz": 20.0})
        self.assertEqual(minigame_speed.resolve(self.pose), (19.5, 20))
        self.assertEqual(self.request("POST", path, {"reset": True})[1]["file_state"], "missing")
        self.assertFalse(self.speed.exists())
        self.assertFalse(self.pose.exists())

    def test_invalid_requests_do_not_overwrite_speed_or_pose(self):
        path = API + "/speed"
        self.assertEqual(self.request("POST", path, {"level": 3})[0], 200)
        saved = self.speed.read_bytes()
        for raw in (b'{"level":0}', b'{"level":6}', b'{"level":true}', b'{"hz":20.1}',
                    b'{"hz":0}', b'{"level":2,"hz":20}', b'{"reset":false}', b'[]',
                    b'{"hz":3,"hz":4}', b'!', b" " * 4097):
            with self.subTest(raw=raw[:32]):
                self.assertEqual(self.request("POST", path, raw=raw)[0], 400)
                self.assertEqual(self.speed.read_bytes(), saved)
        self.assertFalse(self.pose.exists())

    def test_local_cookie_and_origin_gates(self):
        path = API + "/speed"
        for endpoint in (API, path, "/special-actions"):
            self.assertEqual(self.request("GET", endpoint, cookie="")[0], 403)
        for method in ("GET", "POST"):
            self.assertEqual(self.request(method, path, {"level": 4}, origin="https://other.invalid")[0], 403)
        self.assertFalse(self.control.exists())


class LaunchEnvironmentTests(unittest.TestCase):
    def test_default_in_direct_chat_and_supervised_run_environments(self):
        import start_home_capture
        import xg_ctl
        with patch.dict(os.environ), patch.object(xg_ctl.xg_account, "manifest_for", return_value=None):
            for k in (*FLAGS, AUTO):
                os.environ.pop(k, None)
            for env in (xg_ctl.runner_env(), start_home_capture.build_env(None, None)):
                self.assertEqual([env[k] for k in FLAGS], ["1"] * 3)
                self.assertNotIn(AUTO, env)
            self.assertTrue(all(k not in os.environ for k in FLAGS))

    def test_explicit_parent_and_per_launch_values_win(self):
        import xg_ctl
        with patch.dict(os.environ, {**dict.fromkeys(FLAGS, "0"), AUTO: "1"}), \
             patch.object(xg_ctl.xg_account, "manifest_for", return_value=None):
            env = xg_ctl.runner_env()
            self.assertEqual([env[k] for k in FLAGS], ["0"] * 3)
            self.assertEqual(env[AUTO], "1")
            env = xg_ctl.runner_env(extra={FLAGS[1]: "1", AUTO: "0"})
            self.assertEqual([env[k] for k in FLAGS], ["0", "1", "0"])
            self.assertEqual(env[AUTO], "0")
