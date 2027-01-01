"""T241：调用发布版房间与聊天实现；复用离线 Actor、假发送和禁止联网的夹具。"""
import json
from unittest import TestCase
from unittest.mock import Mock, patch

import test_t173_chat as chat
import test_t173_seats as seats


class SeatReceiptTests(TestCase):
    def setUp(self):
        f = self.f = seats.SeatRequestTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.c, self.t = f.c, f.t

    def issue(self):
        c = self.c
        c.path.write_text('{"pose":"sit","near":"owner-fixture"}', encoding="utf-8")
        with patch("friend_warp_runtime.poll"), patch("desktop_actions.poll_voice"):
            c._poll_commands(None)
        return str(c.path.stat().st_mtime_ns)

    def state(self):
        self.c._write_state()
        return json.loads(self.c.path.with_suffix(".state.json").read_bytes())

    def test_request_waits_for_witness_and_release_not_an_inferred_neighbor(self):
        c = self.c
        c.seats = {5547: {"origin": (1., 1., 0.), "yaw": 16}}
        c._sit_failed("no_seat")
        revision = self.issue()
        since = c._sit_pending["since"]
        self.f.observe(5546, 2)
        self.t.seated[2] = 5546
        c._sit_tick(since + 1)
        doc = self.state()
        self.assertEqual(doc["sit_request"], revision)
        self.assertIn("sit_pending", doc)
        self.assertNotIn("sit_failed", doc)
        c.walk_to.assert_not_called()
        self.t.seated.clear()
        c._sit_tick(since + 2)
        c.walk_to.assert_called_once()
        self.assertEqual(c.after_arrive["seat"], 5546)
        self.f.observe(5546, 2)  # 同人同座，只有采样时间变化。
        c._after(c.after_arrive.copy())
        doc = self.state()
        self.assertEqual((doc["sit_request"], doc["sitting"], doc["seat"]), (revision, True, 5546))
        self.assertNotIn("sit_pending", doc)
        self.assertNotIn("sit_failed", doc)
        self.assertIsNone(c._last_sit_failure)

    def test_no_witness_bounded_and_failure_is_not_replayed(self):
        revision = self.issue()
        self.c._sit_tick(self.c._sit_pending["since"] + 2)
        self.f.failure("no_seat", "先坐")
        doc = self.state()
        self.assertEqual(doc["sit_request"], revision)
        self.assertEqual(doc["sit_failed"]["reason"], "no_seat")
        self.f.observe()
        self.c._sit_tick()
        self.c.walk_to.assert_not_called()
        self.f.request()
        self.c.walk_to.assert_called_once()
        self.assertNotIn("sit_failed", self.state())

    def test_wait_does_not_cross_sender_slot_reuse_or_epoch(self):
        self.issue()
        self.t._slot_versions[2] += 1
        self.f.observe()
        self.c._sit_tick()
        self.f.failure("seat_target_missing", "没找到你")
        self.t.seat_book.clear()
        self.c._apply({"pose": "sit", "near": "owner-fixture", "_sit_request": "next"})
        self.t.seat_epoch += 1
        self.f.observe()
        self.c._sit_tick()
        self.f.failure("seat_room_changed", "没找到你")
        self.c.walk_to.assert_not_called()

    def test_witness_slot_reuse_during_walk_still_invalidates_commit(self):
        self.f.observe()
        self.issue()
        self.t._slot_versions[3] += 1
        self.c._after(self.c.after_arrive.copy())
        self.assertIsNone(self.c.sitting)
        self.assertNotIn("sit_pending", self.state())

    def test_repeated_sit_on_bound_prop_never_starts_getup(self):
        c = self.c
        self.f.observe()
        self.f.request()
        c._after(c.after_arrive.copy())
        original = c.event
        c._prop_seat_state = {"phase": "seated", "seat": 5546}
        with patch.object(c, "_prop_seat_exit") as exit_prop:
            new_id = self.issue()
            exit_prop.assert_not_called()
        self.assertIs(c.event, original)
        self.assertEqual(c.sitting, 5546)
        self.assertEqual(self.state()["sit_request"], new_id)

    def test_second_coverage_check_busy_reuses_request_then_commits(self):
        c = self.c
        self.f.observe()
        ok = (True, "clear", None)
        outcomes = [ok, (False, "seat_coverage_backend_busy", None), ok, ok]
        with patch.object(c, "_prop_seat_dynamic_work", return_value=True), \
                patch.object(c, "_prop_seat_interaction_check", side_effect=outcomes):
            self.issue()
            self.assertIsNone(c.sitting)
            self.assertEqual(self.state()["sit_pending"]["seat"], 5546)
            pending = c._prop_seat_pending_commit
            self.assertEqual(pending["home_request"], c._home_sit_pending["request"])
            c._sit_tick(pending["created"] + 1)
        self.assertEqual(c.sitting, 5546)
        self.assertNotIn("sit_pending", self.state())

    def test_busy_deadline_does_not_move_or_commit_unproven_geometry(self):
        self.f.observe()
        c = self.c
        with patch.object(c, "_prop_seat_dynamic_work", return_value=True), \
                patch.object(c, "_prop_seat_interaction_check", side_effect=[
                    (True, "clear", None), (False, "seat_coverage_revision_pending", None)]):
            self.issue()
            c._sit_tick(c._prop_seat_pending_commit["created"] + 20)
        self.f.failure("snapshot_timeout", "加载")
        c.walk_to.assert_not_called()


