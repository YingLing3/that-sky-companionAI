"""One approved download and transactional preparation for all local accounts."""
from __future__ import annotations

from collections import deque
import math
import secrets
import subprocess
import threading
import time

import xg_account
import xg_paths
from xg_gamedata import bootstrap, common, pack_download
from xg_gamedata.terrain_packs import SOURCE_BUILD


MESSAGES = {
    "gamedata_version": "当前开局数据要求 0.17.1-433999，请清除 XG_GAME_VERSION 旧版覆盖后重启。",
    "gamedata_auth": "请先登录小光服务账号，并确认订阅有效。",
    "gamedata_network": "网络连接多次中断。请检查网络或加速器后点“重试”；已下载的部分会保留。",
    "gamedata_download_stalled": "多次连接超时或没有收到新数据。请检查网络或加速器后点“重试”；已下载的部分会保留。",
    "gamedata_pack_missing": "服务器上缺少所需资源包。请稍后点“重试”，或联系维护者；已下载的部分会保留。",
    "gamedata_rate_limited": "下载请求已被服务限流。请稍后点“重试”；已下载的部分会保留。",
    "gamedata_service_unavailable": "资源服务暂不可用。请稍后点“重试”；已下载的部分会保留。",
    "gamedata_manifest_timeout": "读取资源清单超时。请检查网络后点“重试”；已下载的部分会保留。",
    "bundle_notice_unavailable": "暂时读不到开局数据公告。请稍后刷新，或从小光服务器下载（较慢）。",
    "bundle_notice_invalid": "开局数据公告无效。请刷新或使用小光服务器下载。",
    "bundle_quark_url": "公告中的夸克分享地址无效，未打开。请刷新公告或使用服务器下载。",
    "bundle_github_url": "GitHub 下载地址或跳转不受信任，已停止。请改用夸克网盘。",
    "bundle_github_failed": "GitHub 下载多次失败。可保留断点重试，或改用夸克网盘。",
    "bundle_github_digest": "GitHub 整包的大小或 SHA-256 不符，未导入。请重新下载或改用夸克。",
    "bundle_github_conflict": "开局数据目录已有同名文件但校验不符。请移走该文件，再点击自动下载。",
    "bundle_incomplete": "开局数据整包不完整，可能还在下载。请在夸克里确认下载完成，必要时重新下载。",
    "bundle_folder_unavailable": "开局数据目录不可用。请检查安装目录的写入权限和磁盘空间。",
    "bundle_folder_crowded": "开局数据目录中的文件太多。请把无关文件移走后再试。",
    "bundle_filename": "开局数据文件名不正确。请使用公告中的完整文件名，不用解压，也不要改名。",
    "bundle_manifest": "整包清单或版本无法识别。请重新下载公告所示开局数据。",
    "bundle_not_found": "尚未找到开局数据。请把下载好的 ZIP 放入下方完整路径，再点“我放好了，开始导入”。",
    "bundle_unsafe": "开局数据的目录、条目或大小不安全，已停止导入。请重新下载原始整包。",
    "bundle_delete_expired": "开局数据文件或任务已经变化，未删除。",
    "starter_plan": "未能读取清单或校验本地缓存，请点“重试”重新查看大小。",
    "starter_plan_expired": "这次预检已失效，请点“重试”重新查看大小。",
    "starter_install": "准备开局数据失败，请点“重试”；已通过校验的下载可复用。",
    "starter_lock": "等待本机资源锁超时。请关闭其他正在准备资源的实例后点“重试”。",
    "starter_verify_timeout": "本机开局数据校验超时。请检查磁盘及可用空间后点“重试”。",
    "gamedata_map_missing": "资源清单缺少地图，未用于开局。请重新检查清单。",
    "gamedata_manifest": "资源清单无效，请刷新后重试。",
    "gamedata_archive": "压缩包内容无效，未用于开局。",
    "gamedata_integrity": "下载校验失败，请重试。",
    "gamedata_storage": "本机文件不可写或被占用，请关闭占用程序后重试。",
    "gamedata_space": "本机可用空间不足，请清理空间后重试。",
    "gamedata_cancelled": "已取消。可重新查看大小并继续下载。",
    "gamedata_busy": "正在处理另一批数据，请稍后重试。",
    "gamedata_plan_changed": "资源清单或本机游戏号已变化，请重新查看大小并确认。",
    "gamedata_consent_required": "请先确认下载大小。",
    "bootstrap_file_missing": "开局数据包缺少必要文件，已有数据已保留。请重新下载完整开局数据包；若仍失败，请将 starter-missing.log 发给维护者。",
    "bootstrap_account_changed": "本机游戏号在准备过程中变化；此前的数据未切换，请重新查看大小。",
}

_lock = threading.Lock()
_offer = None
_plan_job = {}
_task = {}
_cancel = None


def _reply_error(code, message=None):
    return {"ok": False, "code": code, "message": message or MESSAGES.get(
        code, f"开局数据准备失败（{code}）。已有数据保留，请点“重试”。")}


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


