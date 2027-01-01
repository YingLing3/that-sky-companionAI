"""T241: exercise the actual memory endpoints and worker without starting any service."""
import ast
from collections import deque
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import shutil
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

APP = Path(__file__).resolve().parents[1] / "app"
BOT = APP / "bot"
SCRATCH = APP.parent / ".t241" / "mem"


def module(path):
    spec = importlib.util.spec_from_file_location("test_memory_" + path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def functions(path, names, **ns):
    """Isolate real HTTP and companion functions from game/login dependencies."""
    tree = ast.parse(path.read_text("utf-8"))
    body = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in names]
    for n in tree.body:
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) == "LOG_EVENTS":
            body.append(n)
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), ns)
    return NS(**ns)


class MemoryResetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        cls.proc = NS(find_script=Mock(), argv_flag=functions(APP / "xg_proc.py", {"argv_flag"}).argv_flag)
        cls.clock = NS(time=time.time, monotonic=time.monotonic, sleep=None)
        with patch.dict(os.environ, XG_DATA_DIR=str(SCRATCH)):
            cls.paths = module(APP / "xg_paths.py")
        with patch.dict(sys.modules, xg_paths=cls.paths):
            cls.memory = module(BOT / "memory.py")
        cls.http = functions(BOT / "control_api.py",
            {"do_GET", "do_POST", "_retired_resource_route", "_reset_memory", "logs", "tail_jsonl"},
            urlsplit=urlsplit, parse_qs=parse_qs, subprocess=subprocess, Path=Path, json=json,
            secrets=secrets, deque=deque, time=cls.clock, LOCK=threading.Lock(),
            xg_paths=cls.paths, xg_proc=cls.proc, xg_account=NS(active_id=lambda: "test"))

    def setUp(self):
        # Use inherited workspace permissions rather than Windows' owner-only mkdtemp ACL.
        root = (SCRATCH / secrets.token_hex(12)).resolve()
        self.assertEqual(root.parent, SCRATCH.resolve())
        root.mkdir()
        self.addCleanup(shutil.rmtree, root)
        self.paths.DATA = root
        self.paths.CONTROL = root / "control"
        self.paths.LOGS = root / "logs"
        self.paths.LOGS.mkdir()
        self.log = self.paths.LOGS / "companion.jsonl"
        self.file = self.paths.LOGS / "memory.json"
        self.cmd = self.paths.CONTROL / "memory_reset"
        self.ack = self.paths.CONTROL / "memory_reset.result"
        self.old = {"recent": [{"id": "old", "text": "old", "role": "user"}], "summary": "before",
                    "events": ["event"], "people": {"a": {"notes": ["remember"]}}}
        self.paths.write_json(self.file, self.old)
        self.log.write_bytes(b'{"event":"diagnostic"}\n{"event":"heard","msg":"before","ts":"same"}\n')
        self.proc.find_script.return_value = []
        self.clock.sleep = Mock(side_effect=AssertionError("unexpected wait"))
        self.clock.monotonic = time.monotonic

    def post(self, scope):
        raw = json.dumps({"scope": scope}).encode()
        request = NS(path="/xiaoguang/memory/reset", headers={"Content-Length": str(len(raw))},
                     rfile=io.BytesIO(raw), authed=lambda: True, same_origin=lambda: True, reply=lambda *a: a)
        with patch.dict(sys.modules, memory=self.memory):
            return self.http.do_POST(request)

    def visible(self):
        code, body = self.http.do_GET(NS(path="/xiaoguang/logs?limit=80",
                                         authed=lambda: True, reply=lambda *a: a))
        self.assertEqual(code, 200)
        return [r["text"] for r in body["rows"]]

    def online(self):
        self.proc.find_script.return_value = [{"pid": os.getpid(), "argv": ["--account", "test"]}]
        self.ingress = threading.Lock()
        self.bot = NS(lock=threading.Lock(), send_lock=threading.RLock(), response_lock=threading.RLock(),
                      pending={("a", "local"): ["old"]}, _chat_rows=["old"], _chat_scope="old",
                      _chat_generated_at=1)
        worker = functions(BOT / "ai_companion.py", {"watch_memory_reset", "log"},
                           LOG=self.log, os=os, json=json, time=time, bot=self.bot, memory_mod=self.memory,
                           ingress_lock=self.ingress, cancel=NS(wait=Mock(side_effect=[False, True])), print=Mock())
        self.bot.memory = self.memory.Memory(None, worker.log, path=self.file)
        self.clock.sleep = lambda _: worker.watch_memory_reset()

    def test_offline_chat_preserves_notes_and_other_files_even_with_partial_last_record(self):
        self.old["other_setting"] = 3
        self.paths.write_json(self.file, self.old)
        self.log.write_bytes(self.log.read_bytes() + b'{"partial":')
        before = self.log.read_bytes()
        self.assertEqual(self.visible(), ["before"])
        self.assertEqual(self.post("chat")[0], 200)
        self.assertEqual(self.paths.read_json(self.file), dict(self.old, summary="", recent=[], events=[]))
        self.assertTrue(self.log.read_bytes().startswith(before))
        self.assertFalse(self.cmd.exists())
        self.assertEqual(self.visible(), [])
        self.assertEqual(self.visible(), [])
        with self.log.open("ab") as f:
            f.write(b'{"event":"said","msg":"after","ts":"same"}\n')
        self.assertEqual(self.visible(), ["after"])
        self.assertEqual(self.post("all")[0], 200)
        self.assertEqual(self.paths.read_json(self.file)["people"], {})
        self.assertEqual(self.visible(), [])

    def test_new_log_file_and_boundary_older_than_tail(self):
        self.assertEqual(self.post("chat")[0], 200)
        with self.log.open("ab") as f:
            f.write(b'{"event":"internal"}\n' * 520 + b'{"event":"heard","msg":"new"}\n')
        self.assertEqual(self.visible(), ["new"])
        self.log.rename(self.log.with_suffix(".old"))
        self.log.write_bytes(b'{"event":"said","msg":"rotated"}\n')
        self.assertEqual(self.visible(), ["rotated"])

    def test_invalid_or_unreadable_is_not_destructive(self):
        self.assertEqual(self.post("unknown")[0], 400)
        self.file.write_bytes(b'{')
        self.assertEqual(self.post("chat")[0], 400)
        self.assertEqual(self.file.read_bytes(), b'{')
        self.assertEqual(self.visible(), ["before"])

    def test_online_chat_requires_successful_ack_and_invalidates_live_context(self):
        self.online()
        with self.log.open("ab") as f:
            f.write(b'{"interrupted":')
        self.paths.write_json(self.ack, {"ok": True, "request_id": "stale", "scope": "chat"})
        self.bot.memory.pending_notes["a"] = 4
        self.assertEqual(self.post("chat")[0], 200)
        self.assertEqual(self.visible(), [])
        self.assertFalse(self.cmd.exists())
        self.assertNotEqual(self.paths.read_json(self.ack)["request_id"], "stale")
        self.assertEqual(self.bot.memory.generation, 1)
        self.assertEqual(self.bot.memory.data, dict(self.old, recent=[], events=[], summary=""))
        self.assertEqual(self.paths.read_json(self.file), self.bot.memory.data)
        self.assertFalse(self.bot.pending or self.bot._chat_rows or self.bot.memory.pending_notes)
        self.assertIsNone(self.bot._chat_scope)
        self.assertIsNone(self.bot._chat_generated_at)
        self.assertEqual(self.bot.memory.history(), [])

    def test_online_all(self):
        self.online()
        self.assertEqual(self.post("all")[0], 200)
        self.assertEqual(self.paths.read_json(self.file), dict(recent=[], summary="", events=[], people={}))
        self.assertEqual(self.bot.memory.data["people"], {})
        self.assertEqual(self.visible(), [])

    def test_write_failure_keeps_rows_and_reports_error(self):
        self.online()
        with patch.object(self.bot.memory, "save", return_value=False):
            status, result = self.post("all")
        self.assertEqual(status, 500)
        self.assertFalse(result["ok"])
        self.assertEqual(self.bot.memory.data, self.old)
        self.assertEqual(self.bot.memory.generation, 0)
        self.assertTrue(self.bot._chat_rows)
        self.assertEqual(self.visible(), ["before"])

    def test_busy_consumer_or_stale_ack_is_not_success(self):
        self.online()
        self.clock.monotonic = Mock(side_effect=[0, 0, 9])
        self.paths.write_json(self.ack, {"scope": "all", "ok": True, "request_id": "old"})
        with self.ingress:
            status, result = self.post("all")
        self.assertEqual((status, result["error"]), (504, "memory_reset_timeout"))
        self.assertFalse(self.cmd.exists())
        self.assertEqual(self.bot.memory.data, self.old)
        self.assertEqual(self.visible(), ["before"])

    def test_worker_rejects_expired_or_other_process_requests(self):
        self.online()
        for pid, expires in ((os.getpid(), time.time() - 60), (0, time.time() + 60)):
            self.paths.write_json(self.cmd, {"scope": "all", "pid": pid, "request_id": "old",
                                             "expires": expires})
            self.memory.consume_reset(self.bot, self.ingress)
            self.assertFalse(self.ack.exists())
            self.assertEqual(self.bot.memory.data, self.old)

    def test_ack_covers_the_log_boundary_not_only_the_model(self):
        self.online()
        with patch.object(self.memory, "_record_reset", side_effect=OSError("disk full")):
            status, result = self.post("chat")
        self.assertEqual((status, result["ok"]), (500, False))
        self.assertFalse(self.bot.pending or self.bot._chat_rows)
        self.assertEqual(self.visible(), ["before"])

    def test_process_selection(self):
        self.proc.find_script.return_value = [{"pid": 1, "argv": ["--account", "other"]}]
        self.assertEqual(self.post("all")[0], 409)
        self.assertEqual(self.paths.read_json(self.file), self.old)
        self.proc.find_script.return_value = [{"pid": 2, "argv": ["--list-models"]}]
        self.assertEqual(self.post("chat")[0], 200)
        self.proc.find_script.assert_called_with("bot/ai_companion.py", within=self.paths.APP)


if __name__ == "__main__":
    unittest.main()
