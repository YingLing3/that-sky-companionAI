# -*- coding: utf-8 -*-
"""首次设置：告知风险、选择账号、下载开局数据、设置 AI 和主人。"""
from __future__ import annotations

import re
import subprocess
import sys
import threading
import time
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
for _p in (str(APP), str(APP / "bot")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import xg_account
import xg_exec
import xg_paths

WIZARD_VERSION = 1
RISK_VERSION = 1
RISK_TEXT = (
    "第三方程序、直连网易服务器、账号可能被封（我们的号曾被判“使用外挂、脚本”封禁）、"
    "不得使用主号。请使用单独的账号，并自行承担风险。"
)
RISK_REQUIRED = "请先在设置向导第一步阅读并确认风险告知（不得使用主号）。"
DOWNLOAD_GUIDE = "请到“安装与资源”的“准备开局数据”下载或重试。"
STEP_IDS = ("risk", "service", "login", "starter", "ai", "owner", "finish")
LOCK = threading.RLock()


def consent_ok():
    record = _cfg().get("consent")
    if not isinstance(record, dict) or record.get("accepted") is not True:
        return False
    if "version" not in record:
        return True  # Clients that wrote explicit consent before recording its version.
    version = record["version"]
    return type(version) is int and version >= RISK_VERSION


def accept_consent(web_port):
    with LOCK:
        if consent_ok():
            return False
        cfg = _cfg()
        cfg["consent"] = {"accepted": True, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                          "version": RISK_VERSION, "text": RISK_TEXT}
        cfg.setdefault("web", {"port": web_port})
        xg_paths.save_config(cfg)
        return True


def _cfg():
    return xg_paths.config() or {}


def _wizard():
    w = _cfg().get("wizard")
    if not isinstance(w, dict):
        w = {}
    w.setdefault("version", WIZARD_VERSION)
    w.setdefault("steps", {})
    return w


def _save(w):
    with LOCK:
        cfg = _cfg()
        cfg["wizard"] = w
        xg_paths.save_config(cfg)


def mark(step, done=True, detail=None, message=""):
    if step not in STEP_IDS:
        raise ValueError("未知向导步骤：" + str(step))
    with LOCK:
        w = _wizard()
        steps = w.setdefault("steps", {})
        cur = steps.get(step) if isinstance(steps.get(step), dict) else {}
        cur.update(done=bool(done), at=time.strftime("%Y-%m-%d %H:%M:%S"))
        if detail is not None:
            cur["detail"] = detail
        if message:
            cur["message"] = message
        steps[step] = cur
        _save(w)
    return cur


def _accounts():
    doc = xg_paths.read_json(xg_paths.ACCOUNTS_JSON, None)
    if isinstance(doc, dict):
        items = doc.get("accounts", doc)
    else:
        items = doc
    if isinstance(items, dict):
        items = list(items.values())
    return [x for x in (items or []) if isinstance(x, dict)]


def active_account():
    try:
        return xg_account.active_id() or ""
    except Exception:
        return ""


def _ai_configured():
    try:
        import llm_providers
        return bool(llm_providers.settings_status(llm_providers.load_settings()).get("configured"))
    except Exception:
        return False



def onboarding_status():
    import starter_setup

    account = active_account()
    accounts = [{"id": r["id"], "alias": str(r.get("alias") or r["id"])}
                for r in _accounts() if isinstance(r.get("id"), str)
                and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", r["id"]) and r.get("user_uuid")]
    selected = account if account in {r["id"] for r in accounts} else ""
    accepted = consent_ok()
    # Don't examine resource packs or start validation before acknowledgement.
    ready = bool(accepted and selected and starter_setup.all_ready())
    risk = {"id": "risk", "title": "风险告知", "done": accepted,
            "hint": "" if accepted else RISK_REQUIRED}
    if accepted:
        risk["at"] = (_cfg().get("consent") or {}).get("at")
    rows = [
        risk,
        {"id": "service", "title": "登录小光服务", "done": False},
        {"id": "login", "title": "选游戏号", "done": bool(selected)},
        {"id": "starter", "title": "准备开局数据", "done": ready,
         "hint": "" if ready else DOWNLOAD_GUIDE},
        {"id": "ai", "title": "AI 接口", "done": bool(accepted and _ai_configured())},
        {"id": "owner", "title": "选择主人", "done": xg_paths.OWNER_UUID.is_file()},
    ]
    complete = bool(_wizard().get("completed_at") and
                    all(row["done"] for row in rows if row["id"] != "service"))
    rows.append({"id": "finish", "title": "完成上线", "done": complete})
    return {"steps": rows, "accounts": accounts, "selected": selected, "ready": ready,
            "existing": None, "checking": False, "completed": complete}


def is_complete(rows=None):
    rows = onboarding_status()["steps"] if rows is None else rows
    return bool(consent_ok() and _wizard().get("completed_at") and
                all(row.get("done") for row in rows if row["id"] != "service"))


def needs_first_run():
    # Existing users who accepted the notice may still use their old local
    # data after a failed or postponed migration. Resources remain reachable.
    return not consent_ok() or (not _wizard().get("completed_at") and not _accounts())


def summary():
    import starter_setup
    import starter_cleanup

    onboarding = onboarding_status()
    rows = onboarding["steps"]
    current = next((r["id"] for r in rows if not r["done"]), None)
    return {"ok": True, "version": WIZARD_VERSION, "steps": rows, "current": current,
            "completed": onboarding["completed"], "onboarding": onboarding,
            "completed_at": _wizard().get("completed_at"), "account": active_account(),
            "aiConfigured": next(r["done"] for r in rows if r["id"] == "ai"),
            "starterTask": starter_setup.state(),
            "resourceCleanup": starter_cleanup.status(xg_paths.DATA)}


def login_done():
    accounts = _accounts()
    if not accounts:
        return {"ok": False, "message": "还没登录游戏号：先在下面用手机号/邮箱登录一个号"}
    acc = active_account()
    ids = [str(a.get("id") or "") for a in accounts]
    if not acc or acc not in ids:
        # 2026-11-08 Claude：登录成功只把号写进账号库，不会设成“当前使用的号”
        # （服务器后台是登录后再点“切换到这个号”）。向导里自动选刚登录的那个（最新加入的）。
        newest = max(accounts, key=lambda a: float(a.get("created_at") or 0))
        acc = str(newest.get("id") or "")
        if not acc:
            return {"ok": False, "message": "账号库里的号没有编号，请重新登录一次"}
        f = xg_paths.CONTROL / "active_account"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(acc + "\n", encoding="utf-8")
    mark("login", True, detail={"account": acc}, message="已登录：" + acc)
    return {"ok": True, "account": acc}


def ai_done():
    if not _ai_configured():
        return {"ok": False, "message": "AI 接口还没配齐：填服务商/地址/模型/Key，点测试通过再保存"}
    mark("ai", True, message="AI 接口已配置")
    return {"ok": True}


def owner_done(uuid, title="", persona=""):
    uuid = str(uuid or "").strip()
    if not xg_account.UUID_RE.fullmatch(uuid):
        return {"ok": False, "message": "好友 uuid 格式不对"}
    why = ""
    if title:
        import owner_title
        ok, why = owner_title.set_title(str(title))
        if not ok:
            return {"ok": False, "message": why}
    xg_paths.OWNER_UUID.parent.mkdir(parents=True, exist_ok=True)
    xg_paths.OWNER_UUID.write_text(uuid + "\n", encoding="utf-8")
    if persona:
        try:
            xg_exec.run([xg_paths.python_exe(), "-B", str(xg_paths.BOT_CODE / "personas.py"),
                         "select", str(persona)], cwd=str(xg_paths.APP),
                        capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            pass
    mark("owner", True, detail={"uuid": uuid, "title": title, "persona": persona},
         message="已选好主人")
    return {"ok": True, "uuid": uuid, "message": "主人已保存" + ("；称呼" + why if why else "")}


def finish():
    if not consent_ok():
        return {"ok": False, "code": "risk_required", "message": RISK_REQUIRED}
    rows = onboarding_status()["steps"]
    missing = [r["title"] for r in rows if r["id"] not in ("service", "finish") and not r["done"]]
    if missing:
        return {"ok": False, "message": "还没完成：" + "、".join(missing)}
    with LOCK:
        w = _wizard()
        w["completed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        w.setdefault("steps", {})["finish"] = {
            "done": True, "at": w["completed_at"], "message": "向导完成"}
        _save(w)
    return {"ok": True, "completed": True, "message": "完成，可以上线了"}
