"""小光控制接口（W1 本机版）：只监听 127.0.0.1，必须带令牌。

和服务器版的区别
================
* 不再依赖 sky-play：静态页由这个进程直接提供（GET / 返回改过的 xiaoguang.html，
  /static/* 是 js/css）。API 路径仍然是前端现在用的 `/xiaoguang/...`，
  bot_api.py 原来做的转发这里自己实现；同时兼容不带前缀的 `/status`、`/accounts`。
* 启动时随机端口（`--port 0`）写 DATA/control/web.json；访问令牌由启动器生成，
  用环境变量 `XG_WEB_TOKEN` 传给子进程（不放命令行，进程列表看不到）。浏览器第一次
  带 `?t=<token>` 打开，服务端换成 HttpOnly cookie，之后只认 cookie；去掉 sky-play 登录。
* 首次运行（DATA 下没有 config.json）：`GET /` 先给风险告知页，勾选同意走
  `POST /api/consent`，写入同意时间后才显示面板。
* 进程/脚本操作全部走 xg_ctl、xg_proc、xg_runtime（不再 bash / pgrep / /proc）。
* 桌面版通过 `XG_PARENT_PID` + `XG_PARENT_CREATE_TIME` 传入宿主身份；看门狗每
  2.5 秒核对一次，宿主消失（崩溃/任务管理器结束/注销）就执行与 `/api/quit`
  相同的清理后退出，避免留下孤儿后台。

用法：python bot/control_api.py [--port 8791] [--token TOKEN] [--no-window]
"""
import argparse
from collections import deque
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

_APP = Path(__file__).resolve().parent.parent
os.environ.setdefault("SKY_AI_ROOT", str(_APP))
if not os.environ.get("XG_DATA_DIR"):
    if os.name == "nt":
        _base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
        os.environ["XG_DATA_DIR"] = str(Path(_base) / "XiaoGuang" / "data")
    else:
        os.environ["XG_DATA_DIR"] = str(Path.home() / ".local/share/xiaoguang")
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(_APP))
sys.path.insert(0, str(_APP / "launcher"))
# 与 runner 同序：overlay（asset_catalog_v32c / catalog_account_pins）和地形源码
# 必须在第一次 import qfsky 之前就在路径里，否则 extend_path 合并不到 overlay。
if (_APP / "src").is_dir():
    sys.path.append(str(_APP / "src"))
if (_APP / "escort-v31-server").is_dir():
    sys.path.insert(0, str(_APP / "escort-v31-server"))

import map_catalog                                # noqa: E402  地图清单
import owner_title                                # noqa: E402
import xg_account                                 # noqa: E402
import xg_exec                                    # noqa: E402
import xg_paths                                   # noqa: E402
import xg_proc                                    # noqa: E402
import xg_runtime                                 # noqa: E402
import llm_providers                              # noqa: E402  W2：各家 AI 接口设置/测试
import autostart                                  # noqa: E402  W4：开机自启动
import wizard                                     # noqa: E402  W4：首次安装向导

COOKIE = "xg_token"
LOG_EVENTS = {"heard", "said", "emote", "control", "not_replied", "offer_to_me", "offer_accept_requested",
              "offer_denied", "offer_expired", "friend_add", "friend_code_shared", "outfit_read", "reply_fixed"}

_AI_QUERIES = {"/ai/test": (threading.Lock(), "测试 AI 连接"),
               "/ai/models": (threading.Lock(), "查询 AI 模型列表")}
_OPERATIONS = {
    "/login/send-sms": "发送验证码", "/login/verify": "验证登录", "/login/email": "登录账号",
    "/login/confirm-sms": "确认短信登录", "/api/auth-service/continue": "确认登录",
    "/renew": "续期账号", "/accounts/renew": "续期账号", "/accounts/select": "切换账号",
    "/accounts/delete": "删除账号", "/accounts/remark": "修改账号备注",
    "/api/accounts/auto-renew": "保存自动续期设置",
    "/start": "上线", "/go": "上线或换图", "/restart": "重新上线", "/stop": "下线",
    "/api/restart_service": "重启后台", "/chat/restart": "重启聊天",
    "/api/device/ensure": "检查设备", "/api/device/register": "注册设备",
    "/api/wizard/starter/start": "安装开局数据", "/api/wizard/starter/bundle": "处理开局数据",
    "/api/old-data": "清理旧数据", "/api/autostart": "设置开机启动",
    "/ai": "保存 AI 设置", "/memory/reset": "清空记忆", "/api/chat/send": "发送聊天消息",
    "/owner": "设置主人", "/owner/title": "处理称呼", "/chat/trigger": "设置聊天前缀",
}


def _operation(api, data):
    if api == "/api/old-data" and data.get("action") == "preview":
        return "统计旧数据"
    if api in _OPERATIONS:
        return _OPERATIONS[api]
    for prefix, label in (("/api/starter-terrain/", "处理地图地形"), ("/api/wizard/", "保存向导设置"),
                          ("/personas/", "处理人设")):
        if api.startswith(prefix):
            return label
    return "处理本地操作"


class _OperationLock:
    """同一时间只有一个所有者。只有自动清理接受让路请求，前台操作之间绝不排队。"""
    HANDOFF_SECONDS = 3.0
    _AUTO = object()

    def __init__(self):
        self._condition = threading.Condition()
        self._owner = None
        self._waiting = None
        self.interrupt = threading.Event()

    def automatic(self):
        with self._condition:
            if self._owner or self._waiting:
                return False
            self.interrupt.clear()
            self._owner = self._AUTO
            return True

    def pause_automatic(self):
        # 不需要操作锁的按钮也让后台停手，但不等磁盘、不占交接位。
        with self._condition:
            if self._owner is self._AUTO:
                self.interrupt.set()

    def request(self, api, data):
        label = _operation(api, data)
        with self._condition:
            if self._owner is self._AUTO and not self._waiting:
                # 原子预留唯一的交接位；即使清理已退出，第二次点击也不能插队。
                self._waiting = label
                self.interrupt.set()
                try:
                    if not self._condition.wait_for(lambda: not self._owner, self.HANDOFF_SECONDS):
                        raise TimeoutError("正在暂停自动清理，磁盘仍在响应。本次操作未执行，请稍后重试。")
                finally:
                    self._waiting = None
            if self._waiting or self._owner:
                return f"正在{self._waiting or self._owner}，请稍候"
            self._owner = label
            return None

    def acquire(self, blocking=True, timeout=-1):
        with self._condition:
            limit = self.HANDOFF_SECONDS if timeout < 0 else timeout
            if not self._condition.wait_for(lambda: not (self._owner or self._waiting), limit if blocking else 0):
                return False
            self._owner = "处理本地操作"
            return True

    def locked(self):
        with self._condition:
            return bool(self._owner or self._waiting)

    def release(self):
        with self._condition:
            if not self._owner:
                raise RuntimeError("release unlocked lock")
            self._owner = None
            self._condition.notify_all()

    def __enter__(self):
        if not self.acquire():
            raise TimeoutError("正在处理本地操作，请稍候")
        return self

    def __exit__(self, *_):
        self.release()


LOCK = _OperationLock()

PARENT_CHECK_SECONDS = 2.5
PARENT_PID_ENV = "XG_PARENT_PID"
PARENT_CREATE_ENV = "XG_PARENT_CREATE_TIME"
_SHUTDOWN_LOCK = threading.Lock()
_SHUTDOWN_STARTED = False
_SERVER = None

BOT = xg_paths.BOT_CODE
WEB = xg_paths.WEB
PINNED = {"service_account.js", "desktop.css", "desktop.js", "auth_service.js", "xiaoguang.html", "xiaoguang.js", "xiaoguang.css", "style.css",
          "standalone.css", "ai_settings.js", "w4b.js", "wizard.html", "wizard.js", "wizard.css",
          "starter_terrain.js", "starter_bundle.js"}

_TERRAIN_JOBS = None
_TERRAIN_INIT = threading.Lock()


def _terrain_jobs():
    global _TERRAIN_JOBS
    with _TERRAIN_INIT:
        if _TERRAIN_JOBS is None:
            from xg_gamedata.terrain_packs import MapDownloads

            def account_lookup():
                account = xg_account.active_id()
                record = xg_account.account_by_id(account) if account else None
                return account, (record or {}).get('user_uuid')

            _TERRAIN_JOBS = MapDownloads(xg_paths.DATA, account_lookup)
        return _TERRAIN_JOBS


STARTER_REQUIRED = "这个游戏号还没换成最新的开局数据，或地形没下载完。请到“安装与资源”把开局数据准备好，再上线。"
STARTER_UPGRADING = "正在适配最新热更的地图数据并校验，请稍等半分钟再点上线。"