def _current_game():
    return xg_paths.GAME_VERSION == common.GAME_VERSION == f"{common.APK_VERSION}-{SOURCE_BUILD}"


def _store():
    if not _current_game():
        raise pack_download.PackDownloadError("gamedata_version")
    return pack_download.service_store(xg_paths.DATA / "gamedata-packs")


def terrain_complete():
    """Cheap page/status check; the migration worker verifies actual asset bytes."""
    return _current_game() and pack_download.PackStore(xg_paths.DATA / "gamedata-packs").present(
        purpose="online", expected_build=SOURCE_BUILD)


def all_ready(accounts=None):
    accounts = account_snapshot() if accounts is None else accounts
    if not accounts or not terrain_complete():
        return False
    pack_generation = bootstrap.pack_generation(xg_paths.DATA)
    return bool(pack_generation and all(
        bootstrap.ready_for_pack(xg_paths.DATA, *account, pack_generation) for account in accounts))


def blocks_online(identity):
    """所有号都只用下载的最新数据：没换好数据（还在用老录图）或地形不全都不上线。"""
    row = xg_account.account_by_id(identity) or {}
    return bool(row.get("user_uuid") and not (
        terrain_complete() and bootstrap.ready_for_pack(
            xg_paths.DATA, identity, row["user_uuid"], bootstrap.pack_generation(xg_paths.DATA))))


def _clock(seconds):
    m, s = divmod(max(0, int(seconds)), 60)
    return f"{m}:{s:02d}"


def _speed(n):
    return f"{n / 1024**2:.1f} MiB/s" if n >= 1024**2 else f"{n / 1024:.1f} KiB/s"


def _snapshot():
    # Caller holds _lock; no disk or service calls on the status path.
    task = {k: v for k, v in _task.items() if not k.startswith("_")}
    if not task.get("running"):
        return task
    now = time.monotonic()
    elapsed = max(0, now - _task["_started"])
    task["elapsedSeconds"] = int(elapsed)
    detail = [f"已用时 {_clock(elapsed)}"]
    if task["stage"] == "download":
        phase = task.get("phase")
        if task.get("pack"):
            detail.append(f"当前包：{task['label']}（{task['pack']}）" if task["label"] != task["pack"]
                          else f"当前包：{task['pack']}")
        # Wall-clock buckets of actual network bytes; resumed offsets and local verification
        # never inflate speed. Old buckets expire even when no callback is received.
        sec = int(now)
        size = sum(n for tick, n in _task["_samples"] if sec - tick < 5)
        window = max(0.25, min(elapsed, now - (sec - 4)))
        rate = int(size / window) if phase == "download" else 0
        remain = max(0, task["total"] - task["bytes"])
        eta = math.ceil(remain / rate) if rate else None
        task.update(bytesPerSecond=rate, etaSeconds=eta)
        detail.extend([f"速度 {_speed(rate)}", "预计剩余 " + (_clock(eta) if eta is not None else "待估算")])
        if phase == "retry":
            delay = max(0, math.ceil(_task["_retry_at"] - now))
            detail.append(f"{delay} 秒后重连" if delay else "正在重连")
    task["detail"] = " · ".join(detail)
    return task


def state():
    with _lock:
        return _snapshot()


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
        preview = store.plan(purpose="online", expected_build=SOURCE_BUILD)
        if not preview["count"] and not preview.get("needsCommit") and all_ready(accounts):
            return {"ok": True, "existing": True, "accountCount": len(accounts),
                    "bytes": 0, "message": "全部游戏号的开局数据与地形已准备好。"}
    except pack_download.PackDownloadError as exc:
        return _reply_error(exc.code)
    except (OSError, ValueError, RuntimeError, KeyError):
        return _reply_error("starter_plan")
    unchanged = account == _account() and accounts == account_snapshot()
    with _lock:
        if _task.get("running"):
            return _reply_error("gamedata_busy")
        if not unchanged:
            return _reply_error("gamedata_plan_changed")
        approval = secrets.token_urlsafe(24)
        _offer = (approval, account, accounts, preview["key"], preview["total"], time.monotonic())
    return {"ok": True, "approval": approval, "account": account[0], "accountCount": len(accounts),
            "bytes": preview["total"], "count": preview["count"], "build": preview["build"]}


def _plan_worker(job):
    try:
        result = plan()
    except Exception:
        result = _reply_error("starter_plan")
    with _lock:
        job["result"] = result


