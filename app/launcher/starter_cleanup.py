"""Retire only explicitly recognized client artifacts after actual downloaded-data use."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import time
from uuid import uuid4

ACCOUNT = re.compile(r"[a-zA-Z0-9_-]{1,64}\Z")
RECORD = re.compile(r"[a-zA-Z0-9_-]{1,120}\Z")
HEX = re.compile(r"[a-f0-9]{64}\Z")
USER_UUID = re.compile(r"(?:[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})\Z")
TX = re.compile(r"[a-f0-9]{32}\Z")
VERSION = re.compile(r"0\.\d{1,3}\.\d{1,3}-\d{5,10}\Z")
BLOB = re.compile(r"blob-[a-f0-9]{32}\Z")
PART = re.compile(r"[a-f0-9]{64}\.part\Z")
STAGE = re.compile(r"(?:stage|tmp)-[a-f0-9]{32}\Z")
APK = re.compile(r"(?:merged|base|split_[a-zA-Z0-9_.-]{1,80})\.apk\Z")
HOP = re.compile(r"hop-[0-9a-f-]{36}\.json(?:\.pending)?\Z")
CAPTURE_LOG = re.compile(r"gamemsg-(?:exp-)?\d{4}-\d{4}\.jsonl\Z")
TASK_LOG = re.compile(r"task_[a-zA-Z0-9_-]{1,80}\.jsonl\Z")
SUMMARY_LOG = re.compile(r"[A-Za-z0-9_]{1,72}_auto_[0-9_-]{8,24}_summary\.json\Z")
KNOWN_LOGS = {"capture.out", "control_api.out", "companion.out", "desktop-backend.log",
              "long_runner.out", "long_runner.jsonl", "xg_ctl.jsonl", "xg_go.log", "control_api.log"}
RECORD_FILES = {"record.json", "actor.bin", "scene.bin", "cache.bin", "capture_evidence.json", ".xg-bootstrap.json"}
CATALOG_FILES = {"manifest.json", "source-metadata.json", "scene-provenance.json",
                 "scene.bin", "cache.bin", "actor.bin", "placement.json"}
GENERATED_EXTENSIONS = {".bin", ".json", ".npz", ".npy", ".glb", ".obj", ".ply", ".stl", ".f32", ".u32", ".i32", ".f64"}
PROTECTED = re.compile(r"(?:^|[-_.])(?:account|accounts|ai|secret|secrets|key|keys|token|tokens|credentials|password|config|settings|owner|persona|personas|chat|memory|notes|outfit|outfits|seats|learning)(?:$|[-_.])", re.I)
MIGRATION = Path("control/starter-migration")
STATE = MIGRATION / "cleanup.json"
RETIRED = MIGRATION / "retired"
USAGE = MIGRATION / "used"
PACKS = Path("gamedata-packs")
RELEASE = Path("runtime/terrain-experimental-20261104/release-v20-hop-trial")
CAPTURES = Path("runtime/private/current_profiles")
LEASE_ARTIFACTS = Path("runtime/terrain-experimental-20261104/online-asset-catalog-32maps-v32c")
MAX_AGE = 14 * 24 * 3600
MAX_LOG_BYTES = 64 * 1024**2
_SWEEP_INTERVAL = 120
_LAST = {}


def _name(value, rule):
    return (isinstance(value, str) and rule.fullmatch(value) and
            not PureWindowsPath(value).is_reserved())


def _guard(info, hardlinks=False):
    if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & 0x400):
        raise ValueError("cleanup_link")
    if stat.S_ISREG(info.st_mode):
        if info.st_nlink != 1 and not hardlinks:
            raise ValueError("cleanup_link")
    elif not stat.S_ISDIR(info.st_mode):
        raise ValueError("cleanup_type")


def _under(root, relative=Path("."), hardlinks=False):
    relative = Path(relative)
    if relative.is_absolute() or relative.drive or ".." in relative.parts or any(
            ":" in part or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
            for part in relative.parts):
        raise ValueError("cleanup_escape")
    base = Path(root)
    if not base.is_absolute() or base == Path(base.anchor) or ".." in base.parts:
        raise ValueError("cleanup_data_root")
    if os.name == "nt":
        from xg_paths import long_path
        base = Path(long_path(base))
    p = base / relative
    for parent in [*reversed(p.parents), p]:
        try:
            _guard(parent.lstat(), hardlinks)
        except FileNotFoundError:
            break
    return p


def _read(root, relative, limit=65536):
    p = _under(root, relative)
    with p.open("rb") as stream:
        raw = stream.read(limit + 1)
    if not raw or len(raw) > limit:
        raise ValueError("cleanup_document_size")
    return raw


def _doc(root, relative, limit=65536):
    value = json.loads(_read(root, relative, limit))
    if not isinstance(value, dict):
        raise ValueError("cleanup_document_shape")
    return value


def _write(root, relative, value):
    p = _under(root, relative)
    p.parent.mkdir(parents=True, exist_ok=True)
    p = _under(root, relative)
    temp = _under(root, Path(relative).parent / (".tmp-" + uuid4().hex))
    try:
        with temp.open("xb") as f:
            f.write(json.dumps(value, separators=(",", ":")).encode("ascii"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, p)
    finally:
        temp.unlink(missing_ok=True)


def _pack_state(root, *, verify_files=False):
    from xg_gamedata import pack_download
    if _under(root, PACKS / "pending.json").exists():
        raise ValueError("cleanup_pack_pending")
    raw = _read(root, PACKS / "index.json", 64 * 1024**2)
    doc = json.loads(raw)
    info = doc["manifest"]
    pack_download._manifest(info)
    selected = pack_download._selection(info, "online", None)
    records = doc["records"]
    if not isinstance(records, dict) or not selected:
        raise ValueError("cleanup_pack_index")
    kept = set()
    for pid, row in records.items():
        if not isinstance(row, dict) or not _name(row.get("blob"), BLOB):
            raise ValueError("cleanup_pack_index")
        expected = info["packs"].get(pid)
        if expected and row.get("sha256") == expected["sha256"]:
            kept.add(row["blob"])
    for pid in selected:
        row = records[pid]
        base = PACKS / "packs" / row["blob"]
        meta = info["packs"][pid]
        if (row.get("sha256") != meta["sha256"] or row.get("size") != meta["size"]
                or not _under(root, base).is_dir() or not isinstance(row.get("paths"), dict)
                or "files" in meta and len(row["paths"]) != meta["files"]):
            raise ValueError("cleanup_pack_incomplete")
        if verify_files:
            # Download already hashes approved files. Before irreversible deletion,
            # recheck each path and size, including missing-after-room state.
            for asset, proof in row["paths"].items():
                if (not isinstance(proof, list) or len(proof) != 2 or type(proof[0]) is not int
                        or proof[0] < 0 or not _name(proof[1], HEX)):
                    raise ValueError("cleanup_pack_index")
                parts = pack_download._parts(asset)
                entry = _under(root, base.joinpath(*parts)).lstat()
                if not stat.S_ISREG(entry.st_mode) or entry.st_size != proof[0]:
                    raise ValueError("cleanup_pack_incomplete")
    # Bind to the committed manifest plus selected on-disk blobs, not a task state.
    pin = [(k, records[k]["blob"], records[k]["sha256"]) for k in sorted(selected)]
    digest = sha256(json.dumps([info.get("build"), pin], separators=(",", ":")).encode("ascii")).hexdigest()
    return digest, kept


def pack_generation(data):
    """Snapshot the installed generation before the runner is started, never fetch."""
    try:
        return _pack_state(data)[0]
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def record_room_use(data, account, generation, packs):
    """Called only after the existing supervisor has verified a fresh confirmed room."""
    if not _name(account, ACCOUNT) or not _name(generation, HEX) or not _name(packs, HEX):
        return False
    if pack_generation(data) != packs:
        return False
    try:
        _write(data, USAGE / (account + ".json"), {"generation": generation, "packs": packs})
        return True
    except (OSError, ValueError, TypeError):
        return False


def _generation(data, account, user_uuid):
    from xg_gamedata import bootstrap
    # A room observation does not by itself certify every map in an older
    # starter install. Require the transactional verifier's matching receipt.
    if not bootstrap.ready_for_pack(data, account, user_uuid, bootstrap.pack_generation(data)):
        return None
    return bootstrap.generation(data, account, user_uuid)


def _binding(user_uuid):
    from qfsky.join0167_profile import account_binding
    return account_binding(user_uuid)


def _used(root, account, user_uuid, packs):
    try:
        generation = _generation(root, account, user_uuid)
        row = _doc(root, USAGE / (account + ".json"))
        return bool(_name(generation, HEX) and row == {"generation": generation, "packs": packs})
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return False


def status(data):
    try:
        fields = _doc(data, STATE)
        size = fields["freedBytes"]
        if type(size) is int and size >= 0:
            return {"freedBytes": size}
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {"freedBytes": 0}


def _names(root, relative):
    try:
        return tuple(p.name for p in _under(root, relative).iterdir())
    except (OSError, ValueError):
        return ()


def _target(root, relative, category, add, busy, *, accept=None, last=None, hardlinks=False):
    """Snapshot only this candidate; reject any unknown, linked, or replaced child."""
    snapshots, dirs = [], []
    try:
        p = _under(root, relative, hardlinks)
        def scan(path):
            i = path.lstat()
            _guard(i, hardlinks)
            child = path.relative_to(p).as_posix()
            if stat.S_ISDIR(i.st_mode):
                if accept is not None and child != "." and not accept(child, True):
                    raise ValueError("cleanup_unknown")
                dirs.append(path)
                for entry in path.iterdir():
                    scan(entry)
            else:
                if accept is not None and not accept(child, False):
                    raise ValueError("cleanup_unknown")
                snapshots.append((path, i))
        scan(p)
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    snapshots.sort(key=lambda entry: entry[0].name == last)
    for path, before in snapshots:
        if busy():
            return False
        try:
            child = Path(relative) / path.relative_to(p)
            path = _under(root, child, hardlinks)
            after = path.lstat()
            _guard(after, hardlinks)
            fields = ("st_dev", "st_ino", "st_mtime_ns", "st_size")
            if any(getattr(before, k) != getattr(after, k) for k in fields):
                return False
            path.unlink()
            add(category, before.st_size)
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            return False
    for path in reversed(dirs):
        try:
            if busy():
                return False
            _under(root, Path(relative) / path.relative_to(p)).rmdir()
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            return False
    return True


def _record_file(name, directory):
    return not directory and name in RECORD_FILES


def _catalog_file(name, directory):
    p = Path(name)
    if any(not _name(k, RECORD) for k in (p.parts if directory else p.parts[:-1])):
        return False
    return directory or p.name in CATALOG_FILES


def _generated(name, directory):
    p = Path(name)
    return all(re.fullmatch(r"[A-Za-z0-9_.-]{1,135}", part) and not PROTECTED.search(part)
               and part.casefold() not in {"names", "icons", "props"} for part in p.parts) and (
        directory or p.suffix in GENERATED_EXTENSIONS)


def _terrain(name, directory):
    """本机生成地形的目录：除成品外还有程序自己写的日志、锁和中间文件。"""
    parts = Path(name).parts
    return all(re.fullmatch(r"[A-Za-z0-9_.~-]{1,135}", part) and not PROTECTED.search(part) for part in parts) and (
        directory or Path(name).suffix.lower() in GENERATED_EXTENSIONS | {".log", ".lock", ".jso", ".tmp", ".pending"})


def _pack_child(name, directory):
    from xg_gamedata.pack_download import _parts
    try:
        pieces = _parts(name)
        return all(not PROTECTED.search(p) for p in pieces)
    except (ValueError, RuntimeError):
        return False


def _expired(root, path, now, *, max_size=None):
    try:
        info = _under(root, path).lstat()
        return info.st_mtime <= now - MAX_AGE or (max_size is not None and info.st_size > max_size)
    except (OSError, ValueError):
        return False


def _retire_account(root, account, user_uuid, add, busy):
    parent = RETIRED / account
    for child in _names(root, parent):
        if not _name(child, TX):
            continue
        rel = parent / child
        try:
            receipt = _doc(root, rel / "receipt.json")
            records = receipt["record_dirs"]
            if (receipt.get("schema") != 1 or not _name(receipt.get("generation"), HEX)
                    or not isinstance(records, list) or len(records) > 500
                    or any(not _name(r, RECORD) or r.startswith("xg-start-") for r in records)):
                continue
            done = True
            for name in records:
                record = CAPTURES / name
                if not _under(root, record).exists():
                    continue
                try:
                    meta = _doc(root, record / "record.json")
                except FileNotFoundError:
                    # Only a directory we finished emptying may lose the metadata.
                    if not _names(root, record):
                        done = _target(root, record, "recordings", add, busy, accept=_record_file) and done
                    else:
                        done = False
                    continue
                if ((meta.get("account_binding") or {}).get("value") != _binding(user_uuid)
                        or meta.get("source_kind") == "android-default-identity"):
                    done = False
                    continue
                done = _target(root, record, "recordings", add, busy, accept=_record_file, last="record.json") and done
            done = _target(root, rel / "catalog", "old_catalogs", add, busy, accept=_catalog_file) and done
            done = _target(root, rel / "starter-record", "old_catalogs", add, busy, accept=_record_file) and done
            if done and _names(root, rel) == ("receipt.json",):
                _target(root, rel, "old_catalogs", add, busy, accept=lambda n, d: not d and n == "receipt.json")
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            continue


def _shared(root, current_game, kept_blobs, now, add, busy):
    def remove(path, category, check=None):
        return _target(root, path, category, add, busy, accept=check)

    # The current generated terrain can be retired too: every account has now used
    # the pack-pinned data. The names, icons, catalog/props readers' data stay put.
    known_file = lambda n, d: n == "." and not d
    scoped = [RELEASE / "assets", RELEASE / "terrain"]
    remove(RELEASE / "multimap-catalog.json", "old_terrain", known_file)
    for version in _names(root, Path("game")):
        if not _name(version, VERSION):
            continue
        folder = Path("game") / version
        scoped.append(folder / "terrain")
        if version != current_game:
            scoped.append(folder / "catalog-inputs")
    for target in scoped:
        # 同一份地形会在两个版本目录间硬链接；删掉一个名字不影响另一个。
        _target(root, target, "old_terrain", add, busy, accept=_terrain, hardlinks=True)
    for base in (Path("game/apk"), *(Path("game") / name / "apk" for name in _names(root, Path("game"))
                                      if _name(name, VERSION))):
        for name in _names(root, base):
            if _name(name, APK):
                remove(base / name, "apk", known_file)
    remove(Path("runtime/native/libBootloader.so"), "native", known_file)
    for name in _names(root, Path("hop-proofs")):
        if _name(name, HOP):
            remove(Path("hop-proofs") / name, "old_terrain", known_file)
    for name in _names(root, PACKS / "packs"):
        if _name(name, BLOB) and name not in kept_blobs:
            remove(PACKS / "packs" / name, "obsolete_packs", _pack_child)
    for parent, rule in ((PACKS / "partial", PART), (PACKS, STAGE)):
        for name in _names(root, parent):
            p = parent / name
            if _name(name, rule) and _expired(root, p, now):
                remove(p, "expired_downloads", known_file if (rule is PART or name.startswith("tmp-")) else _pack_child)
    _purge_trash(root, add, busy)


def _purge_trash(root, add, busy):
    # The original service revalidates its own indexed batch, content policy and
    # fingerprint immediately before removing it. Never recurse through trash/.
    from data_cleanup import CleanupService
    if not _under(root, Path("trash/.xg-cleanup-index.json")).is_file() or busy():
        return
    service = CleanupService(root, is_online=busy, is_busy=busy)
    preview = service.purge_preview()
    if preview.get("ok") and not busy():
        purged = service.purge(preview["plan_id"], confirm=True)
        if purged.get("ok"):
            add("old_trash", preview.get("total_bytes", 0))


def _expire_logs(root, now, add, busy):
    parent = Path("logs")
    for name in _names(root, parent):
        p = parent / name
        if (name in KNOWN_LOGS or _name(name, TASK_LOG) or _name(name, SUMMARY_LOG)) and _expired(
                root, p, now, max_size=MAX_LOG_BYTES):
            _target(root, p, "expired_logs", add, busy, accept=lambda n, d: n == "." and not d)
    for parent, category, rule in ((Path("captures"), "expired_captures", CAPTURE_LOG),
                                    (LEASE_ARTIFACTS, "expired_logs", None)):
        for name in _names(root, parent):
            p = parent / name
            if (name == "candidate-runner.out" if rule is None else _name(name, rule)) and _expired(
                    root, p, now, max_size=MAX_LOG_BYTES):
                _target(root, p, category, add, busy, accept=lambda n, d: n == "." and not d)


def sweep(data, accounts, *, current_game, busy, now=time.time, throttle=True):
    """Offline only; any unknown or protected path is retained. Call under API lock."""
    next_check = 0.0
    busy_result = True

    def blocked(*, force=False):
        # Process enumeration is costly. API LOCK plus the pack writer lock
        # serialize UI work; also periodically recheck foreign/local processes.
        nonlocal next_check, busy_result
        observed = time.monotonic()
        if force or observed >= next_check or busy_result:
            try:
                busy_result = bool(busy())
            except Exception:
                busy_result = True
            next_check = observed + 0.25
        return busy_result

    if blocked(force=True) or not _name(current_game, VERSION):
        return status(data)
    slot = str(Path(os.path.abspath(data)))
    clock = now()
    if throttle and clock - _LAST.get(slot, float("-inf")) < _SWEEP_INTERVAL:
        return status(data)
    _LAST[slot] = clock
    counts = {}
    def add(category, size):
        if type(size) is int and size > 0:
            counts[category] = counts.get(category, 0) + size
    try:
        accounts = tuple(accounts)
        if (not accounts or len(accounts) > 500 or
                any(not _name(a, ACCOUNT) or not isinstance(u, str) or not USER_UUID.fullmatch(u)
                    for a, u in accounts) or
                len({a.casefold() for a, _ in accounts}) != len(accounts)):
            return status(data)
        from xg_gamedata import pack_download
        # Downloader operations may originate outside the API's general lock.
        pack_root = _under(data, PACKS)
        if not pack_root.is_dir() or _under(data, MIGRATION / "pending.json").exists():
            return status(data)
        with pack_download._writer(pack_root):
            packs, kept_blobs = _pack_state(data)
            used = [(a, u) for a, u in accounts if _used(data, a, u, packs)]
            if not used or blocked() or _pack_state(data, verify_files=True) != (packs, kept_blobs):
                return status(data)
            for a, u in used:
                if blocked():
                    break
                _retire_account(data, a, u, add, blocked)
            if len(used) == len(accounts) and not blocked():
                _shared(data, current_game, kept_blobs, clock, add, blocked)
                _expire_logs(data, clock, add, blocked)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        pass
    if counts:
        try:
            total = status(data)["freedBytes"] + sum(counts.values())
            # File is the compact cleanup log: categories and sizes only, no
            # account names, filesystem paths, room details or growing history.
            _write(data, STATE, {"freedBytes": total, "lastBytesByCategory": counts})
        except (OSError, ValueError, TypeError):
            pass
    return status(data)