def _starter_block_reply():
    try:
        from xg_gamedata import bootstrap
        upgrading = bootstrap.legacy_upgrade_running()
    except Exception:
        upgrading = False
    return {"ok": False, "message": STARTER_UPGRADING if upgrading else STARTER_REQUIRED}


def _retired_resource_route(path):
    normalized = path.rstrip("/")
    roots = ("/api/capture", "/api/wizard/capture", "/api/wizard/mumu", "/api/wizard/apk",
             "/api/wizard/data", "/api/wizard/props", "/api/wizard/catalog",
             "/api/wizard/task", "/api/wizard/cleanup")
    return any(normalized == root or normalized.startswith(root + "/") for root in roots)

def _retired_resource_reply():
    return {"ok": False, "code": "resource_retired", "message": "此功能已停用。" + wizard.DOWNLOAD_GUIDE}


# ------------------------------------------------------------------ 状态
def consent_ok() -> bool:
    return wizard.consent_ok()


def wizard_done() -> bool:
    try:
        return bool(wizard.is_complete())
    except Exception:
        return False


def ai_status() -> dict:
    """AI 设置摘要（绝不含 key）。配置坏了也只返回错误，不让 /status 挂掉。"""
    try:
        return llm_providers.settings_status(llm_providers.load_settings())
    except Exception as exc:
        return {"ok": False, "configured": False, "has_key": False,
                "error": llm_providers._scrub(f"AI 设置读取失败：{type(exc).__name__}")}


def chat_running() -> bool:
    return bool(xg_proc.find_script("bot/ai_companion.py"))


def _cleanup_online() -> bool:
    """Process-only maintenance gate; do not load account/AI configuration."""
    try:
        scripts = (xg_runtime.RUN_SCRIPTS + xg_runtime.GO_SCRIPTS +
                   ("bot/ai_companion.py", "launcher/supervisor_sixhour.py", "candidate_supervisor_sixhour_v22.py"))
        return bool(xg_proc.find_any_script(scripts))
    except Exception:
        return True  # An unverified offline state must never permit data moves.


def _cleanup_busy() -> bool:
    try:
        import starter_setup
        return starter_setup.busy() or bool(_TERRAIN_JOBS and _TERRAIN_JOBS.busy())
    except Exception:
        return True


def _accounts_doc():
    data = xg_paths.read_json(xg_paths.ACCOUNTS_JSON, None)
    if isinstance(data, dict):
        items = data.get("accounts", data)
    else:
        items = data
    if isinstance(items, dict):
        items = list(items.values())
    return [x for x in (items or []) if isinstance(x, dict)]


def _account_view(a, active_id):
    note = a.get("status_note") or ""
    ban = xg_account.BAN_RE.search(note)
    banned, until = xg_account.ban_status(a)
    uuid = a.get("user_uuid") or ""
    try:
        maps = len(xg_account.recorded_maps(uuid))
    except Exception:
        maps = 0
    ready = bool(uuid) and maps > 0 and not banned
    why = ""
    if not uuid:
        why = "账号库里没有 user_uuid"
    elif banned:
        why = "这个号被封了（禁止登录%s）" % (("至 " + until) if until else "")
    elif maps == 0:
        why = xg_account.NO_CAPTURE_NOTE
    return {"id": a.get("id"), "alias": a.get("alias") or "", "uuid": uuid[:8],
            "platform": a.get("platform") or "", "status": a.get("status") or "unknown",
            "note": note[:120], "bannedUntil": ban.group(1) if ban else None,
            "created": time.strftime("%m-%d %H:%M", time.localtime(a["created_at"])) if a.get("created_at") else None,
            "active": a.get("id") == active_id,
            "ready": ready, "readyNote": why, "maps": maps}


def accounts_payload():
    import account_renewal
    result = account_cmd("list")
    preference = account_renewal.enabled()
    for account in result.get("accounts", []):
        account["auto_renew_enabled"] = preference
    return result


def account_status():
    aid = xg_account.active_id()
    acc = xg_account.account_by_id(aid)
    if not acc:
        return {"state": "unknown", "note": "没有当前账号"}
    return {"state": acc.get("status") or "unknown", "note": (acc.get("status_note") or "")[:120]}


def _reset_memory(scope, timeout=8.0):
    """Called under LOCK. Offline writes locally; online needs this command's receipt."""
    if scope not in ("chat", "all"):
        return 400, {"ok": False, "message": "请选择清空聊天上下文或全部记忆。"}
    rows = [r for r in xg_proc.find_script("bot/ai_companion.py", within=xg_paths.APP)
            if not {"--dry-run", "--list-models"}.intersection(r.get("argv") or ())]
    if not rows:
        from memory import reset_offline
        reset_offline(scope)
    else:
        account = xg_proc.argv_flag(rows[0].get("argv") or [], "--account")
        if len(rows) != 1 or (account and account != xg_account.active_id()):
            return 409, {"ok": False, "message": "聊天进程与当前账号不匹配，请重启聊天后再试。"}
        command = xg_paths.CONTROL / "memory_reset"
        result = xg_paths.CONTROL / "memory_reset.result"
        rid = secrets.token_hex(16)
        deadline = time.monotonic() + timeout
        xg_paths.write_json(command, {"scope": scope, "request_id": rid, "pid": rows[0]["pid"],
                                      "expires": time.time() + timeout})
        try:
            while True:
                ack = xg_paths.read_json(result)
                if isinstance(ack, dict) and ack.get("request_id") == rid and ack.get("scope") == scope:
                    if ack.get("ok") is not True:
                        return 500, {"ok": False, "error": "memory_reset_failed",
                                     "message": "聊天进程未能保存清空结果，请检查文件权限及磁盘空间。"}
                    break
                if time.monotonic() >= deadline:
                    return 504, {"ok": False, "error": "memory_reset_timeout",
                                 "message": "未收到聊天进程的清空确认，请等当前回复结束后刷新，必要时重启聊天再试。"}
                time.sleep(0.1)
        finally:
            # Do not let a stalled worker reset a later conversation on restart.
            pending = xg_paths.read_json(command)
            if isinstance(pending, dict) and pending.get("request_id") == rid:
                command.unlink(missing_ok=True)
    what = "全部记忆" if scope == "all" else "聊天上下文，已保留人物记忆"
    return 200, {"ok": True, "scope": scope, "message": "已清空" + what + "。"}


def tail_jsonl(path, n):
    try:
        with Path(path).open(encoding="utf-8", errors="replace") as f:
            lines = deque(f, maxlen=max(n * 6, 400))
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def logs(limit):
    rows = []
    for e in tail_jsonl(xg_paths.LOGS / "companion.jsonl", limit):
        if not isinstance(e, dict):
            continue
        ev = e.get("event")
        # Reset only this view. A rotated file starts fresh, and a boundary
        # older than the bounded tail cannot have any pre-reset rows in it.
        if ev == "memory_reset":
            rows.clear()
            continue
        if not isinstance(ev, str) or ev not in LOG_EVENTS:
            continue
        who = e.get("name") or (e.get("sender") or e.get("target") or "")[:8]
        text = e.get("msg") or e.get("note") or e.get("reason") or ""
        if ev == "emote":
            text = e.get("name", "")
        if ev == "control":
            text = f"{e.get('kind') or e.get('pose')}"
        if ev.startswith("offer"):
            text = e.get("name") or str(e.get("type", ""))
        rows.append({"ts": e.get("ts", ""), "event": ev,
                     "who": who if ev not in ("said", "emote", "control") else "小光",
                     "text": str(text)[:200]})
    return rows[-limit:]


