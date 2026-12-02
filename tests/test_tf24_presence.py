"""No credential/bootstrap imports: exercise the real isolated functions with local doubles."""
import argparse
import ast
import importlib.util
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

BOT = Path(__file__).resolve().parents[1] / "app/bot"
SOURCE = BOT / "ai_companion.py"
def load_source(names, **bindings):
    body = [n for n in ast.parse(SOURCE.read_text("utf-8")).body if getattr(n, "name", None) in names]
    exec(compile(ast.Module(body=body, type_ignores=[]), str(SOURCE), "exec"), bindings)
    return bindings


class NoModelTests(unittest.TestCase):
    def test_start_proceeds_to_account_heartbeat_and_ws_runtime(self):
        llm = NS(configured=False)
        client, lock, run_chat = Mock(), Mock(), Mock()
        client.session.return_value = {"user_uuid": "offline-fixture"}
        lock.acquire.return_value = True
        heartbeat = Mock()
        ns = load_source({"main"}, argparse=argparse, threading=threading,
                         load_secrets=Mock(), LLM=lambda: llm, ROOT=Path("."), log=Mock(),
                         chat_runtime=NS(ChatInstanceLock=lambda *_: lock), _run_chat=run_chat)
        with patch.dict(sys.modules, xg_auth_client=NS(Client=lambda: client, heartbeat=heartbeat)), \
             patch.object(sys, "argv", ["chat", "--map", "1", "--account", "one"]):
            ns["main"]()
        run_chat.assert_called_once()
        self.assertIs(run_chat.call_args.args[1], llm)
        self.assertTrue(run_chat.call_args.args[3].is_set())
        heartbeat.assert_called_once()
        self.assertFalse(heartbeat.call_args.kwargs["refresh_session"])
        lock.release.assert_called_once()

    def test_no_model_observes_friend_event_over_mock_ws(self):
        log, bot, cancel, ws, relay = Mock(), Mock(), Mock(), Mock(), Mock()
        bot.names = {}
        cancel.is_set.return_value = False
        cancel.wait.return_value = True
        def create_ws(**kw):
            ws.connect.side_effect = lambda: (kw["on_event"]({"type":"online","friend_id":"fixture"}), True)[1]
            return ws
        fake_account = NS(active_id=lambda:"one", state_dir=lambda _:Path("."))
        ns = load_source({"_run_chat"}, Companion=lambda *a, **kw:bot, log=log, OWNER="fixture",
                         threading=Mock(), ChatRelay=lambda *a:relay, active_gate=Mock(),
                         cn_user_agent=Mock(), chat_presence=Mock(), load_account=lambda _: {},
                         ChatWs=create_ws)
        with patch.dict(sys.modules, xg_account=fake_account, xg_proc=Mock(), xg_runtime=Mock(),
                        qfsky=NS(fp=Mock())):
            ns["_run_chat"](NS(account="one", map=1, dry_run=False),
                            NS(configured=False, model=""), {}, cancel)
        bot.refresh_names.assert_called_once()
        ws.connect.assert_called_once()
        ws.close.assert_called_once()
        self.assertIn("friend_online", [c.args[0] for c in log.call_args_list])
        names = [c.kwargs.get("name") for c in ns["threading"].Thread.call_args_list]
        self.assertIn("offers", names)

    def test_memory_keeps_lines_without_starting_worker_or_model_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sp = importlib.util.spec_from_file_location("tf24_memory", BOT/"memory.py")
            mem = importlib.util.module_from_spec(sp)
            with patch.dict(sys.modules, xg_paths=NS(DATA=root,LOGS=root)):
                sp.loader.exec_module(mem)
            with patch.object(mem.threading,"Thread",side_effect=AssertionError("no worker")):
                store = mem.Memory(None, path=root/"history.json")
            with patch.object(mem, "RECENT_MAX", 1), patch.object(mem, "NOTE_EVERY", 1):
                store.add_line("user","friend","测试好友","one")
                store.add_line("user","friend","测试好友","two")
            self.assertTrue(store.jobs.empty())
            self.assertEqual([r["text"] for r in store.data["recent"]], ["one","two"])

    def test_model_methods_fail_before_provider(self):
        cls = load_source({"LLM"})["LLM"]
        llm = cls.__new__(cls)
        llm.settings = NS(configured=False)
        for method, args in (("chat", ([],)), ("complete", ("hello",)), ("models", ())):
            with self.subTest(method=method), self.assertRaisesRegex(RuntimeError, "^ai_not_configured$"):
                getattr(llm, method)(*args)

    def test_two_model_turns_skip_once_and_local_command_is_still_dispatched(self):
        tree = ast.parse(SOURCE.read_text("utf-8"))
        method = next(n for n in next(x for x in tree.body if getattr(x,"name",None)=="Companion").body
                      if getattr(n,"name",None)=="_respond_locked")
        log = Mock()
        ns = dict(time=time, log=log,
                  travel_chat_v25=NS(route_pending=lambda *_: NS(handled=False, remaining=None)),
                  social_commands=NS(classify=lambda _: None), game_context=NS(query_intent=lambda _: None))
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(SOURCE), "exec"), ns)
        bot = NS(lock=threading.Lock(), pending={}, global_last=0, last_reply={}, llm=NS(configured=False),
                 _llm_skip_logged=False, _local_motion_without_model=Mock(side_effect=[False, False, True]))
        for line in ("问候", "天气", "挥手"):
            bot.pending[("friend","local")] = [line]
            ns["_respond_locked"](bot, "friend", "local")
        log.assert_called_once_with("llm_not_configured_skip")
        self.assertEqual(bot._local_motion_without_model.call_args.args, ("friend","挥手"))
        self.assertIn("friend", bot.last_reply)


class WSStatusTests(unittest.TestCase):
    def test_account_process_freshness_and_disconnect(self):
        spec = importlib.util.spec_from_file_location("tf24_presence", BOT/"chat_presence.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as tmp:
            now = [200.]
            ws = mod.Presence(tmp, 102, lambda: now[0])
            row = {"pid":102, "argv":["--account","a"], "create_time":190}
            check=lambda: mod.connected(tmp, [row], "a", now[0])
            self.assertFalse(check())
            ws.publish(True)
            self.assertTrue(check())
            self.assertFalse(mod.connected(tmp,[row],"b",now[0]))
            self.assertFalse(mod.connected(tmp,[dict(row,create_time=201)],"a",201))
            now[0]+=mod.TTL
            self.assertFalse(check())
            ws.publish(True)
            self.assertTrue(check())
            ws.publish(False)
            self.assertFalse(check())
