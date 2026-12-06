"""Bound network waits including DNS/header stalls. The worker never touches disk/UI."""
from http.client import HTTPException
import queue
import socket
import threading
import time


class RetryTransfer(Exception):
    def __init__(self, code="network", retry_after=0):
        super().__init__(code)
        self.code, self.retry_after = code, retry_after


# A blocked OS resolver cannot be cancelled in CPython. Bound orphaned workers
# process-wide; they close late responses without writing to the file or job.
_slots = threading.BoundedSemaphore(4)


class Stream:
    def __init__(self, open_response, check, chunk, idle, header_timeout, total_timeout=None):
        self.open_response, self.check, self.chunk = open_response, check, chunk
        self.idle, self.header_timeout, self.total_timeout = idle, header_timeout, total_timeout
        self.messages = queue.Queue(maxsize=2)
        self.stop = threading.Event()
        self.response = None

    def _put(self, kind, value):
        while not self.stop.is_set():
            try:
                self.messages.put((kind, value), timeout=.1)
                return True
            except queue.Full:
                pass
        return False

    def _run(self):
        try:
            with self.open_response() as response:
                self.response = response
                if not self._put("head", (response.status, response.headers)):
                    return
                read = getattr(response, "read1", response.read)
                while not self.stop.is_set():
                    data = read(self.chunk)
                    if not self._put("data", data) or not data:
                        return
        except TimeoutError:
            self._put("error", RetryTransfer("stall" if self.response else "header_timeout"))
        except (OSError, HTTPException, EOFError):
            self._put("error", RetryTransfer())
        except Exception as exc:
            self._put("error", exc)
        finally:
            self.response = None
            _slots.release()

    def _next(self, timeout, code):
        end = time.monotonic() + timeout
        if self.deadline is not None:
            end = min(end, self.deadline)
        while True:
            self.check()
            left = end - time.monotonic()
            if left <= 0:
                raise RetryTransfer(code)
            try:
                kind, val = self.messages.get(timeout=min(.25, left))
            except queue.Empty:
                continue
            if kind == "error":
                raise val
            return val

    def __enter__(self):
        self.deadline = time.monotonic() + self.total_timeout if self.total_timeout is not None else None
        if not _slots.acquire(blocking=False):
            raise RetryTransfer("header_timeout")
        try:
            threading.Thread(target=self._run, daemon=True, name="gamedata-http").start()
        except BaseException:
            _slots.release()
            raise
        try:
            self.status, self.headers = self._next(self.header_timeout, "header_timeout")
        except BaseException:
            self._abort()
            raise
        return self

    def read(self):
        return self._next(self.idle, "stall")

    def _abort(self):
        self.stop.set()
        # http.client/urllib (HTTP and HTTPS): shutdown wakes a concurrent
        # recv immediately. The reader owns close(); cross-thread close can block.
        raw = getattr(getattr(self.response, "fp", None), "raw", None)
        sock = getattr(raw, "_sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def __exit__(self, *_exc):
        self._abort()
