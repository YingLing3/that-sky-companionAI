"""特殊动作的本地菜单适配器。可在 Windows control_api 或 Android setup_api 中复用。

这里只产生语义命令；未执行游戏动作、收发数据或推断玩家身份。传入的路径由调用方固定。
"""
import errno
import json
import os
import stat
import tempfile
from pathlib import Path

NAMES = {"GroundSit": "坐姿", "Seek": "躲猫猫", "ArmWrestle": "掰手腕"}
GAMES = ("Seek","ArmWrestle")
DEFS = {"GroundSit": "UiEmoteSit0", "Seek": "UiEmoteHideSeek", "ArmWrestle": "UiEmoteAP32ArmWrestleA"}


class NotEnabled(ValueError):
    pass


def available(en):
    # This is the local App's publishing switch, not a report of the runner's env.
    return (os.getenv("CLAUDEWORK_GROUND_SIT", "1") != "0" if en == "GroundSit"
            else en in GAMES and os.getenv("CLAUDEWORK_MINIGAME", "1") == "1")


def menu():
    from motion_catalog import emote_ui_levels, ground_sit_menu_entry
    ground = ground_sit_menu_entry()
    rows = []
    for en, label in NAMES.items():
        rows.append({"en": ground["en"] if en == "GroundSit" else en, "name": label, "kind": "emote" if en == "GroundSit" else "minigame",
                     "level_list": emote_ui_levels(ground) if en == "GroundSit" else [],
                     "icon": f"/api/special-actions/icon/{en}", "icon_key": en, "sprite": ground["icon"] if en == "GroundSit" else DEFS[en],
                     "commands": ["play"] if en == "GroundSit" else ["play", "join", "leave"],
                     "app_enabled": available(en)})
    return {"ok": True, "items": rows, "runner_enabled": None, "queued_is_not_executed": True}


def command(action, data):
    """play {name:GroundSit,ui_level:1..3} 或 {name:Seek|ArmWrestle}；
    join/leave {game?:Seek|ArmWrestle}，未指定游戏时只允许 runner 解析唯一有效局。"""
    if type(data) is not dict or action not in ("play","join","leave"):
        raise ValueError("未知操作或参数格式")
    if action == "play":
        if set(data) - {"name","ui_level","level"} or ("ui_level" in data and "level" in data):
            raise ValueError("play 参数无效")
        en = data.get("name")
        if type(en) is not str: raise ValueError("需要动作名")
        en = next((k for k,v in NAMES.items() if en in (k,v)), None)
        if en is None: raise ValueError("未知特殊动作；坐下仍属于原椅子指令")
        if en == "GroundSit":
            level = data.get("ui_level",data.get("level",1))
            if type(level) is not int or level not in (1,2,3): raise ValueError("坐姿只接受整数 1–3")
            result = {"pose":"ground_sit","ui_level":level}
        else:
            if len(data) != 1: raise ValueError("小游戏不接受动画等级")
            result = {"pose":"minigame","action":"host","game":en}
    else:
        if set(data) - {"game"}: raise ValueError("只接受可选 game")
        en = data.get("game")
        if "game" in data and en not in GAMES: raise ValueError("未知小游戏")
        result = {"pose":"minigame","action":action}
        if en is not None: result["game"]=en
    if not available(en or "Seek"):
        raise NotEnabled("App 的对应动作开关未启用；未排队")
    return result


def queue(control_file, action, data):
    """同目录原子替换 runner 的最新意图文件，不宣称已经加入、结算或获胜。"""
    doc = command(action,data)
    dst = Path(control_file)
    dst.parent.mkdir(parents=True,exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dst.parent, prefix=".special-", suffix=".tmp",
                                         mode="w",encoding="utf-8",delete=False) as f:
            tmp=Path(f.name)
            json.dump(doc,f,ensure_ascii=False,separators=(",",":"))
            f.flush()
            os.fsync(f.fileno())
        # The desktop poller consumes this exact file revision. Keep the
        # legacy pose document unchanged and avoid JS rounding of ns timestamps.
        revision=str(tmp.stat().st_mtime_ns)
        os.replace(tmp,dst)
    finally:
        if tmp is not None: tmp.unlink(missing_ok=True)
    result={"ok":True,"status":"queued","message":"已写入本地意图，是否执行以小光当前房间状态为准。"}
    if doc["pose"]=="minigame":result["request_id"]=revision
    return result


_ACTION_MESSAGES = {
    "accepted": {"host": "发起请求已受理，等待对方加入。", "join": "加入请求已受理，等待对方确认。",
                 "leave": "离开请求已处理，已取消待执行的小游戏请求。"},
    "pending": {"finishing_match": "上一局正在结算，结束后会重试。",
                "not_idle": "小光正在收尾或忙于其他动作，稍后自动重试。",
                "peer_busy_in_game": "对方还在上一局，等待退出后重试。",
                "peer_not_inviting": "暂未收到对方的邀请，正在等待。"},
    "rejected": {"bad_sender": "主人信息不可用或小游戏未启用。",
                 "no_matching_game": "没有对应的小游戏或待执行请求。",
                 "already_in_match": "正在游戏中，请等本局结束或先离开。",
                 "request_pending": "已有请求在等待。",
                 "peer_not_valid": "对方不在当前房间或状态已过期。",
                 "cooldown": "操作太快，请稍后重试。",
                 "peer_too_far": "距离过远，请靠近对方后重试。",
                 "peer_not_inviting": "对方还未发出邀请。",
                 "game_kind_mismatch": "对方邀请的是另一种小游戏。",
                 "invite_already_used": "这个邀请已使用，请等待新邀请。",
                 "peer_busy_in_game": "对方正在游戏中，请等对方退出后再发起。",
                 "binding_lost": "房间或对方状态已变化，请重新发起。",
                 "pending_timeout": "等待超时，请确认双方空闲或已发出邀请后重试。"},
}


