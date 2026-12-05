"""Local WS liveness; no message, account credential or endpoint is persisted."""
import json
import math
import os
import time
from pathlib import Path

TTL = 15

class Presence:
    def __init__(self, directory, pid=None, clock=time.time):
        self.pid = os.getpid() if pid is None else pid
        self.path = Path(directory) / ("chat-ws-%d.json" % self.pid)
        self.clock = clock
        self.last = None

    def publish(self, connected):
        now = self.clock()
        if connected and self.last is not None and 0 <= now-self.last < 4:
            return
        try:
            if not connected:
                self.path.unlink(missing_ok=True)
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            try:
                tmp.write_text(json.dumps({"at": now}), encoding="utf-8")
                os.replace(tmp, self.path)
            finally:
                tmp.unlink(missing_ok=True)
            self.last = now
        except OSError:
            pass  # Diagnostics must never break WS reconnect.
        finally:
            if not connected:
                self.last = None


def connected(directory, rows, account, now=None):
    now = time.time() if now is None else now
    for row in rows:
        try:
            argv = row.get("argv") or []
            if argv[argv.index("--account")+1] != account:
                continue
            pid = int(row["pid"])
            doc = json.loads((Path(directory) / ("chat-ws-%d.json" % pid)).read_text("utf-8"))
            ts = float(doc["at"])
            if math.isfinite(ts) and float(row["create_time"]) <= ts and 0 <= now-ts < TTL:
                return True
        except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError):
            continue
    return False
