"""Local, account-scoped chat history and at-most-once relay IPC. No network or model."""
import re
try:
    import sqlite3
except (ImportError, OSError):
    sqlite3 = None  # missing SQLite extension must not disable normal Companion chat
import time
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path

HISTORY_CAP = 500
PAGE_MAX = 500
STATUS_CAP = 64
HEARTBEAT_TTL = 5.0
QUEUE_TTL = 12.0
PROCESS_TTL = 30.0
RATE_SECONDS = 2.0
_WHO = {"other", "xiaoguang", "owner_relay"}
_CHANNEL = {"local", "global", "world", "friend", "friends", "private", "group", "table"}
_FAILURE = {"moderation_blocked", "rules_unavailable", "invalid_text", "send_rejected",
            "send_unknown", "room_changed", "chat_offline", "expired", "credential_like",
            "storage_unavailable"}
_HEXID = re.compile(r"[0-9a-f]{32}\Z")
# Whitelist history fields; also fail closed for common credentials pasted inside text/nickname.
# A generic sentence or an unlabelled short string cannot be identified as a secret by syntax alone.
_SECRET = re.compile(
    r"(?i)(?:\b(?:bearer|basic)\s+[a-z0-9+/_=.:-]{5,}|-----BEGIN [^-]*PRIVATE KEY"
    r"|(?:access[_-]?token|refresh[_-]?token|api[_-]?key|secret[_-]?key|authorization"
    r"|password|passwd|token|session2?|cookie|client[_-]?secret|密码|令牌|密钥)"
    r"""["'\s]*[:=：]\s*\S"""
    r"|\beyJ[a-z0-9_-]{5,}\.[a-z0-9_-]+\.[a-z0-9_-]+"
    r"|\b(?:sk-[a-z0-9_-]{10,}|gh[pousr]_[a-z0-9_]{12,}|AKIA[A-Z0-9]{16})"
    r"|(?<![a-z0-9])(?=[a-f0-9]*[a-f])(?=[a-f0-9]*[0-9])[a-f0-9]{32,}(?![a-z0-9]))"
)


class ChatError(ValueError):
    """Public exception: code only; never reflect raw transport errors or untrusted payloads."""
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _unsafe(c):
    return unicodedata.category(c) in {"Cc", "Cs"} or c in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"


def validate_text(text):
    if not isinstance(text, str):
        raise ChatError("invalid_text")
    text = text.strip()
    if not 1 <= len(text) <= 100 or any(_unsafe(c) for c in text):
        raise ChatError("invalid_text")
    if _SECRET.search(text):
        raise ChatError("credential_like")
    return text


def _display(value, limit, fallback=""):
    if not isinstance(value, str):
        return fallback
    value = value.strip()
    if not value:
        return fallback
    if _SECRET.search(value[:limit + 512]):
        return "［已隐藏疑似凭据］"
    return "".join(" " if _unsafe(c) else c for c in value[:limit]) or fallback


def _ident(value):
    return isinstance(value, str) and _HEXID.fullmatch(value) is not None


def _integer(value, default, maximum):
    if value is None:
        return default
    if type(value) is not int or not 0 <= value <= maximum:
        raise ChatError("bad_page")
    return value


