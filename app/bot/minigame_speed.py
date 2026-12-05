"""Local arm-wrestling rate policy. No imports of runner, account or transport."""
import json
import math
import os
from pathlib import Path
import stat
import tempfile


FILE_NAME = "minigame_speed.json"
MAX_BYTES = 4096
LEVEL_RATES = ((1., 2.), (2., 4.), (4., 6.), (5., 8.), (15., 20.))


def validate_setting(obj):
    """Exactly one of {"hz": number 1..20} or {"level": integer 1..5}; never coerce strings."""
    if type(obj) is dict and set(obj) == {"hz"}:
        value = obj["hz"]
        # Bound first: float(very_large_int) could overflow; NaN/inf fail the range.
        if type(value) in (int, float) and 1 <= value <= 20:
            return {"hz": float(value)}
    elif type(obj) is dict and set(obj) == {"level"}:
        value = obj["level"]
        if type(value) is int and 1 <= value <= 5:
            return {"level": value}
    raise ValueError("expected hz:1..20 or level:1..5")


def rates(setting):
    setting = validate_setting(setting)
    if "level" in setting:
        return LEVEL_RATES[setting["level"] - 1]
    hz = setting["hz"]
    return max(1., hz - .5), min(20., hz + .5)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate speed setting key")
        result[key] = value
    return result


def parse_setting(raw):
    """Parse one UTF-8 speed document. Do not coerce bools, repeated keys, strings or oversized blobs."""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise ValueError("speed document is not a bounded UTF-8 document")
    return validate_setting(json.loads(raw.decode("utf-8"), object_pairs_hook=_unique))


def _read(pose_path):
    """One open/read for both the next-match view and the runner. Never follow a link or block on a FIFO."""
    if pose_path is None:
        return None, "missing"
    try:
        path = Path(pose_path).with_name(FILE_NAME)
        # Only regular local control files. In particular, never wait on a FIFO.
        if not stat.S_ISREG(path.lstat().st_mode):
            return None, "invalid"
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as f:
            opened = os.fstat(f.fileno())
            if not stat.S_ISREG(opened.st_mode):
                return None, "invalid"
            if not getattr(os, "O_NOFOLLOW", 0):
                current = path.lstat()
                if not stat.S_ISREG(current.st_mode) or not os.path.samestat(current,opened):
                    return None, "invalid"
            raw = f.read(MAX_BYTES + 1)
        return parse_setting(raw), "valid"
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError, RecursionError, TypeError):
        return None, "invalid"


def read_setting(pose_path):
    return _read(pose_path)[0]


def _view(setting, state):
    low, high = rates(setting) if setting is not None else (None, None)
    return {"ok": True, "source": "file" if setting is not None else "runner_env_or_default",
            "file_state": state, "setting": setting, "hz_min": low, "hz_max": high,
            "levels": [{"level": i, "hz_min": a, "hz_max": b}
                       for i, (a, b) in enumerate(LEVEL_RATES, 1)],
            "applies": "next_arm_game"}


def read_view(pose_path):
    """Settings display for the Android bridge, not the effective rate of a running game."""
    return _view(*_read(pose_path))


def save_setting(pose_path, doc):
    """Atomically store next-match preference; setup_api narrows its public request to level or reset."""
    path = Path(pose_path).with_name(FILE_NAME)
    if type(doc) is dict and set(doc) == {"reset"} and doc["reset"] is True:
        path.unlink(missing_ok=True)
        return _view(None, "missing")
    valid = validate_setting(doc)
    raw = (json.dumps(valid, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix=".arm-speed-", delete=False) as f:
            temp = Path(f.name)
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return _view(valid, "valid")


def environment_rates():
    """Preserve the legacy environment behavior, including inverted min/max."""
    def bounded(key, default):
        try:
            v = float(os.environ.get("CLAUDEWORK_MINIGAME_HZ_" + key, default))
        except (TypeError, ValueError, OverflowError):
            return default
        return min(20., max(1., v)) if math.isfinite(v) else default
    low = bounded("MIN", 5.)
    return low, max(low, bounded("MAX", 8.))


def resolve(pose_path):
    """Per-match rates as two floats; file wins, else legacy env, then defaults."""
    chosen = read_setting(pose_path)
    return rates(chosen) if chosen is not None else environment_rates()
