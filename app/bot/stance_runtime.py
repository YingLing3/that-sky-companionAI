"""Account- and room-scoped desktop stance command/receipt. No account/session data on the IPC wire."""
import json
import os
from contextlib import contextmanager
from pathlib import Path
import re
import tempfile
import threading
import time
import uuid

REQ, ACK = "stance.command.json", "stance.receipt.json"
TTL = 75.0
HEX = re.compile(r"[0-9a-f]{32}")
ERROR = {
    "outfit_busy": "另一个装扮操作尚未完成，请稍后重试",
    "bad_stance": "站姿无效", "stance_no_room": "小光尚未连接房间", "stance_busy": "上一个站姿正在处理",
    "stance_stale": "请求已过期、已下线或已换号", "stance_timeout": "未收到完整确认，请检查连接后重试",
    "account_in_use": "账号正在其他客户端使用", "auth_service_lease_expired": "授权租约已过期",
    "unauthorized": "账号授权未通过", "outfit_read_failed": "无法读取当前装扮",
    "outfit_rejected": "服务器拒绝换装", "outfit_mismatch": "服务器读回的站姿与所选不符",
    "outfit_changed": "服务器装扮在处理期间发生变化", "stance_server_failed": "装扮服务未确认",
    "stance_actor_failed": "服务器已确认，但本地角色字段未更新或未保存",
    "stance_frame_timeout": "服务器已确认，房间尚未确认生成新站姿帧", "stance_io": "站姿控制文件读写失败",
}
_ui_lock = threading.Lock()


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="."+path.name+"-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(obj, stream, ensure_ascii=False, separators=(",", ":"))
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def read(path):
    try:
        with path.open("rb") as f:
            raw = f.read(2049)
        obj = json.loads(raw) if len(raw) <= 2048 else None
        return obj if isinstance(obj, dict) else {}
    except (ValueError, OSError, RecursionError):
        return {}


def error(code, status=409):
    code = code if isinstance(code, str) and code in ERROR else "stance_server_failed"
    return status, {"ok": False, "status": "error", "error": code, "message": ERROR[code]}


def fresh(q, run, now):
    return (isinstance(run, str) and HEX.fullmatch(run) is not None and q.get("run") == run
            and isinstance(q.get("request_id"), str) and HEX.fullmatch(q["request_id"]) is not None
            and type(q.get("id")) is int and 0 <= q["id"] <= 14
            and type(q.get("at")) in (int, float) and 0 <= now-q["at"] < TTL)


@contextmanager
def publish_guard(directory):
    """Chat and UI run in distinct desktop processes; a stale file is not a live lock."""
    with _ui_lock:
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "stance.publish.lock").open("a+b") as stream:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    yield False
                    return
                try:
                    yield True
                finally:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    yield False
                    return
                try:
                    yield True
                finally:
                    fcntl.flock(stream, fcntl.LOCK_UN)


def submit(directory, run, sid):
    if type(sid) is not int or not 0 <= sid <= 14:
        return error("bad_stance", 400)
    if not isinstance(run, str) or not HEX.fullmatch(run):
        return error("stance_no_room")
    with publish_guard(directory) as acquired:
        if not acquired:
            return error("stance_busy")
        prev = read(directory/REQ)
        ack = read(directory/ACK)
        if fresh(prev, run, time.time()) and (ack.get("request_id") != prev["request_id"]
                or ack.get("status") not in ("ok", "error")):
            return error("stance_busy")
        q = dict(run=run, id=sid, at=time.time(), request_id=uuid.uuid4().hex)
        write(directory/REQ, q)
    return result(directory, run, q["request_id"])


def result(directory, run, request_id=None):
    q = read(directory/REQ)
    if not q.get("request_id") or run is None or q.get("run") != run or (
            request_id is not None and request_id != q.get("request_id")):
        return error("stance_stale")
    ack = read(directory/ACK)
    ref = {"id": q.get("id"), "request_id": q["request_id"]}
    if ack.get("request_id") == q["request_id"] and ack.get("run") == run:
        if ack.get("status") == "ok":
            return 200, dict(ref, ok=True, status="ok", message="站姿已保存，房间角色帧已更新")
        if ack.get("status") == "error":
            n, msg = error(ack.get("error"), 422)
            return n, dict(msg, **ref)
    if not fresh(q, run, time.time()):
        return error("stance_timeout")
    return 202, dict(ref, ok=True, status="pending", message="站姿已提交，等待服务器和房间角色帧确认")


