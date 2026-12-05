"""Desktop action menu. UI receives only display fields; the runner owns room changes."""
from pathlib import Path
import json
import queue
import threading
import time
import uuid

import xg_account
import xg_paths
import stance_runtime

LOCKED = "这个号还没解锁这个叫声"
VOICE_CACHE = {}
VOICE_INTENT = "desktop-voice.intent.json"
VOICE_MESSAGES = {"outfit_busy": "另一个装扮操作尚未完成，请稍后重试", "voice_locked": LOCKED, "voice_unknown": "未能核实这个号的叫声解锁状态",
                  "voice_unverified": "装扮服务未确认选中的音色", "room_busy": "当前房间动作不允许叫声",
                  "room_changed": "房间或账号已变化", "busy": "上一个叫声仍在处理"}


def failure(code, message, status=409):
    return status, {"ok": False, "error": code, "message": message}


def live_state():
    path = xg_paths.CONTROL / "pose.state.json"
    try:
        age = time.time() - path.stat().st_mtime
        if not -1 <= age < 5:
            return {}
        s = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(s, dict) or not isinstance(s.get("desktop_room"), str)
                or not stance_runtime.HEX.fullmatch(s["desktop_room"])
                or not s.get("desktop_account") or s["desktop_account"] != xg_account.active_id()):
            return {}
        return s
    except (OSError, ValueError, TypeError, RuntimeError):
        return {}


def wardrobe_for(account):
    import wardrobe
    root, client = wardrobe._make_client(account)
    return wardrobe.Wardrobe(client, root=root, control_dir=xg_account.state_dir(account))


def _owned(w):
    ids = {r["id"] for r in w.owned_voices() if type(r.get("id")) is int and 0 <= r["id"] <= 15
           and r["id"] not in (7, 11, 13, 15)}
    if w.last_error:
        raise ValueError("voice_unknown")
    return ids | {0}


def voice_rows(state):
    import wardrobe
    ids = None
    if state:
        acct, gen = state["desktop_account"], state["desktop_room"]
        hit = VOICE_CACHE.get((acct, gen))
        if hit and 0 <= time.monotonic() - hit[0] < 30:
            ids = hit[1]
        else:
            try:
                ids = _owned(wardrobe_for(acct))
                VOICE_CACHE.clear()
                VOICE_CACHE[acct, gen] = (time.monotonic(), ids)
            except Exception:
                ids = None
    return [{"id": v["id"], "name": wardrobe.voice_label(v),
             "owned": True if v["id"] == 0 else (v["id"] in ids if ids is not None else None)}
            for v in wardrobe.VOICES if v["id"] not in (7, 11, 13, 15)]


def menu():
    import motion_catalog
    import solo_emotes
    import stance
    rows = []
    for name, item in motion_catalog._load_catalog()[0]["emotes"].items():
        if item.get("ground_sit"):
            continue  # the existing three-stage sit control owns this action
        levels = motion_catalog.emote_ui_levels(item)
        rows.append(dict(name=name, levels=levels, continuous=solo_emotes.levels(item)))
    return dict(ok=True, emotes=rows, stances=[{"id": v, "name": n} for v,n in stance.STANCES.items()])


def state_payload(s):
    import solo_emotes
    return dict(ok=True, online=bool(s), room=s.get("desktop_room"), attitude=s.get("attitude"),
                voice_result=s.get("desktop_voice_result"), **solo_emotes.public_state(s))


def read_route(route, query):
    if route == "/api/candle":
        import candle_flag
        return 200, {"ok": True, "mode": candle_flag.get_mode()}
    if route == "/api/actions":
        return 200, menu()
    if route == "/api/voices":
        return 200, {"ok": True, "voices": voice_rows(live_state())}
    if route == "/api/stance" and "request_id" in query:
        return stance_runtime.desktop_status(query["request_id"][0])
    return 200, state_payload(live_state())


def write_route(route, data):
    import candle_flag
    if route == "/api/candle":
        if set(data) != {"mode"} or data["mode"] not in ("off", "lit", "unlit"):
            return failure("bad_mode", "只接受 mode：off、unlit 或 lit", 400)
        return 200, {"ok": True, "mode": candle_flag.set_mode(data["mode"])}
    if route == "/api/stance":
        if set(data) != {"id"}:
            return stance_runtime.error("bad_stance", 400)
        return stance_runtime.apply_desktop(data["id"])
    if route == "/api/voice":
        if (set(data) != {"id", "loud"} or type(data["id"]) is not int or not 0 <= data["id"] <= 15
                or type(data["loud"]) is not bool):
            return failure("bad_voice", "叫声编号或大叫参数无效", 400)
        if data["id"] in (7, 11, 13, 15):
            return failure("voice_locked", LOCKED)
        cmd = dict(pose="desktop_voice", voice=data["id"], loud=data["loud"])
    elif route == "/api/actions/stop" and data == {}:
        cmd = {"pose": "stop_emote"}
    elif route == "/api/actions/play" and set(data) == {"name", "level"}:
        import motion_catalog
        import solo_emotes
        name, level = data["name"], data["level"]
        if (not isinstance(name, str) or not 0 < len(name) <= 80 or type(level) is not int
                or not 1 <= level <= 64):
            return failure("bad_emote", "动作或等级无效", 400)
        row = motion_catalog._load_catalog()[0]["emotes"].get(name)
        if not row or row.get("ground_sit") or level not in motion_catalog.emote_ui_levels(row):
            return failure("bad_emote", "未找到该动作或菜单等级", 400)
        plan = motion_catalog.resolve_emote(f"{level}级{name}")
        if not plan or plan["name"] != name or plan["ui_level"] != level:
            return failure("bad_emote", "未找到该等级的动作素材", 400)
        cmd = solo_emotes.play_command(plan)
    else:
        return failure("invalid_request", "动作参数无效", 400)
    s = live_state()
    if not s:
        return failure("no_room", "小光尚未连接房间")
    if route == "/api/voice":
        owned = next((r["owned"] for r in voice_rows(s) if r["id"] == data["id"]), False)
        if owned is not True:
            code = "voice_unknown" if owned is None else "voice_locked"
            return failure(code, VOICE_MESSAGES[code])
    rid = uuid.uuid4().hex
    cmd.update(desktop_room=s["desktop_room"], issued=time.time(), request_id=rid)
    path = xg_paths.CONTROL/"pose.json"
    if route == "/api/voice":
        # Leave the generic single-slot pose mailbox to ordinary emotes/chat. A second
        # tap cannot replace a promised voice request while the first is being checked.
        path = Path(xg_account.state_dir(s["desktop_account"]))/VOICE_INTENT
        previous = stance_runtime.read(path)
        stamp = previous.get("issued")
        result = s.get("desktop_voice_result") or {}
        if (previous.get("desktop_room") == s["desktop_room"] and type(stamp) in (float, int)
                and -1 <= time.time()-stamp < 30 and previous.get("request_id") != result.get("request_id")):
            return failure("busy", VOICE_MESSAGES["busy"])
    stance_runtime.write(path, cmd)
    return 202, {"ok": True, "status": "queued", "request_id": rid,
                 "message": "已提交，等待房间执行"}


