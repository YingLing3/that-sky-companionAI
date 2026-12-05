"""Shared exact-text review. Never invokes an LLM, rewrites text or opens a connection."""
import re

from chat_local_store import ChatError, validate_text

# Same expression and groups used for the companion's ordinary replies.
BANNED = re.compile(r"(微信|vx|qq号|加我(微信|vx|qq|v信|电话)|手机号|电话|转账|红包|充值|代练|外挂|政治|色情|约炮|赌博|http|www\.|\.com)", re.I)
REVIEW_GROUPS = ("shield", "intercept", "replace")


def forbidden_words(title):
    words = {"主人": title}
    if title != "哥哥" and "哥哥" not in title:
        words["哥哥"] = title
    return words


def review_text(text):
    """Return exactly the trimmed user text, or a UI-safe machine error code."""
    text = validate_text(text)
    if BANNED.search(text):
        raise ChatError("moderation_blocked")
    try:
        import owner_title
        import textcheck
        words = forbidden_words(owner_title.get())
        if any(bad in text and bad != good for bad, good in words.items()):
            raise ChatError("moderation_blocked")
        engine = textcheck.engine()
        engine.require_ready()
        hits = engine.check(text, REVIEW_GROUPS)
    except ChatError:
        raise
    except Exception:
        raise ChatError("rules_unavailable") from None
    if hits:
        raise ChatError("moderation_blocked")
    return text
