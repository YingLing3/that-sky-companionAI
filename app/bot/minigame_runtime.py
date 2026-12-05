"""T116: single-room, own-Actor minigame controller. No network on import.
Transport, time, local owner identity, and locomotion are adapters. Only a peer
whose UUID is the configured owner can start or join with this implementation.
"""
from __future__ import annotations
import math
import os
import random
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
import anim_pose as ap
import minigame_speed
import minigame_wire as wire
from minigame_session import Binding, Config, Session

KINDS={"Seek":1,"ArmWrestle":2}
NAMES={v:k for k,v in KINDS.items()}
ARM_WARMUP=9.75  # 2109, first host rollover ~9.6–10.2s after phase=3
WAIT={"Seek":"SeekEmote_1Enter","ArmWrestle":"ArmWrestleEmote_1Enter"}
A1="ArmWrestleGame_1Enter"
A2="ArmWrestleGame_2Enter"
ALIGN_CLEAR=""   # measured generation with literal KEY=0, not a hashed animation
WIN="ArmWrestleGame_Exit"
LOSE="ArmWrestleGameLose1"
PRO,CON="ArmWrestleGamePros","ArmWrestleGameCons"
POINT="PointEmote_2Enter"

def seek_find_enabled():
    return os.environ.get("CLAUDEWORK_MINIGAME_SEEK_FIND","1")=="1"

def _xz(a,b):
    return math.hypot(a[0]-b[0],a[2]-b[2])

def _xyz(v):
    return isinstance(v,(tuple,list)) and len(v)==3 and all(isinstance(a,(int,float)) and math.isfinite(a) for a in v)

class SeekPatrol:
    """Local gameplay policy; the cone and the ground corridor are not native client hit tests.
    Only the coarse search hint guides waypoints; a fresh hider observation can confirm a sighting.
    Geometry/route planning runs in service(), not under the outgoing frame scheduler.
    """
    def __init__(self,here,now,rng):
        self.home=tuple(here);self.goal=None;self.route=[];self.visited=[]
        self.n=rng.randint(2,4);self.wait=now+2.1;self.notice=now+rng.uniform(20.,38.)
        self.hint=None;self.hint_until=now;self.scan=0

    @staticmethod
    def in_cone(origin,heading,target):
        if not _xyz(origin) or not _xyz(target) or not isinstance(heading,(float,int)) or not math.isfinite(heading):return False
        dx=target[0]-origin[0];dz=target[2]-origin[2];d=math.hypot(dx,dz)
        if not .04<d<=2. or abs(target[1]-origin[1])>1.25:return False
        h=math.radians(heading)
        return (dx*math.sin(h)+dz*math.cos(h))/d>=.5-1e-9

    @staticmethod
    def visible(wm,origin,heading,target):
        if not SeekPatrol.in_cone(origin,heading,target):return False
        # Recorded WalkMap: same floor, straight DDA corridor, no unsupported
        # gap or blocked corner. It is not a mesh raycast through walls/props.
        if not all(callable(getattr(wm,k,None)) for k in ("ground_at","_nearest_node","_line_visible")):return False
        for pt in (origin,target):
            y=wm.ground_at(pt[0],pt[2],near_y=pt[1])
            if y is None or not math.isfinite(y) or abs(y-pt[1])>.95:return False
        a=wm._nearest_node(origin);b=wm._nearest_node(target)
        return a is not None and b is not None and wm._line_visible(a,b)

    def choose(self,wm,here,peer,now,rng):
        if len(self.visited)<self.n:
            # 2–4 genuinely reached distinct points around the *departure* area.
            for _ in range(4):
                pt=wm.random_target(self.home,2.,5.,rng=rng)
                if _xyz(pt) and _xz(here,pt)>=1.2 and all(_xz(w,pt)>=1.2 for w in self.visited):break
            else:return False
        else:
            # Refresh a noisy region at intervals, NOT a live chase to the exact peer.
            if self.hint is None or now>=self.hint_until:
                a=rng.uniform(-math.pi,math.pi);r=rng.uniform(.8,1.65)
                self.hint=(peer[0]+r*math.sin(a),peer[1],peer[2]+r*math.cos(a))
                self.hint_until=now+rng.uniform(6.,10.)
            hx,hy,hz=self.hint
            dx,dz=hx-here[0],hz-here[2];d=math.hypot(dx,dz)
            length=min(d,rng.uniform(2.0,4.5));u=length/max(d,.01)
            # A sideways offset and short legs rather than a bee-line. Near the
            # region, circle it and look around; never stand exactly on the hider.
            jitter=rng.uniform(-.85,.85)
            if d<1.15:
                a=rng.uniform(-math.pi,math.pi)
                ask=(hx+1.4*math.sin(a),hy,hz+1.4*math.cos(a))
            else:ask=(here[0]+dx*u-dz/d*jitter,here[1]+(hy-here[1])*u,here[2]+dz*u+dx/d*jitter)
            pt=wm.nearest_walkable(ask)
            if not _xyz(pt) or _xz(pt,ask)>1.5 or _xz(here,pt)<.25:return False
        if not _xyz(pt) or _xz(here,pt)>12:return False
        route=wm.path(here,pt,max_nodes=1600)
        if (not route or not all(_xyz(step) for step in route) or
                _xz(here,route[0])>1.4 or abs(here[1]-route[0][1])>1.25 or math.dist(pt,route[-1])>.8):return False
        self.route=[tuple(step) for step in route if math.dist(here,step)>.2]
        self.goal=tuple(pt) if self.route else None
        return bool(self.route)