def _ui():
    import desktop_actions
    state = desktop_actions.live_state()
    if not state:
        return None, None
    import xg_account
    return Path(xg_account.state_dir(state["desktop_account"])), state["desktop_room"]


def apply_desktop(sid):
    if type(sid) is not int or not 0 <= sid <= 14:
        return error("bad_stance", 400)
    try:
        directory, generation = _ui()
        return submit(directory, generation, sid) if directory else error("stance_no_room")
    except (OSError, ValueError, RuntimeError):
        return error("stance_io", 503)


def desktop_status(rid):
    directory, generation = _ui()
    return result(directory, generation, rid) if directory else error("stance_stale")


class ControllerBridge:
    """Only poll/commit on the pose worker. Slow profile API calls run on ONE background job."""
    def __init__(self, directory, generation, server, decode, overrides, log):
        self.d, self.generation, self.server = directory, generation, server
        self.decode, self.overrides, self.log = decode, overrides, log
        self.job = self.hook = None
        self.seen = None

    def valid(self, q):
        return fresh(q, self.generation(), time.time()) and read(self.d/REQ).get("request_id") == q["request_id"]

    def finish(self, q, code=None):
        if self.hook is not None and self.overrides.get("stance_observer") is self.hook:
            self.overrides.pop("stance_observer", None)
        self.hook = self.job = None
        self.log("stance_apply", status="err" if code else "ok", value=q["id"], code=code or "ok")
        if read(self.d/REQ).get("request_id") == q["request_id"]:
            write(self.d/ACK, dict(run=q["run"], request_id=q["request_id"],
                                  status="error" if code else "ok", error=code))

    def poll(self, apply_actor):
        job = self.job
        if job is None:
            try:
                stat = (self.d/REQ).stat()
                signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            except FileNotFoundError:
                return
            if signature == self.seen:
                return
            q = read(self.d/REQ)
            self.seen = signature
            if not self.valid(q):
                return
            if read(self.d/ACK).get("request_id") == q["request_id"]:
                return  # After process death never replay an unconfirmed upstream SET.
            write(self.d/ACK, dict(run=q["run"], request_id=q["request_id"], status="working"))
            job = self.job = {"q": q, "done": threading.Event(), "frame": threading.Event(), "code": "stance_server_failed"}

            def work():
                try:
                    self.server(q["id"], lambda: self.valid(q))
                    job["code"] = None
                except Exception as exc:
                    code = getattr(exc, "code", None)
                    if (not isinstance(code, str) or code not in ERROR) and len(exc.args) == 1 and isinstance(exc.args[0], str):
                        code = exc.args[0]
                    job["code"] = code if isinstance(code, str) and code in ERROR else "stance_server_failed"
                finally:
                    job["done"].set()
            try:
                threading.Thread(target=work, name="stance-profile", daemon=True).start()
            except RuntimeError:
                self.finish(q, "stance_server_failed")
            return
        q = job["q"]
        if not self.valid(q):
            return self.finish(q, "stance_stale")
        if not job["done"].is_set():
            return
        if job["code"]:
            return self.finish(q, job["code"])
        if self.hook is None:
            try:
                if not apply_actor(q["id"]):
                    return self.finish(q, "stance_actor_failed")
            except Exception:
                return self.finish(q, "stance_actor_failed")
            def observe(body):
                if not job["frame"].is_set() and self.decode(body) == q["id"]:
                    job["frame"].set()
            self.hook = self.overrides["stance_observer"] = observe
            job["until"] = time.monotonic() + 5.0
        if job["frame"].is_set():
            self.finish(q)
        elif time.monotonic() >= job["until"]:
            self.finish(q, "stance_frame_timeout")


def for_controller(account, stop, overrides, decode, log, run):
    if not account:
        return None
    import xg_account
    def generation():
        return run() if not stop.is_set() and xg_account.active_id() == account else None
    def server(value, valid):
        import stance
        stance.set_checked(value, account, valid)
    return ControllerBridge(Path(xg_account.state_dir(account)), generation, server, decode, overrides, log)
