"""Core-side consumer of private, same-account desktop chat intents."""
import threading
import time
import uuid

from chat_local_store import ChatError
from chat_relay_policy import review_text


def active_gate(active_account, account_id, runner_epoch):
    """Switching the active account immediately retires an older chat consumer."""
    return lambda: runner_epoch() if account_id and active_account() == account_id else False


class ChatRelay:
    """One consumer per ChatInstanceLock. Session rotates on websocket OR room changes."""
    def __init__(self, bot, store_factory, online, log):
        self.bot = bot
        self.own = bot.account["user_uuid"]
        self.store_factory = store_factory
        self.online = online
        self.log = log
        self.store = None
        self.init_lock = threading.Lock()
        self.session = self.scope = None
        self.last_note = float("-inf")

    def _store(self):
        if self.store is None:
            with self.init_lock:
                if self.store is None:
                    self.store = self.store_factory()
        return self.store

    def _warn(self):
        # Do not copy exception payloads or chat text into diagnostic records.
        if time.monotonic() - self.last_note > 30:
            self.last_note = time.monotonic()
            try:
                self.log("chat_local_unavailable")
            except Exception:
                pass

    def record(self, who, name, ch, text):
        # An unavailable history DB must not interrupt ordinary chat.
        try:
            self._store().append(who, name, ch, text)
        except Exception:
            self._warn()

    def close(self):
        session, self.session, self.scope = self.session, None, None
        if session:
            try:
                self._store().offline(session)
            except Exception:
                self._warn()

    def _scope(self, connected):
        if self.bot.dry_run or not connected():
            return None
        runner_epoch = self.online()
        if (not runner_epoch or self.bot.account.get("user_uuid") != self.own
                or self.bot.client.uid != self.own):
            return None
        room = self.bot._chat_room_scope()
        # Only a fresh room observation with this account's unique slot qualifies.
        return room[0][:4] + (runner_epoch,) if room is not None and room[0][0] == self.own else None

    def tick(self, connected):
        """Called by the chat WS loop; never by a UI thread or an LLM callback."""
        try:
            scope = self._scope(connected)
            if not scope:
                self.close()
                return
            if scope != self.scope:
                self.close()
                self.scope, self.session = scope, uuid.uuid4().hex
            store, session = self._store(), self.session
            if not store.heartbeat(session):
                return  # a superseding connection has retired this consumer
            # A model rewrite may hold the send lock. Keep the heartbeat alive
            # without claiming any intent until the common transport lock is free.
            if not self.bot.send_lock.acquire(blocking=False):
                return
            try:
                row = store.claim(session)
                if row:
                    self._consume(store, row, session, scope, connected)
            finally:
                self.bot.send_lock.release()
        except Exception:
            self._warn()

    def _consume(self, store, row, session, scope, connected):
        # A claim is terminal/non-replayable even on crash or ambiguous transport error.
        state, reason, text = "failed", "send_unknown", ""
        try:
            text = review_text(row["text"])
            if not store.heartbeat(session) or self._scope(connected) != scope:
                reason = "room_changed"
            else:
                # Same default in-room channel, account and map as Companion.send.
                # No inbound sender/channel/recipient, no on_chat/pass_review/LLM.
                accepted, _ = self.bot._post_game_chat(text, "local", scope[1], once=True)
                if accepted:
                    state, reason = "submitted", ""
                else:
                    reason = "send_rejected"
        except ChatError as exc:
            reason = exc.code
        except Exception as exc:
            status = getattr(exc, "status", None)
            if type(status) is int and 400 <= status < 500:
                reason = "send_rejected"
        store.finish(row["id"], session, state, reason=reason, name="小光", ch="local", text=text)
