"""Retire only explicitly recognized client artifacts after actual downloaded-data use."""
from __future__ import annotations

from hashlib import sha256
from itertools import chain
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
_AUTO_LIMIT = 900
_MANUAL_LIMIT = 570
_RETIRING = ".xg-retiring.json"


class _Paused(Exception):
    """Leave the writer and API locks normally. Never reuse a partial verification."""


def _noop():
    pass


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
        base = Path(long_path(base, force=True))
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
        from xg_paths import _replace_retry
        _replace_retry(temp, p, attempts=5, delay=0.025)
    finally:
        temp.unlink(missing_ok=True)


def _pack_state(root, *, verify_files=False, check=_noop):
    from xg_gamedata import pack_download
    if _under(root, PACKS / "pending.json").exists():
        raise ValueError("cleanup_pack_pending")
    raw = _read(root, PACKS / "index.json", 64 * 1024**2)
    if verify_files:
        # 事务收据依赖索引摘要。Windows 原位改写可能保留全部缓存键，删除前以实读字节复核。
        from xg_gamedata import bootstrap
        if sha256(raw).hexdigest() != bootstrap.pack_generation(root):
            raise ValueError("cleanup_pack_index")
    doc = json.loads(raw)
    info = doc["manifest"]
    pack_download._manifest(info)
    selected = pack_download._selection(info, "online", None)
    records = doc["records"]
    if not isinstance(records, dict) or not selected:
        raise ValueError("cleanup_pack_index")
    kept = set()
    for pid, row in records.items():
        check()
        if not isinstance(row, dict) or not _name(row.get("blob"), BLOB):
            raise ValueError("cleanup_pack_index")
        expected = info["packs"].get(pid)
        if expected and row.get("sha256") == expected["sha256"]:
            kept.add(row["blob"])
    for pid in selected:
        check()
        row = records[pid]
        base = PACKS / "packs" / row["blob"]
        meta = info["packs"][pid]
        if (row.get("sha256") != meta["sha256"] or row.get("size") != meta["size"]
                or not _under(root, base).is_dir() or not isinstance(row.get("paths"), dict)
                or "files" in meta and len(row["paths"]) != meta["files"]):
            raise ValueError("cleanup_pack_incomplete")
        if verify_files:
            # 进房后也可能损坏。真正删旧数据前按块校验内容，读失败或让路均不得放行。
            for asset, proof in row["paths"].items():
                check()
                if (not isinstance(proof, list) or len(proof) != 2 or type(proof[0]) is not int
                        or proof[0] < 0 or not _name(proof[1], HEX)):
                    raise ValueError("cleanup_pack_index")
                parts = pack_download._parts(asset)
                path = _under(root, base.joinpath(*parts))
                entry = path.lstat()
                if not stat.S_ISREG(entry.st_mode) or entry.st_size != proof[0]:
                    raise ValueError("cleanup_pack_incomplete")
                with path.open("rb") as stream:
                    if pack_download._hash(stream, check) != tuple(proof):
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
    # A tf40 receipt can still match its own old index and room proof. It
    # must never authorize retirement while the new release is uninstalled.
    from xg_gamedata.pack_download import PackStore
    from xg_gamedata.terrain_packs import SOURCE_BUILD
    if (bootstrap.GAME_VERSION != bootstrap.CURRENT_GAME_VERSION
            or not PackStore(Path(data) / PACKS).present(expected_build=SOURCE_BUILD)):
        return None
    return bootstrap.generation(data, account, user_uuid)


def _ready(root, account, user_uuid):
    """新数据已按当前下载包逐号校验过（不要求这个号已经上过线）。"""
    try:
        return bool(_name(_generation(root, account, user_uuid), HEX))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return False


class _Tally:
    """按类别累计字节；dry=True 时只统计，_target 不删任何东西。"""

    def __init__(self, dry=False, check=_noop):
        self.dry, self.counts, self.check = dry, {}, check

    def __call__(self, category, size):
        if type(size) is int and size > 0:
            self.counts[category] = self.counts.get(category, 0) + size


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


