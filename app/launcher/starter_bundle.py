"""Desktop step four: read-only discovery, explicit transfer and migration using the existing pack store."""
from __future__ import annotations

from collections import deque
from hashlib import sha256
from pathlib import Path
import secrets
import threading
import time

import starter_setup as setup
from xg_gamedata import bundle_location as location, bundle_network as network, pack_download as pd

# Cache only public notice fields. A polling tab never initiates a pack transfer.
_catalog_lock = threading.Lock()
_catalog = {"notice": None, "noticeAt": 0., "probeAt": 0., "probe": {},
            "reading": False, "checking": False, "noticeError": "", "probeName": None}


def _start_bg(fn, name, *args):
    threading.Thread(target=fn, args=args, name=name, daemon=True).start()


def _read():
    try:
        result, error = network.fetch_notice(), ""
    except pd.PackDownloadError as exc:
        result, error = None, exc.code
    except Exception:
        result, error = None, "bundle_notice_unavailable"
    with _catalog_lock:
        _catalog.update(notice=result, noticeError=error, noticeAt=time.monotonic(), reading=False)


def _probe(name):
    try:
        found = location.detect(name)
    except (OSError, ValueError, RuntimeError):
        found = {"code": "gamedata_storage"}
    with _catalog_lock:
        _catalog.update(probe=found, checking=False, probeAt=time.monotonic(), probeName=name)


def catalog(refresh=False):
    with _catalog_lock:
        now = time.monotonic()
        notice = _catalog["notice"]
        name = notice["fileName"] if notice else None
        age = now - _catalog["noticeAt"]
        if not _catalog["reading"] and (not _catalog["noticeAt"] or age > (600 if notice else 30)
                                        or refresh and age > 2):
            _catalog["reading"] = True
            try:
                _start_bg(_read, "starter-notice")
            except RuntimeError:
                _catalog.update(reading=False, noticeError="bundle_notice_unavailable", noticeAt=now)
        if not _catalog["checking"] and (not _catalog["probeAt"] or name != _catalog["probeName"]
                                         or now - _catalog["probeAt"] >= 2):
            _catalog["checking"] = True
            try:
                _start_bg(_probe, "starter-file-search", name)
            except RuntimeError:
                _catalog.update(checking=False, probe={"code": "gamedata_storage"}, probeAt=now)
        probe = dict(_catalog["probe"])
        if _catalog["probeName"] != name:
            probe.update(path="", wrongName=False)
        code = _catalog["noticeError"]
        return {"ok": True, "notice": {k: notice[k] for k in ("fileName","size","sha256","build")} if notice else None,
                "noticeLoading": _catalog["reading"], "noticeError": setup.MESSAGES.get(code, "") if code else "",
                "probe": probe, "task": setup.state()}


def _notice(expected):
    with _catalog_lock:
        item = _catalog["notice"]
        if not item or time.monotonic() - _catalog["noticeAt"] > 600:
            raise pd.PackDownloadError("bundle_notice_unavailable")
        if expected != item["sha256"]:
            raise pd.PackDownloadError("gamedata_plan_changed")
        return dict(item)


def _init_locked(account, accounts, mode, size):
    setup._offer = None
    stop = setup._cancel = threading.Event()
    setup._task = {"ok": True, "running": True, "account": account[0], "accountCount": len(accounts),
                   "_accounts": tuple(row[0] for row in accounts), "_started": time.monotonic(),
                   "_samples": deque(maxlen=5), "_wire": 0, "stage": "download", "phase":"preflight",
                   "source":mode,"bytes":0, "total":size, "message":"正在准备开局数据…"}
    return stop


def _begin(action, data):
    if data.get("confirm") is not True:
        return setup._reply_error("gamedata_consent_required")
    account = setup._account()
    accounts = setup.account_snapshot()
    if not account or account not in accounts:
        return setup._reply_error("starter_account","请先选择有效的游戏号，再准备开局数据。")
    if action == "github":
        notice = _notice(data.get("sha256"))
    else:
        with _catalog_lock:
            notice = dict(_catalog["notice"]) if _catalog["notice"] else None
    with setup._lock:
        if setup._task.get("running"):
            return setup._reply_error("gamedata_busy")
        waiting = setup._task.get("_supplement")
        if action == "supplement" and (not waiting or waiting["id"] != data.get("approval")
                or waiting["account"] != account or waiting["accounts"] != accounts
                or time.monotonic() - waiting["created"] > 600):
            return setup._reply_error("gamedata_plan_changed")
        size = notice["size"] if action=="github" else (waiting["bytes"] if action=="supplement" else 0)
        stop = _init_locked(account, accounts, action, size)
        try:
            if action == "supplement":
                _start_bg(setup._run,"starter-patch-missing",account,accounts,waiting["key"],stop,
                          waiting["allowed"],waiting["receipt"])
            else:
                _start_bg(_work,"starter-bundle",account,accounts,stop,action,notice,
                          action == "import" and data.get("bundled") is True)
        except RuntimeError:
            setup._task.update(setup._reply_error("starter_install"), running=False, stage="done")
        return setup._snapshot()


