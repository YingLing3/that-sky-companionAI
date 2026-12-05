"""Optional account renewal before a user-requested Android online session."""
from __future__ import annotations

import json
import math
import os
import tempfile
import threading
import time
from pathlib import Path

# The deadline covers configuration, listing, polling AND session refresh together.
MAX_WAIT = 55.0
_owed = set()
_guard = threading.Lock()
_PUBLIC_CODES = frozenset({
    "account_in_use", "reauth_required", "verification_required", "renew_backoff",
    "renew_in_progress", "renew_failed", "auth_service_unavailable", "unauthorized",
    "account_deleted", "not_found", "account_not_found", "auth_service_not_configured",
    "account_identity_changed", "rate_limited", "service_restarted", "renew_timeout",
})


def _file(control=None):
    if control is None:
        import xg_paths
        control = xg_paths.CONTROL
    return Path(control) / "auto_renew.json"


def enabled(control=None):
    try:
        obj = json.loads(_file(control).read_text(encoding="utf-8"))
        value = obj.get("enabled") if isinstance(obj, dict) else None
        return value if type(value) is bool else True
    except (FileNotFoundError, ValueError, UnicodeError):
        return True


def preference(action, payload, control=None):
    if action not in ("get", "set"):
        return 404, {"ok": False, "error": "unknown_command"}
    if (action == "set" and (set(payload) != {"enabled"} or type(payload["enabled"]) is not bool)
            or action == "get" and payload):
        return 400, {"ok": False, "error": "invalid_request"}
    try:
        if action == "get":
            value = enabled(control)
        else:
            value = payload["enabled"]
            path = _file(control)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8",
                                                 prefix=".renew-", newline="\n", delete=False) as f:
                    tmp = f.name
                    json.dump({"enabled": value}, f)
                    f.write("\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
            finally:
                if tmp:
                    try:
                        os.unlink(tmp)
                    except FileNotFoundError:
                        pass
        return 200, {"ok": True, "enabled": value}
    except OSError:
        return 503, {"ok": False, "error": "renew_pref_storage"}


def due(row, now):
    if row.get("status") == "retry_wait":
        return True
    try:
        when = float(row.get("last_renew_at") or 0)
    except (ValueError, TypeError, OverflowError):
        return True
    return not math.isfinite(when) or when <= 0 or now - when > 6 * 3600


def before_online(identity, cancel, log, *, client_factory=None, control=None, timeout=MAX_WAIT):
    """Best effort. No payloads or exception strings enter the log or reach the UI."""
    deadline = time.monotonic() + max(0.0, min(timeout, MAX_WAIT))
    stop = threading.Event()
    done = threading.Event()
    outcome = []

    def stopped():
        return stop.is_set() or cancel.is_set() or time.monotonic() >= deadline

    def work():
        try:
            if stopped() or not enabled(control):
                return
            if client_factory is None:
                from xg_auth_client import Client
                client = Client()
            else:
                client = client_factory()
            if stopped():
                return
            result = client.request("GET", "/v1/accounts", timeout=min(30., max(.001, deadline - time.monotonic())))
            row = next((r for r in result["accounts"] if r.get("id") == identity), None)
            if stopped():
                return
            if row is None:
                outcome.append(("pre_start_renew_failed", "account_not_found"))
                return
            if not due(row, time.time()):
                return
            client.renew(identity, deadline=deadline, stopped=stopped)
            outcome.append(("pre_start_renewed", ""))
        except Exception as exc:
            code = getattr(exc, "code", None)
            outcome.append(("pre_start_renew_failed", code if isinstance(code, str) and code in _PUBLIC_CODES
                            else "renew_failed"))
        finally:
            with _guard:
                _owed.discard(identity)
            done.set()

    if cancel.is_set():
        return
    with _guard:
        if identity in _owed:
            return
        _owed.add(identity)
    try:
        threading.Thread(target=work, name="xg-before-online-renew", daemon=True).start()
    except RuntimeError:
        with _guard:
            _owed.discard(identity)
        log("pre_start_renew_failed", "worker_unavailable")
        return
    try:
        while not cancel.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                log("pre_start_renew_failed", "renew_timeout")
                break
            if done.wait(min(left, .1)):
                if outcome and not cancel.is_set():
                    log(*outcome[0])
                break
    finally:
        stop.set()


def preflight(identity, *, still_selected=None):
    """Desktop startup diagnostics: fixed event + public code, never account data."""
    import xg_paths

    def note(event, code):
        try:
            xg_paths.LOGS.mkdir(parents=True, exist_ok=True)
            with (xg_paths.LOGS / "renewal.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"event": event, "code": code, "time": int(time.time())}) + "\n")
        except OSError:
            pass

    class Selection:
        def is_set(self):
            return still_selected is not None and not still_selected()

    before_online(identity, Selection(), note)


def startup_error(code):
    from account_login import AUTH_ERROR_MESSAGES
    if code == "account_selection_changed":
        return code, "已取消上线：启动期间所选游戏号发生变化。"
    if isinstance(code, str) and code in AUTH_ERROR_MESSAGES:
        return code, "上线失败：" + AUTH_ERROR_MESSAGES[code]
    return "startup_auth_failed", "上线失败：未能取得游戏号的授权，请刷新账号状态。"