def status():
    owner = xg_account.owner_uuid()
    lv = xg_runtime.live(owner)
    from chat_presence import connected
    chat_rows = xg_proc.find_script("bot/ai_companion.py")
    chat = bool(chat_rows)
    aid = xg_account.active_id()
    try:
        chat_connected = bool(aid and connected(xg_account.state_dir(aid), chat_rows, aid))
    except (OSError, ValueError, TypeError):
        chat_connected = False
    ai = ai_status()
    maps = [{"id": m["id"], "name": m["name"], "region": m["region"], "scene": m["scene"], "ready": True}
            for m in xg_runtime.startable_maps()]
    st = xg_paths.read_json(xg_paths.POSE_STATE, None) or {}
    room = st.get("room") or {}
    offers = st.get("offers") or []
    return {
        "online": lv["online"], "runner": lv["runner"], "chat": chat, "chatConnected": chat_connected,
        "startupError": lv.get("startupError"),
        "phase": "observing" if lv["online"] else None,
        "map": lv["map"], "mapName": lv["mapName"], "followOwner": True,
        "changing": lv["changing"], "pendingMap": lv["pendingMap"], "pendingName": lv["pendingName"],
        "going": lv["going"], "windowEnd": lv["windowEnd"], "home": xg_runtime.HOME,
        "segment": None, "since": lv["since"], "stopped": None,
        "room": {"players": lv["players"], "ownerHere": lv["ownerHere"], "pose": lv["pose"],
                 "offers": len(offers), "updated": st.get("ts")},
        "session": account_status(), "maps": maps, "owner": owner, "v": 2,
        "stable": xg_runtime.stable_info(), "ownerTitle": owner_title.get(),
        "autoRenew": {"lastTry": None, "lastOk": None, "result": None, "note": "", "lastRenewAt": None},
        "consent": consent_ok(),
        "aiConfigured": bool(ai.get("configured")),
        "aiProvider": ai.get("provider"),
        "wizardCompleted": wizard_done(),
    }


# ------------------------------------------------------------------ 动作
def _run(args, stdin=None, timeout=120):
    try:
        r = xg_exec.run([str(xg_paths.python_exe()), "-B", *map(str, args)], cwd=str(xg_paths.APP),
                        input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                        env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=os.pathsep.join(
                            [str(xg_paths.BOT_CODE), str(xg_paths.QFSKY_CODE.parent),
                             str(xg_paths.SRC), str(xg_paths.APP)])))
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except UnicodeError:
        return -1, "账号或本地工具返回的文字编码无效。"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)