@dataclass(frozen=True)
class Peer:
    binding: Binding
    engine: object
    own_uuid: str
    uuid: str
    map_id: int
    observed: float
    fields: dict
    anim: dict

def enabled():
    return os.environ.get("CLAUDEWORK_MINIGAME")=="1"

def _same(a,b):
    return (a is not None and b is not None and a.engine is b.engine and
            a.binding==b.binding and a.uuid==b.uuid and a.own_uuid==b.own_uuid)

class RunnerSession(Session):
    enabled = staticmethod(enabled)  # Same explicit opt-in as chat and the app.


class MatchClip(ap.AnimEvent):
    """Role-specific blend; after a confirmed End only the local reaction remains."""
    REACTIONS={WIN:1.60, LOSE:3.15, "CheerEmote_1":1.85, "PoutEmote_1":1.95, POINT:1.9}
    def configure(self,name,mode,hold,state):
        self.name,self.mode,self.hold,self.state=name,mode,hold,state
    def phase(self,now):
        delay=self.REACTIONS.get(self.name)
        return ("idle" if delay is not None and now-self.t0>=delay+.35 else "playing"),0
    def post(self,body,now):
        cur=ap.read(body)
        if "clock" not in cur:return body
        if self.start is None:self.start=cur["clock"]
        age=max(0.,now-self.t0)
        hold=self.hold
        if self.name==ALIGN_CLEAR:
            fade=round(7*min(1.,max(0.,(age-1.2)/.50)))
            pose=(fade,7 if fade else 0,7 if fade else 0)
        elif self.name=="SeekEmote_1Exit":
            code=min(7,max(0,round((age-1.95)*16))) if self.mode==0 else 0
            pose=(code,0,0)
        elif self.name in self.REACTIONS:
            # 2109: Pout/Cheer/Lose/Win have their own recovery, all ultimately 777.
            code=min(7,max(0,round((age-self.REACTIONS[self.name])*25)))
            pose=(code,)*3
            if code==7:hold=0
        else:pose=(0,0,0)
        return self._post_emote(body,gen=self.gen,key=self.key,start=self.start,mode=self.mode,
                                emote_hold=hold,emote_state=self.state,code90=pose[0],code_f48=pose[1],code_f70=pose[2])


