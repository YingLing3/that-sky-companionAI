"""持烛外观：只装饰自己的出站完整 Actor；没有动作命令、槽位或发送接口。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import time

import xg_paths


_UNLIT = {"0x1716a94": 1, "0x21dde54": 1}
_LIT = {**_UNLIT, "0x21ddebc": 15, "0x21df0e4": 31}
_MODES = {"off": {}, "unlit": _UNLIT, "lit": _LIT}
# Schema of the four fields, not a table of absolute wire offsets. Layout varies per frame.
_WIDTH_COUNT = {"0x1716a94": (1, 1), "0x21dde54": (1, 1), "0x21ddebc": (4, 1),
                "0x21df0e4": (5, 3)}
_MAX_JSON = 1024
_POLL = 0.20
_AUDIT = 2.0
_lock = threading.RLock()
_path = _stamp = None
_mode = "off"
_poll_at = _audit_at = 0.0
_last_warning = float("-inf")


def _warn(code):
    # No bad data, actor body, account identifier, or exception message in logs.
    global _last_warning
    with _lock:
        now = time.monotonic()
        if now - _last_warning < 60:
            return
        _last_warning = now
    try:
        folder = Path(xg_paths.LOGS)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "candle-flag.log").open("a", encoding="utf-8", newline="\n") as f:
            f.write(code + "\n")
    except OSError:
        pass


def _unique(pairs):
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise ValueError("duplicate_key")
    return doc


def _decode(raw):
    if len(raw) > _MAX_JSON:
        raise ValueError("oversized")
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if type(doc) is dict and doc.get("enabled") is False and set(doc) == {"enabled"}:
        return "off"
    if type(doc) is dict and doc.get("enabled") is True and set(doc) == {"enabled", "flags"}:
        flags = doc["flags"]
        if type(flags) is dict and all(type(v) is int for v in flags.values()):
            for mode in ("unlit", "lit"):
                if flags == _MODES[mode]:
                    return mode
    raise ValueError("invalid_config")


def _signature(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _read_mode(*, fresh=False):
    global _path, _stamp, _mode, _poll_at, _audit_at
    with _lock:
        folder = xg_paths.CONTROL
        now = time.monotonic()
        if not fresh and _path == folder and now < _poll_at:
            return _mode
        changed_path = _path != folder
        _path, _poll_at = folder, now + _POLL
        path = Path(folder) / "candle_flag.json"
        try:
            stamp = _signature(path.stat())
            # fstat pins the opened file rather than accidentally stamping the
            # previous inode during another process's atomic replacement.
            if fresh or changed_path or stamp != _stamp or now >= _audit_at:
                _stamp, _audit_at = stamp, now + _AUDIT
                with path.open("rb") as f:
                    _stamp = _signature(os.fstat(f.fileno()))
                    _mode = _decode(f.read(_MAX_JSON + 1))
        except FileNotFoundError:
            _mode, _stamp = "off", None
        except OSError:
            _mode, _stamp = "off", None
            _warn("candle_config_unreadable")
            if fresh:  # A UI GET must not misreport a permissions or storage error as a real OFF.
                raise
        except (ValueError, RecursionError):
            _mode = "off"
            _warn("candle_config_invalid")
        return _mode


def get_mode():
    """UI/聊天读取最新文件。旧/坏配置均回退 off；不从输入采纳任意字段。"""
    return _read_mode(fresh=True)


def set_mode(mode):
    """原子替换整个配置。非法 mode 或写失败时不谎报成功。"""
    global _poll_at, _stamp
    if type(mode) is not str or mode not in _MODES:
        raise ValueError("invalid_candle_mode")
    doc = {"enabled": mode != "off"}
    if mode != "off":
        doc["flags"] = _MODES[mode]
    raw = (json.dumps(doc, separators=(",", ":")) + "\n").encode("utf-8")
    path = Path(xg_paths.CONTROL) / "candle_flag.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".candle-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    with _lock:
        _poll_at, _stamp = 0.0, None
    return mode


def _apply(body, mode):
    # candle_pose.tokens/labels both parse the entire body. Use their *same*
    # SHA-pinned codec once and access the actual field boundaries instead.
    # The nearest-label convention in CP.labels also covers unrelated trailing
    # history fields (animation clock, count, etc.); never write them.
    from qfsky.long0167.actor_codec.actor_wire_0167 import inspect_actor_wire
    from qfsky.long0167.actor_codec.actor_wire_schema_0167 import PUBLIC_ELF_SHA256
    obs = inspect_actor_wire(body, verified_profile_sha256=PUBLIC_ELF_SHA256, check_zero_padding=False)
    flags = _MODES[mode]
    hits = dict.fromkeys(flags, 0)
    out = bytearray(body)
    touched = False
    for label, bit in obs._boundaries:
        if label not in flags:
            continue
        hits[label] += 1
        width, count = _WIDTH_COUNT[label]
        # All approved values are all-ones at the pinned width. Raw alignment
        # and untouched padding from the original body are preserved byte-for-byte.
        if bit < 0 or bit + width * count > obs.bit_length or flags[label] != (1 << width) - 1:
            raise ValueError("candle_field_shape")
        for pos in range(bit, bit + width * count):
            byte, shift = divmod(pos, 8)  # game wire is LSB-first
            mask = 1 << shift
            if not out[byte] & mask:
                out[byte] |= mask
                touched = True
    counts = dict(obs._counts)
    poses = counts["pose_records"] + counts["history_pose_records"]
    if any(n != (poses if label == "0x1716a94" else 1) for label, n in hits.items()):
        raise ValueError("candle_field_count")
    return bytes(out) if touched else body


def patch_body(body):
    """调用者只提供自己的当帧完整 body；不修改种子、包头、增量/回执或其他玩家。"""
    try:
        mode = _read_mode()
        if mode != "off":
            return _apply(body, mode)
    except Exception:
        # Cosmetic failure must not stop the original pose or disconnect the runner.
        _warn("candle_frame_unchanged")
    return body
