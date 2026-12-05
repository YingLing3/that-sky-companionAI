"""421629 两人、短实体引用的普通社交小游戏。纯函数/本地计时；无网络、无凭据。

调用方每次按当前房间代次核对名册、绑定身份、双方 Actor 和局阶段；本模块不
推断 UUID，不把旧房间相同数字当作同一玩家。Actor 写入只针对本地槽位的
原始底板；拒绝未白名单字段。广播接收与本端提交使用不同的信封格式。
"""
import math
import random
import struct

import anim_pose
from qfsky.long0167.actor_codec.actor_wire_0167 import inspect_actor_wire
from qfsky.long0167.actor_codec.actor_wire_schema_0167 import PUBLIC_ELF_SHA256

SCORE = 0x5452cf2b
END = 0xf5619cb4
FOUND = 0xc9b4b6d5
HEADER = struct.Struct("<IBH")

# (native BL label, token kind, width in storage units, maximum accepted value)
# advantage_wire is the real 0..8 offset code corresponding to -4..+4.
SPECS = {
    "game_phase": ("0x21de6e8", "raw",1,4),
    "game_kind": ("0x21de700", "bits",2,2),
    "game_host_ref_wire": ("0x21de638", "raw",1,255),
    "game_open": ("0x21de628", "bits",1,1),
    "hide_ready": ("0x21de618", "bits",1,1),
    "interaction_pulse": ("0x21dd830", "bits",1,1),
    "countdown_wire": ("0x21de6d8", "bits",9,511),
    "wrestle_advantage_wire": ("0x21de718", "bits",4,8),
    "wrestle_flag_252": ("0x21de728", "bits",1,1),
    "wrestle_round_u8": ("0x21de738", "raw",1,3),
    "hide_value_wire": ("0x21ddca8", "bits",5,31),
}
HOST_WRITES = frozenset(("game_phase","game_kind","game_open","interaction_pulse","countdown_wire",
                         "wrestle_advantage_wire","wrestle_round_u8"))
JOIN_WRITES = frozenset(("game_kind","game_host_ref_wire","hide_ready","hide_value_wire",
                         "interaction_pulse","wrestle_flag_252","wrestle_round_u8"))


def _u(n, lo, hi, name):
    if type(n) is not int or not lo <= n <= hi:
        raise ValueError(name)
    return n


def _pair(own, peer):
    _u(own,1,255,"own_slot")
    _u(peer,1,255,"peer_slot")
    if own == peer:
        raise ValueError("identical_slots")


def _ts(t):
    if type(t) not in (int,float) or not math.isfinite(t):
        raise ValueError("bad_monotonic_time")


def _layout(body):
    obs = inspect_actor_wire(body,verified_profile_sha256=PUBLIC_ELF_SHA256,check_zero_padding=False)
    starts = anim_pose._starts(obs)
    bounds = {}
    for label,pos in obs._boundaries:
        bounds.setdefault(label,[]).append(pos)
    from bisect import bisect_left
    loc = {}
    for k,(label,kind,width,_) in SPECS.items():
        positions = bounds.get(label,[])
        if len(positions)!=1:
            raise ValueError("game_label_"+k)
        i = bisect_left(starts,positions[0])
        token = obs._tokens[i]
        if (token.kind,token.extent)!=(kind,width):
            raise ValueError("game_shape_"+k)
        loc[k] = starts[i], token
    return loc


def read_actor(body):
    return {k:(int.from_bytes(tok.value,"little") if tok.kind=="raw" else tok.value)
            for k,(_,tok) in _layout(body).items()}


