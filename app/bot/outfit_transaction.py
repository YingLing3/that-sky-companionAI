"""Bounded, process-shared exclusion for one account's profile read/modify/write."""
from contextlib import contextmanager
import errno
from functools import wraps
import math
import os
from pathlib import Path
import threading
import time

_active = threading.local()


class OutfitBusy(RuntimeError):
    code = "outfit_busy"

    def __init__(self):
        super().__init__(self.code)


@contextmanager
def transaction(directory, *, timeout=15.0):
    """One explicit account directory, one OS lock. Only same-thread/same-dir nesting."""
    if directory is None or not Path(directory).is_absolute():
        raise ValueError("outfit_scope_required")
    root = Path(directory).resolve()
    key = (os.getpid(), os.path.normcase(str(root)))
    held = getattr(_active, "key", None)
    if held == key:
        yield
        return
    if held is not None and held[0] == key[0]:
        raise RuntimeError("outfit_scope_changed")
    timeout = float(timeout)
    if not math.isfinite(timeout):
        raise ValueError("invalid_timeout")
    deadline = time.monotonic() + max(0., min(timeout, 30.))
    root.mkdir(parents=True, exist_ok=True)
    # Never unlink this marker. Closing the owning handle (including process death)
    # releases the lock; unlink/recreate would allow two independent locks on POSIX.
    with (root / "outfit.write.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            def take():
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            def take():
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                take()
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) and getattr(exc, "winerror", None) != 33:
                    raise
                left = deadline - time.monotonic()
                if left <= 0:
                    raise OutfitBusy() from None
                time.sleep(min(left, .025))
        _active.key = key
        try:
            yield
        finally:
            del _active.key
            # The file object's context closes the handle under *all* exceptions.


def serialized(method):
    """Wardrobe instances are pinned to self.control at construction."""
    @wraps(method)
    def guarded(self, *args, **kwargs):
        try:
            with transaction(self.control):
                return method(self, *args, **kwargs)
        except OutfitBusy:
            return {"ok": False, "reason": "outfit_busy", "message": "这个号正在更新装扮，请稍后重试。"}
    return guarded
