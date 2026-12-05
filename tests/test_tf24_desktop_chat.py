"""Offline desktop chat: no game/server, no real accounts or review data."""
import ast
import io
import json
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

BOT = Path(__file__).resolve().parents[1] / "app" / "bot"
sys.path.insert(0, str(BOT))
import chat_relay_policy
import chat_local_store
import desktop_chat
import relay_core


class LocalChat24(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.aid = "fixture"
        self.args = (lambda: self.aid, lambda aid: self.root / aid, lambda _: True)

    def api(self, action, payload, **kw):
        return desktop_chat.handle(action, payload, *self.args, **kw)

    def test_bad_requests_never_create_db(self):
        for action, payload in (("history", {"limit": False}), ("send", {"text": "a", "sender": "else"}),
                                ("send", {"text": " "}), ("send", {"text": "a\nb"}), ("status", {"id": "oops"})):
            self.assertEqual(self.api(action, payload)[0], 400)
        self.assertEqual(desktop_chat.handle_get("history", {"limit": ["1","2"]}, *self.args)[0], 400)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_wire_body_rejects_duplicates_and_nonobjects(self):
        for raw in (b'{"text":"a","text":"b"}',b'[]',b'x',b'{}' * 2500):
            with self.assertRaises(ValueError):
                desktop_chat.decode_send(raw, len(raw))

    def test_history_is_bounded_paginated_and_per_account(self):
        db = chat_local_store.ChatStore(self.root / self.aid)
        for i in range(504):
            db.append("other", "伙伴", "local", str(i))
        page = self.api("history", {"limit": 500})[1]
        self.assertEqual(len(page["messages"]), 500)
        self.assertEqual(page["messages"][0]["text"], "4")
        db.append("xiaoguang", "小光", "local", "新的")
        code, extra = desktop_chat.handle_get("history", {"since": [str(page["next_since"])]}, *self.args)
        self.assertEqual(code, 200)
        self.assertEqual([x["text"] for x in extra["messages"]], ["新的"])
        self.aid = "separate"
        self.assertEqual(self.api("history", {})[1]["messages"], [])

    def test_exact_review_fails_closed(self):
        with self.assertRaisesRegex(chat_local_store.ChatError, "moderation_blocked"):
            chat_relay_policy.review_text("加我微信")
        with patch.dict(sys.modules, {"textcheck": types.SimpleNamespace(engine=Mock(side_effect=OSError())),
                                      "owner_title": types.SimpleNamespace(get=lambda: "哥哥")}):
            with self.assertRaisesRegex(chat_local_store.ChatError, "rules_unavailable"):
                chat_relay_policy.review_text("你好")

    def test_relay_single_submission_and_receipt(self):
        db = chat_local_store.ChatStore(self.root / self.aid)
        bot = types.SimpleNamespace(account={"user_uuid":"own"}, client=types.SimpleNamespace(uid="own"),
            dry_run=False, send_lock=threading.Lock(), _chat_room_scope=lambda: (("own", 42, 1, 1), {"own"}, 0),
            _post_game_chat=Mock(return_value=(True,"ok")))
        epoch = [1]
        r = relay_core.ChatRelay(bot, lambda: db, relay_core.active_gate(self.args[0], "fixture", lambda: epoch[0]), Mock())
        self.assertEqual(self.api("send", {"text":"你好"})[1]["error"], "chat_offline")
        r.tick(lambda: True)
        with patch.object(chat_relay_policy,"review_text",side_effect=lambda s:s), patch.object(relay_core,"review_text",side_effect=lambda s:s):
            stream = db.history()["stream"]
            self.assertEqual(self.api("send", {"text":"你好"}, expected="0"*32)[1]["error"], "room_changed")
            code, queued = self.api("send", {"text":" 你好 "}, expected=stream)
            self.assertEqual(code, 202)
            self.assertEqual(self.api("send", {"text":"太快了"})[0], 429)
            r.tick(lambda: True)
            r.tick(lambda: True)
            self.assertEqual(self.api("status", {"id": queued["id"]})[1]["status"], "submitted")
            bot._post_game_chat.assert_called_once_with("你好","local",42,once=True)
            self.assertEqual(db.history()["items"][0]["who"], "owner_relay")
            self.aid = "different"
            r.tick(lambda: True)
            self.assertIsNone(r.scope)

    def test_restart_retires_queued_intent(self):
        db = chat_local_store.ChatStore(self.root / self.aid)
        epoch = [11]
        bot = types.SimpleNamespace(account={"user_uuid":"u"}, client=types.SimpleNamespace(uid="u"),dry_run=False,
            send_lock=threading.Lock(), _chat_room_scope=lambda: (("u",42,1,1),{},0), _post_game_chat=Mock())
        r = relay_core.ChatRelay(bot,lambda: db,lambda:epoch[0],Mock())
        r.tick(lambda:True)
        with patch.object(chat_relay_policy,"review_text",side_effect=lambda s:s):
            rid = db.enqueue("hello")["id"]
        epoch[0] += 1
        r.tick(lambda:True)
        self.assertEqual(db.status(rid)["state"],"failed")
        bot._post_game_chat.assert_not_called()

    def test_actual_handler_cookie_origin_lock_and_bad_payload(self):
        from urllib.parse import parse_qs, urlsplit
        source = (BOT / "control_api.py").read_text(encoding="utf8")
        handler = next(n for n in ast.parse(source).body if isinstance(n,ast.ClassDef) and n.name=="Handler")
        methods = [n for n in handler.body if getattr(n, "name", "") in {"do_POST","do_GET","same_origin"}]
        lock = threading.Lock()
        env = {"urlsplit":urlsplit, "parse_qs":parse_qs, "json":json, "LOCK":lock,
               "_retired_resource_route":lambda path: False,
               "xg_account":types.SimpleNamespace(active_id=self.args[0], state_dir=self.args[1])}
        exec(compile(ast.Module(body=methods, type_ignores=[]),"<local-handler>", "exec"),env)
        def call(method, path, auth, origin, raw=b'{"text":" "}'):
            fake = types.SimpleNamespace(path=path, rfile=io.BytesIO(raw),
                headers={"Host":"localhost", "Origin":origin, "Content-Length":str(len(raw))},
                authed=lambda:auth, reply=lambda code,doc:(code,doc))
            fake.same_origin=lambda:env["same_origin"](fake)
            return env[method](fake)
        for verb, path in (("do_POST","/api/chat/send"),("do_GET","/api/chat/history"),
                           ("do_GET","/api/chat/status?id=bad")):
            self.assertEqual(call(verb,path,False,"http://localhost")[0],403)
            self.assertEqual(call(verb,path,True,"http://unrelated.invalid")[0],403)
        lock.acquire()
        try:
            self.assertEqual(call("do_POST","/api/chat/send",True,"http://localhost")[0],409)
        finally:
            lock.release()
        for data in (b'[]', b'{"text":"x","text":"y"}', b'{"text":"", "account":"else"}'):
            self.assertEqual(call("do_POST","/api/chat/send",True,"http://localhost",data)[0],400)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_control_gate_order(self):
        source = (BOT / "control_api.py").read_text(encoding="utf8")
        methods = next(n for n in ast.parse(source).body if isinstance(n,ast.ClassDef) and n.name=="Handler").body
        post = ast.get_source_segment(source, next(n for n in methods if getattr(n,"name","")=="do_POST"))
        self.assertLess(post.index("not self.authed()"), post.index('if api == "/api/chat/send"'))
        self.assertLess(post.index("not self.same_origin()"), post.index('if api == "/api/chat/send"'))
        self.assertLess(post.index("not LOCK.acquire"), post.index('if api == "/api/chat/send"'))
        get = ast.get_source_segment(source,next(n for n in methods if getattr(n,"name","")=="do_GET"))
        self.assertLess(get.index("not self.authed()"), get.index('"/api/chat/history"'))
        self.assertIn("self.same_origin()",get[get.index('"/api/chat/history"'):get.index("from desktop_chat import handle_get")])

if __name__ == "__main__":
    unittest.main()