def _work(account, accounts, stop, action, notice, bundled=False):
    def progress(label, done, total):
        with setup._lock:
            setup._task.update(label=label,bytes=done,total=total)

    def received(ev):
        with setup._lock:
            job = setup._task
            wire = ev["wireBytes"]
            delta = max(0,wire-job["_wire"])
            samples, tick = job["_samples"], int(time.monotonic())
            if delta:
                if samples and samples[-1][0] == tick:
                    delta += samples.pop()[1]
                samples.append((tick,delta))
            phase=ev["phase"]
            job.update(_wire=wire,phase=phase,pack=ev["pack"],label=ev["label"],attempt=ev["attempt"])
            if ev.get("suggestQuark"):
                job["suggestQuark"] = True
            if phase == "retry":
                job["_retry_at"] = time.monotonic()+ev.get("retryIn",0)
            job["message"] = ("GitHub 下载停滞或已多次中断，可改用夸克网盘。" if job.get("suggestQuark")
                              else "正在校验 GitHub 整包…" if phase=="verify" else "正在从 GitHub 下载开局数据…")

    try:
        if action=="github":
            source=network.download_github(notice,location.inbox(),progress=progress,transfer_event=received,cancelled=stop.is_set)
        else:
            found=location.detect(notice["fileName"] if notice else None)
            if not found.get("path"):
                raise pd.PackDownloadError(found.get("code") or ("bundle_filename" if found.get("wrongName") else "bundle_not_found"))
            source=Path(found["path"])
            if bundled:
                from xg_gamedata.bundle_import import safe_chain
                if not found.get("bundled") or safe_chain(source).st_size != location.BUNDLED_SIZE:
                    raise pd.PackDownloadError("gamedata_plan_changed")
                with setup._lock:
                    setup._task.update(stage="import", phase="verify", message="正在校验随包数据…")
                digest = sha256()
                done = 0
                with source.open("rb") as stream:
                    while block := stream.read(1024 * 1024):
                        if stop.is_set():
                            raise pd.PackDownloadError("gamedata_cancelled")
                        done += len(block)
                        if done > location.BUNDLED_SIZE:
                            break
                        digest.update(block)
                        progress("433999", done, location.BUNDLED_SIZE)
                if done != location.BUNDLED_SIZE or digest.hexdigest() != location.BUNDLED_SHA256:
                    raise pd.PackDownloadError("bundle_local_digest")
        try:
            receipt = location.deletion_receipt(source)
        except (OSError,ValueError,RuntimeError):
            receipt = None   # Downloads and extracted directories are never deletion candidates.
        with setup._lock:
            setup._task.update(phase="import",stage="import",pack="",label="",bytes=0,total=0,
                               message="正在按服务器在线清单核验并导入开局数据…")
        seeded=setup._store().seed_bundle(source,purpose="online",progress=progress,cancelled=stop.is_set)
        if action=="github" and (seeded["bundleManifestSha256"]!=notice["manifestSha256"] or seeded["bundleBuild"]!=notice["build"]):
            raise pd.PackDownloadError("bundle_manifest")
        if stop.is_set():
            raise pd.PackDownloadError("gamedata_cancelled")
        if account!=setup._account() or accounts!=setup.account_snapshot():
            raise pd.PackDownloadError("gamedata_plan_changed")
        missing=seeded["missing"]; key=seeded["plan"]["key"]
        if missing:
            with setup._lock:
                if stop.is_set():
                    raise pd.PackDownloadError("gamedata_cancelled")
                token=secrets.token_urlsafe(24)
                setup._task.update(ok=True,running=False,stage="supplement",supplementId=token,
                                   missing=list(missing),mismatch=seeded["mismatch"],missingBytes=seeded["missingBytes"],
                                   outdatedBundle=seeded["stale"],message="可用的开局数据已保留，等待确认补齐。",
                                   _supplement={"id":token,"created":time.monotonic(),"key":key,"allowed":tuple(missing),
                                                "bytes":seeded["missingBytes"],"receipt":receipt,
                                                "account":account,"accounts":accounts})
            return
        with setup._lock:
            setup._task.update(stage="download",phase="verify",message="正在校验已导入的开局数据…",
                               _wire=0,_samples=deque(maxlen=5))
        setup._run(account,accounts,key,stop,(),receipt)
        return
    except pd.PackDownloadError as exc:
        failure=setup._reply_error(exc.code)
    except Exception:
        failure=setup._reply_error("starter_install")
    with setup._lock:
        setup._task.update(failure,running=False,stage="done")
        if failure.get("code") == "bundle_local_digest":
            setup._task["message"] = "随包文件校验不符。请重新解压，或按普通整包导入，仅复用在线清单验证通过的部分。"
        if action=="github" and failure.get("code","").startswith("bundle_github"):
            setup._task["suggestQuark"] = True


def action(verb,data):
    try:
        if verb=="refresh":
            return catalog(refresh=True)
        if verb=="folder":
            return location.open_folder()
        if verb=="quark":
            return location.open_quark(_notice(data.get("sha256"))["url"])
        if verb in ("github","import","supplement"):
            return _begin(verb,data)
        if verb=="delete":
            with setup._lock:
                receipt=setup._task.get("_deleteReceipt")
                if (data.get("confirm") is not True or not receipt or setup._task.get("running")
                        or setup._task.get("deleteId")!=data.get("ticket")):
                    return setup._reply_error("bundle_delete_expired")
                setup._task.pop("_deleteReceipt",None)
                setup._task.pop("deleteId",None)
            return location.delete_bundle(receipt)
        return setup._reply_error("bundle_action","未知的开局数据操作。")
    except pd.PackDownloadError as exc:
        return setup._reply_error(exc.code)
    except (ValueError,RuntimeError,OSError):
        return setup._reply_error("gamedata_storage")

