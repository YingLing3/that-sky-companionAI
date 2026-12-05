"""纯本地聊天意图。小游戏不经过普通表情目录，不从玩家输入读取 slot 或分数。"""
import math
import os
from pathlib import Path
import tempfile


def command(text):
    if not isinstance(text, str):
        return None
    s = text.strip().lstrip("/／").strip().rstrip("。！!").strip()
    joins = ("来加入", "加入", "加入我的小游戏", "来加入我的局")
    leaves = ("退出小游戏", "结束小游戏", "不玩了", "结束躲猫猫", "结束掰手腕")
    if s in joins or s in leaves:
        return {"pose": "minigame", "action": "join" if s in joins else "leave"}
    for game, names in (("Seek", ("躲猫猫", "捉迷藏")), ("ArmWrestle", ("掰手腕", "扳手腕"))):
        for name in names:
            if s in (name, "玩"+name, "来"+name, "来玩"+name, "发起"+name, "一起玩"+name):
                return {"pose": "minigame", "action": "host", "game": game}
            if s in ("加入"+name, "来加入"+name, "加入我的"+name, "我开了"+name):
                return {"pose": "minigame", "action": "join", "game": game}
    return None


def speed_intent(text):
    """只认点名掰手腕的完整短句；“快一点”也可能指走、飞或说话。"""
    if not isinstance(text, str):
        return None
    s = text.strip().lstrip("/／").strip().rstrip("。！!").strip()
    for name in ("掰手腕", "扳手腕"):
        if s.startswith(name):
            return {"慢一点":"down", "快一点":"up", "用尽全力":"max"}.get(s[len(name):].strip())
    return None


def _set_speed(intent, pose_path):
    # Read with the runner's parser so a custom hz or env-only setup remains
    # adjustable. Pick the adjacent *nominal midpoint*, not a per-tap override.
    import minigame_speed as policy
    lo, hi = policy.resolve(pose_path)
    mid = (lo + hi) / 2
    options = [(i, a, b) for i, (a,b) in enumerate(policy.LEVEL_RATES,1)]
    if intent == "up":
        level = next((row for row in options if (row[1]+row[2])/2 > mid), None)
    elif intent == "down":
        level = next((row for row in reversed(options) if (row[1]+row[2])/2 < mid), None)
    elif intent == "max":
        level = options[-1] if mid < sum(options[-1][1:])/2 else None
    else:
        raise ValueError("unknown speed intent")
    if level is None:
        return "掰手腕已经没有更慢的档位了。" if intent == "down" else "掰手腕已经没有更快的档位了。"
    number, low, high = level
    dest = Path(pose_path).with_name("minigame_speed.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".arm-speed-", delete=False) as f:
            temp = Path(f.name)
            f.write(('{"level":%d}\n' % number).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, dest)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return f"掰手腕已调到 {number} 档，约每秒 {low:g}–{high:g} 下，下一局生效。"


def handle(bot, sender, message, ch, owner, *, pose_path=None):
    adjustment = speed_intent(message)
    cmd = None if adjustment else command(message)
    if cmd is None and adjustment is None:
        return False
    if not owner or sender != owner or not bot.can_see(sender, ch):
        return True  # 不让别人的同名请求继续落入 LLM/tool 路径。
    if adjustment:
        # Like the local App, storing a preference does not enable a game,
        # start a match, cancel movement, or write a pose.json action.
        if not bot.dry_run:
            try:
                if pose_path is None:
                    raise ValueError("missing control file")
                line = _set_speed(adjustment,pose_path)
            except (OSError, ValueError):
                line = "速度设置没能保存，原来的设置不变。"
            bot.send(line,ch,recipient=sender)
        return True
    if os.environ.get("CLAUDEWORK_MINIGAME") != "1":
        bot.send("小游戏还没打开。", ch, recipient=sender)
        return True
    if bot.dry_run:
        return True
    ok = bot.control(cmd, kind="minigame", action=cmd["action"])
    phrase = {"host": "好，我来开一局。", "join": "我来看看你开的局。", "leave": "好，我退出这局。"}
    bot.send(phrase[cmd["action"]] if ok else "动作命令没有写进去，稍后再试。", ch, recipient=sender)
    return True


def result_line(event, *, own, owner, map_id, now, seen):
    """只认当前身份/地图内的新鲜结果。由调用方记 id；不由 End 的两个首字节猜赢家。"""
    if not isinstance(event, dict) or not own or not owner or own == owner:
        return None
    if event.get("own_uuid") != own or event.get("owner_uuid") != owner or not map_id:
        return None
    if str(event.get("map_id")) != str(map_id):
        return None
    eid, ts = event.get("id"), event.get("at")
    if not isinstance(eid, str) or not eid or len(eid)>256 or eid in seen:
        return None
    if type(ts) not in (int,float) or not math.isfinite(ts) or not 0 <= now-ts <= 12:
        return None
    words = {"win": "这一局我赢啦！还来吗？", "lose": "你赢啦！再来一局？",
             "found": "找到啦！这局真好玩。", "hidden": "这回藏住啦！", "ended": "这一局结束啦。"}
    return (eid, words[event["outcome"]]) if isinstance(event.get("outcome"),str) and event["outcome"] in words else None