def _names(root, relative, check=_noop):
    # Path.iterdir 在部分 Python 版本会先列完整个目录。
    try:
        names = []
        with os.scandir(_under(root, relative)) as entries:
            for entry in entries:
                check()
                names.append(entry.name)
        return tuple(names)
    except (OSError, ValueError):
        return ()


def _target(root, relative, category, add, busy, *, accept=None, last=None, hardlinks=False):
    """Snapshot only this candidate; reject any unknown, linked, or replaced child."""
    check = getattr(add, "check", _noop)
    entrypoints, first, snapshots, tail, dirs = [], [], [], [], []
    check()
    try:
        p = _under(root, relative, hardlinks)
        def scan(path):
            check()
            i = path.lstat()
            _guard(i, hardlinks)
            child = path.relative_to(p).as_posix()
            if stat.S_ISDIR(i.st_mode):
                if accept is not None and child != "." and not accept(child, True):
                    raise ValueError("cleanup_unknown")
                dirs.append(path)
                with os.scandir(path) as entries:
                    for entry in entries:
                        scan(path / entry.name)
            else:
                if accept is not None and not accept(child, False):
                    raise ValueError("cleanup_unknown")
                # 旧地形/场景的就绪入口必须先失效，不能留着指向半删的文件。
                if path.name == last:
                    tail.append((path, i))
                elif path.parent == p and path.name.casefold() in ("multimap-catalog.json", "index.json"):
                    entrypoints.append((path, i))
                elif path.name.casefold() in ("manifest.json", "record.json"):
                    first.append((path, i))
                else:
                    snapshots.append((path, i))
        scan(p)
    except FileNotFoundError:
        return not dirs  # 子项在扫描中消失不代表整个目录已清完。
    except (OSError, ValueError):
        return False
    if getattr(add, "dry", False):
        for path, before in chain(entrypoints, first, snapshots, tail):
            check()
            # 同一份文件有多个硬链接时只算一次，别把能腾出的空间报大了。
            add(category, before.st_size // max(1, before.st_nlink))
        return True
    if last == "record.json" and tail:
        # 全目录准入后才撤下旧录图入口。保留原绑定用于下次复核；中断后
        # register_pending 也不会把缺了 actor/scene 的录图重新登记。
        path, before = tail[0]
        marker = path.with_name(_RETIRING)
        if busy() or marker.exists():
            return False
        try:
            source = _under(root, Path(relative) / last)
            current = source.lstat()
            if (not os.path.samestat(current, before) or current.st_size != before.st_size
                    or current.st_mtime_ns != before.st_mtime_ns or busy()):
                return False
            source.rename(marker)
            tail = [(marker, before)]
        except (OSError, ValueError):
            return False
    for path, before in chain(entrypoints, first, snapshots, tail):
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
            if busy():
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
    for child in _names(root, parent, add.check):
        add.check()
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
                add.check()
                record = CAPTURES / name
                if not _under(root, record).exists():
                    continue
                try:
                    metadata = "record.json" if _under(root, record / "record.json").exists() else _RETIRING
                    meta = _doc(root, record / metadata)
                except FileNotFoundError:
                    # Only a directory we finished emptying may lose the metadata.
                    if not _names(root, record, add.check):
                        done = _target(root, record, "recordings", add, busy, accept=_record_file) and done
                    else:
                        done = False
                    continue
                if ((meta.get("account_binding") or {}).get("value") != _binding(user_uuid)
                        or meta.get("source_kind") == "android-default-identity"):
                    done = False
                    continue
                def allowed(child, directory):
                    if child == _RETIRING:
                        return metadata == _RETIRING and not directory
                    return _record_file(child, directory) and (child != "record.json" or child == metadata)
                done = _target(root, record, "recordings", add, busy, accept=allowed, last=metadata) and done
            done = _target(root, rel / "catalog", "old_catalogs", add, busy, accept=_catalog_file) and done
            done = _target(root, rel / "starter-record", "old_catalogs", add, busy, accept=_record_file) and done
            if getattr(add, "dry", False):
                if done:
                    add("old_catalogs", _under(root, rel / "receipt.json").lstat().st_size)
            elif done and _names(root, rel, add.check) == ("receipt.json",):
                _target(root, rel, "old_catalogs", add, busy, accept=lambda n, d: not d and n == "receipt.json")
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            continue


def _shared_targets(root, current_game, kept_blobs, now, check):
    # 锁外预判和锁内清理共用候选清单；预判只看入口，不递归、不校验包内文件。
    known_file = lambda n, d: n == "." and not d
    yield RELEASE / "multimap-catalog.json", "old_terrain", known_file
    yield RELEASE / "assets", "old_terrain", _terrain
    yield RELEASE / "terrain", "old_terrain", _terrain
    versions = []
    for version in _names(root, Path("game"), check):
        check()
        if not _name(version, VERSION):
            continue
        folder = Path("game") / version
        versions.append(folder)
        if version != current_game:
            yield folder / "terrain", "old_terrain", _terrain
            yield folder / "catalog-inputs", "old_terrain", _terrain
    for folder in [Path("game"), *versions]:
        check()
        base = folder / "apk"
        for name in _names(root, base, check):
            check()
            if _name(name, APK):
                yield base / name, "apk", known_file
    yield Path("runtime/native/libBootloader.so"), "native", known_file
    for name in _names(root, Path("hop-proofs"), check):
        check()
        if _name(name, HOP):
            yield Path("hop-proofs") / name, "old_terrain", known_file
    for name in _names(root, PACKS / "packs", check):
        check()
        if _name(name, BLOB) and name not in kept_blobs:
            yield PACKS / "packs" / name, "obsolete_packs", _pack_child
    for parent, rule in ((PACKS / "partial", PART), (PACKS, STAGE)):
        for name in _names(root, parent, check):
            check()
            p = parent / name
            if _name(name, rule) and _expired(root, p, now):
                yield p, "expired_downloads", known_file if rule is PART or name.startswith("tmp-") else _pack_child
    parent = Path("logs")
    for name in _names(root, parent, check):
        check()
        p = parent / name
        if (name in KNOWN_LOGS or _name(name, TASK_LOG) or _name(name, SUMMARY_LOG)) and _expired(
                root, p, now, max_size=MAX_LOG_BYTES):
            yield p, "expired_logs", known_file
    for parent, category, rule in ((Path("captures"), "expired_captures", CAPTURE_LOG),
                                    (LEASE_ARTIFACTS, "expired_logs", None)):
        for name in _names(root, parent, check):
            check()
            p = parent / name
            if (name == "candidate-runner.out" if rule is None else _name(name, rule)) and _expired(
                    root, p, now, max_size=MAX_LOG_BYTES):
                yield p, category, known_file


def _shared(root, current_game, kept_blobs, now, add, busy):
    for path, category, accept in _shared_targets(root, current_game, kept_blobs, now, add.check):
        if busy():
            return
        # 同一份地形会在两个版本目录间硬链接；删掉一个名字不影响另一个。
        done = _target(root, path, category, add, busy, accept=accept, hardlinks=accept is _terrain)
        if not done and path == RELEASE / "multimap-catalog.json":
            return  # 旧目录的入口仍在，保留它引用的资源。
    _purge_trash(root, add, busy)


def _purge_trash(root, add, busy):
    # The original service revalidates its own indexed batch, content policy and
    # fingerprint immediately before removing it. Never recurse through trash/.
    from data_cleanup import CleanupService
    if not _under(root, Path("trash/.xg-cleanup-index.json")).is_file() or busy():
        return
    service = CleanupService(root, is_online=busy, is_busy=busy, checkpoint=busy)
    preview = service.purge_preview()
    add.check()
    if preview.get("ok") and getattr(add, "dry", False):
        add("old_trash", preview.get("total_bytes", 0))
    elif preview.get("ok") and not busy():
        purged = service.purge(preview["plan_id"], confirm=True)
        if purged.get("ok"):
            add("old_trash", preview.get("total_bytes", 0))
        elif purged.get("removed_bytes"):
            add("old_trash", purged["removed_bytes"])
        add.check()


def _eligible(accounts):
    return (0 < len(accounts) <= 500 and
            all(_name(a, ACCOUNT) and isinstance(u, str) and USER_UUID.fullmatch(u) for a, u in accounts) and
            len({a.casefold() for a, _ in accounts}) == len(accounts))


def _has_work(root, accounts, ready, current_game, kept, clock, check):
    for account, _ in ready:
        check()
        for tx in _names(root, RETIRED / account, check):
            check()
            try:
                if _name(tx, TX) and _under(root, RETIRED / account / tx / "receipt.json").is_file():
                    return True
            except (OSError, ValueError):
                continue
    if len(ready) < len(accounts):
        return False
    for path, _, accept in _shared_targets(root, current_game, kept, clock, check):
        check()
        try:
            if _under(root, path, hardlinks=accept is _terrain).exists():
                return True
        except (OSError, ValueError):
            continue  # 与 _target 一样逐项保留不可确认的链接，不拦住其他候选。
    index = Path("trash/.xg-cleanup-index.json")
    return _under(root, index).is_file() and bool(_doc(root, index, 32 * 1024**2).get("batches"))


def _throttled(slot, clock):
    return 0 <= clock - _LAST.get(slot, float("-inf")) < _SWEEP_INTERVAL


def automatic_due(data, snapshot, *, current_game, busy, now=time.time):
    """只读预检，不给删除授权。无候选时连操作锁、进程枚举和逐文件校验都跳过。"""
    slot, clock = os.path.abspath(data), now()
    if _throttled(slot, clock):
        return False
    _LAST[slot] = clock
    try:
        if (not _name(current_game, VERSION) or not _under(data, PACKS / "index.json").is_file()
                or _under(data, MIGRATION / "pending.json").exists()):
            return False
        accounts = tuple(snapshot() or ())
        if not _eligible(accounts) or not _under(data, USAGE).is_dir():
            return False
        packs, kept = _pack_state(data)
        ready = [(a, u) for a, u in accounts if _ready(data, a, u)]
        if (not any(_used(data, a, u, packs) for a, u in ready)
                or not _has_work(data, accounts, ready, current_game, kept, clock, _noop) or busy()):
            return False
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return False
    # 预检成功不消费本轮；被前台抢先时下次空闲再试。
    _LAST.pop(slot, None)
    return True


def sweep(data, accounts, *, current_game, busy, now=time.time, throttle=True, manual=False, dry=False,
          interrupted=None):
    """Offline only; any unknown or protected path is retained. Call under API lock.

    自动清理：至少一个号用当前这批新数据真正进过房（证明本机能用），此后凡是新数据校验通过的号
    都清旧录图；全部号都校验通过才清共用的旧地形/安装包，不必等每个号都上线。
    manual=True：哥哥或用户在界面上确认过，不再要求进过房；dry=True 只统计不删除。
    """
    slot, clock = os.path.abspath(data), now()
    if not manual and throttle and _throttled(slot, clock):
        return status(data)
    if not manual:
        _LAST[slot] = clock
    deadline = time.monotonic() + (_MANUAL_LIMIT if manual else _AUTO_LIMIT)
    next_check = 0.0
    busy_result = False

    def check():
        # 让路不能复用 250ms 的进程检查缓存，也不能只跳出最内层循环。
        if (interrupted and interrupted()) or time.monotonic() >= deadline:
            raise _Paused

    def blocked(*, force=False):
        # Process enumeration is costly. API LOCK plus the pack writer lock
        # serialize UI work; also periodically recheck foreign/local processes.
        nonlocal next_check, busy_result
        check()
        if not busy_result and (force or time.monotonic() >= next_check):
            try:
                busy_result = bool(busy())
            except Exception:
                busy_result = True
            next_check = time.monotonic() + 0.25
            check()
        return busy_result

    add = _Tally(dry, check)
    counts = add.counts
    reason = "cleanup_not_ready"
    try:
        accounts = tuple(accounts)
        if not _name(current_game, VERSION) or not _eligible(accounts) or blocked(force=True):
            return status(data)
        from xg_gamedata import pack_download
        # Downloader operations may originate outside the API's general lock.
        pack_root = _under(data, PACKS)
        if not pack_root.is_dir() or _under(data, MIGRATION / "pending.json").exists():
            return status(data)
        with pack_download._writer(pack_root):
            packs, kept_blobs = _pack_state(data, check=check)
            ready, proven = [], manual
            for a, u in accounts:
                check()
                if _ready(data, a, u):
                    ready.append((a, u))
                    proven = proven or _used(data, a, u, packs)
            if manual and len(ready) != len(accounts):
                return {"ok": False, "code": reason}
            if not proven or blocked():
                return status(data)
            if not manual and not _has_work(data, accounts, ready, current_game, kept_blobs, clock, check):
                return status(data)
            if (_pack_state(data, verify_files=True, check=check) != (packs, kept_blobs)
                    or blocked(force=True) or _under(data, MIGRATION / "pending.json").exists()):
                return status(data)
            for a, u in ready:
                if blocked():
                    break
                _retire_account(data, a, u, add, blocked)
            if len(ready) == len(accounts) and not blocked():
                _shared(data, current_game, kept_blobs, clock, add, blocked)
            reason = "" if not blocked() else "cleanup_busy"
    except _Paused:
        reason = "cleanup_timeout" if manual else "cleanup_busy"
        if not manual:
            _LAST.pop(slot, None)  # 已删字节仍记账；下次从头核实，不信任中断前的快照。
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        pass
    if dry:
        return {"ok": not reason, "code": reason, "bytes": sum(counts.values()), "categories": dict(counts)}
    if counts:
        try:
            total = status(data)["freedBytes"] + sum(counts.values())
            # File is the compact cleanup log: categories and sizes only, no
            # account names, filesystem paths, room details or growing history.
            _write(data, STATE, {"freedBytes": total, "lastBytesByCategory": counts})
        except (OSError, ValueError, TypeError):
            pass
    if manual:
        return {"ok": not reason, "code": reason, "bytes": sum(counts.values()), "categories": dict(counts),
                **status(data)}
    return status(data)


_MANUAL = {"cleanup_not_ready": "还有游戏号没准备好最新的开局数据。请先完成上面的“开局数据与地形”，再清理。",
           "cleanup_timeout": "本次处理时间较长，已暂停。请重新预览，再继续清理剩余旧数据。",
           "cleanup_busy": "小光在线或正在处理数据，这次没有清完。请让小光下线后再试。"}
_LABELS = (("old_terrain", "旧版本地形"), ("apk", "旧安装包"), ("recordings", "旧版本机数据"), ("old_catalogs", "旧地图目录"),
           ("obsolete_packs", "过期下载包"), ("old_trash", "旧回收区"), ("expired_downloads", "下载残留"),
           ("expired_captures", "旧运行记录"), ("expired_logs", "旧日志"), ("native", "旧组件"))


def manual(data, accounts, action, confirm, *, current_game, busy, now=time.time):
    """界面按钮：preview 只统计；clean 必须带 confirm=True。"""
    if action not in ("preview", "clean") or action == "clean" and confirm is not True:
        return {"ok": False, "code": "cleanup_confirm", "message": "请先查看可以清理多少，再确认清理。"}
    if busy():
        return {"ok": False, "code": "cleanup_busy", "message": "请先让小光下线，并等待当前资源任务结束。"}
    result = sweep(data, accounts, current_game=current_game, busy=busy, now=now,
                   manual=True, dry=action == "preview")
    if "code" not in result:  # sweep 的早退分支只返回累计值
        result = {"ok": False, "code": "cleanup_not_ready"}
    sizes = result.pop("categories", {})
    result["items"] = [{"label": label, "bytes": sizes[key]} for key, label in _LABELS if sizes.get(key)]
    if not result["ok"]:
        result["message"] = _MANUAL.get(result["code"], _MANUAL["cleanup_not_ready"])
    return result
