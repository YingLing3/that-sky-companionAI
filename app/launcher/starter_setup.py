"""One approved download and transactional preparation for all local accounts."""
from __future__ import annotations

import secrets
import subprocess
import threading
import time

import xg_account
import xg_paths
from xg_gamedata import bootstrap, pack_download


MESSAGES = {
    "gamedata_auth": "请先登录小光服务账号，并确认订阅有效。",
    "gamedata_network": "未能连接资源服务，检查连接后重试。",
    "gamedata_manifest": "资源清单无效，请刷新后重试。",
    "gamedata_archive": "压缩包内容无效，未用于开局。",
    "gamedata_integrity": "下载校验失败，请重试。",
    "gamedata_storage": "本机文件不可写或被占用，请关闭占用程序后重试。",
    "gamedata_space": "本机可用空间不足，请清理空间后重试。",
    "gamedata_cancelled": "已取消。可重新查看大小并继续下载。",
    "gamedata_busy": "正在处理另一批数据，请稍后重试。",
    "gamedata_plan_changed": "资源清单或本机游戏号已变化，请重新查看大小并确认。",
    "gamedata_consent_required": "请先确认下载大小。",
    "bootstrap_account_changed": "本机游戏号在准备过程中变化；此前的数据未切换，请重新查看大小。",
}

_lock = threading.Lock()
_offer = None
_task = {}
_cancel = None


def _reply_error(code, message=None):
    return {"ok": False, "code": code, "message": message or MESSAGES.get(
        code, "未能准备开局数据；已有数据保留，可重试。")}


def _account():
    identity = xg_account.active_id()
    row = xg_account.account_by_id(identity)
    if row and row.get("user_uuid"):
        return identity, row["user_uuid"]


def account_snapshot():
    """Only public account identifiers; missing or conflicting rows fail closed."""
    rows = xg_account._items()
    out = []
    try:
        for row in rows:
            pair = row.get("id"), row.get("user_uuid")
            bootstrap._identity(*pair)
            out.append(pair)
        if (len({a.lower() for a, _ in out}) != len(out)
                or len({u.lower().replace("-", "") for _, u in out}) != len(out)):
            return ()
    except (ValueError, TypeError):
        return ()
    return tuple(sorted(out))


def _store():
    return pack_download.service_store(xg_paths.DATA / "gamedata-packs")


def terrain_complete():
    """Cheap page/status check; the migration worker verifies actual asset bytes."""
    return pack_download.PackStore(xg_paths.DATA / "gamedata-packs").present(purpose="online")


def all_ready(accounts=None):
    accounts = account_snapshot() if accounts is None else accounts
    if not accounts or not terrain_complete():
        return False
    pack_generation = bootstrap.pack_generation(xg_paths.DATA)
    return bool(pack_generation and all(
        bootstrap.ready_for_pack(xg_paths.DATA, *account, pack_generation) for account in accounts))


def blocks_online(identity):
    """Keep legacy fallback during migration; downloaded profiles need all terrain."""
    row = xg_account.account_by_id(identity) or {}
    return bool(row.get("user_uuid") and bootstrap.is_bound(xg_paths.DATA, identity, row["user_uuid"])
                and not terrain_complete())


def state():
    with _lock:
        return {key: val for key, val in _task.items() if key != "_accounts"}


def busy(identity=None):
    with _lock:
        return bool(_task.get("running") and
                    (identity is None or identity in _task.get("_accounts", ())))