def patch_own_actor(body, *, own_slot, actor_slot, peer_slot, role, fields):
    """只在 role 的白名单内改当前自身底板指定比特；不改其他 actor/坐标/OFFER/装扮。"""
    _u(own_slot,1,255,"own_slot")
    _u(actor_slot,1,255,"actor_slot")
    if actor_slot!=own_slot:
        raise ValueError("foreign_actor")
    if role not in ("host","join"):
        raise ValueError("bad_role")
    if role=="join" or peer_slot is not None:
        _pair(own_slot,peer_slot)
    if not isinstance(fields,dict):
        raise ValueError("fields_expected")
    allowed = HOST_WRITES if role=="host" else JOIN_WRITES
    if not set(fields)<=allowed:
        raise ValueError("game_field_wrong_role_or_unknown")
    for name,v in fields.items():
        _u(v,0,SPECS[name][3],"out_of_range_"+name)
    if "game_host_ref_wire" in fields and fields["game_host_ref_wire"] not in (0,peer_slot):
        raise ValueError("unbound_host_ref")
    if not fields:
        return body
    result = bytearray(body)
    loc = _layout(body)
    for name,v in fields.items():
        bit,tok = loc[name]
        if tok.kind=="raw":
            if bit%8 or tok.extent!=1:
                raise ValueError("raw_shape")
            result[bit//8]=v
        else:
            for shift in range(tok.extent):
                idx,ofs=divmod(bit+shift,8)
                result[idx]=(result[idx]&~(1<<ofs))|(((v>>shift)&1)<<ofs)
    result=bytes(result)
    return body if result==body else result


def decode_game(payload, *, epoch, own_slot, peer_slot, host_slot):
    """只读接收侧广播；只给已绑定双方、同 epoch、与已知布局相符的社交游戏事件。

    End 只报告游戏/结束，不推断胜者。Found 不据任意距离触发。
    b2==b3 是本次两人局的实抓形态；未验证的上下文只观察，不驱动游戏。
    """
    _pair(own_slot,peer_slot)
    _u(epoch,0,255,"epoch")
    if host_slot not in (own_slot,peer_slot):
        raise ValueError("host_not_bound")
    if not isinstance(payload,bytes) or len(payload)<4 or payload[0]!=2 or payload[1]!=epoch:
        return []
    src,ctx=payload[2:4]
    if src not in (own_slot,peer_slot) or src!=ctx:
        return []
    join=peer_slot if host_slot==own_slot else own_slot
    out=[]
    offset=4
    while offset<len(payload):
        if offset+7>len(payload):
            return []
        k,h,n=HEADER.unpack_from(payload,offset)
        offset+=7
        length=n&0x1fff
        if offset+length>len(payload):
            return []
        b=payload[offset:offset+length]
        offset+=length
        if h!=0 or n!=length:  # Other flags can be framed; do not interpret as verified event.
            continue
        if k==SCORE and len(b)==7 and src==join and b[:2]==bytes((host_slot,join)) and b[2] in (0,1,2):
            out.append(dict(kind="score",src=src,round=b[2],count=int.from_bytes(b[3:],"little")))
        elif k==FOUND and src==host_slot and b==bytes((join,host_slot)):
            out.append(dict(kind="found",src=src,target=join,seeker=host_slot))
        elif (k==END and len(b)==12 and src==host_slot and b[2]==host_slot and b[5]==join
              and b[6:]==bytes(6)):
            # Aligned short refs after a single bit and alignment padding. Unknown bits are not victory.
            if b[:2]==b"\x02\x00" and b[3]==host_slot and b[4]==0:
                game="ArmWrestle"
            elif b[0]!=2 and b[3]==0 and b[4] in (0,1):
                game="Seek"
            else:
                continue
            out.append(dict(kind="end",src=src,game=game,participants=(host_slot,join),
                            prefix_hex=b[:2].hex(),ref0=b[2],ref1=b[3],flag=b[4]&1))
    return out


def _own_game(epoch,own,key,b):
    # Normal outgoing 14/02 form, not third-party capture's relayed [2,epoch,src,ctx].
    _u(epoch,0,255,"epoch"); _u(own,1,255,"own_slot")
    return bytes((2,epoch,0,own))+HEADER.pack(key,0,len(b))+b


def arm_end_game(*,epoch,own_slot,peer_slot,role,completed_rounds):
    """双方已参与并完成 0/1/2 三窗才可结束。相反胜负的两场 body 完全相同。"""
    _pair(own_slot,peer_slot)
    if role!="host" or not isinstance(completed_rounds,(tuple,set,frozenset,list,dict)):
        return None
    if len(completed_rounds)!=3 or any(type(r) is not int for r in completed_rounds) or set(completed_rounds)!={0,1,2}:
        return None
    b=bytes((2,0,own_slot,own_slot,0,peer_slot))+bytes(6)
    return _own_game(epoch,own_slot,END,b)


def seek_timeout_game(*,epoch,own_slot,peer_slot,role,host_state,peer_state,deadline,now):
    """找人阶段在本地计时真正到期、仍有一个已绑定躲藏者时，发“躲过时间”终局。

    host_state 由本局自己刚发布的投影取得，peer_state 由相同房间的新鲜本人 Actor 取得。
    0x25daa1c: 仅首字节==2选掰手腕；其余值选躲猫猫。0x25dab44..60: flag=0
    对参与躲藏者显示赢。没有实抓自然超时；规范化 kind=1,reserved=0，不模仿
    Seek 本地发包器栈上的 4e b6。Found 与超时是不同结局；本函数绝不发送 Found。
    """
    _pair(own_slot,peer_slot);_u(epoch,0,255,"epoch");_ts(deadline);_ts(now)
    if (role!="host" or now<deadline or not isinstance(host_state,dict) or not isinstance(peer_state,dict)
        or (host_state.get("game_phase"),host_state.get("game_kind"),host_state.get("game_open"))!=(3,1,1)
        or (peer_state.get("game_kind"),peer_state.get("game_host_ref_wire"),peer_state.get("hide_ready"))!=(1,own_slot,1)):
        return None
    return _own_game(epoch,own_slot,END,bytes((1,0,own_slot,0,0,peer_slot))+bytes(6))


class SeekFindExchange:
    """一局一实例；只编码本地寻找者与本局已加入的唯一躲者，不接收任意 target。

    调用者持有本局锁，负责当前 epoch/名册/双方身份、加入确认、视野与地形；
    重绑、取消或离场必须丢弃本实例。found/end 各最多交给本地队列一次。
    confirm_found 表示本地提交成功，并非服务器确认。
    """
    __slots__ = ("_epoch", "_own", "_peer", "_role", "_stage")

    def __init__(self, *, epoch, own_slot, peer_slot, role):
        _pair(own_slot, peer_slot)
        self._epoch = _u(epoch, 0, 255, "epoch")
        if role not in ("host", "join"):
            raise ValueError("bad_role")
        self._own, self._peer, self._role = own_slot, peer_slot, role
        self._stage = "search"

    def _in_game(self, host_state, peer_state):
        return (self._role == "host" and isinstance(host_state, dict)
                and isinstance(peer_state, dict)
                and (host_state.get("game_kind"), host_state.get("game_phase"),
                     host_state.get("game_open")) == (1, 3, 1)
                and (peer_state.get("game_kind"), peer_state.get("game_phase"),
                     peer_state.get("game_host_ref_wire")) == (1, 0, self._own))

    def found(self, *, host_state, peer_state):
        if (self._stage != "search" or not self._in_game(host_state, peer_state)
                or peer_state.get("hide_ready") != 1):
            return None
        self._stage = "found_prepared"
        return _own_game(self._epoch, self._own, FOUND, bytes((self._peer, self._own)))

    def confirm_found(self):
        if self._stage != "found_prepared":
            return False
        self._stage = "found_submitted"
        return True

    def end(self, *, host_state, peer_state, point_published):
        # 0x25d4c4c..54 counts each member's hidden bit; 0x25d525c..60
        # finishes a find when no hider remains. Wait for the bound hider's
        # response (2109 L1779), not just our own Point animation/timer.
        if (self._stage != "found_submitted" or point_published is not True
                or not self._in_game(host_state, peer_state)
                or peer_state.get("hide_ready") != 0):
            return None
        self._stage = "end_prepared"
        # Seek's constructor at 0x25d5414..54ec has no visible assignment to
        # +0x28/+0x29. Only +0x28==2 dispatches to Arm (0x25daa1c..24).
        # Choose known Seek kind 1 and zero aux, never reuse sample's 4e b6.
        body = bytes((1, 0, self._own, 0, 1, self._peer)) + bytes(6)
        return _own_game(self._epoch, self._own, END, body)


def advantage_after(wire,own_count,peer_count):
    """主机已观察自己的轮次==peer.round+1 时调用。0x25db6b4..6f0。
    wire 是减去 4 前的原始偏移码；有界序列化端不能输出 0..8 之外的码。
    """
    _u(wire,0,8,"advantage_wire")
    _u(own_count,0,0xffffffff,"own_count"); _u(peer_count,0,0xffffffff,"peer_count")
    delta=own_count-peer_count
    change=(1+(abs(delta)>10))*(1 if delta>0 else -1 if delta<0 else 0)
    return min(8,max(0,wire+change))


class TapWindow:
    """两人掰手腕；0 窗为开场，1/2 窗在约 5 秒的本地输入期计数。不追补跳帧。

    只接收单次事件或生成下一次本地输入，无直接设置分数接口；输赢不影响计时。
    可调 1..20 Hz 并留停顿；.count 为当前窗的实际本地输入数；关闭每窗至多一次。
    """
    PRESETS={"easy":(2.,4.),"normal":(5.,8.),"hard":(6.,8.)}

    def __init__(self,own_slot,peer_slot,epoch,*,difficulty="normal",rng=None,
                 hz_min=None,hz_max=None,pause_chance=.07):
        _pair(own_slot,peer_slot); _u(epoch,0,255,"epoch")
        if difficulty not in self.PRESETS:
            raise ValueError("difficulty")
        low,high=self.PRESETS[difficulty]
        low=low if hz_min is None else hz_min
        high=high if hz_max is None else hz_max
        if not all(type(x) in (float,int) and math.isfinite(x) for x in (low,high,pause_chance)):
            raise ValueError("bad_tap_range")
        if not 1<=low<=high<=20 or not 0<=pause_chance<=1:
            raise ValueError("bad_tap_range")
        self.own_slot,self.peer_slot,self.epoch=own_slot,peer_slot,epoch
        self.hz_min,self.hz_max,self.pause_chance=low,high,pause_chance
        self._rng=rng if rng is not None else random.Random()
        self.round_id=-1;self._count=0;self._closed=True
        self._start=None; self._next=None; self._last=None; self._last_tap=None

    @property
    def count(self):return self._count

    def _now(self,now):
        _ts(now)
        if self._last is not None and now<self._last:
            raise ValueError("time_reversed")
        self._last=now

    def _delay(self):
        d=1/self._rng.uniform(self.hz_min,self.hz_max)
        if self._rng.random()<self.pause_chance:
            d+=self._rng.uniform(.18,.5)
        return d

    def begin(self,round_id,now):
        self._now(now)
        if type(round_id) is not int or round_id not in (0,1,2) or round_id!=self.round_id+1 or not self._closed:
            return False
        self.round_id=round_id;self._closed=False;self._count=0;self._start=now;self._last_tap=None
        self._next=now+self._delay() if round_id else None
        return True

    def tap(self,now):
        self._now(now)
        if self._closed or self.round_id not in (1,2) or not self._start<=now<self._start+5.:
            return False
        if self._last_tap is not None and now-self._last_tap<.05-1e-9:
            return False
        self._last_tap=now;self._count+=1
        return True

    def poll(self,now):
        self._now(now)
        if self._closed or self._next is None or now<self._next:
            return False
        ok=self.tap(now)
        self._next=now+self._delay()
        return ok

    def close(self,now,*,role):
        self._now(now)
        if role not in ("host","join"):
            raise ValueError("role")
        if self._closed or now-self._start<4.:
            return None
        self._closed=True;self._next=None
        if role=="host":
            return None  # Host compares in memory; no host score broadcast was seen.
        return struct.pack("<BBBI",self.peer_slot,self.own_slot,self.round_id,self._count)

    def close_game(self,now,*,role):
        b=self.close(now,role=role)
        return _own_game(self.epoch,self.own_slot,SCORE,b) if b is not None else None