def current(ctl, cmd):
    stamp = cmd.get("issued")
    return (type(stamp) in (float, int) and -1 <= time.time()-stamp < 30 and
            cmd.get("desktop_room") and ctl._desktop_generation() == cmd["desktop_room"] and
            getattr(ctl, "_desktop_account", None) and not ctl.stop.is_set() and
            xg_account.active_id() == ctl._desktop_account)


def select_voice(acct, directory, vid, valid):
    import wardrobe
    from outfit_transaction import transaction
    with transaction(directory):
        if not valid():
            return "room_changed"
        w = wardrobe_for(acct)
        ids = _owned(w)
        if vid not in ids:
            return "voice_locked"
        if not valid():
            return "room_changed"
        name = wardrobe.voice_label(wardrobe.VOICE_BY_ID[vid])
        plan = w.plan_voice(name, current=w.current(force=True))
        if plan.get("voice") != vid:
            return "voice_unverified"
        if plan.get("reason") != "noop":
            if not plan.get("ok") or not valid():
                return "voice_unverified"
            result = w.apply_voice(plan)
            if not result.get("ok") and result.get("reason") != "noop":
                return "voice_unverified"
        if not valid():
            return "room_changed"
        stance_runtime.write(directory/"voices_owned.json", {"owned": sorted(ids)})
    return "ok"


def _voice_result(ctl, cmd, code):
    ctl._desktop_voice_result = dict(request_id=cmd["request_id"], ok=code=="ok",
        message=VOICE_MESSAGES.get(code, "已触发一次大叫" if cmd["loud"] else "已触发一次普通叫声"))
    ctl.log("voice_apply", code=code, loud=cmd["loud"])


def begin_voice(ctl, cmd, directory):
    if (type(cmd.get("voice")) is not int or not 0 <= cmd["voice"] <= 15 or
            type(cmd.get("loud")) is not bool or not isinstance(cmd.get("request_id"), str)):
        return
    if getattr(ctl, "_desktop_voice_job", None):
        return _voice_result(ctl, cmd, "busy")
    done = queue.Queue(1)
    ctl._desktop_voice_job = cmd, done
    def work():
        try:
            code = select_voice(ctl._desktop_account, directory, cmd["voice"], lambda: current(ctl, cmd))
        except Exception as exc:
            code = "outfit_busy" if getattr(exc, "code", None) == "outfit_busy" else "voice_unknown"
        done.put_nowait(code)
    try:
        threading.Thread(target=work, daemon=True, name="desktop-voice-profile").start()
    except RuntimeError:
        ctl._desktop_voice_job = None
        _voice_result(ctl, cmd, "voice_unknown")


def poll_voice(ctl, directory):
    finish_voice(ctl)
    if not getattr(ctl, "_desktop_account", None):
        return
    cmd = stance_runtime.read(directory/VOICE_INTENT)
    rid = cmd.get("request_id")
    if (not isinstance(rid, str) or not stance_runtime.HEX.fullmatch(rid)
            or rid == getattr(ctl, "_desktop_voice_seen", None) or not current(ctl, cmd)):
        return
    ctl._desktop_voice_seen = rid
    begin_voice(ctl, cmd, directory)


def finish_voice(ctl):
    job = getattr(ctl, "_desktop_voice_job", None)
    if not job:
        return
    cmd, done = job
    try:
        code = done.get_nowait()
    except queue.Empty:
        return
    ctl._desktop_voice_job = None
    if code == "ok":
        from room_pose import _owned_voice_ids, voice_of
        if not current(ctl, cmd):
            code = "room_changed"
        elif cmd["voice"] not in _owned_voice_ids():
            code = "voice_locked"
        else:
            ctl._set_voice(cmd["voice"])
            if voice_of(ctl.seed) != cmd["voice"]:
                code = "voice_unverified"
            elif not ctl._apply({"pose":"shout","kind":"long" if cmd["loud"] else "short", "count":1}):
                code = "room_busy"
    _voice_result(ctl, cmd, code)