class ChatStore:
    """state_dir is xg_account.state_dir(active_id) from the caller, never a UI path."""
    def __init__(self, state_dir, *, clock=time.time, monotonic=time.monotonic):
        if sqlite3 is None:
            raise ChatError("storage_unavailable")
        self.path = Path(state_dir) / "chat_local_v1.sqlite3"
        self._wall = clock
        self._mono = monotonic
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            raise ChatError("storage_unavailable") from None
        with self._tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS ctrl (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), stream TEXT NOT NULL, session TEXT,
                beat REAL, wall REAL, enqueued REAL, dispatched REAL)""")
            c.execute("INSERT OR IGNORE INTO ctrl(singleton,stream) VALUES (1,?)", (uuid.uuid4().hex,))
            c.execute("""CREATE TABLE IF NOT EXISTS hist (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, who TEXT NOT NULL,
                name TEXT NOT NULL, ch TEXT NOT NULL, text TEXT NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS intent (
                id TEXT PRIMARY KEY, session TEXT NOT NULL, created REAL NOT NULL, wall REAL NOT NULL,
                claimed REAL, text TEXT, state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '')""")
            c.execute("CREATE TABLE IF NOT EXISTS retired (session TEXT PRIMARY KEY)")

    @contextmanager
    def _tx(self, *, write=True):
        c = None
        try:
            c = sqlite3.connect(self.path, timeout=2, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA secure_delete=ON")
            # DELETE rollback journal (SQLite default for this new DB); never leave a growing WAL.
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield c
            c.commit()
        except (sqlite3.Error, OSError):
            raise ChatError("storage_unavailable") from None
        finally:
            if c is not None:
                c.close()  # rollback any uncommitted transaction

    @staticmethod
    def _ctrl(c):
        return c.execute("SELECT * FROM ctrl WHERE singleton=1").fetchone()

    @staticmethod
    def _recent(then, now, ttl):
        return then is not None and 0 <= now - then <= ttl

    def _live(self, row, m, w):
        return bool(row["session"]) and self._recent(row["beat"], m, HEARTBEAT_TTL) and self._recent(row["wall"], w, HEARTBEAT_TTL)

    @staticmethod
    def _retire(c, old, reason):
        if old:
            c.execute("INSERT OR IGNORE INTO retired(session) VALUES(?)", (old,))
            c.execute("DELETE FROM retired WHERE rowid NOT IN (SELECT rowid FROM retired ORDER BY rowid DESC LIMIT 64)")
            c.execute("UPDATE intent SET state='failed',reason=?,text=NULL WHERE session=? AND state='queued'", (reason, old))
            # A processing request may already have left the device; do not claim failure to deliver.
            c.execute("UPDATE intent SET state='failed',reason='send_unknown',text=NULL WHERE session=? AND state='processing'", (old,))

    def heartbeat(self, session):
        if not _ident(session):
            raise ChatError("invalid_session")
        with self._tx() as c:
            row, m, w = self._ctrl(c), self._mono(), self._wall()
            old = row["session"]
            if old != session:
                if c.execute("SELECT 1 FROM retired WHERE session=?", (session,)).fetchone():
                    return False  # a late heartbeat from a disconnected worker cannot take over
                self._retire(c, old, "room_changed")
            elif not self._live(row, m, w):
                self._gc(c, m, w, False)  # stale queued intents do not resurrect on wake
            c.execute("UPDATE ctrl SET session=?,beat=?,wall=? WHERE singleton=1",
                      (session, m, w))
            return True

    def offline(self, session):
        if not _ident(session):
            raise ChatError("invalid_session")
        with self._tx() as c:
            if self._ctrl(c)["session"] != session:
                return False
            self._retire(c, session, "chat_offline")
            c.execute("UPDATE ctrl SET session=NULL,beat=NULL,wall=NULL WHERE singleton=1")
            return True

    @staticmethod
    def _gc(c, m, w, live):
        c.execute("""UPDATE intent SET state='failed',reason='expired',text=NULL WHERE state='queued'
                     AND (created>? OR created<? OR wall>? OR wall<?)""", (m, m-QUEUE_TTL, w, w-QUEUE_TTL))
        if not live:
            c.execute("UPDATE intent SET state='failed',reason='chat_offline',text=NULL WHERE state='queued'")
        c.execute("""UPDATE intent SET state='failed',reason='send_unknown',text=NULL
                     WHERE state='processing' AND (claimed>? OR claimed<?)""", (m, m-PROCESS_TTL))

    def enqueue(self, text):
        text = validate_text(text)
        # Do not even consult/install a native engine if the core is already known to be offline.
        with self._tx(write=False) as c:
            row = self._ctrl(c)
            if not self._live(row, self._mono(), self._wall()):
                raise ChatError("chat_offline")
            session = row["session"]
        from chat_relay_policy import review_text
        approved = review_text(text)
        if approved != text:
            raise ChatError("moderation_blocked")  # explicit rejection, never rewrite owner speech
        with self._tx() as c:
            row, m, w = self._ctrl(c), self._mono(), self._wall()
            if not self._live(row, m, w):
                raise ChatError("chat_offline")
            if row["session"] != session:
                raise ChatError("room_changed")
            if row["enqueued"] is not None and 0 <= m - row["enqueued"] < RATE_SECONDS:
                raise ChatError("rate_limited")
            self._gc(c, m, w, True)
            rid = uuid.uuid4().hex
            c.execute("INSERT INTO intent(id,session,created,wall,text,state) VALUES(?,?,?,?,?,'queued')",
                      (rid, session, m, w, text))
            c.execute("UPDATE ctrl SET enqueued=? WHERE singleton=1", (m,))
            c.execute("""DELETE FROM intent WHERE rowid IN (SELECT rowid FROM intent ORDER BY rowid DESC LIMIT -1 OFFSET ?)
                         AND state IN ('failed','submitted')""", (STATUS_CAP,))
            return {"id": rid, "state": "queued"}

    def claim(self, session):
        if not _ident(session):
            raise ChatError("invalid_session")
        with self._tx() as c:
            row, m, w = self._ctrl(c), self._mono(), self._wall()
            live = self._live(row, m, w)
            self._gc(c, m, w, live)
            if not live or row["session"] != session:
                return None
            if row["dispatched"] is not None and 0 <= m - row["dispatched"] < RATE_SECONDS:
                return None
            item = c.execute("SELECT id,text FROM intent WHERE state='queued' AND session=? ORDER BY rowid LIMIT 1",
                             (session,)).fetchone()
            if item is None:
                return None
            c.execute("UPDATE intent SET state='processing',text=NULL,claimed=? WHERE id=?", (m, item["id"]))
            c.execute("UPDATE ctrl SET dispatched=? WHERE singleton=1", (m,))
            return dict(item)

    def status(self, rid):
        if not _ident(rid):
            raise ChatError("unknown_id")
        with self._tx() as c:
            row, m, w = self._ctrl(c), self._mono(), self._wall()
            self._gc(c, m, w, self._live(row, m, w))
            result = c.execute("SELECT id,state,reason FROM intent WHERE id=?", (rid,)).fetchone()
            if result is None:
                raise ChatError("unknown_id")
            return dict(result)

    def finish(self, rid, session, state, *, reason="", name="小光", ch="local", text=""):
        if not _ident(session) or not _ident(rid) or state not in ("failed", "submitted"):
            raise ChatError("invalid_result")
        if state == "submitted":
            text = validate_text(text)
        with self._tx() as c:
            item = c.execute("SELECT state,reason FROM intent WHERE id=? AND session=?", (rid, session)).fetchone()
            if not item or not (item["state"] == "processing" or
                                item["state"] == "failed" and item["reason"] == "send_unknown" and state == "submitted"):
                return False
            if state == "submitted":
                self._append(c, "owner_relay", name, ch, text)
            reason = "" if state == "submitted" else reason if reason in _FAILURE else "send_unknown"
            c.execute("UPDATE intent SET state=?,reason=?,text=NULL WHERE id=?", (state, reason, rid))
            return True

    def _append(self, c, who, name, ch, text):
        if who not in _WHO:
            raise ChatError("invalid_history")
        safe_text = _display(text, 500)
        if not safe_text:
            return False
        safe_name = _display(name, 48, "玩家" if who == "other" else "小光")
        safe_ch = ch if isinstance(ch, str) and ch in _CHANNEL else "other"
        c.execute("INSERT INTO hist(t,who,name,ch,text) VALUES(?,?,?,?,?)",
                  (self._wall(), who, safe_name, safe_ch, safe_text))
        c.execute("DELETE FROM hist WHERE seq <= (SELECT seq FROM hist ORDER BY seq DESC LIMIT 1 OFFSET ?)",
                  (HISTORY_CAP,))
        return True

    def append(self, who, name, ch, text):
        if who not in ("other", "xiaoguang"):
            raise ChatError("invalid_history")  # relay history belongs to finish() only
        with self._tx() as c:
            return self._append(c, who, name, ch, text)

    def history(self, since=0, limit=50):
        since = _integer(since, 0, 2**63-1)
        limit = _integer(limit, 50, PAGE_MAX)
        if not limit:
            raise ChatError("bad_page")
        with self._tx(write=False) as c:
            stream = self._ctrl(c)["stream"]
            top = c.execute("SELECT COALESCE(MAX(seq),0) FROM hist").fetchone()[0]
            if since and since <= top + 1:
                rows = c.execute("SELECT * FROM hist WHERE seq>? ORDER BY seq LIMIT ?", (since-1, limit+1)).fetchall()
                more = len(rows) > limit
                rows = rows[:limit]
            else:
                rows = c.execute("SELECT * FROM hist ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()[::-1]
                more = False  # latest page already ends at current head
            return {"items": [{k: row[k] for k in ("t", "who", "name", "ch", "text")} for row in rows],
                    "cursor": rows[-1]["seq"] + 1 if rows else min(max(1, since), top + 1),
                    "has_more": more, "stream": stream}
