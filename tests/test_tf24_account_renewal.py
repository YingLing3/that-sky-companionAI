"""Offline tests for desktop renew preferences, broker checks and HTTP endpoints."""
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT / "app", ROOT / "app" / "bot", ROOT / "app" / "launcher"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))


class RenewalTests(unittest.TestCase):
    def setUp(self):
        import account_renewal
        self.r = account_renewal
        directory = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.dir = Path(directory.name)
        self.addCleanup(directory.cleanup)

    def test_preference_default_corrupt_and_atomic_write(self):
        self.assertTrue(self.r.enabled(self.dir))
        target = self.dir / "auto_renew.json"
        target.write_text("{broken", encoding="utf-8")
        self.assertTrue(self.r.enabled(self.dir))
        self.assertEqual(self.r.preference("set", {"enabled": False}, self.dir)[0], 200)
        original = target.read_bytes()
        self.assertFalse(self.r.enabled(self.dir))
        for bad in ({"enabled": 1}, {"enabled": None}, {}, {"enabled": True, "x": False}):
            self.assertEqual(self.r.preference("set", bad, self.dir)[0], 400)
            self.assertEqual(target.read_bytes(), original)

    def test_due_strict_six_hours_or_retry(self):
        now = 90000
        for row, expected in (({"last_renew_at": now-21600},False), ({"last_renew_at": now-21601},True),
                              ({"last_renew_at": now, "status":"retry_wait"},True), ({},True),
                              ({"last_renew_at":"bad"},True)):
            with self.subTest(row=row): self.assertIs(self.r.due(row,now), expected)

    def test_preflight_preference_and_broker_error(self):
        import xg_auth_client
        fake, log = Mock(), Mock()
        fake.request.return_value = {"accounts":[{"id":"mine", "status":"retry_wait"}]}
        fake.renew.side_effect = xg_auth_client.AuthError("verification_required", 409)
        self.r.before_online("mine", threading.Event(), log, client_factory=lambda:fake, control=self.dir)
        self.assertEqual(fake.renew.call_args.args,("mine",))
        self.assertIn("deadline", fake.renew.call_args.kwargs)
        self.assertEqual(fake.request.call_args.args, ("GET","/v1/accounts"))
        log.assert_called_once_with("pre_start_renew_failed","verification_required")
        fake.reset_mock(); log.reset_mock()
        self.r.preference("set", {"enabled":False}, self.dir)
        self.r.before_online("mine", threading.Event(), log, client_factory=lambda:fake, control=self.dir)
        fake.request.assert_not_called(); log.assert_not_called()

    def test_preflight_success_and_fresh_skip(self):
        fake, log = Mock(), Mock()
        fake.request.return_value = {"accounts": [{"id":"mine","last_renew_at":1}]}
        self.r.before_online("mine", threading.Event(), log, client_factory=lambda:fake, control=self.dir)
        log.assert_called_once_with("pre_start_renewed","")
        log.reset_mock();fake.reset_mock()
        fake.request.return_value = {"accounts": [{"id":"mine","last_renew_at":time.time()}]}
        self.r.before_online("mine", threading.Event(), log, client_factory=lambda:fake, control=self.dir)
        fake.renew.assert_not_called();log.assert_not_called()

    def test_budget_covers_stuck_list_and_cancels_late_work(self):
        self.assertTrue(0 < self.r.MAX_WAIT <= 60)
        release, exited = threading.Event(), threading.Event()
        fake, log = Mock(), Mock()
        def blocked(*args, **kwargs):
            release.wait(2)
            exited.set()
            return {"accounts":[{"id":"slow","status":"retry_wait"}]}
        fake.request.side_effect = blocked
        try:
            start = time.monotonic()
            self.r.before_online("slow",threading.Event(),log,client_factory=lambda:fake,control=self.dir,timeout=.06)
            self.assertLess(time.monotonic()-start, 1)
            log.assert_called_once_with("pre_start_renew_failed","renew_timeout")
        finally:
            release.set()
        self.assertTrue(exited.wait(1))
        fake.renew.assert_not_called()

    def test_expired_shared_deadline_stops_poll_without_final_session(self):
        import xg_auth_client as auth
        client = object.__new__(auth.Client)
        reply = {"status":"running","job_id":"fake"}
        clock = Mock(side_effect=[10.,10.,10.,12.,12.])
        with patch.object(auth,"cache_get",return_value={}), patch.object(auth.time,"monotonic",clock), patch.object(
                auth.time,"sleep"), patch.object(client,"request",return_value=reply) as request, patch.object(
                client,"session") as finish:
            with self.assertRaises(auth.AuthError) as error:
                client.renew("mine", deadline=11.)
            self.assertEqual(error.exception.code,"renew_timeout")
            self.assertEqual(request.call_count,1)
            self.assertLessEqual(request.call_args.kwargs["timeout"],1.)
            finish.assert_not_called()

    def test_overlapping_preflight_does_not_start_second_renewal(self):
        started, release = threading.Event(), threading.Event()
        fake, log = Mock(), Mock()
        def hold(*args, **kwargs):
            started.set(); release.wait(2)
            return {"accounts":[{"id":"mine","status":"retry_wait"}]}
        fake.request.side_effect = hold
        args = dict(client_factory=lambda:fake,control=self.dir,timeout=1.)
        first = threading.Thread(target=self.r.before_online,args=("mine",threading.Event(),log),kwargs=args)
        first.start()
        try:
            self.assertTrue(started.wait(1.))
            self.r.before_online("mine",threading.Event(),log,**args)
            self.assertEqual(fake.request.call_count,1)
        finally:
            release.set();first.join(1.)
        self.assertFalse(first.is_alive())
        fake.renew.assert_called_once()

    def test_launcher_preflight_is_cold_only_and_session_always_checked(self):
        import start_home_capture as launch, xg_auth_client as auth
        calls = []
        f = Mock(); f.session.side_effect = lambda i:calls.append(("authorize",i))
        def renew(i, *, still_selected):
            self.assertTrue(still_selected());calls.append(("preflight",i))
        with patch.object(self.r,"preflight",renew), patch.object(launch.xg_account,"active_id",return_value="mine"), patch.object(
                auth,"Client",return_value=f):
            self.assertTrue(launch.authorize_launch("mine",fresh_online=True))
            self.assertTrue(launch.authorize_launch("mine",fresh_online=False))
        self.assertEqual(calls,[("preflight","mine"),("authorize","mine"),("authorize","mine")])

    def test_switch_before_or_during_preflight_cancels_before_game_access(self):
        import start_home_capture as launch, xg_auth_client as auth
        with patch.object(launch.xg_account,"active_id",side_effect=["other","mine","other"]), patch.object(
                self.r,"preflight") as renew, patch.object(auth,"Client") as client, patch("builtins.print"):
            self.assertFalse(launch.authorize_launch("mine",fresh_online=True))
            renew.assert_not_called()
            self.assertFalse(launch.authorize_launch("mine",fresh_online=True))
            self.assertEqual(renew.call_count,1)
            client.assert_not_called()

    def http(self, verb, path, value=None, *, authenticated=True, foreign=False, raw=None):
        import control_api
        h = object.__new__(control_api.Handler)
        body = raw if raw is not None else json.dumps(value or {}).encode()
        h.path, h.headers = path, {"Host":"127.0.0.1:5050","Content-Length":str(len(body))}
        if foreign: h.headers["Origin"] = "http://foreign.invalid"
        h.rfile, h.wfile = io.BytesIO(body), io.BytesIO()
        codes = []
        h.send_response, h.send_header, h.end_headers = codes.append, lambda *a:None, lambda:None
        h.authed = lambda:authenticated
        with patch.object(control_api.xg_paths, "CONTROL", self.dir):
            getattr(h, "do_" + verb)()
        return codes[0], json.loads(h.wfile.getvalue())

    def test_preference_handler_guards(self):
        import control_api
        path = "/xiaoguang/api/accounts/auto-renew"
        self.assertEqual(self.http("GET",path)[1]["enabled"],True)
        self.assertEqual(self.http("GET",path,authenticated=False)[0],403)
        self.assertEqual(self.http("POST",path,{"enabled":False},foreign=True)[0],403)
        self.assertEqual(self.http("POST",path,{"enabled":False},authenticated=False)[0],403)
        with control_api.LOCK:
            self.assertEqual(self.http("POST",path,{"enabled":False})[0],409)
        for raw in (b'{"enabled":false,"enabled":true}',b'{"enabled":1}',b'{"enabled":false,"extra":1}'):
            self.assertEqual(self.http("POST",path,raw=raw)[0],400)
        self.assertFalse((self.dir / "auto_renew.json").exists())
        self.assertEqual(self.http("POST",path,{"enabled":False}),(200,{"ok":True,"enabled":False}))

    def test_manual_button_validation_and_lease_error(self):
        import control_api
        path = "/xiaoguang/accounts/renew"
        with patch.object(control_api.xg_account,"account_by_id",return_value={"id":"mine"}), patch.object(
                control_api,"account_cmd",return_value={"ok":False,"error":"renew_backoff","message":"刚续期失败过"}) as cmd:
            for data in ({"account":[]},{"account":"a/b"},{},{"account":"mine","extra":1}):
                self.assertGreaterEqual(self.http("POST",path,data)[0],400)
            cmd.assert_not_called()
            code,out = self.http("POST",path,{"account":"mine"})
            self.assertEqual((code,out["error"]),(409,"renew_backoff"))
            cmd.assert_called_once_with("renew",{"account":"mine"})

    def test_manual_during_cold_launch_never_renews_same_account_twice(self):
        import control_api
        with patch.object(control_api.xg_account,"account_by_id",return_value={"id":"mine"}), patch.object(
                control_api.xg_runtime,"going",return_value={"account":"mine"}), patch.object(
                control_api,"account_cmd") as command:
            code, result = self.http("POST","/xiaoguang/accounts/renew",{"account":"mine"})
            self.assertEqual((code,result["error"]),(409,"renew_in_progress"))
            command.assert_not_called()
            self.assertEqual(self.http("POST","/xiaoguang/accounts/select",{"account":"other"})[0],409)

    def test_remark_receipt_scoped_to_owner_and_no_reupload_after_clear(self):
        import account_login as login, account_preferences as prefs
        fake = Mock(config={"owner_id":"owner-A","url":"test"})
        fake.request.return_value = {"ok":True,"remark":"本机备注"}
        with patch.object(prefs.xg_paths,"CONTROL",self.dir), patch.object(prefs,"known_account",
                return_value={"id":"mine","alias":"原名"}), patch.object(login,"Client",return_value=fake):
            result=login.cmd_remark({"account":"mine","nickname":"本机备注"})
            self.assertTrue(result["ok"])
            fake.request.assert_called_once_with("POST","/v1/accounts/mine/remark",{"remark":"本机备注"})
            scope = prefs.cache_scope(fake.config)
            self.assertEqual(prefs.nickname("mine",scope=scope),"本机备注")
            self.assertEqual(prefs.nickname("mine",scope="other"),"")
            self.assertEqual(prefs.nickname("mine",scope=scope,pending_only=True),"")
            fake.request.return_value={"ok":True,"remark":"别的值"}
            self.assertEqual(login.cmd_remark({"account":"mine","nickname":"新名"})["error"],"invalid_remark_receipt")
            self.assertEqual(prefs.nickname("mine",scope=scope),"本机备注")
