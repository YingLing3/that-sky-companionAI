"""Desktop same-origin chat API. No network and no account/recipient fields accepted."""
import re
import json
from chat_local_store import ChatError, ChatStore, validate_text

def decode_send(raw, size):
    if not 0 < size <= 4096 or len(raw) != size:
        raise ValueError("invalid size")
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate field")
        return result
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(doc, dict):
        raise ValueError("expected object")
    return doc


_CHAT_ERRORS = {
    "chat_offline": (409, "小光不在房间里，或聊天进程未就绪。"),
    "invalid_text": (400, "请输入 1–100 个字符的单条消息，不能含换行或控制字符。"),
    "credential_like": (400, "消息疑似包含凭据，请移除后再发。"),
    "moderation_blocked": (422, "这句话未通过本地文本审核，请修改。"),
    "rules_unavailable": (503, "本地审核词表或 PCRE2 引擎未就绪，没有发送。"),
    "rate_limited": (429, "发得太快了，请间隔至少 2 秒。"),
    "room_changed": (409, "账号或房间已切换，未发送。"),
    "unknown_id": (404, "当前账号中没有这条代发回执，或回执已过期。"),
    "storage_unavailable": (503, "本机聊天记录暂时不可用。"),
    "invalid_request": (400, "聊天参数不正确。"),
}
_CHAT_RECEIPTS = {
    "queued": "已排队，等待小光提交。",
    "processing": "小光正在提交，请勿重复发送。",
    "submitted": "小光已提交发言。",
    "failed": "小光没有确认提交；不会自动重发。",
}
_CHAT_FAILURES = {
    "room_changed": "账号或房间已切换，未发送。",
    "expired": "代发已过期，未发送。",
    "send_rejected": "本次发言被拒绝，未重新提交。",
    "send_unknown": "发言结果不明；请先在游戏内查看，不会自动重发。",
}


def _chat_error(code):
    status, message = _CHAT_ERRORS.get(code, (503, "本机聊天操作未完成。"))
    return status, {"ok": False, "error": code if code in _CHAT_ERRORS else "chat_unavailable",
                    "message": message}


def handle(action, payload, active_account, state_dir, online, expected=None):
    if action == "history":
        since, limit = payload.get("since", 0), payload.get("limit", 50)
        if (payload.keys() - {"since", "limit"} or type(since) is not int
                or not 0 <= since <= 2**63 - 1 or type(limit) is not int or not 1 <= limit <= 500):
            return _chat_error("invalid_request")
    elif action == "send":
        if payload.keys() != {"text"} or not isinstance(payload["text"], str):
            return _chat_error("invalid_request")
    elif action == "status":
        if (payload.keys() != {"id"} or not isinstance(payload["id"], str)
                or not re.fullmatch(r"[0-9a-f]{32}", payload["id"])):
            return _chat_error("invalid_request")
    else:
        return 404, {"ok": False, "error": "unknown_command", "message": "没有这个聊天操作。"}
    aid = active_account()
    if not isinstance(aid, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", aid):
        if action == "history":
            return 200, {"ok": True, "messages": [], "next_since": 0, "has_more": False, "stream": ""}
        return _chat_error("unknown_id" if action == "status" else "chat_offline")
    try:
        if action == "send":
            validate_text(payload["text"])
            if not online(aid):
                return _chat_error("chat_offline")
        if expected is not None and not re.fullmatch(r"[a-f0-9]{32}", expected):
            return _chat_error("invalid_request")
        directory = state_dir(aid)
        if not (directory / "chat_local_v1.sqlite3").is_file():
            if action == "history":
                return 200, {"ok": True, "messages": [], "next_since": 0, "has_more": False, "stream": ""}
            return _chat_error("chat_offline" if action == "send" else "unknown_id")
        db = ChatStore(directory)
        if expected and db.history(limit=1)["stream"] != expected:
            return _chat_error("room_changed")
        if action == "history":
            page = db.history(since=since, limit=limit)
            return 200, {"ok": True, "messages": page["items"], "next_since": page["cursor"],
                         "has_more": page["has_more"], "stream": page["stream"]}
        receipt = db.enqueue(payload["text"]) if action == "send" else db.status(payload["id"])
        state = receipt["state"]
        msg = _CHAT_RECEIPTS[state]
        if state == "failed":
            reason = receipt.get("reason", "")
            msg = _CHAT_FAILURES.get(reason) or _CHAT_ERRORS.get(reason, (None, msg))[1]
        return (202 if action == "send" else 200), {
            "ok": True, "id": receipt["id"], "status": state, "message": msg}
    except ChatError as exc:
        return _chat_error(exc.code)
    except (OSError, ValueError):
        return _chat_error("storage_unavailable")


def handle_get(action, query, *args):
    """Convert exactly one decimal per cursor/page field; reject unknown or repeated fields."""
    payload = {}
    for field, values in query.items():
        if len(values) != 1:
            return _chat_error("invalid_request")
        value = values[0]
        if action == "history":
            if field not in ("limit", "since") or not re.fullmatch(r"[0-9]{1,19}", value):
                return _chat_error("invalid_request")
            value = int(value)
        payload[field] = value
    return handle(action, payload, *args)
