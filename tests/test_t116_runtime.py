"""T116 offline controller regressions: no transport, real timers, or game process."""
import os
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


APP = Path(__file__).resolve().parents[1] / "app"
# The runner imports many local helpers; keep import discovery side-effect-free.
with patch.dict(sys.modules), patch.dict(os.environ), patch.object(sys, "path", [
        str(APP), str(APP / "src"), str(APP / "bot"), *sys.path]):
    import anim_pose
    import minigame_runtime as runtime
    import minigame_session as session
    import minigame_wire as wire
    import room_pose


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class FloorController:
    """Only the terrain label conversion is stubbed; the real action guard runs."""
    def __init__(self):
        self.tracker = SimpleNamespace(
            lock=threading.RLock(), _engine=object(), room_generation=1, epoch=2,
            slots={3: "bot", 4: "owner"}, _slot_versions={3: 1, 4: 1},
            _own_social_binding_locked=lambda: 3)
        self.motion = self.sitting = self.social = self.follow = self.event = None
        self.holding = False
        self.base = self.override = self.position = (0., 0., 0.)
        self.logs, self.walks = [], []
        self.anim_lock = threading.Lock()

    def _active_running(self):
        return False

    def _set_override(self, base):
        self.override = base

    def log(self, event, **kw):
        self.logs.append((event, kw))

    def _walkmap(self):
        return SimpleNamespace(random_target=lambda *args: (1., 0., 0.),
                               path=lambda start, end: [start, end])

    class GroundCommit:
        @room_pose._solo_action
        def walk_to(ctl, point, label):
            ctl.walks.append((point, label))
            return True

    def walk_to(self, point, label, **kw):
        self.walks.append((point, label))
        return self.GroundCommit.walk_to(self, point, label="bounded_pilot")


class RuntimeHotfixTests(unittest.TestCase):
    def setUp(self):
        flag = patch.dict(os.environ, {"CLAUDEWORK_MINIGAME": "1"})
        flag.start()
        self.addCleanup(flag.stop)

    def setup_game(self, role):
        ctl = FloorController()
        clock = Clock()
        game = runtime.Game(ctl, self.fail, mono=clock, wall=clock)
        ctl._minigame = game
        game.owner = "owner"
        game.peer = runtime.Peer(
            session.Binding("1", 2, 3, 4, "1", "1", "synthetic"),
            ctl.tracker._engine, "bot", "owner", 1, clock(),
            {"game_phase": int(role == "join"), "game_open": int(role == "join"),
             "game_kind": int(role == "join"), "game_host_ref_wire": 0},
            {"ox": 0., "oy": 0., "oz": 1.})
        return ctl, clock, game

    def test_terrain_remap_keeps_minigame_only_inside_runtime_walk_window(self):
        ctl, clock, game = self.setup_game("join")
        self.assertTrue(game.command({"action": "join", "game": "Seek"}))
        match = game.match
        with patch.object(room_pose.time, "monotonic", clock), patch.object(
                game, "stop", wraps=game.stop) as stop:
            game._walk(hide=True)
            self.assertIsNotNone(match)
            self.assertIs(game.match, match)
            self.assertEqual([label for _, label in ctl.walks], ["minigame_hide", "bounded_pilot"])
            self.assertGreater(ctl._minigame_walk_until, clock())
            clock.t = ctl._minigame_walk_until - .001
            ctl.GroundCommit.walk_to(ctl, (2., 0., 0.), "bounded_pilot")
            stop.assert_not_called()
            clock.t = ctl._minigame_walk_until + .001
            ctl.GroundCommit.walk_to(ctl, (3., 0., 0.), "bounded_pilot")
            stop.assert_called_once_with("other_action")
            self.assertIsNone(game.match)
            self.assertEqual(ctl.logs[-1][0], "minigame_end")

    def test_pending_continuous_action_retries_once_idle_host_and_join(self):
        for role, expected_state in (("host", "offer"), ("join", "joining")):
            with self.subTest(role=role):
                ctl, clock, game = self.setup_game(role)
                ctl.event = anim_pose.ContinuousEmoteEvent(1, 2, {"gen": 0}, clock())
                cmd = {"action": role, "game": "Seek"}
                self.assertIs(game.command(cmd), True)
                clock.t += 1.
                game.service()
                self.assertIsNone(game.match)
                self.assertEqual(ctl.logs, [("minigame_pending", dict(cmd, reason="not_idle"))])
                ctl.event = None
                clock.t += 1.
                game.service()
                self.assertIsNone(game.pending_cmd)
                self.assertEqual((game.match["game"], game.match["role"], game.match["state"]),
                                 ("Seek", role, expected_state))
                self.assertEqual(game.match["session"].phase, "waiting")
                match = game.match
                game.service()
                self.assertIs(game.match, match)

    def test_busy_request_expires_after_five_seconds_and_logs_only_once(self):
        ctl, clock, game = self.setup_game("host")
        ctl.event = anim_pose.ContinuousEmoteEvent(1, 2, {"gen": 0}, clock())
        cmd = {"action": "host", "game": "Seek"}
        self.assertIs(game.command(cmd), True)
        clock.t += 5.
        game.service()
        self.assertIsNotNone(game.pending_cmd)
        self.assertIsNone(game.match)
        clock.t += .001
        ctl.event = None
        game.service()
        game.service()
        self.assertIsNone(game.pending_cmd)
        self.assertIsNone(game.match)
        self.assertEqual(ctl.logs, [("minigame_pending", dict(cmd, reason="not_idle")),
                                    ("minigame_reject", dict(cmd, reason="pending_timeout"))])


class TwentyHzTests(unittest.TestCase):
    def test_session_accepts_20_hz_and_limits_local_taps(self):
        binding = session.Binding("1", 2, 3, 4, "1", "1", "synthetic")
        with patch.dict(os.environ, {"CLAUDEWORK_MINIGAME": "1"}):
            cfg = session.Config(hz_min=20., hz_max=20.)
            s = session.Session(binding, "ArmWrestle", "host", 0., config=cfg)
            self.assertTrue(s.observe(binding, binding, "user_start", 0.))
            s.observe(binding, binding, "started", 0.)
            self.assertFalse(s.poll(binding, .049))
            self.assertEqual(s.poll(binding, .05)[0].kind, "tap_local")
            self.assertFalse(s.poll(binding, .099))
            self.assertEqual(s.poll(binding, .10)[0].value, 2)
        with self.assertRaises(ValueError):
            session.Config(hz_min=20., hz_max=20.001)

    def test_wire_20_hz_accepts_50ms_gap_but_not_49ms(self):
        with self.assertRaises(ValueError):
            wire.TapWindow(3, 4, 2, hz_min=15., hz_max=20.001)
        w = wire.TapWindow(3, 4, 2, hz_min=20., hz_max=20., pause_chance=0)
        self.assertTrue(w.begin(0, 0.))
        w.close(5., role="host")
        self.assertTrue(w.begin(1, 5.))
        self.assertFalse(w.poll(5.049))
        self.assertTrue(w.poll(5.05))
        self.assertFalse(w.tap(5.099))
        self.assertTrue(w.tap(5.10))
        self.assertEqual(w.count, 2)


if __name__ == "__main__":
    unittest.main()