def plan():
    global _offer
    account = _account()
    accounts = account_snapshot()
    if not account or account not in accounts:
        return _reply_error("starter_account", "请先选择有效的游戏号，并确认本机账号资料完整。")
    with _lock:
        if _task.get("running"):
            return _reply_error("gamedata_busy")
        _offer = None
    try:
        store = _store()
        preview = store.plan(purpose="online")
        if not preview["count"] and all_ready(accounts):
            return {"ok": True, "existing": True, "accountCount": len(accounts),
                    "bytes": 0, "message": "全部游戏号的开局数据与地形已准备好。"}
    except pack_download.PackDownloadError as exc:
        return _reply_error(exc.code)
    except (OSError, ValueError, RuntimeError, KeyError):
        return _reply_error("starter_plan")
    with _lock:
        if _task.get("running"):
            return _reply_error("gamedata_busy")
        if account != _account() or accounts != account_snapshot():
            return _reply_error("gamedata_plan_changed")
        approval = secrets.token_urlsafe(24)
        _offer = (approval, account, accounts, preview["key"], preview["total"], time.monotonic())
    return {"ok": True, "approval": approval, "account": account[0], "accountCount": len(accounts),
            "bytes": preview["total"], "count": preview["count"], "build": preview["build"]}


def start(approval, confirm):
    global _offer, _task, _cancel
    if confirm is not True or not isinstance(approval, str):
        return _reply_error("gamedata_consent_required")
    account = _account()
    accounts = account_snapshot()
    with _lock:
        if _task.get("running"):
            return _reply_error("gamedata_busy")
        if (not _offer or approval != _offer[0] or account != _offer[1] or accounts != _offer[2]
                or time.monotonic() - _offer[5] > 600):
            return _reply_error("gamedata_plan_changed")
        _, _, _, key, total, _ = _offer
        _offer = None
        _cancel = threading.Event()
        _task = {"ok": True, "running": True, "account": account[0], "stage": "download",
                 "accountCount": len(accounts), "_accounts": tuple(aid for aid, _ in accounts),
                 "bytes": 0, "total": total, "message": "正在下载开局数据和全部地图地形…"}
        initial = {key: val for key, val in _task.items() if key != "_accounts"}
        threading.Thread(target=_run, args=(account, accounts, key, _cancel),
                         daemon=True, name="starter-setup").start()
        return initial


def cancel():
    with _lock:
        if _task.get("running") and _task.get("stage") == "download":
            _cancel.set()
            _task["message"] = "正在取消下载…"
            return {"ok": True, "message": "正在取消…"}
    return _reply_error("starter_not_cancellable", "当前没有可取消的下载，或正在校验并提交开局数据。")


def _run(account, accounts, key, stop):
    def download_progress(_label, current, total):
        with _lock:
            _task.update(bytes=current, total=total)

    def ready_to_commit():
        return account == _account() and accounts == account_snapshot()

    def verify_progress(done, total):
        with _lock:
            _task.update(accountsDone=done, accountCount=total,
                         message=f"正在校验开局数据：{done}/{total} 个游戏号。")

    def prepare():
        store = _store()
        store.execute(key, purpose="online", progress=download_progress, cancelled=stop.is_set)
        with _lock:
            if stop.is_set():
                raise pack_download.PackDownloadError("gamedata_cancelled")
            _task.update(stage="install", accountsDone=0, message="正在校验下载的开局数据与全部地形…")
        packs = store.installed(purpose="online")
        if not packs or not packs.get(bootstrap.PACKAGE):
            raise pack_download.PackDownloadError("gamedata_integrity")
        if not ready_to_commit():
            raise bootstrap.BootstrapError("bootstrap_account_changed")
        return packs

    try:
        result = bootstrap.migrate_all(xg_paths.DATA, accounts, prepare=prepare,
                                       can_commit=ready_to_commit, progress=verify_progress)
        xg_account.cache_clear()
        result.update(message="全部游戏号的开局数据与地形已准备好。")
    except pack_download.PackDownloadError as exc:
        result = _reply_error(exc.code)
    except bootstrap.BootstrapError as exc:
        result = _reply_error(exc.code)
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.TimeoutExpired):
        result = _reply_error("starter_install")
    finally:
        with _lock:
            _task.update(locals().get("result") or _reply_error("starter_install"),
                         running=False, stage="done")
            _task.pop("_accounts", None)
