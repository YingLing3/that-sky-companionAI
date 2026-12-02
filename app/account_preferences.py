"""Account remarks. Keep old clients' id -> text entries readable."""
import hashlib
import json
import unicodedata

import xg_paths
from xg_auth_client import AuthError, _disk_lock, atomic, cache_get, read_config


# Not a valid broker account ID. Metadata and text change in one atomic replace.
_META = "$remark_sync_v1"


def _read():
    value = xg_paths.read_json(xg_paths.CONTROL / "account_nicknames.json", {})
    return value if isinstance(value, dict) else {}


def labels():
    return {k: v for k, v in _read().items() if k != _META and isinstance(v, str)}


def cache_scope(config=None):
    if config is None:
        try:
            config = read_config()
        except AuthError:
            return ""
    # Old token-only configurations have no stable owner ID. Never store tokens.
    scope = ["owner", config["owner_id"]] if config.get("owner_id") else ["token", config.get("token", "")]
    scope.append(config.get("url", "").rstrip("/"))
    return hashlib.sha256(json.dumps(scope).encode()).hexdigest()


def nickname(identity, *, scope=None, pending_only=False):
    identity = str(identity)
    data = _read()
    value = data.get(identity)
    if not isinstance(value, str) or not value:
        return ""
    records = data.get(_META)
    entry = records.get(identity) if isinstance(records, dict) else None
    if isinstance(entry, dict):
        if entry.get("scope") != (cache_scope() if scope is None else scope):
            return ""
        if pending_only and entry.get("synced") == value:
            return ""  # Cache, not a legacy edit. Never re-upload after a remote clear.
    return value


def known_account(identity):
    row = cache_get(str(identity))
    if not row:
        raise ValueError("没有这个账号，请先刷新账号列表")
    return row


def normalize(value):
    if not isinstance(value, str):
        raise ValueError("备注昵称必须是文字")
    # Reject controls and Unicode line/paragraph separators before strip().
    if any(unicodedata.category(c).startswith("C") or unicodedata.category(c) in ("Zl", "Zp") for c in value):
        raise ValueError("备注昵称不能包含换行、控制字符或不可见字符")
    value = unicodedata.normalize("NFC", value).strip()
    if len(value) > 40:
        raise ValueError("备注昵称最多 40 个字")
    return value


def _update(identity, value, entry):
    identity = str(identity)
    with _disk_lock():
        data = _read()
        records = data.get(_META)
        if not isinstance(records, dict):
            records = {}
        if value:
            if data.get(identity) == value and records.get(identity) == entry:
                return
            data[identity] = value
            records[identity] = entry
        else:
            # The same ID at another configured service is not our label to clear.
            previous = records.get(identity)
            if entry is not None and isinstance(previous, dict) and previous.get("scope") != entry["scope"]:
                return
            if identity not in data and identity not in records:
                return
            data.pop(identity, None)
            records.pop(identity, None)
        if records:
            data[_META] = records
        else:
            data.pop(_META, None)
        atomic(xg_paths.CONTROL / "account_nicknames.json", json.dumps(data, ensure_ascii=False).encode("utf-8"))


def save(identity, value, *, scope=None, synced=False):
    known_account(identity)
    value = normalize(value)
    entry = {"scope": cache_scope() if scope is None else scope}
    if synced:
        entry["synced"] = value
    _update(identity, value, entry)
    return value


def remove(identity):
    """Remove only this account's local label and its sync marker."""
    _update(identity, "", None)