def read_action_status(state_file):
    """Return only this panel's acknowledgement, never account or room data."""
    result={"ok":True,"notice":None}
    try:
        with Path(state_file).open("rb") as f:
            raw=f.read(1024*1024+1)
        if len(raw)>1024*1024:return result
        doc=json.loads(raw)
    except FileNotFoundError:
        return result
    except (ValueError,RecursionError):
        return result
    info=doc.get("minigame_notice") if isinstance(doc,dict) else None
    if not isinstance(info,dict):return result
    rid,status,reason=(info.get(key) for key in ("request_id","status","reason"))
    if not (isinstance(rid,str) and 1<=len(rid)<=20 and rid.isascii() and rid.isdigit()
            and isinstance(status,str) and isinstance(reason,str)):return result
    message=_ACTION_MESSAGES.get(status,{}).get(reason)
    if message:
        result["notice"]=dict(request_id=rid,status=status,reason=reason,message=message)
    return result


# Same file format and ranges as the runner's minigame_speed.py. The App
# serves settings only; it does not import runner or read its environment.
_SPEED_LEVELS = ((1, 2), (2, 4), (4, 6), (5, 8), (15, 20))
SPEED_MAX_BYTES = 4096


def parse_speed_json(raw):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("字段重复")
            obj[key] = value
        return obj
    if not 0 < len(raw) <= SPEED_MAX_BYTES:
        raise ValueError("速度设置须为不超过 4096 字节的 JSON 对象")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except (ValueError, RecursionError) as exc:
        raise ValueError("速度设置须为 UTF-8 JSON 对象，且字段不能重复") from exc


def _speed_setting(doc):
    if type(doc) is dict:
        if set(doc) == {"level"} and type(doc["level"]) is int and 1 <= doc["level"] <= 5:
            return {"level": doc["level"]}
        if set(doc) == {"hz"} and type(doc["hz"]) in (int, float) and 1 <= doc["hz"] <= 20:
            return {"hz": float(doc["hz"])}
    raise ValueError("请选择 1–5 的整数档位，或输入 1–20 Hz 的数值；一次只选一种")


def _speed_view(setting, state):
    lo = hi = None
    if setting:
        if "level" in setting:
            lo, hi = _SPEED_LEVELS[setting["level"] - 1]
        else:
            v = setting["hz"]
            lo, hi = max(1, v - .5), min(20, v + .5)
        message = "已配置文件偏好；下一局掰手腕开始时读取。"
    elif state == "invalid":
        message = "速度文件无效；下一局使用 runner 环境配置，未配置时默认 5–8 Hz。"
    else:
        message = "未设置文件偏好；下一局使用 runner 环境配置，未配置时默认 5–8 Hz。"
    return {"ok": True, "source": "file" if setting else "runner_env_or_default",
            "file_state": state, "setting": setting, "hz_min": lo, "hz_max": hi,
            "levels": [{"level": i, "hz_min": a, "hz_max": b} for i, (a, b) in enumerate(_SPEED_LEVELS, 1)],
            "applies": "next_arm_game", "message": message}


def read_arm_speed(control_file):
    """GET is read-only, including when the control directory/file is absent or invalid."""
    dst = Path(control_file).with_name("minigame_speed.json")
    try:
        if not stat.S_ISREG(dst.lstat().st_mode):
            return _speed_view(None, "invalid")  # includes both live and dangling symlinks
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(dst, flags), "rb") as f:
            opened = os.fstat(f.fileno())
            if not stat.S_ISREG(opened.st_mode):
                return _speed_view(None, "invalid")
            if not getattr(os, "O_NOFOLLOW", 0):
                # On systems lacking NOFOLLOW, check the path still identifies
                # this same regular file, without reading through a substituted link.
                current = dst.lstat()
                if not stat.S_ISREG(current.st_mode) or not os.path.samestat(opened, current):
                    return _speed_view(None, "invalid")
            raw = f.read(SPEED_MAX_BYTES + 1)
    except FileNotFoundError:
        return _speed_view(None, "missing")
    except OSError as exc:
        if exc.errno == errno.ELOOP:  # replaced with a symlink before open
            return _speed_view(None, "invalid")
        raise
    try:
        setting = _speed_setting(parse_speed_json(raw))
    except ValueError:
        return _speed_view(None, "invalid")
    return _speed_view(setting, "valid")


def save_arm_speed(control_file, doc):
    """Authenticated setting, independent of the action enable switch. Never touch pose.json."""
    dst = Path(control_file).with_name("minigame_speed.json")
    if type(doc) is dict and set(doc) == {"reset"} and doc["reset"] is True:
        dst.unlink(missing_ok=True)  # Atomic removal, idempotent. No action triggered.
        return _speed_view(None, "missing")
    setting = _speed_setting(doc)
    raw = (json.dumps(setting, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dst.parent, prefix=".arm-speed-", suffix=".tmp",
                                         mode="wb", delete=False) as f:
            tmp = Path(f.name)
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dst)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return _speed_view(setting, "valid")

