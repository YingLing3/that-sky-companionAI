"""Two in-memory controllers, fixture Actors, fake clock. No transport or worker threads."""
from dataclasses import replace
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
with patch.dict(sys.modules), patch.dict(os.environ), patch.object(sys, "path", [
        str(APP), str(APP / "src"), str(APP / "bot"), *sys.path]):
    import minigame_runtime as rt
    import minigame_speed as speed
    import minigame_wire as wire
    import special_actions as panel

BODY = (ROOT / "tests/fixtures/actor_0168_candle.bin").read_bytes()
GAME = "ArmWrestle"


class ArmRematch(unittest.TestCase):
    def setUp(self):
        flags = patch.dict(os.environ, CLAUDEWORK_MINIGAME="1")
        flags.start()
        self.addCleanup(flags.stop)
        folder = tempfile.TemporaryDirectory(prefix="arm-", dir=ROOT / "tests")
        self.addCleanup(folder.cleanup)
        self.now = 100.
        self.sent, self.logs = [], []
        self.h, self.j = [self.controller(Path(folder.name), own) for own in (3, 4)]
        self.rates(5, 1)

    def controller(self, root, own):
        clock = lambda: self.now
        peer = 7 - own
        slots = {3: "host", 4: "guest"}
        t = NS(lock=threading.RLock(), _engine=object(), room_generation=7, epoch=2, slots=slots,
               _slot_versions={3: 1, 4: 1}, _own_social_binding_locked=lambda: own)
        c = NS(path=root / str(own) / "pose.json", tracker=t, motion=None, sitting=None, social=None,
               event=None, follow=None, holding=False, anim_lock=threading.Lock(),
               _active_running=lambda: False, _set_override=lambda body: None, _walkmap=lambda: None,
               base=BODY, position=(0., 0., 0.), log=lambda event, **kw: self.logs.append((event, kw)))
        game = rt.Game(c, lambda frame: self.relay(game, frame), mono=clock, wall=clock, rng=random.Random(42))
        game.owner = slots[peer]
        binding = rt.Binding("7", 2, own, peer, "1", "1", "local")
        game._remember(rt.Peer(binding, t._engine, slots[own], slots[peer], 1, self.now,
                               wire.read_actor(BODY), dict(ox=0., oy=0., oz=0.)))
        return game

    def other(self, g):
        return self.j if g is self.h else self.h

    def relay(self, g, frame):
        # Only adapt the envelope. Scores and End bodies come from the real opposite role.
        other = self.other(g)
        self.assertEqual(frame[:4], bytes((2, 2, 0, g.peer.binding.own)))
        self.sent.append(wire.HEADER.unpack_from(frame, 4)[0])
        other.rpc(other.peer.engine, frame[:2] + frame[3:4] + frame[3:])

    def render(self, g):
        other = self.other(g)
        body = g.c.event.post(BODY, self.now) if g.c.event else BODY
        fields = wire.read_actor(g.render(body, self.now))
        other._remember(replace(other.peer, observed=self.now, fields=fields))
        return fields

    def issue(self, g, role, expected=True):
        action, payload = ("play", {"name": GAME}) if role == "host" else (role, {"game": GAME})
        queued = panel.queue(g.c.path, action, payload)
        g.c.last_mtime = g.c.path.stat().st_mtime_ns
        self.assertEqual(queued["request_id"], str(g.c.last_mtime))
        cmd = json.loads(g.c.path.read_bytes())
        self.assertEqual(cmd, dict(pose="minigame", game=GAME, action=role))
        self.assertIs(g.command(cmd), expected)
        self.assertEqual(g.notice["request_id"], queued["request_id"])
        return queued["request_id"]

    def rates(self, host, guest):
        for g, level in ((self.h, host), (self.j, guest)):
            before = g.c.path.read_bytes() if g.c.path.exists() else None
            self.assertEqual(panel.save_arm_speed(g.c.path, {"level": level})["applies"], "next_arm_game")
            self.assertEqual(before, g.c.path.read_bytes() if g.c.path.exists() else None)
            g.c.expected = speed.LEVEL_RATES[level - 1]

    def begin(self, first=True):
        if first:
            self.issue(self.h, "host")
        self.assertEqual(self.render(self.h)["game_phase"], 1)
        if first:
            self.issue(self.j, "join")
        else:
            self.j.service()
        for g in (self.h, self.j):
            m = g.match
            self.assertEqual(g.notice["status"], "accepted")
            self.assertEqual((m["adv"], m["round"], m["scores"], m["counts"]), (4, 0, {}, {}))
            for config in (m["session"].cfg, m["clicks"]):
                self.assertEqual((config.hz_min, config.hz_max), g.c.expected)
        self.now += .8
        self.assertEqual(self.render(self.j)["game_host_ref_wire"], 3)
        self.assertEqual(self.render(self.h)["game_phase"], 3)
        self.render(self.j)
        self.sent.clear()

    def compete(self, seconds=20):
        start = self.now
        for i in range(seconds):
            # Drive real taps independently of the coarser test Actor cadence.
            for tick in range(1, 51):
                self.now = start + i + tick * .02
                for g in (self.h, self.j):
                    if g.match["round"] in (1, 2):
                        g.match["clicks"].poll(self.now)
            self.render(self.h)
            self.render(self.j)
            self.render(self.h)
        if seconds == 20:
            self.assertEqual(self.sent, [wire.SCORE] * 3)
            self.assertEqual(self.h.match["state"], "result")
            self.assertEqual(self.h.match["applied"], 3)
            self.assertNotEqual(self.h.match["adv"], 4)
            if {self.h.c.expected, self.j.c.expected} == {(1., 2.), (15., 20.)}:
                self.assertIn(self.h.match["adv"], (0, 8))  # real +/-2 steps

    def finish(self):
        for i in range(5):
            self.now += 1
            self.render(self.h)
            if i < 4:
                self.render(self.j)
        self.assertEqual(self.sent, [wire.SCORE] * 3 + [wire.END])
        self.assertEqual({g.result["outcome"] for g in (self.h, self.j)}, {"win", "lose"})
        self.assertTrue(all(not g.match and g.cleanup for g in (self.h, self.j)))

    def clear(self):
        for g in (self.j, self.h, self.j):
            f = self.render(g)
            self.assertEqual((f["game_phase"], f["game_host_ref_wire"], f["game_open"]), (0, 0, 0))
        self.now += 2.4  # allow the published local reaction to settle
        self.h.service()
        self.j.service()

    def test_both_roles_replay_all_five_rates_after_success(self):
        self.begin()
        self.compete()
        self.finish()
        for host, guest in [(1, 5), (5, 2), (2, 4), (4, 1), (3, 5), (5, 3)]:
            with self.subTest(host=host, guest=guest):
                old = [g.result["id"] for g in (self.h, self.j)]
                self.rates(host, guest)
                host_id = self.issue(self.h, "host")
                self.assertEqual(self.h.notice["reason"], "peer_busy_in_game")
                self.issue(self.j, "join")
                self.assertEqual(self.j.notice["reason"], "peer_not_inviting")
                self.h.c.last_mtime += 1
                self.clear()
                self.begin(first=False)
                self.assertEqual(self.h.notice["request_id"], host_id)
                self.compete()
                self.finish()
                self.assertTrue(all(g.result["id"] not in old for g in (self.h, self.j)))
        self.clear()
        self.assertTrue(all(not g.active() and g.pending_cmd is None for g in (self.h, self.j)))

    def test_result_does_not_preempt_and_speed_only_changes_on_accept(self):
        self.begin()
        self.compete()
        previous = self.h.match
        self.rates(1, 5)
        self.issue(self.h, "host")
        self.assertEqual(self.h.notice["reason"], "finishing_match")
        self.assertIs(self.h.match, previous)
        self.assertEqual(previous["clicks"].hz_min, 15.)
        self.finish()
        self.clear()
        self.assertEqual(self.h.match["state"], "offer")
        self.assertEqual(self.h.match["clicks"].hz_min, 1.)

    def test_join_observes_result_without_replaying_a_late_score(self):
        self.begin()
        self.compete(seconds=19)
        guest = self.j
        self.assertEqual(guest.match["round"], 2)
        # Final active rollover was not observed. The stale round in a result
        # Actor must not cause a score attempt outside the scoring phase.
        f = dict(guest.peer.fields, game_phase=4, wrestle_round_u8=3, wrestle_advantage_wire=8)
        for seconds in (1, 4, 4, 4, 1):
            self.now += seconds
            guest._remember(replace(guest.peer, fields=f, observed=self.now))
            self.render(guest)
            if guest.match:
                self.assertEqual(guest.match["state"], "result")
        self.assertEqual(self.sent, [wire.SCORE] * 2)
        self.assertIsNone(guest.match)
        self.assertEqual(self.logs[-1][1]["reason"], "no_peer_end")

    def test_pending_leave_timeout_and_slot_reuse(self):
        self.issue(self.j, "join")
        self.issue(self.j, "leave")
        self.assertIsNone(self.j.pending_cmd)
        self.issue(self.j, "join")
        self.now += 5.01
        self.j.service()
        self.assertEqual(self.j.notice["reason"], "pending_timeout")
        self.render(self.h)
        self.issue(self.j, "join")
        self.j.c.tracker._slot_versions[3] += 1
        self.j.service()
        self.assertEqual(self.j.notice["reason"], "peer_not_valid")
        self.assertIsNone(self.j.pending_cmd)
        self.assertFalse(self.j.active())

    def test_deferred_panel_command_keeps_its_original_request_id(self):
        queued = panel.queue(self.h.c.path, "play", {"name": GAME})
        self.h.c.last_mtime = self.h.c.path.stat().st_mtime_ns + 77
        cmd = json.loads(self.h.c.path.read_bytes())
        cmd["_panel_request"] = queued["request_id"]
        self.assertTrue(self.h.command(cmd))
        self.assertEqual(self.h.notice["request_id"], queued["request_id"])
        self.assertEqual(self.h.notice["status"], "accepted")

    def test_old_retry_cannot_overwrite_newer_rejection(self):
        self.issue(self.j, "join")
        self.j.c.last_mtime += 1
        self.assertFalse(self.j.command(panel.command("leave", {"game": "Seek"})))
        self.j.service()
        self.assertEqual(self.j.notice["request_id"], str(self.j.c.last_mtime))
        self.assertEqual(self.j.notice["reason"], "no_matching_game")

    def test_foreign_busy_actor_not_queued_or_published(self):
        f = dict(self.h.peer.fields, game_kind=2, game_host_ref_wire=6)
        self.h._remember(replace(self.h.peer, fields=f))
        self.issue(self.h, "host", expected=False)
        self.assertIsNone(self.h.pending_cmd)
        self.assertFalse(self.h.active())
        self.assertEqual(self.h.notice["status"], "rejected")
        state = self.h.c.path.with_name("state.json")
        state.write_text(json.dumps(dict(owner_uuid="private", minigame_notice=dict(
            self.h.notice, room="private", message="private"))), encoding="utf-8")
        result = panel.read_action_status(state)
        self.assertEqual(result["notice"]["reason"], "peer_busy_in_game")
        self.assertNotIn("private", str(result))