class Game:
    """One owner, one match, one local tap counter. No catch-up scoring."""
    def __init__(self, ctl, sender, *, mono=time.monotonic, wall=time.time, rng=None):
        self.c,self.sender,self.mono,self.wall=ctl,sender,mono,wall
        self.lock=threading.RLock()
        self.rng=rng or random.Random()
        self.peer=None
        self.match=None
        self.result=None
        self.owner=None
        self.motion=None
        self.steps=[]
        self.autojoin=False
        self.consumed=None
        self.latest_frame=None
        self.cleanup=None

    def refresh(self):
        path=Path(self.c.path).parent
        owner=os.environ.get("OWNER_UUID")
        if not owner:
            try: owner=(path/"owner_uuid").read_text(encoding="utf8").strip()
            except OSError: owner=None
        try: owner=str(uuid.UUID(owner))
        except (TypeError,ValueError,AttributeError):owner=None
        auto=os.environ.get("CLAUDEWORK_MINIGAME_AUTOJOIN")
        if auto is None:
            # Persistent per-control setting. An explicit environment 0 always wins.
            try:auto=(path/"minigame_autojoin").read_text(encoding="utf8").strip()
            except OSError:auto=None
        auto=auto=="1"
        with self.lock:
            self.owner,self.autojoin=owner,auto
            if not enabled() or (self.match and self.match["peer"].uuid!=owner):
                self._drop("disabled_or_owner_changed",restore=False)

    def actor(self, tracker, slot, identity, version, generation, body, at):
        # Called AFTER the existing authenticated receiver decoded the entire snapshot.
        if not enabled() or identity!=self.owner:return
        with tracker.lock:
            own=tracker._own_social_binding_locked()
            if (own is None or own==slot or tracker.room_generation!=generation or
                    tracker.slots.get(slot)!=identity or tracker._slot_versions.get(slot)!=version or
                    not tracker._social_source_fresh_locked(slot)):return
            engine,mm=tracker._engine,tracker.confirmed_map_id
            b=Binding(str(generation),tracker.epoch,own,slot,
                      str(tracker._slot_versions[own]),str(version),str(generation)+":"+identity)
            own_uuid=tracker.own_uuid
        fields=wire.read_actor(body)
        aa=ap.read(body)
        p=Peer(b,engine,own_uuid,identity,mm,at,fields,
               {k:aa[k] for k in ("ox","oy","oz","yaw1","key","gen","mode","emote_hold")})
        with self.lock:
            if identity!=self.owner or not enabled():return
            self.peer=p
            if fields["game_phase"]!=1:self.consumed=None

    def valid_locked(self,p,now):
        # Caller holds tracker.lock. Re-check even when queuing an already built payload.
        t=self.c.tracker
        return (p is not None and enabled() and p.uuid==self.owner and
                t._engine is p.engine and t.room_generation==int(p.binding.room) and
                t.epoch==p.binding.epoch and t._own_social_binding_locked()==p.binding.own and
                t.slots.get(p.binding.peer)==p.uuid and t.slots.get(p.binding.own)==p.own_uuid and
                str(t._slot_versions.get(p.binding.peer))==p.binding.peer_incarnation and
                str(t._slot_versions.get(p.binding.own))==p.binding.own_incarnation and
                0<=now-p.observed<=5.0)
    def _valid(self,p,now):
        with self.c.tracker.lock:return self.valid_locked(p,now)
    def _send(self,game):
        p=self.peer
        if not game or not self.match or not _same(p,self.match["peer"]):return False
        with self.c.tracker.lock:
            if not self.valid_locked(p,self.mono()):return False
            if game[:4]!=bytes((2,p.binding.epoch,0,p.binding.own)):return False
            # Epoch and UUID continuity alone do not prove continued membership:
            # verify the latest peer Actor still names our live game before every send.
            m=self.match;f=p.fields
            if f["game_kind"]!=KINDS[m["game"]]:return False
            if m["role"]=="host":
                if not m["seen_member"] or f["game_host_ref_wire"]!=p.binding.own:return False
            elif f["game_phase"]!=3 or not m.get("last_fields") or m["last_fields"].get("game_host_ref_wire")!=p.binding.peer:
                return False
            self.sender(game)
            return True

    def _idle(self):
        c=self.c
        return (c.motion is None and c.sitting is None and c.social is None and not c._active_running()
                and c.follow is None and not c.holding and not getattr(c,"_once_action",None)
                and not c.anim_lock.locked() and not getattr(c,"route",None)
                and not getattr(c,"_solo_gate",None) and not getattr(c,"_sit_pending",None)
                and not getattr(c,"_home_sit_pending",None) and not getattr(c,"candle_reply",None)
                and not isinstance(c.event,(ap.ContinuousEmoteEvent,ap.GroundSitEvent))
                and not (isinstance(c.event,ap.AnimEvent) and c.event.phase(self.mono())[0]!="idle"))
    def _reject(self,cmd,reason,retry=False):
        # T116 hotfix：拒绝原因写日志；仅“还在收尾上一个动作”时排队，service() 5 s 内逐帧重试。
        now=self.mono()
        pend=getattr(self,"pending_cmd",None)
        if retry:
            if pend is None or pend[0] is not cmd:
                self.pending_cmd=(cmd,now)
                self.c.log("minigame_pending",action=cmd.get("action"),game=cmd.get("game"),reason=reason)
            return True
        if pend is not None and pend[0] is cmd:self.pending_cmd=None
        self.c.log("minigame_reject",action=cmd.get("action"),game=cmd.get("game"),reason=reason)
        return False
    def command(self,cmd):
        with self.lock:
            now=self.mono()
            if cmd.get("action")=="leave":
                # The Android panel has two separate leave buttons. A request
                # naming a game must not cancel the other active game.
                if "game" in cmd and (self.match is None or cmd["game"]!=self.match["game"]):
                    return False
                self.pending_cmd=None
                self._drop("user_leave");return True
            p=self.peer
            if cmd.get("action") not in ("host","join"):return self._reject(cmd,"bad_action")
            if self.match is not None:return self._reject(cmd,"already_in_match")
            if p is None or not self._valid(p,now):return self._reject(cmd,"owner_not_valid")
            role=cmd["action"]
            game=cmd.get("game")
            if role=="join":
                if p.fields["game_phase"]!=1 or not p.fields["game_open"]:
                    return self._reject(cmd,"owner_not_inviting",retry=True)
                game=game or NAMES.get(p.fields["game_kind"])
                if KINDS.get(game)!=p.fields["game_kind"]:return self._reject(cmd,"game_kind_mismatch")
                if self.consumed==p.binding:return self._reject(cmd,"invite_already_used")
            if game not in KINDS:return self._reject(cmd,"unknown_game")
            if role=="host" and (p.fields["game_phase"] or p.fields["game_host_ref_wire"]):
                return self._reject(cmd,"owner_busy_in_game")
            if math.dist(self.c.position,tuple(p.anim[k] for k in ("ox","oy","oz")))>12:
                return self._reject(cmd,"owner_too_far")
            if not self._idle():return self._reject(cmd,"not_idle",retry=True)
            self.pending_cmd=None
            self.cleanup=None
            # Accepted host/join is the match boundary: sample once, never in a tap,
            # Score handler, refresh, or round transition. Seek has no tap-speed file.
            lo,hi=(minigame_speed.resolve(getattr(self.c,"path",None))
                   if game=="ArmWrestle" else (5.,8.))
            ses=RunnerSession(p.binding,game,role,now,config=Config(hz_min=lo,hz_max=hi,run_timeout=150.),rng=self.rng)
            if not ses.observe(p.binding,p.binding,"user_start" if role=="host" else "peer_offer",now,
                               source=None if role=="host" else p.binding.peer):return False
            self.match=m=dict(id=uuid.uuid4().hex,game=game,role=role,peer=p,session=ses,created=now,
                   state="offer" if role=="host" else "joining",since=now,started=None,round=0,adv=4,
                   clicks=wire.TapWindow(p.binding.own,p.binding.peer,p.binding.epoch,hz_min=lo,hz_max=hi,rng=self.rng),
                   scores={},counts={},applied=0,clip=None,anim=None,last_stamp=None,last_frame=None,
                   prior_event=self.c.event,moved=False,found=False,seen_member=False,terminal=None,reaction=False,published=False)
            if role=="host":self._clip(WAIT[game],8,1,2)
            if role=="join":self.consumed=p.binding
            self.c._set_override(self.c.base)
            return True

    def _clip(self,name,mode,hold,state,fx=0):
        m=self.match;old=m["clip"]
        if old is None or name!=old[0]:
            if m["anim"] is not None:m["last_stamp"]=m["anim"].stamp()
            m["anim"]=None
        m["clip"]=(name,mode,hold,state,fx)
    def _stage(self,phase,now):
        m=self.match
        m["state"],m["since"]=phase,now
        if phase=="hide":
            m["session"].observe(m["peer"].binding,m["peer"].binding,"countdown",now,seconds=21)
        if phase in ("arm","search"):
            m["session"].observe(m["peer"].binding,m["peer"].binding,"started",now)
            m["started"]=now
        if phase=="arm":
            m["clicks"].begin(0,now)
            if m["role"]=="host":self._clip(A1,0,1,2)
            else:self._clip(ALIGN_CLEAR,0,0,0)
        if phase=="search" and m["role"]=="host":
            self._clip("SeekEmote_1Exit",7,1,0)
            m["seek_patrol"]=None

    def _finish(self,outcome):
        m=self.match;p=m["peer"]
        self.result=dict(id=m["id"],at=self.wall(),owner_uuid=p.uuid,own_uuid=p.own_uuid,map_id=p.map_id,
                         game=m["game"],outcome=outcome)
    def _drop(self,reason,restore=True):
        m=self.match
        if m is None:return
        self.match=None
        self.steps=[]
        # Only stop *our* still-current walk; never reset a replacement flight/follow.
        if self.motion is not None and self.motion is self.c.motion:
            self.c.position=self.motion.pos(self.mono())
            if hasattr(self.c,"_terrain_invalidate"):self.c._terrain_invalidate()
            if self.c.motion is self.motion:self.c.motion=None
        self.motion=None
        self.cleanup=None
        if restore and enabled() and self._valid(self.peer,self.mono()) and _same(self.peer,m["peer"]):
            # Two outgoing clean frames precede returning to the ordinary stream.
            m["clean_reason"]=reason
            self.cleanup=(m,2)
            if m["anim"] is not None and self.c.sitting is None and self.c.social is None:
                if m["role"]=="host" and m["state"]=="offer":
                    self.c.event=ap.EmoteExitEvent(ap.anim_key(WAIT[m["game"]].replace("Enter","Exit")),
                                                   m["anim"].stamp(),self.mono())
                elif reason in ("peer_end","host_end") and m["clip"] and m["clip"][0] in MatchClip.REACTIONS:
                    self.c.event=m["anim"]  # same gen/clock; finish Pout or Arm reaction over base
                else:self.c.event=ap.ClearEvent(m["anim"].stamp())
        self.c._set_override(self.c.base)
        self.c.log("minigame_end",game=m["game"],role=m["role"],reason=reason)
    def stop(self,reason):
        with self.lock:
            m=self.match
            if (reason=="other_action" and m and m["published"] and m["anim"] is not None
                    and self.c.event is m["prior_event"] and _same(self.peer,m["peer"])
                    and self._valid(self.peer,self.mono())):
                # Keep the live sender generation monotone before the next
                # ordinary action computes previous/stamp; never carry it across rooms.
                self.c.event=ap.ClearEvent(m["anim"].stamp())
            self._drop(reason,restore=False)
            self.cleanup=None
            if reason in ("switch_map","reset","relocate"):
                self.peer=self.result=self.consumed=None
    def tap_clock(self):
        # Render/snapshot frequency is not a click rate. This worker only counts
        # actual local ticks in running windows; it never changes either Actor or sends.
        while not self.c.stop.is_set():
            with self.lock:
                m=self.match; now=self.mono()
                ticking=bool(m and m["state"]=="arm" and m["round"] in (1,2) and enabled()
                             and _same(self.peer,m["peer"]) and self._valid(self.peer,now))
                if ticking:m["clicks"].poll(now)
            self.c.stop.wait(.015 if ticking else .12)

    def active(self): return self.match is not None or self.cleanup is not None
    def public(self):
        m=self.match
        return ({"game":m["game"],"role":m["role"],"stage":m["state"],"round":m["round"]}
                if m else None)

    def _halt_seek_walk(self):
        motion=self.motion;c=self.c
        if motion is not None and motion is c.motion:
            c.position=tuple(motion.pos(self.mono()))
            if hasattr(c,"_terrain_invalidate"):c._terrain_invalidate()
            if c.motion is motion:c.motion=None
        self.motion=None

    def _search_service(self,m,p,now):
        """Only called with game.lock for the exact active host; do not touch peers."""
        if not seek_find_enabled():
            if m.get("seek_patrol") is not None:self._halt_seek_walk();m["seek_patrol"]=None
            return
        if m.get("found_at") is not None or now>=m["since"]+120:return
        f=p.fields
        if (not m["seen_member"] or not m["published"] or not _same(m["peer"],p)
                or f.get("game_host_ref_wire")!=p.binding.own or f.get("game_kind")!=1
                or f.get("game_phase")!=0 or f.get("hide_ready")!=1
                or not 0<=now-p.observed<=1.5 or (m.get("last_fields") or {}).get("game_phase")!=3):
            self._halt_seek_walk();m["seek_patrol"]=None
            return
        c=self.c;wm=c._walkmap();here=c.position;peer=tuple(p.anim[k] for k in ("ox","oy","oz"))
        if wm is None or not _xyz(here) or not _xyz(peer):
            self._halt_seek_walk();m["seek_patrol"]=None
            return
        patrol=m.get("seek_patrol")
        if patrol is None:patrol=m["seek_patrol"]=SeekPatrol(here,now,self.rng)
        if now<patrol.wait:return
        sample=m.get("seek_own_pose")
        motion=c.motion
        here_now=here if motion is None else motion.pos(now)
        if motion is not None and self.motion is not motion:return
        head_now=getattr(motion,"heading",None) if motion is not None else getattr(c,"heading",None)
        if head_now is None and sample:head_now=sample[2]
        if (len(patrol.visited)>=patrol.n and now>=patrol.notice and sample and 0<=now-sample[0]<=1.5
                and patrol.in_cone(here_now,head_now,peer)
                and patrol.visible(wm,sample[1],sample[2],peer)):
            exchange=wire.SeekFindExchange(epoch=p.binding.epoch,own_slot=p.binding.own,peer_slot=p.binding.peer,role="host")
            msg=exchange.found(host_state=m["last_fields"],peer_state=f)
            if msg is not None:
                try:sent=self._send(msg)
                except (RuntimeError,OSError,ValueError):
                    self._drop("find_transport_error");return   # delivery ambiguous: no retry
                if sent:
                    exchange.confirm_found()
                    m["find_exchange"],m["found_at"]=exchange,now
                    self._halt_seek_walk();self._clip(POINT,0,0,0,fx=1)
                    return
        if c.motion is not None:return
        self.motion=None
        if patrol.goal is not None and not patrol.route:
            if math.dist(here,patrol.goal)<=.9:
                if len(patrol.visited)<patrol.n:patrol.visited.append(patrol.goal)
                # Do not turn to the peer to manufacture a FOV match: randomized
                # look relative to the last *sent* facing, observed again next frame.
                heading=sample[2] if sample else getattr(c,"heading",None)
                if heading is not None:c.heading=(heading+self.rng.choice((-1,1))*self.rng.uniform(24.,72.)+180.)%360.-180.
                patrol.wait=now+self.rng.uniform(1.,3.)
            else:patrol.wait=now+1.
            patrol.goal=None
            return
        if not patrol.route and not patrol.choose(wm,here,peer,now,self.rng):
            patrol.wait=now+1.;return
        pt=patrol.route.pop(0)
        c._minigame_walk_until=time.monotonic()+15.0  # T116 hotfix：见 room_pose guarded
        c.walk_to(pt,"minigame_seek",speed=self.rng.uniform(1.75,2.55))
        self.motion=c.motion
        if self.motion is None:patrol.route.clear();patrol.goal=None;patrol.wait=now+1.

    def _walk(self,hide):
        m=self.match;c=self.c;p=self.peer
        # Walk maps contain verified connected paths; no geometry => stay put.
        if self.motion is not None and self.motion is c.motion:return
        if c.motion is not None:return
        if not self.steps and not m["moved"]:
            if not hide and m["role"]!="join":return
            wm=c._walkmap()
            if wm is None:return
            here=tuple(c.position)
            peer=tuple(p.anim[k] for k in ("ox","oy","oz"))
            if hide:
                dest=wm.random_target(here,3.,6.)
            else:
                # 2109 alignment: 0.87–0.94 horizontal, roughly host-forward;
                # never copy another avatar's height, skeleton, or world position.
                yaw=math.radians(ap.yaw_heading(p.anim["yaw1"]))
                ask=(peer[0]+.90*math.sin(yaw),here[1],peer[2]+.90*math.cos(yaw))
                dest=wm.nearest_walkable(ask)
                if dest and math.hypot(dest[0]-ask[0],dest[2]-ask[2])>.8:return
            route=wm.path(here,dest) if dest and math.dist(dest,here)<=10 else None
            if not route:return
            self.steps=[pt for pt in route if math.dist(here,pt)>.16]
            m["moved"]=True
        if self.steps:
            pt=self.steps.pop(0)
            c._minigame_walk_until=time.monotonic()+15.0  # T116 hotfix：见 room_pose guarded
            c.walk_to(pt,"minigame_hide" if hide else "minigame_arm",face=None if hide else
                      tuple(p.anim[k] for k in ("ox","oy","oz")))
            self.motion=c.motion
        elif m["moved"] and not hide:
            c.heading=ap.heading_to(c.position,tuple(p.anim[k] for k in ("ox","oy","oz")))

    def rpc(self,engine,game):
        if not enabled() or not self.match or not isinstance(game,bytes) or game[:1]!=b"\x02":return
        with self.lock:
            m=self.match;p=self.peer;now=self.mono()
            if not m or not _same(p,m["peer"]) or p.engine is not engine or not self._valid(p,now):return
            b=p.binding;host=b.own if m["role"]=="host" else b.peer
            for e in wire.decode_game(game,epoch=b.epoch,own_slot=b.own,peer_slot=b.peer,host_slot=host):
                if e["src"]!=b.peer:continue
                if e["kind"]=="score" and m["state"]=="arm" and m["role"]=="host":
                    n=e["round"]
                    due=m["started"]+ARM_WARMUP+5.*n
                    # Permit only this boundary, allowing a packet to arrive a
                    # frame ahead of local rollover. No late cross-window scoring.
                    if (p.fields["game_host_ref_wire"]==b.own and p.fields["game_kind"]==2
                            and n==m["applied"] and n in (m["round"],m["round"]-1)
                            and -.45<=now-due<=2.0 and n not in m["scores"]):
                        m["scores"][n]=e["count"]
                if (e["kind"]=="found" and m["state"]=="search" and m["role"]=="join" and e["target"]==b.own
                        and p.fields["game_phase"]==3 and p.fields["game_kind"]==1
                        and (m.get("last_fields") or {}).get("game_host_ref_wire")==b.peer):
                    m["found"]=True;self._clip("PoutEmote_1",0,0,0)
                if e["kind"]=="end" and m["role"]=="join" and m["seen_member"] and e["game"]==m["game"]:
                    self._finish(m["terminal"] or ("found" if m["found"] else "hidden" if e["game"]=="Seek" and e.get("flag")==0 else "ended"))
                    self._drop("peer_end");return

    def _terminal(self,outcome,now):
        m=self.match
        self._stage("result",now);m["terminal"]=outcome
        if outcome=="lose":self._clip(LOSE,0,int(m["role"]=="host"),0)

    def _step(self,now):
        m=self.match;p=self.peer
        if not m:return
        if not _same(p,m["peer"]) or not self._valid(p,now):
            self._drop("binding_lost",restore=False);return
        if m["session"].phase=="ended" or now-m["created"]>165:
            self._drop("timeout");return
        role=m["role"];game=m["game"];f=p.fields;st=m["state"]
        if self.c.sitting is not None or self.c.social is not None or self.c._active_running():
            self._drop("other_owner");return
        if m["seen_member"]:
            if role=="host" and (f["game_host_ref_wire"]!=p.binding.own or f["game_kind"]!=KINDS[game]):
                self._drop("peer_left_game");return
            if role=="join" and ((f["game_phase"] and f["game_kind"]!=KINDS[game]) or
                    (f["game_phase"]==1 and st not in ("offer","joining"))):
                self._drop("peer_replaced_game");return
        if st in ("offer","joining"):
            if now-m["created"]>25:self._drop("no_join");return
            member=(f["game_host_ref_wire"]==p.binding.own and f["game_kind"]==KINDS[game]) if role=="host" else (
                    f["game_phase"] in (2,3) and f["game_kind"]==KINDS[game])
            if not m["published"] or not member or (role=="join" and m["last_fields"].get("game_host_ref_wire")!=p.binding.peer):return
            m["seen_member"]=True
            # Both recorded host clips advanced two generations on lobby commit;
            # Seek 639.843 still names the wait as h_key. No intermediate sender/key is inferred.
            if role=="host":m["commit_extra_gen"]=True
            self._stage("hide" if game=="Seek" else "arm",now)
            if game=="Seek" and role=="host":
                # Same named clip restarts when the lobby commits.
                old=m["anim"]; m["last_stamp"]=old.stamp() if old else None; m["anim"]=None
                self._clip(WAIT[game],7,1,2)
        st=m["state"];age=now-m["since"]
        if st=="hide" and role=="host" and age>=1.:self._clip(WAIT[game],7,1,0)
        if st=="hide" and ((role=="host" and age>=21) or (role=="join" and f["game_phase"]==3)):
            self._stage("search",now)
        elif st=="search":
            if role=="host" and m.get("found_at") is not None:
                # 2109: Found broadcast -> own Point actor (FX=1) -> End ~0.48s later.
                # Wait for an emitted Point frame. No stale/departed member or retry.
                point=m.get("point_at")
                if now-m["found_at"]>6:self._drop("find_unconfirmed");return
                if (point is not None and f.get("hide_ready")==0 and p.observed>=m["found_at"]
                        and 0<=now-p.observed<=1.5 and now>=max(point+.16,m["found_at"]+.45)):
                    msg=m["find_exchange"].end(host_state=m["last_fields"],peer_state=f,point_published=True)
                    try:sent=self._send(msg) if msg else False
                    except (RuntimeError,OSError,ValueError):sent=False
                    if sent:self._finish("win")
                    self._drop("host_end" if sent else "find_end_unconfirmed");return
                return
            if role=="host" and age>=2.1:self._clip("SeekEmote_1Exit",0,0,0)
            # Time-out also covers disabled, unsampled terrain, high or unseen hiders.
            if role=="host" and age>=120:
                # Bound peer explicitly joined *this* match before countdown; no
                # one was tagged. Only a confirmed active hider can win on time.
                packet=wire.seek_timeout_game(epoch=p.binding.epoch,own_slot=p.binding.own,
                        peer_slot=p.binding.peer,role="host",host_state=m.get("last_fields") or {},
                        peer_state=f,deadline=m["since"]+120.,now=now) if m["seen_member"] else None
                sent=self._send(packet) if packet else False
                self._finish("lose" if sent else "ended")
                self._drop("seek_timeout_confirmed" if sent else "seek_timeout_local");return
        elif st=="arm":
            run=now-m["started"];n=m["round"];w=m["clicks"]
            if role=="join" and age>=2.25 and m["clip"] and m["clip"][0]==ALIGN_CLEAR:self._clip(A2,0,0,0)
            if role=="host" and age>=1 and m["clip"] and m["clip"][0]==A1:self._clip(A1,0,1,0)
            if n in (1,2):w.poll(now)
            # Guest keys rounds to published host round, not to a private wall clock.
            due=run >= ARM_WARMUP+5*n if role=="host" else f["wrestle_round_u8"]==n+1
            if n<3 and due:
                if role=="host":
                    w.close(now,role="host")
                    m["counts"][n]=w.count
                else:
                    packet=w.close_game(now,role="join")
                    if packet is None or not self._send(packet):return
                m["round"]+=1
                if m["round"]<3:w.begin(m["round"],now)
            if role=="host":
                while m["applied"] in m["counts"] and m["applied"] in m["scores"]:
                    i=m["applied"];before=m["adv"]
                    m["adv"]=wire.advantage_after(before,m["counts"][i],m["scores"][i]);m["applied"]+=1
                    if m["applied"]==3 and m["adv"]!=4:
                        self._terminal("win" if m["adv"]>4 else "lose",now);break
                    if before!=m["adv"] and m["adv"]!=4:self._clip(PRO if m["adv"]>4 else CON,0,1,0)
            else:
                adv=f["wrestle_advantage_wire"]
                if f["game_phase"]==4 and adv!=4:
                    self._terminal("win" if adv<4 else "lose",now)
                elif m["round"]>=1 and adv!=m["adv"] and adv!=4:
                    self._clip(PRO if adv<4 else CON,0,0,0)
                m["adv"]=adv
            if run>35 and m["state"]=="arm":
                self._finish("ended");self._drop("no_confirmed_decision");return
        elif st=="result":
            if m["terminal"]=="win" and 1.<=age<3:self._clip(WIN,0,int(role=="host"),0)
            if m["terminal"]=="win" and age>=3 and not m["reaction"]:
                self._clip("CheerEmote_1",0,0,0);m["reaction"]=True
            if role=="host" and age>=4.8:
                body=wire.arm_end_game(epoch=p.binding.epoch,own_slot=p.binding.own,peer_slot=p.binding.peer,
                                       role=role,completed_rounds=m["scores"])
                if self._send(body):self._finish(m["terminal"])
                self._drop("host_end");return
            if age>12:self._drop("no_peer_end");return
        if role=="join" and m["seen_member"] and f["game_phase"]==0 and not m.get("clear_since"):
            m["clear_since"]=now
        if m.get("clear_since") is not None and now-m["clear_since"]>1.5:
            self._drop("peer_cleared");return

    def service(self):
        # Poller only: resolve config and route on its own thread, never an Actor parser callback.
        with self.lock:
            pend=getattr(self,"pending_cmd",None)
            if pend is not None and not self.match:
                if self.mono()-pend[1]>5.0:
                    self.pending_cmd=None
                    self.c.log("minigame_reject",action=pend[0].get("action"),game=pend[0].get("game"),reason="pending_timeout")
                else:
                    self.command(pend[0])
            if not self.match and self.autojoin and enabled() and self.peer:
                self.command({"action":"join"})
            m=self.match
            if not m:return
            if not _same(self.peer,m["peer"]) or not self._valid(self.peer,self.mono()):
                self._drop("stale_peer",restore=False);return
            if m["role"]=="join" and (m["state"]=="hide" or m["state"] in ("joining","arm") and m["game"]=="ArmWrestle"):
                self._walk(m["game"]=="Seek")
            elif m["role"]=="host" and m["game"]=="Seek" and m["state"]=="search":
                self._search_service(m,self.peer,self.mono())

    def render(self,body,now):
        with self.lock:
            if not self.active():return body
            now=max(now,self.mono())
            self._step(now)
            if self.cleanup and not self.match:
                m,n=self.cleanup;p=self.peer
                if not enabled() or not _same(p,m["peer"]) or not self._valid(p,now):
                    self.cleanup=None;return body
                self.cleanup=(m,n-1) if n>1 else None
                values=dict(game_kind=0,game_host_ref_wire=0,game_open=0,game_phase=0,
                            interaction_pulse=0,hide_ready=0,countdown_wire=0)
                # End-frame stale round/advantage observed on wire, not a new score.
                if m["game"]=="ArmWrestle":
                    values.update(wrestle_round_u8=m["round"],wrestle_advantage_wire=m["adv"] if m["role"]=="host" else 4,
                                  wrestle_flag_252=int(m["role"]=="join" and m["round"]==3 and m["clean_reason"]=="peer_end"))
                elif m["role"]=="join" and m["seen_member"] and m["clean_reason"]=="peer_end":
                    values["game_kind"]=1  # observed 52 retained kind alone, NOT a subscription
                elif (m["game"]=="Seek" and m["role"]=="host" and m["clean_reason"]=="host_end"
                      and m["clip"] and m["clip"][0]==POINT and m["anim"] is not None):
                    # At L1787 the host cleared its game but retained its Point generation.
                    # _drop installed that event during this frame, AFTER ctl's normal post.
                    # Reapply it now rather than exposing the old seed on the first tail frame.
                    body=m["anim"].post(body,now)
                return self._patch(body,m,values)
            m=self.match
            if not m:return body
            p=self.peer;st=m["state"];role=m["role"];age=now-m["since"]
            kind=KINDS[m["game"]]
            vals={"game_kind":kind}
            if role=="host":
                phase={"offer":1,"hide":2,"search":3,"arm":3,"result":4}[st]
                timer=(max(0,int(255.5*max(0.,1.05-age/20.))) if st=="hide" else max(0,int(255.5*max(0.,1.-age/120.)))
                        if st=="search" else max(0,int(255.5*max(0.,1.-((m["since"] if st=="result" else now)-m["started"])/508.))) if st in ("arm","result") else 0)
                vals.update(game_phase=phase,game_open=1,game_host_ref_wire=0,countdown_wire=timer,
                            interaction_pulse=int(st in ("hide","arm","result")))
            else:
                # A brief local interaction precedes subscription; host sees host_ref on our Actor.
                early=st=="joining" and age<.65
                vals.update(game_phase=0,game_open=0,game_host_ref_wire=0 if early else p.binding.peer,
                            game_kind=0 if early else kind,
                            interaction_pulse=int(early or (kind==2 and st in ("arm","result"))),
                            hide_ready=int(kind==1 and st=="search" and not m["found"]),
                            hide_value_wire=31 if kind==1 and st=="search" and not m["found"] else 0)
            if kind==2:
                vals["wrestle_round_u8"]=m["round"]
                vals["wrestle_advantage_wire"]=m["adv"] if role=="host" else 4
                vals["wrestle_flag_252"]=int(role=="join" and (st=="arm" and age>=2.25 or st=="result"))
            if m["clip"]:
                current=ap.read(body)
                if "clock" not in current:return body  # no current POSE: wait, never write historical slots
                name,mode,hold,state,fx=m["clip"]
                if m["anim"] is None:
                    prev=m["last_stamp"] or current
                    m["anim"]=MatchClip(ap.anim_key(name) if name else 0,prev,now,fx_selector=fx)
                    if m.pop("commit_extra_gen",False):
                        m["anim"].gen=(m["anim"].gen+1)&0xffffffff
                ev=m["anim"];ev.configure(name,mode,hold,state)
                body=ev.post(body,now)
            body=self._patch(body,m,vals)
            if role=="host" and st=="search" and kind==1:
                # Facing and origin must be those of the published local Actor, not
                # the proposed waypoint or a heading we have only requested to turn to.
                own=ap.read(body)
                m["seek_own_pose"]=(now,tuple(own[k] for k in ("ox","oy","oz")),ap.yaw_heading(own["yaw1"]))
                if (m.get("found_at") is not None and own.get("key")==ap.anim_key(POINT)
                        and own.get("emote_fx")==1 and "point_at" not in m):m["point_at"]=now
            m["last_fields"]=vals
            m["published"]=True
            return body
    @staticmethod
    def _patch(body,m,values):
        b=m["peer"].binding
        allowed=wire.HOST_WRITES if m["role"]=="host" else wire.JOIN_WRITES
        return wire.patch_own_actor(body,own_slot=b.own,actor_slot=b.own,peer_slot=b.peer,role=m["role"],
                                    fields={k:v for k,v in values.items() if k in allowed})