def background_plan(ticket=None):
    """Single flight cache verification; polling never refetches the manifest."""
    global _plan_job
    with _lock:
        job = _plan_job
        if ticket is not None:
            if not isinstance(ticket, str) or ticket != job.get("id"):
                return _reply_error("starter_plan_expired")
            if "result" in job:
                return job["result"]
        elif not job or "result" in job:
            job = _plan_job = {"id": secrets.token_urlsafe(18), "start": time.monotonic()}
            try:
                threading.Thread(target=_plan_worker, args=(job,), name="starter-preview", daemon=True).start()
            except RuntimeError:
                job["result"] = _reply_error("starter_plan")
                return job["result"]
        return {"ok": True, "planning": True, "planId": job["id"],
                "elapsedSeconds": int(time.monotonic() - job["start"])}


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
                 "bytes": 0, "total": total, "_started": time.monotonic(), "_samples": deque(maxlen=5),
                 "_wire": 0, "phase": "preflight", "message": "正在获取资源锁、复核清单及本地缓存…"}
        try:
            threading.Thread(target=_run, args=(account, accounts, key, _cancel),
                             daemon=True, name="starter-setup").start()
        except RuntimeError:
            _task.update(_reply_error("starter_install"), running=False, stage="done")
        return _snapshot()


def cancel():
    with _lock:
        if _task.get("running") and _task.get("stage") in {"download", "import"}:
            _cancel.set()
            _task["message"] = "正在取消下载…"
            return {"ok": True, "message": "正在取消…"}
    return _reply_error("starter_not_cancellable", "当前没有可取消的下载，或正在校验并提交开局数据。")


def _run(account, accounts, key, stop, approved_network=None, bundle_receipt=None):
    def download_progress(label, current, total):
        with _lock:
            _task.update(label=label, bytes=current, total=total)

    def transfer_event(event):
        now = time.monotonic()
        phase = event["phase"]
        with _lock:
            delta = max(0, event["wireBytes"] - _task["_wire"])
            _task["_wire"] = event["wireBytes"]
            samples, tick = _task["_samples"], int(now)
            if delta:
                if samples and samples[-1][0] == tick:
                    delta += samples.pop()[1]
                samples.append((tick, delta))
            _task.update(phase=phase, pack=event["pack"], label=event["label"], attempt=event["attempt"])
            if stop.is_set():
                return
            if phase == "retry":
                _task["_retry_at"] = now + event["retryIn"]
                cause = "连接停滞或超时" if event["reason"] in {"stall", "header_timeout"} else "连接中断或服务暂不可用"
                _task["message"] = f"{cause}（第 {event['attempt']} 次尝试）。已保留断点。"
            else:
                _task["message"] = "正在校验或解压当前包…" if phase == "verify" else "正在下载开局数据和全部地图地形…"

    def ready_to_commit():
        return account == _account() and accounts == account_snapshot()

    def verify_progress(done, total):
        with _lock:
            _task.update(accountsDone=done, accountCount=total,
                         message=f"正在校验开局数据：{done}/{total} 个游戏号。")

    store = receipt = None

    def prepare():
        nonlocal store, receipt
        store = _store()
        receipt = store.execute(key, purpose="online", expected_build=SOURCE_BUILD,
                                progress=download_progress, cancelled=stop.is_set,
                                transfer_event=transfer_event, defer_cleanup=True,
                                **({"approved_network": approved_network} if approved_network is not None else {}))
        with _lock:
            if stop.is_set():
                raise pack_download.PackDownloadError("gamedata_cancelled")
            _task.update(stage="install", accountsDone=0, message="正在校验下载的开局数据与全部地形…")
        packs = store.installed(purpose="online", expected_build=SOURCE_BUILD)
        if not packs or not packs.get(bootstrap.PACKAGE):
            raise pack_download.PackDownloadError("gamedata_integrity")
        if not ready_to_commit():
            raise bootstrap.BootstrapError("bootstrap_account_changed")
        return packs

    try:
        result = bootstrap.migrate_all(xg_paths.DATA, accounts, prepare=prepare,
                                       can_commit=ready_to_commit, progress=verify_progress)
        # Only the outer migration has made the pack index durable now. A failure/restart
        # before this point must leave verified archives available for the next attempt.
        if store is not None and result.get("ok"):
            store.cleanup_downloads(receipt)
        xg_account.cache_clear()
        result.update(message="全部游戏号的开局数据与地形已准备好。")
        if result.get("ok") and bundle_receipt:
            result.update(deleteId=secrets.token_urlsafe(24), _deleteReceipt=bundle_receipt)
            identity = getattr(bundle_receipt, "identity", ())
            if isinstance(identity, tuple) and len(identity) >= 3 and type(identity[2]) is int:
                result.update(deleteName=bundle_receipt.name, deleteBytes=identity[2])
    except pack_download.PackDownloadError as exc:
        result = _reply_error(exc.code)
    except bootstrap.BootstrapError as exc:
        result = _reply_error(exc.code)
    except subprocess.TimeoutExpired:
        result = _reply_error("starter_verify_timeout")
    except TimeoutError:
        result = _reply_error("starter_lock")
    except Exception:
        # Deliver even unexpected worker failures; do not return/log exception text (credentials).
        result = _reply_error("starter_install")
    finally:
        with _lock:
            _task.update(locals().get("result") or _reply_error("starter_install"),
                         running=False, stage="done")
            _task.pop("_accounts", None)
            if not _task.get("ok"):
                _task.pop("account", None)
