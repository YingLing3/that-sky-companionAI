"""T116：纯本地小游戏意图；无传输、帐号、Actor/RPC 编码或自动判胜。

适配器须先验证真人观测的方向、帧、角色和身份，才能提交本模块的语义事件。
Binding 是本地票据，不是包布局；peer 是观察/配对对象，不代表 OFFER_TARGET。
每个实例只服务一局；reject 旧票据，绝不把过期槽位当新玩家。时间为外部单调秒。
"""
from __future__ import annotations

import math
import os
import random
from dataclasses import dataclass


def _number(v):
    return type(v) in (int, float) and math.isfinite(v)


def _point(p):
    return isinstance(p, (list, tuple)) and len(p) == 3 and all(_number(v) for v in p)


@dataclass(frozen=True)
class Binding:
    room: str
    epoch: int
    own: int
    peer: int
    own_incarnation: str
    peer_incarnation: str
    ticket: str  # unique local round nonce (not a wire ID)

    def __post_init__(self):
        if any(not isinstance(s,str) or not s.strip() for s in
               (self.room,self.own_incarnation,self.peer_incarnation,self.ticket)):
            raise ValueError("missing room/incarnation/ticket")
        if type(self.epoch) is not int or not 0 <= self.epoch <= 255:
            raise ValueError("bad epoch")
        if any(type(v) is not int or not 1 <= v <= 255 for v in (self.own,self.peer)) or self.own == self.peer:
            raise ValueError("invalid slot pair")


@dataclass(frozen=True)
class Intent:
    kind: str
    own: int
    value: object = None


@dataclass(frozen=True)
class Config:
    hz_min: float = 5.
    hz_max: float = 8.
    wait_timeout: float = 30.
    start_grace: float = 10.
    run_timeout: float = 120.
    hide_radius: float = 8.  # local distance ceiling; never a teleport

    def __post_init__(self):
        if not all(_number(v) and v > 0 for v in
                   (self.hz_min,self.hz_max,self.wait_timeout,self.start_grace,self.run_timeout,self.hide_radius)):
            raise ValueError("invalid local limit")
        if not 1 <= self.hz_min <= self.hz_max <= 20:
            raise ValueError("tap rate must be 1..20 Hz")
        if max(self.wait_timeout,self.start_grace,self.run_timeout) > 600 or self.hide_radius > 32:
            raise ValueError("excessive local limit")


class Session:
    def __init__(self, binding: Binding, game: str, role: str, now: float, *,
                 config: Config | None = None, rng=None):
        if not isinstance(binding,Binding) or game not in ("Seek","ArmWrestle") or role not in ("host","join"):
            raise ValueError("invalid game/role/binding")
        if not _number(now):
            raise ValueError("bad time")
        self.binding, self.game, self.role = binding, game, role
        self.cfg = config or Config()
        self.rng = rng if rng is not None else random.Random()
        self.phase, self.reason = "idle", None
        self.last, self.until = now, now + self.cfg.wait_timeout
        self.tap_count, self.next_tap, self.hide_issued = 0, None, False
        if not self.enabled(): self._end("disabled")

    @staticmethod
    def enabled():
        return os.environ.get("CLAUDEWORK_MINIGAME") == "1"

    def _end(self, why):
        self.phase, self.reason, self.next_tap = "ended", why, None
        return ()

    def _valid(self, current, now):
        if self.phase == "ended": return False
        if not self.enabled():
            self._end("disabled"); return False
        if current != self.binding:
            self._end("context_changed"); return False
        if not _number(now) or now < self.last:
            self._end("clock_invalid"); return False
        self.last = now
        if now >= self.until:
            self._end("local_timeout"); return False
        return True

    def _one(self, name, value=None):
        return (Intent(name,self.binding.own,value),)

    def observe(self, current, event_binding, event, now, *, source=None, seconds=None):
        """current 来自当前身份映射；event_binding 来自已归属的观测。两者独立核对。

        user_start/cancel 为本地用户命令；peer_offer 为明确来自绑定 peer 的观察；
        countdown/started/finished 为适配器归一化且已验证的局状态，不猜其线上 sender。
        """
        if not self._valid(current,now) or event_binding != self.binding: return ()
        if event == "cancel":
            self._end("local_abandon"); return self._one("abandon_local")
        if self.phase == "idle":
            local_start = self.role == "host" and event == "user_start" and source is None
            matched_offer = (self.role == "join" and event == "peer_offer"
                             and type(source) is int and source == self.binding.peer)
            if not (local_start or matched_offer): return ()
            self.phase = "waiting"
            self.until = now + self.cfg.wait_timeout
            return self._one("host_request" if local_start else "join_request")
        if event == "finished":
            return self._end("observed_finish")  # Not proof of who won, nor that a local cancellation reached the game.
        if event == "countdown" and self.phase == "waiting":
            if not _number(seconds) or not 0 <= seconds <= 60: return ()
            self.phase, self.until = "countdown", now + seconds + self.cfg.start_grace
        elif event == "started" and self.phase in ("waiting","countdown"):
            self.phase, self.until = "running", now + self.cfg.run_timeout
            if self.game == "ArmWrestle": self.next_tap = now + self._interval()
        return ()

    def _interval(self):
        return 1. / self.rng.uniform(self.cfg.hz_min,self.cfg.hz_max)

    def poll(self, current, now, *, origin=None, walkable_points=()):
        """只产生自己槽位的本地意图。地面点必须由上游寻路已验证；不据人距推断“找到”。"""
        if not self._valid(current,now) or self.phase != "running": return ()
        if self.game == "ArmWrestle":
            if now < self.next_tap: return ()
            self.tap_count += 1
            self.next_tap = now + self._interval()  # 忽略错过的时隙；从不补堆积，只是本地点击，不是网络分数。
            return self._one("tap_local",self.tap_count)
        if self.role == "join" and not self.hide_issued and _point(origin):
            points = [tuple(p) for p in walkable_points if _point(p) and 0.5 <= math.dist(origin,p) <= self.cfg.hide_radius]
            if points:
                self.hide_issued = True
                return self._one("walk_to_hide_point",self.rng.choice(points))
        return ()