def _last_json(text):
    for line in reversed((text or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


def account_cmd(cmd, payload=None):
    code, out = _run([BOT / "account_login.py", cmd], stdin=json.dumps(payload or {}, ensure_ascii=False), timeout=390 if cmd == "renew" else 195)
    return _last_json(out) or {"ok": False, "message": "账号工具没有返回结果：" + out[-160:]}


# 切号原有的 Client.session 校验没有可见的超时参数。沿用账号工具的
# 进程边界，输入只走 stdin，结果只传成功标志或错误码，不传会话内容。
_CHECK_SWITCH = """
import json, sys
sys.path[:0] = sys.argv[1:]
from xg_auth_client import Client, AuthError
try:
    Client().session(json.load(sys.stdin))
except AuthError as exc:
    print(json.dumps({"ok": False, "error": exc.code}))
    sys.exit(2)
else:
    print(json.dumps({"ok": True}))
"""


_ERROR_HINTS = {
    "account_deleted": "该账号已删除，请刷新账号列表并选择其他账号。",
    "account_not_found": "没有找到该账号，请刷新账号列表。",
    "auth_service_unavailable": "暂时无法连接账号服务，请检查网络后重试。",
    "session_expired": "登录状态已过期，请重新登录。",
    "identity_session_invalid": "服务登录已失效，请重新登录。",
    "lease_conflict": "账号正被占用，请在其他设备下线后重试。",
    "account_in_use": "账号正在使用中，请下线后重试。",
    "renew_backoff": "续期请求过于频繁，请稍后重试。",
    "forbidden": "登录状态无效，请从客户端重新打开页面。",
    "origin": "请求来源无效，请从客户端重新打开页面。",
    "token_used": "启动链接已使用，请从客户端重新打开页面。",
    "not_found": "没有找到请求的内容，请刷新页面。",
    "bad_json": "请求格式不正确，请刷新页面后重试。",
    "bad_length": "请求长度不正确，请检查输入后重试。",
    "invalid_request": "请求参数不正确，请检查输入后重试。",
}


def _failure_hint(obj):
    """保留机器码和已有中文提示，兼容旧工具只在续期文案中返回机器码。"""
    message = str(obj.get("message") or "").strip()
    match = re.fullmatch(r"(?:续期未完成[：:]\s*)?([A-Za-z][A-Za-z0-9_.-]{0,95})", message)
    if not match and re.search(r"[一-鿿]", message):
        return obj
    error = obj.get("error") or obj.get("code")
    if match and not error:
        error = match.group(1)
        obj = dict(obj, error=error)
    hint = _ERROR_HINTS.get(str(error))
    if not hint and isinstance(error, str) and re.search(r"[一-鿿]", error):
        hint = error
    return dict(obj, message=hint or "操作未完成，请检查输入或稍后重试。")


def _check_switch(identity):
    code, out = _run(["-c", _CHECK_SWITCH, xg_paths.APP, BOT], stdin=json.dumps(identity), timeout=45)
    result = _last_json(out) if code in (0, 2) else None
    if not isinstance(result, dict):
        return "账号检查超时或服务不可用，未切换账号。"
    if code != 0 or result != {"ok": True}:
        return result.get("error") or "账号检查失败，未切换账号。"
    return None


def persona_cmd(*args, stdin=None):
    code, out = _run([BOT / "personas.py", *args], stdin=stdin, timeout=30)
    return _last_json(out) or {"ok": False, "message": "人设工具没有返回结果：" + out[-160:]}


def kill_chats(timeout=3.0):
    return xg_proc.stop_all(("bot/ai_companion.py",), grace=timeout)


def account_process_matches(row, identity):
    argv = xg_proc.argv_of(row["pid"])
    for i, item in enumerate(argv):
        if item == "--account" and i + 1 < len(argv):
            return str(argv[i + 1]) == identity
        if str(item).startswith("--account="):
            return str(item).split("=", 1)[1] == identity
    return identity == xg_account.active_id()


def _account_delete_processes(identity):
    scripts = (("launcher/supervisor_sixhour.py", "candidate_supervisor_sixhour_v22.py")
               + xg_runtime.GO_SCRIPTS + xg_runtime.RUN_SCRIPTS + ("bot/ai_companion.py",))
    return [row for row in xg_proc.find_any_script(scripts) if account_process_matches(row, identity)]


def delete_account(identity, confirm=False):
    if not isinstance(identity, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", identity) is None:
        return {"ok": False, "error": "invalid_account_id", "message": "账号标识无效，请刷新账号列表"}
    if confirm is not True:
        return {"ok": False, "error": "delete_confirmation_required", "message": "删除游戏账号需要二次确认"}
    from xg_auth_client import cache_is_deleted, AuthError
    try:
        known = xg_account.account_by_id(identity) or cache_is_deleted(identity)
    except AuthError as exc:
        return {"ok": False, "error": exc.code, "message": "账号缓存读取失败，未执行删除"}
    if not known:
        return {"ok": False, "error": "account_not_found", "message": "本机没有这个账号，请先刷新账号列表"}
    if _cleanup_busy():
        return {"ok": False, "error": "task_busy", "message": "请先停止采集或等待当前构建完成，再删除游戏账号"}
    # Deletion never silently disconnects a running account. The user must
    # explicitly stop it first; the global operation lock prevents a new start.
    if _account_delete_processes(identity):
        return {"ok": False, "error": "account_running_stop_required",
                "message": "该账号正在使用，请先让小光下线并停止聊天/换图，再删除账号。"}
    out = account_cmd("delete", {"account": identity, "confirm": True})
    if out.get("ok") or out.get("remote_deleted"):
        xg_account.cache_clear()
        xg_runtime.refresh(identity)
    return out


def renew_account(identity):
    # The broker decides lease ownership (also permits this device's live account).
    if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", identity):
        return {"ok": False, "error": "invalid_account_id", "message": "账号标识无效，请刷新账号列表"}
    if not xg_account.account_by_id(identity):
        return {"ok": False, "error": "account_not_found", "message": "没有这个账号，请先刷新账号列表"}
    pending = xg_runtime.going()
    if pending and pending.get("account") == identity:
        return {"ok": False, "error": "renew_in_progress", "message": "该账号正在上线或换图，请等待此次启动结束后再续期。"}
    out = account_cmd("renew", {"account": identity})
    if not out.get("ok"):
        return _failure_hint(out)
    xg_account.cache_clear()
    return out


def renew(attempts=1):
    from xg_auth_client import Client, AuthError
    try:
        Client().renew(xg_account.active_id())
        return True, "私有服务已完成续期，运行凭据已同步"
    except AuthError as exc:
        return False, "续期未完成：" + _failure_hint({"error": exc.code})["message"]


def stop_little_light():
    kill_chats()
    did = xg_runtime.stop_all()
    try:
        from xg_auth_client import Client
        identity = xg_account.active_id()
        if identity:
            Client().request("POST", "/v1/accounts/" + identity + "/release", timeout=3)
    except Exception:
        pass  # Local stop always succeeds even if the private service is offline.
    return did


def go_map(map_id):
    if not consent_ok():
        raise RuntimeError(wizard.RISK_REQUIRED)
    switching = bool(xg_proc.find_script("bot/long_runner.py"))
    if switching:
        stop_little_light()
        time.sleep(1)
    return xg_runtime.go(int(map_id), fresh_online=not switching)


# ------------------------------------------------------------------ 生命周期
def _lifecycle_event(event, **fields):
    """One append-only JSON log line for startup/exit diagnosis; no secrets."""
    row = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event}
    row.update(fields)
    try:
        xg_paths.LOGS.mkdir(parents=True, exist_ok=True)
        with (xg_paths.LOGS / "control_api.log").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _parent_from_env(environ=None):
    """Return {pid, create_time} supplied by desktop.py, or None when unset/invalid."""
    env = os.environ if environ is None else environ
    raw_pid = env.get(PARENT_PID_ENV)
    if not raw_pid:
        return None
    try:
        pid = int(raw_pid)
        create_time = float(env.get(PARENT_CREATE_ENV) or "")
    except (TypeError, ValueError):
        _lifecycle_event("parent_watchdog_disabled", reason="invalid_parent_identity",
                         parent_pid=str(raw_pid)[:32])
        return None
    if pid <= 0 or create_time <= 0:
        _lifecycle_event("parent_watchdog_disabled", reason="invalid_parent_identity",
                         parent_pid=pid)
        return None
    return {"pid": pid, "create_time": round(create_time, 6)}


def _parent_alive(parent):
    """PID plus creation time: a recycled PID is not our parent."""
    row = xg_proc.identity(parent["pid"])
    if row is None or row.get("state") == "Z":
        return False
    try:
        return abs(float(row["create_time"]) - float(parent["create_time"])) <= 1e-3
    except (KeyError, TypeError, ValueError):
        return False


def _request_shutdown(reason, **fields):
    """Run the same cleanup as /api/quit, exactly once, then stop HTTP serving."""
    global _SHUTDOWN_STARTED
    with _SHUTDOWN_LOCK:
        if _SHUTDOWN_STARTED:
            return False
        _SHUTDOWN_STARTED = True
    _lifecycle_event("shutdown_requested", reason=reason, pid=os.getpid(), **fields)

    def _finish():
        time.sleep(0.8)  # Let /api/quit flush its response before teardown.
        try:
            import launcher
            launcher.stop(xg_paths, all_proc=True)
        except Exception as exc:  # noqa: BLE001 - HTTP shutdown must still run
            _lifecycle_event("shutdown_cleanup_failed", reason=reason,
                             error=type(exc).__name__)
        finally:
            srv = _SERVER
            if srv is not None:
                try:
                    srv.shutdown()
                except Exception:  # noqa: BLE001
                    pass
        _lifecycle_event("shutdown_cleanup_done", reason=reason)

    threading.Thread(target=_finish, name="xg-shutdown", daemon=True).start()
    return True


def _watch_parent(stop_evt, parent):
    """Poll every 2.5 s; the normal /api/quit cleanup runs if the host disappears."""
    if not _parent_alive(parent):
        _lifecycle_event("parent_missing_at_startup", parent_pid=parent["pid"])
        _request_shutdown("parent_exited", parent_pid=parent["pid"])
        return
    while not stop_evt.wait(PARENT_CHECK_SECONDS):
        if not _parent_alive(parent):
            _lifecycle_event("parent_exited", parent_pid=parent["pid"],
                             parent_create_time=parent["create_time"])
            _request_shutdown("parent_exited", parent_pid=parent["pid"])
            return


def _start_parent_watchdog(stop_evt):
    parent = _parent_from_env()
    if parent is None:
        return None
    threading.Thread(target=_watch_parent, args=(stop_evt, parent),
                     name="xg-parent-watchdog", daemon=True).start()
    _lifecycle_event("parent_watchdog_started", parent_pid=parent["pid"],
                     parent_create_time=parent["create_time"],
                     interval=PARENT_CHECK_SECONDS)
    return parent


# ------------------------------------------------------------------ HTTP
def _special_home_link(body):
    """只装饰内存中的已鉴权首页；不改旧文件。找不到可信 <body> 起点则原样返回。"""
    from html.parser import HTMLParser
    if b"data-xg-special-nav" in body:
        return body
    class BodyStart(HTMLParser):
        mark = None
        def handle_starttag(self, tag, attrs):
            if tag == "body" and self.mark is None:
                line, col = self.getpos()
                self.mark = line, col + len(self.get_starttag_text())
    try:
        page = body.decode("utf-8")
        scan = BodyStart(convert_charrefs=False)
        scan.feed(page)
        scan.close()
        if scan.mark is None:
            return body
        line, col = scan.mark
        start = sum(len(s)+1 for s in page.split("\n", line-1)[:line-1]) + col
        link = ('<nav data-xg-special-nav aria-label="动作菜单" style="position:fixed;right:1rem;'
                'bottom:1rem;z-index:1200"><a href="/special-actions" style="display:inline-block;'
                'padding:.4em .8em;border:1px solid #516780;border-radius:1em;background:white;'
                'color:#18344e">特殊动作</a></nav>')
        return (page[:start] + link + page[start:]).encode("utf-8")
    except (ValueError, AssertionError):
        return body


class Handler(BaseHTTPRequestHandler):
    timeout = 10.0  # 包括持锁期间的响应头/响应体写入，断开的页面不能无限占用操作位。
    server_version = "xiaoguang-local"
    protocol_version = "HTTP/1.1"
    server_token = ""
    started_at = time.time()
    token_used = False

    def log_message(self, fmt, *args):
        return  # No URLs, bootstrap tokens or credential-bearing request logs.

    # -- 输出
    def reply(self, code, obj, headers=None):
        if isinstance(obj, dict) and (code >= 400 or obj.get("ok") is False):
            obj = _failure_hint(obj)
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def reply_file(self, path, ctype, headers=None, *, home_link=False):
        try:
            body = Path(path).read_bytes()
        except OSError:
            return self.reply(404, {"error": "not_found"})
        if home_link:
            body = _special_home_link(body)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def redirect(self, location, headers=None):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()

    # -- 鉴权
    def token(self):
        return self.server_token or Handler.server_token

    def cookie_token(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return v
        return ""

    def authed(self):
        return bool(self.token()) and hmac.compare_digest(self.cookie_token(), self.token())

    def same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("Host") or ""
        return origin in (f"http://{host}", f"https://{host}")

    def set_cookie_headers(self):
        return {"Set-Cookie": f"{COOKIE}={self.token()}; HttpOnly; SameSite=Strict; Path=/",
                "X-Content-Type-Options": "nosniff"}

    def do_GET(self):
        u = urlsplit(self.path)
        path = u.path
        q = parse_qs(u.query)

        # 一次性 token 换 cookie（启动器打开浏览器时带的 ?t=）
        if q.get("t") and hmac.compare_digest(q["t"][0], self.token()):
            if Handler.token_used and not self.authed():
                return self.reply(403, {"error": "token_used"})
            Handler.token_used = True
            target = path or "/"
            return self.redirect(target, self.set_cookie_headers())

        if path.startswith("/static/"):
            name = path[len("/static/"):]
            if name not in PINNED:
                return self.reply(404, {"error": "not_found"})
            ctype = {".js": "text/javascript; charset=utf-8",
                     ".css": "text/css; charset=utf-8"}.get(Path(name).suffix, "text/plain; charset=utf-8")
            return self.reply_file(WEB / name, ctype)

        if path in ("/", "/index.html", "/xiaoguang"):
            if not consent_ok():
                return self.redirect("/wizard")
            return self.reply_file(WEB / "xiaoguang.html", "text/html; charset=utf-8", home_link=self.authed())

        if path in ("/desktop", "/desktop/"):
            if self.authed() and wizard.needs_first_run():
                return self.redirect("/wizard")
            return self.reply_file(WEB / "desktop.html", "text/html; charset=utf-8")

        if path in ("/wizard", "/wizard/"):
            return self.reply_file(WEB / "wizard.html", "text/html; charset=utf-8")

        if path == "/api/consent":
            return self.reply(200, {"ok": consent_ok()})

        if path == "/auth/csrf":
            return self.reply(200, {"csrfToken": ""})

        if not self.authed():
            return self.reply(403, {"error": "forbidden"})

        api = path[len("/xiaoguang"):] if path.startswith("/xiaoguang") else path
        if api in ("/api/chat/history", "/api/chat/status"):
            if not self.same_origin():
                return self.reply(403, {"error": "origin"})
            from desktop_chat import handle_get
            code, doc = handle_get(api.rsplit("/", 1)[1], parse_qs(u.query, keep_blank_values=True),
                                   xg_account.active_id, xg_account.state_dir, None)
            return self.reply(code, doc)
        if api in ("/api/candle", "/api/stance", "/api/voices", "/api/actions", "/api/actions/state"):
            if not self.same_origin():
                return self.reply(403, {"error": "origin"})
            import desktop_actions
            try:
                return self.reply(*desktop_actions.read_route(api, q))
            except (OSError, ValueError, ImportError, RuntimeError):
                return self.reply(503, {"ok": False, "message": "未能读取动作或房间状态"})
        if api == "/api/special-actions/settings":
            if not self.same_origin():
                return self.reply(403, {"error": "origin"})
            import minigame_settings
            return self.reply(200, minigame_settings.read_settings(xg_paths.CONTROL / "pose.json"))
        if api == "/api/special-actions/status":
            if not self.same_origin():
                return self.reply(403, {"error": "origin"})
            import special_actions as special
            try:
                result = special.read_action_status(xg_paths.POSE_STATE)
            except (OSError, ValueError):
                return self.reply(503, {"ok": False, "message": "小游戏状态不可读"})
            return self.reply(200, result)
        if api == "/api/special-actions/speed":
            if not self.same_origin():
                return self.reply(403, {"error": "origin"})
            import special_actions as special
            try:
                result = special.read_arm_speed(xg_paths.CONTROL / "pose.json")
            except OSError:
                return self.reply(503, {"ok": False, "message": "本地掰手腕速度设置不可读"})
            return self.reply(200, result)
        if api in ("/special-actions", "/api/special-actions") or api.startswith("/api/special-actions/icon/"):
            import special_actions as special
            if api == "/special-actions":
                return self.reply_file(Path(__file__).with_name("special_actions.html"), "text/html; charset=utf-8",
                                       {"X-Content-Type-Options":"nosniff", "Referrer-Policy":"no-referrer"})
            if api == "/api/special-actions":
                return self.reply(200, special.menu())
            en = api.removeprefix("/api/special-actions/icon/")
            if en not in special.NAMES:
                return self.reply(404, {"error":"unknown_icon"})
            # Only the fixed file inside the installed icon pack. No client path, unpacking or remote fetch.
            icon = Path(xg_paths.DATA) / "game" / xg_paths.GAME_VERSION / "icons/emote" / (en + ".webp")
            return self.reply_file(icon, "image/webp", {"X-Content-Type-Options":"nosniff"})
        if api == "/api/starter-terrain":
            if not self.same_origin():
                return self.reply(403, {"error": "origin"})
            return self.reply(200, _terrain_jobs().status())
        if _retired_resource_route(api):
            return self.reply(410, _retired_resource_reply())
        if api.startswith("/api/service-account/"):
            import xg_service_identity
            busy = bool(xg_proc.find_script("bot/long_runner.py") or chat_running())
            code, result = xg_service_identity.handle(api[len("/api/service-account/"):], method="GET", busy=busy)
            return self.reply(code, result)
        if api == "/api/auth-service/status":
            from xg_auth_client import read_config, AuthError
            try:
                cfg = read_config()
                return self.reply(200, {"ok": True, "configured": True, "url": cfg["url"]})
            except AuthError:
                return self.reply(200, {"ok": True, "configured": False})
        if api == "/api/auth-service/accounts":
            return self.reply(200, account_cmd("list"))

        if api == "/ai":
            return self.reply(200, ai_status())
        if api == "/ai/providers":
            return self.reply(200, {"ok": True, "providers": llm_providers.preset_list(),
                                    "stored_key": ai_status().get("key_hint")})
        if api == "/status":
            return self.reply(200, status())
        if api == "/api/accounts/auto-renew":
            import account_renewal
            return self.reply(*account_renewal.preference("get", {}))
        if api == "/accounts":
            return self.reply(200, accounts_payload())
        if api == "/api/device":
            # W7：本机设备摘要（永远不含 key）。
            try:
                import local_device
                doc = local_device.status_all()
                doc["pool"] = local_device.pool_summary()
                return self.reply(200, doc)
            except Exception as exc:
                return self.reply(500, {"ok": False,
                                        "message": "读取本机设备失败：" + str(exc)[:160]})
        if api == "/chat/trigger":
            path = xg_paths.CONTROL / "chat_trigger.json"
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                doc = {}
            if not isinstance(doc, dict):
                doc = {}
            return self.reply(200, {"ok": True,
                                    "mode": "all" if doc.get("mode") == "all" else "prefix",
                                    "prefix": (doc.get("prefix") if isinstance(doc.get("prefix"), str) and doc.get("prefix").strip() else "/")})
        if api == "/personas":
            return self.reply(200, persona_cmd("list"))
        if api == "/friends":
            return self.reply(200, account_cmd("friends"))
        if api == "/logs":
            n = q.get("limit", ["60"])[0]
            return self.reply(200, {"rows": logs(max(1, min(200, int(n) if n.isdigit() else 60)))})
        if api == "/api/wizard":
            return self.reply(200, wizard.summary())
        if api == "/api/wizard/starter/bundle":
            if not self.same_origin() or not consent_ok():
                return self.reply(403, {"ok": False, "error": "consent_or_origin"})
            import starter_bundle
            return self.reply(200, starter_bundle.catalog())
        if api == "/api/wizard/starter":
            if not self.same_origin():
                return self.reply(403, {"error": "origin"})
            import starter_setup
            return self.reply(200, {"ok": True, "task": starter_setup.state()})
        if api == "/api/autostart":
            return self.reply(200, autostart.status())
        return self.reply(404, {"error": "not_found"})

    def do_POST(self):
        u = urlsplit(self.path)
        path = u.path
        action_route = path.removeprefix("/xiaoguang") in ("/api/candle", "/api/stance", "/api/voice",
                                                               "/api/actions/stop", "/api/actions/play", "/api/actions/friend-warp",
                                                               "/api/special-actions/settings")
        chat_send = path in ("/api/chat/send", "/xiaoguang/api/chat/send")
        speed_route = path in ("/api/special-actions/speed", "/xiaoguang/api/special-actions/speed")
        try:
            n = int(self.headers.get("Content-Length") or 0)
            limit = 4096 if chat_send or action_route or speed_route else 2 * 1024 * 1024
            if (action_route or chat_send) and not 0 < n <= limit:
                self.close_connection = True
                return self.reply(400, {"error": "bad_length"})
            raw = self.rfile.read(n) if 0 <= n <= limit else b""
            # Speed has its own small, duplicate-key-rejecting decoder after the
            # standard cookie/origin/LOCK gates. Leave other endpoints unchanged.
            data = {} if chat_send or speed_route or action_route else json.loads(raw or b"{}")
        except (ValueError, OSError):
            return self.reply(400, {"error": "bad_json"})

        if not isinstance(data, dict):
            return self.reply(400, {"error": "bad_json"})

        if not self.authed():
            return self.reply(403, {"error": "forbidden"})
        if not self.same_origin():
            return self.reply(403, {"error": "origin"})

        api = path[len("/xiaoguang"):] if path.startswith("/xiaoguang") else path
        if api == "/api/consent":
            if consent_ok():
                return self.reply(200, {"ok": True, "already": True})
            if data.get("accepted") is not True:
                return self.reply(400, {"ok": False, "message": "要先勾选同意才能继续"})
            try:
                wizard.accept_consent(self.server.server_address[1])
            except OSError:
                return self.reply(500, {"ok": False, "error": "consent_write_failed",
                                        "message": "未能保存风险确认，请检查配置文件占用、写入权限和磁盘空间后重试。"})
            return self.reply(200, {"ok": True})
        if _retired_resource_route(api):
            return self.reply(410, _retired_resource_reply())
        if api in {"/start", "/go", "/restart", "/api/wizard/login/done", "/api/wizard/starter/start",
                   "/api/wizard/starter/plan", "/api/wizard/starter/bundle", "/api/wizard/ai/done", "/api/wizard/owner", "/api/wizard/finish"}:
            if not consent_ok():
                return self.reply(409, {"ok": False, "code": "risk_required", "message": wizard.RISK_REQUIRED})
        if (api in ("/ai/test", "/ai/models", "/api/auth-service/config", "/api/quit", "/api/wizard/starter/cancel")
                or api.startswith("/api/service-account/")):
            LOCK.pause_automatic()
        if api.startswith("/api/service-account/"):
            import xg_service_identity
            busy = bool(xg_proc.find_script("bot/long_runner.py") or chat_running())
            code, result = xg_service_identity.handle(api[len("/api/service-account/"):], payload=data, busy=busy)
            return self.reply(code, result)
        if api in ("/ai/test", "/ai/models"):
            gate, label = _AI_QUERIES[api]
            if not gate.acquire(blocking=False):
                return self.reply(409, {"ok": False, "error": "busy", "message": f"正在{label}，请稍候"})
            try:
                query = llm_providers.test_for if api == "/ai/test" else llm_providers.models_for
                result = query(data)
            except (ValueError, subprocess.TimeoutExpired):
                return self.reply(400, {"ok": False, "message": label + "失败，请稍后重试。"})
            finally:
                gate.release()
            return self.reply(200, result)
        if api in ("/api/auth-service/config", "/api/auth-service/job"):
            from xg_auth_client import Client, AuthError, configure
            try:
                if api == "/api/auth-service/config":
                    if xg_proc.find_script("bot/long_runner.py") or chat_running():
                        return self.reply(409, {"ok": False, "message": "请先停止小光，再切换登录服务"})
                    cfg = {"url": str(data.get("url", "")), "token": str(data.get("token", ""))}
                    Client(cfg).request("GET", "/v1/accounts")
                    configure(cfg["url"], cfg["token"])
                    return self.reply(200, {"ok": True})
                if api == "/api/auth-service/job":
                    out = Client().request("GET", "/v1/login-jobs/" + str(data.get("job_id", "")))
                    return self.reply(200, out)
            except AuthError as exc:
                return self.reply(400, {"ok": False, "error": exc.code})


        if api == "/api/quit":
            _request_shutdown("api_quit")
            return self.reply(200, {"ok": True, "message": "小光和后台正在退出，可以关掉这个页面了。"})

        if api == "/api/wizard/starter/plan":
            import starter_setup
            if data.get("background") is True and data.get("planId") is not None:
                # Status only: no service request, approval consumption, or process enumeration.
                result = starter_setup.background_plan(data["planId"])
                return self.reply(200 if result.get("ok") else 409, result)
            LOCK.pause_automatic()
            if _cleanup_online() or _cleanup_busy():
                return self.reply(409, {"ok": False, "message": "请先下线，并等待当前资源任务结束。"})
            result = (starter_setup.background_plan(data.get("planId")) if data.get("background") is True
                      else starter_setup.plan())
            return self.reply(200 if result.get("ok") else 409, result)
        if api == "/api/wizard/starter/cancel":
            import starter_setup
            result = starter_setup.cancel()
            return self.reply(200 if result.get("ok") else 409, result)

        if hasattr(LOCK, "request"):
            try:
                conflict = LOCK.request(api, data)
            except TimeoutError as exc:
                return self.reply(503, {"ok": False, "error": "cleanup_timeout", "message": str(exc)})
        else:  # 也兼容嵌入方提供的普通互斥锁。
            conflict = "正在处理本地操作，请稍候" if not LOCK.acquire(blocking=False) else None
        if conflict:
            return self.reply(409, {"ok": False, "error": "busy", "message": conflict})
        try:
            if api == "/api/auth-service/continue":
                from xg_auth_client import AuthError
                try:
                    if data.get("kind") == "upload_sms":
                        out = account_cmd("confirm", {"ticket": data.get("job_id", "")})
                    else:
                        out = account_cmd("verify", {"pending": data.get("job_id", ""), "code": data.get("code", "")})
                    return self.reply(200 if out.get("ok") else 400, out)
                except AuthError as exc:
                    return self.reply(400, {"ok": False, "error": exc.code})
            if api.startswith("/api/starter-terrain/"):
                import starter_setup
                if starter_setup.busy():
                    return self.reply(409, {"ok": False, "message": "开局数据正在准备，请稍后重试。"})
                return self.reply(*_terrain_jobs().act(api[len("/api/starter-terrain/"):], data))
            if api == "/api/chat/send":
                from desktop_chat import decode_send, handle
                try:
                    data = decode_send(raw, n)
                except (UnicodeError, ValueError):
                    return self.reply(400, {"error": "invalid_request"})
                from chat_presence import connected
                def relay_online(aid):
                    return connected(xg_account.state_dir(aid), xg_proc.find_script("bot/ai_companion.py"), aid)
                code, doc = handle("send", data, xg_account.active_id, xg_account.state_dir, relay_online,
                                   expected=self.headers.get("X-XG-Chat-Stream"))
                return self.reply(code, doc)
            if action_route:
                try:
                    def unique(items):
                        doc = dict(items)
                        if len(doc) != len(items):
                            raise ValueError("duplicate")
                        return doc
                    if len(raw) != n or not self.headers["Content-Length"].isascii() or not self.headers["Content-Length"].isdigit():
                        raise ValueError("length")
                    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
                    if not isinstance(data, dict):
                        raise ValueError("not_object")
                except (ValueError, RecursionError):
                    return self.reply(400, {"error": "bad_json", "message": "动作请求格式不正确"})
                if api == "/api/special-actions/settings":
                    import minigame_settings
                    try:
                        result = minigame_settings.save_setting(xg_paths.CONTROL / "pose.json", data)
                    except ValueError as exc:
                        return self.reply(400, {"ok": False, "message": str(exc)})
                    except OSError:
                        return self.reply(503, {"ok": False, "message": "本地小游戏设置未保存"})
                    return self.reply(200, result)
                import desktop_actions
                try:
                    return self.reply(*desktop_actions.write_route(api, data))
                except (OSError, ImportError, ValueError, RuntimeError):
                    return self.reply(503, {"ok": False, "message": "动作或控制状态未保存"})
            if speed_route:
                import special_actions as special
                try:
                    length = self.headers.get("Content-Length") or ""
                    if not length.isascii() or not length.isdigit() or n != len(raw):
                        raise ValueError("掰手腕速度请求长度无效")
                    result = special.save_arm_speed(xg_paths.CONTROL / "pose.json", special.parse_speed_json(raw))
                except ValueError as exc:
                    return self.reply(400, {"ok": False, "message": str(exc)})
                except OSError:
                    return self.reply(503, {"ok": False, "message": "本地掰手腕速度设置未保存"})
                return self.reply(200, result)
            if api in ("/api/special-actions/play", "/api/special-actions/join", "/api/special-actions/leave"):
                import special_actions as special
                try:
                    result = special.queue(xg_paths.CONTROL / "pose.json", api.rsplit("/",1)[1], data)
                except special.NotEnabled as exc:
                    return self.reply(409, {"ok":False, "message":str(exc)})
                except ValueError as exc:
                    return self.reply(400, {"ok":False, "message":str(exc)})
                except OSError:
                    return self.reply(503, {"ok":False, "message":"本地控制文件不可写，未排队"})
                return self.reply(202, result)
            if api == "/chat/trigger":
                # Keep legacy all-chat mode readable/writable; the desktop only
                # exposes explicit-prefix replies. Never coerce an empty prefix.
                mode = data.get("mode", "prefix")
                prefix = data.get("prefix")
                if mode not in ("prefix", "all"):
                    return self.reply(400, {"ok": False, "message": "触发方式无效"})
                if (not isinstance(prefix, str)
                        or any(unicodedata.category(ch).startswith("C")
                               or unicodedata.category(ch) in ("Zl", "Zp") for ch in prefix)):
                    return self.reply(400, {"ok": False, "message": "前缀须为 1～3 个字符，不能含控制字符或换行"})
                prefix = prefix.strip()
                if not 1 <= len(prefix) <= 3:
                    return self.reply(400, {"ok": False, "message": "前缀须为 1～3 个非空字符"})
                try:
                    xg_paths.write_json(xg_paths.CONTROL / "chat_trigger.json",
                                        {"mode": mode, "prefix": prefix})
                except OSError:
                    return self.reply(500, {"ok": False, "message": "保存前缀失败，原设置未更改"})
                return self.reply(200, {"ok": True, "mode": mode, "prefix": prefix,
                                        "message": "已保存，下一句聊天生效"})
            if api in ("/api/device/ensure", "/api/device/register"):
                import local_device
                platform = str(data.get("platform") or "android")
                if api == "/api/device/register" and data.get("confirm") is not True:
                    return self.reply(400, {"ok": False,
                                            "message": "重新注册设备需要二次确认（confirm=true）"})
                try:
                    if api == "/api/device/register":
                        st = local_device.register(platform)
                    else:
                        st = local_device.ensure(platform)
                except Exception as exc:
                    msg = " ".join(str(exc).split())[:200] or "本机设备注册失败"
                    return self.reply(400, {"ok": False, "device": False,
                                            "message": "本机设备注册失败：" + msg})
                out = {"ok": True, "device": st}
                out.update({k: v for k, v in local_device.status_all().items() if k != "ok"})
                out["pool"] = local_device.pool_summary()
                out["message"] = st.get("message") or ""
                return self.reply(200, out)
            if api == "/api/wizard/login/done":
                r = wizard.login_done()
                return self.reply(200 if r.get("ok") else 400, r)
            if api == "/api/wizard/starter/bundle":
                import starter_bundle
                verb = data.get("action")
                if not isinstance(verb, str):
                    return self.reply(400, {"ok": False, "message": "开局数据操作无效。"})
                if verb in ("github", "import", "supplement", "delete") and (_cleanup_online() or _cleanup_busy()):
                    return self.reply(409, {"ok": False, "message": "请先下线，并等待当前开局数据任务结束。"})
                result = starter_bundle.action(verb, data)
                return self.reply(200 if result.get("ok") else 409, result)
            if api == "/api/old-data":
                import starter_cleanup
                import starter_setup
                if not consent_ok():
                    return self.reply(409, {"ok": False, "code": "risk_required", "message": wizard.RISK_REQUIRED})
                r = starter_cleanup.manual(xg_paths.DATA, starter_setup.account_snapshot() or (),
                                           data.get("action"), data.get("confirm"),
                                           current_game=xg_paths.GAME_VERSION,
                                           busy=lambda: _cleanup_online() or _cleanup_busy())
                return self.reply(200 if r.get("ok") else 409, r)
            if api == "/api/wizard/starter/start":
                import starter_setup
                if _cleanup_online() or _cleanup_busy():
                    return self.reply(409, {"ok": False, "message": "请先下线，并等待当前资源任务结束。"})
                r = starter_setup.start(data.get("approval"), data.get("confirm"))
                return self.reply(202 if r.get("ok") else 409, r)
            if api == "/api/wizard/ai/done":
                r = wizard.ai_done()
                return self.reply(200 if r.get("ok") else 400, r)
            if api == "/api/wizard/owner":
                r = wizard.owner_done(data.get("uuid"), data.get("title") or "",
                                      data.get("persona") or "")
                return self.reply(200 if r.get("ok") else 400, r)
            if api == "/api/wizard/finish":
                r = wizard.finish()
                return self.reply(200 if r.get("ok") else 400, r)
            if api == "/api/autostart":
                want = bool(data.get("enabled"))
                r = autostart.enable() if want else autostart.disable()
                return self.reply(200 if r.get("ok") else 500, r)
            if api in ("/start", "/go"):
                import starter_setup
                if starter_setup.busy():
                    return self.reply(409, {"ok": False, "message": "开局数据正在准备，请等待完成后再上线。"})
                if starter_setup.blocks_online(xg_account.active_id()):
                    return self.reply(409, _starter_block_reply())
                target = int(data.get("map") or xg_runtime.HOME)
                try:
                    m = go_map(target)
                except (ValueError, RuntimeError) as exc:
                    return self.reply(409, {"ok": False, "message": str(exc)})
                msg = ("小光正在回遇境，大约半分钟" if target == xg_runtime.HOME
                       else f"小光正在前往「{m['name']}」，大约半分钟")
                return self.reply(200, {"ok": True, "going": target, "message": msg})
            if api == "/api/restart_service":
                # 原地重启后台进程：**必须沿用当前端口**。启动器是用 --port 0（随机端口）
                # 起的，端口记在 control/web.json；直接复用 argv 会换到新随机端口，
                # 页面就变成"无法访问此网站"。
                try:
                    port_now = int(self.server.server_address[1])
                except Exception:
                    port_now = 0
                argv = []
                skip_next = False
                for a in sys.argv[1:]:
                    if skip_next:
                        skip_next = False
                        continue
                    if a == "--port":
                        skip_next = True
                        continue
                    argv.append(a)
                if port_now:
                    argv += ["--port", str(port_now)]
                # 令牌必须原样带上：启动器是用环境变量 XG_WEB_TOKEN 传的，而 main() 启动时
                # 已经把它 pop 掉了；execv 后进程读不到，会退回去读 control/api.token，
                # 结果和页面里的 cookie 对不上 → “本机令牌失效了”。
                try:
                    tokn = self.token()
                except Exception:
                    tokn = ""
                if tokn:
                    argv += ["--token", tokn]
                # 让新进程起来后把小光也重启一遍（按钮语义 = 重启小光 + 后台）
                try:
                    if consent_ok():
                        (xg_paths.CONTROL / "restart_bot_pending").write_text("1", encoding="utf-8")
                except OSError:
                    pass
                script = str(Path(__file__).resolve())

                def _reexec():
                    try:
                        sys.stdout.flush()
                        sys.stderr.flush()
                    except Exception:
                        pass
                    try:
                        os.execv(sys.executable, [sys.executable, "-B", script] + argv)
                    except Exception as exc:  # noqa: BLE001
                        try:
                            (xg_paths.LOGS / "control_api.log").open("a", encoding="utf-8").write(
                                json.dumps({"event": "restart_service_exec_failed", "error": str(exc)[:200]}) + chr(10))
                        except Exception:
                            pass
                threading.Timer(1.0, _reexec).start()
                return self.reply(200, {"ok": True, "port": port_now,
                                        "message": "后台正在重启（端口 %d），3 秒后自动刷新页面" % port_now})
            if api == "/restart":
                import starter_setup
                if starter_setup.blocks_online(xg_account.active_id()):
                    return self.reply(409, _starter_block_reply())
                cur = status()
                target = int(data.get("map") or cur["map"] or xg_runtime.HOME)
                stop_little_light()
                time.sleep(1)
                try:
                    go_map(target)
                except (ValueError, RuntimeError) as exc:
                    return self.reply(409, {"ok": False, "message": str(exc)})
                return self.reply(200, {"ok": True, "going": target, "message": "小光正在原地重连，大约半分钟"})
            if api == "/stop":
                did = stop_little_light()
                return self.reply(200, {"ok": True, "message": "已下线" if did else "本来就不在线"})
            if api == "/ai":
                try:
                    st = llm_providers.save_settings(data)
                except llm_providers.ProviderError as exc:
                    return self.reply(400, {"ok": False, "message": exc.message})
                except Exception as exc:
                    return self.reply(500, {"ok": False,
                                            "message": llm_providers._scrub(f"保存失败：{type(exc).__name__}")})
                running = chat_running()
                out = {"ok": True, **llm_providers.settings_status(st),
                       "chat_running": running, "restart_required": running}
                if running:
                    out["message"] = "已保存。聊天进程正在运行，点“重启聊天生效”让新接口马上生效。"
                elif st.configured:
                    out["message"] = "已保存。下次启动聊天就会用这个接口。"
                else:
                    out["message"] = "已保存，但还没配齐（服务商/地址/模型/Key），聊天暂时用不了。"
                return self.reply(200, out)
            if api == "/chat/restart":
                code_, out = _run([xg_paths.LAUNCHER / "xg_ctl.py", "restart-chat"], timeout=90)
                doc = _last_json(out) or {}
                ok = code_ == 0 and doc.get("ok") is not False
                return self.reply(200 if ok else 500, {
                    "ok": ok, "message": "聊天已重启，新设置已生效" if ok else "重启聊天失败",
                    "detail": re.sub(r"\s+", " ", out)[-300:] if not ok else ""})
            if api in ("/api/accounts/auto-renew", "/accounts/remark", "/accounts/renew", "/renew"):
                def unique_fields(pairs):
                    result = dict(pairs)
                    if len(result) != len(pairs):
                        raise ValueError("duplicate field")
                    return result
                try:
                    if n < 0 or n > 4096 or n != len(raw):
                        raise ValueError("invalid length")
                    data = json.loads(raw or b"{}", object_pairs_hook=unique_fields)
                except (ValueError, UnicodeError):
                    return self.reply(400, {"ok": False, "error": "invalid_request"})
            if api == "/api/accounts/auto-renew":
                import account_renewal
                return self.reply(*account_renewal.preference("set", data))
            if api in ("/renew", "/accounts/renew"):
                if (set(data) != {"account"} and not (api == "/renew" and not data)):
                    return self.reply(400, {"ok": False, "error": "invalid_request", "message": "续期请求参数不正确"})
                identity = data["account"] if "account" in data else xg_account.active_id()
                out = renew_account(identity)
                return self.reply(200 if out.get("ok") else 409, out)
            if api == "/accounts/delete":
                out = delete_account(data.get("account"), data.get("confirm"))
                return self.reply(200 if out.get("ok") else 409, out)
            if api == "/accounts/remark":
                if set(data) != {"account", "nickname"} or not isinstance(data["nickname"], str):
                    return self.reply(400, {"ok": False, "error": "invalid_request", "message": "备注请求参数不正确"})
                out = account_cmd("remark", {"account": data["account"], "nickname": data["nickname"]})
                return self.reply(200 if out.get("ok") else 400, out)
            if api == "/memory/reset":
                code, result = _reset_memory(data.get("scope"))
                return self.reply(code, result)
            if api in ("/personas/select", "/personas/save", "/personas/delete"):
                if api == "/personas/select":
                    out = persona_cmd("select", str(data.get("persona", "")))
                elif api == "/personas/delete":
                    out = persona_cmd("delete", str(data.get("persona", "")))
                else:
                    out = persona_cmd("save", stdin=json.dumps(
                        {"id": data.get("persona") or "", "name": data.get("name") or "",
                         "prompt": data.get("prompt") or ""}, ensure_ascii=False))
                return self.reply(200 if out.get("ok") else 400, out)
            if api == "/owner/title":
                t = str(data.get("title") or "")
                if data.get("check") is True:
                    ok, why = owner_title.check(t)
                    return self.reply(200, {"ok": ok, "message": why})
                ok, why = owner_title.set_title(t)
                if not ok:
                    return self.reply(400, {"ok": False, "message": why})
                running = chat_running()
                message = why + ("。点“重启聊天生效”使用新称呼，不影响游戏连接。" if running
                                 else "。下次启动聊天生效。")
                return self.reply(200, {"ok": True, "message": message, "title": owner_title.get(),
                                        "chat_running": running, "restart_required": running})
            if api == "/owner":
                uuid = str(data.get("uuid") or "").strip()
                if not xg_account.UUID_RE.fullmatch(uuid):
                    return self.reply(400, {"ok": False, "message": "uuid 形状不对"})
                xg_paths.write_text(xg_paths.OWNER_UUID, uuid + "\n")
                return self.reply(200, {"ok": True, "message": "已设为主人，下次上线生效"})
            if api == "/accounts/select":
                import starter_setup
                if starter_setup.busy():
                    return self.reply(409, {"ok": False, "message": "请等待开局数据安装完成或取消下载后再切换账号。"})
                if xg_runtime.going():
                    return self.reply(409, {"ok": False, "error": "startup_pending", "message": "正在上线或换图，请稍后再切换账号。"})
                acc_id = str(data.get("account") or "")
                problem = _check_switch(acc_id)
                if problem:
                    return self.reply(400, _failure_hint({"ok": False, "message": problem}))
                row = xg_account.account_by_id(acc_id)
                if row is None:
                    return self.reply(400, {"ok": False, "message": "没有这个账号"})
                banned, until = xg_account.ban_status(row)
                if banned:
                    return self.reply(409, {"ok": False, "message": "这个号被封了，不能切"})
                try:
                    xg_paths.write_text(xg_paths.ACTIVE_ACCOUNT, acc_id + "\n")
                except OSError:
                    return self.reply(500, {"ok": False, "error": "account_write_failed",
                                            "message": "无法保存当前账号，未切换。请检查文件占用、写入权限和磁盘空间。"})
                xg_account.cache_clear()
                xg_runtime.refresh(acc_id)
                kill_chats()
                return self.reply(200, {"ok": True, "active": acc_id,
                                        "message": f"已切换到 {row.get('alias') or acc_id}，点上线就用新号"})
            routes = {"/login/send-sms": ("send", ("mobile", "platform")),
                      "/login/verify": ("verify", ("pending", "code")),
                      "/login/email": ("email", ("email", "password", "platform", "remember")),
                      "/login/confirm-sms": ("confirm", ("ticket",))}
            if api in routes:
                cmd, keys = routes[api]
                out = account_cmd(cmd, {k: data[k] for k in keys if k in data})
                return self.reply(200 if out.get("ok") else 400, out)
            return self.reply(404, {"error": "not_found"})
        except (ValueError, subprocess.TimeoutExpired) as exc:
            return self.reply(400, {"ok": False, "message": str(exc)[:200]})
        except OSError:
            return self.reply(500, {"ok": False, "error": "local_io_failed",
                                    "message": "本地读写失败，请检查文件占用、权限和磁盘空间。"})
        finally:
            LOCK.release()


def _write_web_json(port, token):
    doc = {"port": int(port), "token": token, "cookie_name": COOKIE, "pid": os.getpid(),
           "create_time": (xg_proc.identity(os.getpid()) or {}).get("create_time"),
           "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "version": 1}
    xg_paths.write_json(xg_paths.WEB_JSON, doc)


def _monitor_loop(stop_evt):
    """自动清理在任务空闲且离线时才运行。"""
    import starter_cleanup
    import starter_setup

    def busy():
        return _cleanup_busy() or _cleanup_online()

    while not stop_evt.is_set():
        try:
            if (not LOCK.locked() and consent_ok()
                    and starter_cleanup.automatic_due(xg_paths.DATA, starter_setup.account_snapshot,
                                                      current_game=xg_paths.GAME_VERSION, busy=busy)
                    and LOCK.automatic()):
                try:
                    # 锁外只做跳过判断；此处重新读取账号、离线状态和所有删除凭据。
                    if consent_ok() and not LOCK.interrupt.is_set():
                        starter_cleanup.sweep(xg_paths.DATA, starter_setup.account_snapshot() or (),
                                              current_game=xg_paths.GAME_VERSION, busy=busy,
                                              interrupted=lambda: LOCK.interrupt.is_set() or stop_evt.is_set())
                finally:
                    LOCK.release()
        except Exception:
            pass
        stop_evt.wait(5.0)


def main(argv=None):
    global _SERVER
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--token", default="")
    a = ap.parse_args(argv)
    from xg_gamedata.bundle_location import ensure_at_startup
    ensure_at_startup()
    xg_paths.ensure_dirs()
    token = a.token or os.environ.pop("XG_WEB_TOKEN", "")
    if not token:
        # 服务器兼容：sky-play 读 DATA/control/api.token（同一份）。没有就生成。
        try:
            token = Path(xg_paths.long_path(xg_paths.CONTROL / "api.token")).read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
        if not token:
            token = secrets.token_urlsafe(24)
            xg_paths.write_text(xg_paths.CONTROL / "api.token", token + "\n")
            xg_paths.private(xg_paths.CONTROL / "api.token")
    Handler.server_token = token
    Handler.started_at = time.time()
    from xg_gamedata.bootstrap import recover_migration
    recover_migration(xg_paths.DATA)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    _SERVER = srv
    port = srv.server_address[1]
    _write_web_json(port, Handler.server_token)

    # 热更后首次启动：把旧版迁移出的 0171 目录（terrainfix.41）原地升级到新证据，
    # 经真实运行时校验后刷新开局回执，免去用户重新准备开局数据。后台执行，不阻塞页面。
    def _upgrade_legacy_catalogs():
        try:
            from xg_gamedata.bootstrap import upgrade_legacy_catalogs
            upgrade_legacy_catalogs(xg_paths.DATA)
        except Exception:
            pass
    try:
        if consent_ok():
            threading.Thread(target=_upgrade_legacy_catalogs, name="legacy-catalog-upgrade", daemon=True).start()
    except Exception:
        pass
    # 上次点“重启后台”留下的标记：起来后把小光也重启一遍
    try:
        _flag = xg_paths.CONTROL / "restart_bot_pending"
        if _flag.exists():
            _flag.unlink()
            def _restart_bot_soon():
                time.sleep(2.0)
                try:
                    if LOCK.request("/restart", {}):
                        return
                    try:
                        if not consent_ok() or _cleanup_busy():
                            return
                        stop_little_light()
                        time.sleep(1.0)
                        _cur = status()
                        go_map(int(_cur.get("map") or xg_runtime.HOME))
                    finally:
                        LOCK.release()
                except Exception:
                    pass
            threading.Thread(target=_restart_bot_soon, daemon=True).start()
    except Exception:
        pass
    print(json.dumps({"event": "control_api_started", "port": port, "pid": os.getpid(),
                      "web": str(xg_paths.WEB_JSON), "data": str(xg_paths.DATA)}, ensure_ascii=False), flush=True)
    stop_evt = threading.Event()
    threading.Thread(target=_monitor_loop, args=(stop_evt,), daemon=True).start()
    _start_parent_watchdog(stop_evt)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_evt.set()
        _SERVER = None
        try:
            doc = xg_paths.read_json(xg_paths.WEB_JSON, None)
            if isinstance(doc, dict) and doc.get("pid") == os.getpid():
                Path(xg_paths.long_path(xg_paths.WEB_JSON)).unlink()
        except OSError:
            pass
        try:
            srv.server_close()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