class SitChatTests(TestCase):
    def setUp(self):
        f = chat.ChatTest()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.bot, self.ai = f.bot, f.ai
        self.bot.send = Mock()

    def test_new_turn_can_retry_at_once_without_model_or_old_watch_block(self):
        bot, ai = self.bot, self.ai
        bot.control, bot._start_sit_watch = Mock(return_value="new"), Mock()
        with patch.object(ai, "_minigame_blocks_action", return_value=False):
            for said in ("坐上去", "请你坐到这把椅子上吧"):
                bot.pending = {("owner", "local"): [said]}
                bot.last_reply, bot.global_last = {}, -10.
                bot._respond_locked("owner", "local")
                if said == "坐上去":
                    ai._pose_state.return_value = {"sit_failed": {"reason": "no_seat", "at": 13}}
                    self.assertEqual(bot._watch_sit_result("owner", "local", 13), "sit_failed")
                    bot._sit_watch_active = {"sender": "owner", "request": "old"}
        self.assertEqual(bot.control.call_count, 2)
        self.assertEqual(bot._start_sit_watch.call_count, 2)
        bot.send.assert_called_once()
        self.assertIn("先坐", bot.send.call_args.args[0])
        bot.llm.chat.assert_not_called()

    def test_repeated_input_writes_once_and_revision_survives_atomic_publish(self):
        bot, ai = self.bot, self.ai
        bot.dry_run = False
        bot.pending = {("owner", "local"): ["坐上去", {"text": "坐上去"}]}
        with patch.object(ai.threading, "Thread") as thread:
            bot._respond_locked("owner", "local")
        self.assertEqual(json.loads(ai.POSE_CONTROL.read_bytes()), {"pose": "sit", "near": "owner"})
        self.assertEqual(bot._sit_watch_active["request"], str(ai.POSE_CONTROL.stat().st_mtime_ns))
        thread.return_value.start.assert_called_once()
        bot.send.assert_not_called()
        bot.llm.chat.assert_not_called()

    def test_previous_075s_failure_and_pending_never_beat_correlated_success(self):
        bot, ai = self.bot, self.ai
        ticket = bot._sit_watch_active = {"sender": "owner", "request": "new"}
        failure = {"reason": "no_seat", "at": 99.8}
        ai._pose_state.side_effect = [
            {"sit_request": "old", "sit_failed": failure},
            {"sit_request": "other", "sit_failed": dict(failure, at=101)},
            {"sit_request": "new", "sit_pending": {"seat": 5546}, "sit_failed": failure},
            {"sit_request": "new", "sitting": True, "seats_here": 0, "sit_failed": failure}]
        with patch.object(ai.time, "sleep"):
            self.assertEqual(bot._watch_sit_result("owner", "local", 100, watch=ticket), "sitting")
        bot.send.assert_called_once()
        self.assertIn("坐好啦", bot.send.call_args.args[0])
        self.assertFalse(bot._sit_watch_active)

    def test_superseded_watch_cannot_send_or_clear_newer(self):
        new = self.bot._sit_watch_active = {"request": "b"}
        self.assertEqual(self.bot._watch_sit_result("owner", "local", 0, watch={"request": "a"}), "superseded")
        self.bot.send.assert_not_called()
        self.assertIs(self.bot._sit_watch_active, new)

    def test_seated_overrides_old_failure_and_zero_free_model_text(self):
        bot, ai = self.bot, self.ai
        doc = {"pose": "sit", "sitting": True, "seat": 5546, "seats_here": 0,
               "sit_failed": {"reason": "no_seat"}, "sit_pending": True}
        ai._pose_state.return_value = doc
        import test_ai_sync
        prompt = test_ai_sync.load_subset(doc)["situation"](1)
        self.assertIn("入座已确认", prompt)
        self.assertNotRegex(prompt, "no_seat|没认出空椅子|上一次坐下没有成功")
        bot.pass_review = lambda text: text
        for text in ("我找不到座位", "找不到位置呀", "附近的椅子我还认不出", "我没坐上去"):
            result = ai.Companion.send(bot, text)
            self.assertEqual(result["text"], "我已经坐好啦～")
        self.assertEqual(ai.Companion.send(bot, "我没找到那张地图")["text"], "我没找到那张地图")
        bot.pass_review = lambda text: "没找到椅子"
        self.assertEqual(ai.Companion.send(bot, "好的")["status"], "superseded")


class SittingTextGuardTests(TestCase):
    def test_other_people_questions_and_room_remarks_are_not_rewritten(self):
        from seat_feedback import contradicts_sitting
        for text in ("他还没有座位", "这个房间没有位置了", "你还没坐下吗",
                     "旁边椅子都满了", "我没在椅子上", "我没找到那张地图"):
            self.assertFalse(contradicts_sitting(text), text)
        for text in ("我找不到座位", "找不到位置呀", "附近的椅子我还认不出",
                     "我没坐上去", "没找到椅子", "我没坐到椅子上"):
            self.assertTrue(contradicts_sitting(text), text)
