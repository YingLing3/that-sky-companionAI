"""TF23: real desktop chat dispatch and five-rate preference, offline fixtures only."""
import ast
from contextlib import ExitStack
from functools import partial
import importlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
APP, BOT = ROOT / "app", ROOT / "app/bot"


class DesktopChatAndSpeed(unittest.TestCase):
    def setUp(self):
        scope = ExitStack()
        self.addCleanup(scope.close)
        ctx = scope.enter_context
        self.data = Path(ctx(tempfile.TemporaryDirectory(prefix="t116-chat-", dir=ROOT / "tests")))
        # The chat module sets QFLY_* and adjusts sys.path at import time. Restore
        # both and its module cache when done; never initialize Companion or SkyClient.
        ctx(patch.dict(os.environ, XG_DATA_DIR=str(self.data), OWNER_UUID="owner",
                       CLAUDEWORK_MINIGAME="1", CLAUDEWORK_GROUND_SIT="1"))
        ctx(patch.dict(sys.modules))
        ctx(patch.object(sys, "path", [str(BOT), str(APP), str(APP / "src"),
                                        str(APP / "escort-v31-server"), *sys.path]))
        for name in ("ai_companion", "motion_catalog", "t116_catalog", "minigame_speed", "minigame_chat"):
            sys.modules.pop(name, None)
        paths = importlib.import_module("xg_paths")
        ctx(patch.object(paths, "DATA", self.data))
        ctx(patch.object(paths, "name_table", side_effect=lambda filename: self.data / filename))
        self.ai = importlib.import_module("ai_companion")
        self.speed = importlib.import_module("minigame_speed")
        self.cat = self.ai.motion_catalog
        self.chat = self.ai.minigame_chat
        self.pose = self.ai.POSE_CONTROL
        self.assertEqual(self.pose, self.data / "control/pose.json")
        self.assertEqual(Path(self.ai.__file__).resolve(), BOT / "ai_companion.py")
        ctx(patch.object(self.ai, "log"))
        ctx(patch.object(self.ai.travel_chat_v25, "capture_ingress", return_value=None))
        # Both Wallow's old data-pack name and its original animation are kept in
        # this minimal catalog, so the real runtime merge must separate it from lying.
        self.catalog = self.data / "catalog.json"
        self.catalog.write_text(json.dumps({"stances": {}, "emotes": {"躺平": {
            "en": "Wallow", "default": "1", "levels": {"1": ["Wallow_1"]},
            "seconds": {"1": 2}, "aliases": []}}}, ensure_ascii=False), encoding="utf-8")
        bot = self.bot = SimpleNamespace(
            dry_run=False, account={"user_uuid": "bot"}, client=SimpleNamespace(), map_id=1,
            name_of=lambda sender: "tester", memory=Mock(), approvals=False,
            can_see=lambda sender, ch: True, send=Mock(), _start_sit_watch=Mock(),
            _remember_chat_context=Mock())
        for name in ("on_chat", "emote", "move", "control"):
            setattr(bot, name, partial(getattr(self.ai.Companion, name), bot))

    def test_slash_sit_levels_and_recline_reach_pose_file(self):
        for msg, lv in (("/坐姿1", 1), ("/坐姿2", 2), ("/坐姿3", 3), ("/躺平", 3)):
            with self.subTest(message=msg):
                self.pose.unlink(missing_ok=True)
                self.bot.on_chat("owner", msg, "local")
                self.assertEqual(json.loads(self.pose.read_bytes()), {"pose": "ground_sit", "ui_level": lv})

    def test_wallow_is_an_animation_and_sit_down_still_requests_a_seat(self):
        self.bot.emote("打滚", "owner")
        roll = json.loads(self.pose.read_bytes())
        self.assertEqual((roll["pose"], roll["name"]), ("anim", "Wallow_1"))
        self.assertIsNone(self.cat.resolve_emote("坐下"))
        self.bot.emote("坐下", "owner")
        self.assertEqual(json.loads(self.pose.read_bytes()), {"pose": "sit", "near": "owner"})
        self.bot._start_sit_watch.assert_called_once_with("owner", "local")

    def test_rate_range_for_every_saved_menu_level_and_top_label(self):
        expected = [(1, 2), (2, 4), (4, 6), (5, 8), (15, 20)]
        for level, rate in enumerate(expected, 1):
            with self.subTest(level=level):
                view = self.speed.save_setting(self.pose, {"level": level})
                self.assertEqual((view["hz_min"], view["hz_max"]), rate)
                self.assertEqual(self.speed.resolve(self.pose), rate)
                self.assertEqual(self.speed.read_setting(self.pose), {"level": level})
        page = (BOT / "special_actions.html").read_text(encoding="utf-8")
        names = ast.literal_eval(re.search(r"const\s+names\s*=\s*(\[[^\]]+\])", page).group(1))
        self.assertEqual(names[5], "很快")

    def test_owner_max_phrase_stores_next_match_not_a_fake_game_action(self):
        self.speed.save_setting(self.pose, {"level": 1})
        self.bot.on_chat("visitor", "/掰手腕用尽全力", "local")
        self.assertEqual(self.speed.read_setting(self.pose), {"level": 1})
        self.bot.on_chat("owner", "/掰手腕用尽全力", "local")
        self.assertEqual(self.speed.read_setting(self.pose), {"level": 5})
        self.assertEqual(self.speed.resolve(self.pose), (15, 20))
        self.assertIn("下一局", self.bot.send.call_args.args[0])
        self.assertFalse(self.pose.exists())
        self.assertIsNone(self.chat.speed_intent("快一点"))
        self.assertIsNone(self.chat.speed_intent("很快"))

    def test_invalid_speed_never_replaces_previous_file(self):
        self.speed.save_setting(self.pose, {"level": 5})
        path = self.pose.with_name("minigame_speed.json")
        before = path.read_bytes()
        for bad in ({"level": 0}, {"level": 6}, {"level": True}, {"level": "3"},
                    {"level": 2, "hz": 8}, {"hz": 20.01}, {"hz": 0}):
            with self.subTest(data=bad):
                with self.assertRaises(ValueError):
                    self.speed.save_setting(self.pose, bad)
                self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.speed.resolve(self.pose), (15, 20))


if __name__ == "__main__":
    unittest.main()
