"""Consent-gated resource downloads, separate from account data."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import random
import threading
import shutil
import stat
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
import zlib

from .pack_stream import RetryTransfer as _RetryTransfer, Stream
from .pack_xz import wire_meta, unpack_xz

HOME = "CandleSpace"
BOOT = "data-bootstrap"
_CHUNK = 128 * 1024
_META = 4 * 1024**2
_INDEX = 64 * 1024**2
_PACK = 2 * 1024**3
_COUNT = 100_000
_ID = re.compile(r"[A-Za-z0-9_-]{1,96}\Z")
_BUILD = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}\Z")
_DIGEST = re.compile(r"[a-fA-F0-9]{64}\Z")
_BLOB = re.compile(r"blob-[a-f0-9]{32}\Z")
_STAGE = re.compile(r"stage-[a-f0-9]{32}\Z")
_DOS = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    prefix + suffix for prefix in ("COM", "LPT") for suffix in "123456789¹²³"
}


class PackDownloadError(RuntimeError):
    """Stable error code; no server body, credentials, or local path."""

    def __init__(self, code, *, reason=""):
        self.code, self.reason = code, reason
        super().__init__(code)


_IDLE = 45.0
_HEADER = 35.0  # leave Caddy its existing 30s upstream-header budget
_LIVE = 12.0  # total per manifest attempt, including headers/body and slow trickles
_BACKOFF = (1, 2, 4, 8, 15, 25, 30, 30, 30, 30, 30, 30, 30)
_RETRY_WINDOW = 240.0
_LOG_LOCK = threading.Lock()


def _pause(delay, check):
    end = time.monotonic() + delay
    while True:
        check()
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(.25, left))


def _failed(reason, *, manifest=False):
    if reason == "http_429":
        return "gamedata_rate_limited"
    if reason.startswith("http_5"):
        return "gamedata_service_unavailable"
    if reason in {"stall", "header_timeout"}:
        return "gamedata_manifest_timeout" if manifest else "gamedata_download_stalled"
    return "gamedata_network"


def _delay(base, exc):
    return max(base * random.uniform(.9, 1.1), exc.retry_after)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _decode(raw):
    def reject(_):
        raise ValueError("invalid number")
    return json.loads(raw, object_pairs_hook=_object, parse_constant=reject)


def _encode(doc):
    return json.dumps(doc, sort_keys=True, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _dos(name):
    return name.split(".", 1)[0].rstrip(" ").upper() in _DOS


def _parts(name):
    parts = name.split("/")
    if len(name) > 1024 or any(
        p in ("", ".", "..") or p.endswith((".", " ")) or _dos(p)
        or len(p.encode("utf-16-le", "surrogatepass")) > 510
        or re.search(r"~[0-9]+(?:\.|$)", p)
        or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF or c in '<>:"\\|?*' for c in p)
        for p in parts
    ):
        raise PackDownloadError("gamedata_archive")
    return parts


def _long_path(path):
    path = os.path.abspath(os.fspath(path))
    if os.name != "nt" or path.startswith("\\\\?\\"):
        return Path(path)
    if path.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + path[2:])
    return Path("\\\\?\\" + path)


def _public_path(path):
    name = str(path)
    if len(name) < 240 and name.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + name[8:])
    if len(name) < 240 and name.startswith("\\\\?\\"):
        return Path(name[4:])
    return path


def _fs(fn, *args, **kw):
    for attempt in range(6):
        try:
            return fn(*args, **kw)
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 5:
                raise
            time.sleep(0.025 * (attempt + 1))


def _check_link(path):
    try:
        info = _fs(path.lstat)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise PackDownloadError("gamedata_storage")


def _child(root, name):
    _check_link(root)
    path = root
    for part in _parts(name):
        path /= part
        _check_link(path)
    return path


def _mkdir(path):
    _fs(path.mkdir, parents=True, exist_ok=True)


def _unlink(path):
    _fs(path.unlink, missing_ok=True)


def _atomic(path, raw):
    temp = _child(path.parent, "tmp-" + uuid4().hex)
    try:
        with _fs(temp.open, "xb") as dst:
            dst.write(raw)
            dst.flush()
            os.fsync(dst.fileno())
        _fs(os.replace, temp, path)
    finally:
        _unlink(temp)


def _read_index(path):
    with _fs(path.open, "rb") as src:
        raw = src.read(_INDEX + 1)
    if len(raw) > _INDEX:
        raise ValueError("cache index limit")
    return _decode(raw)


def _space(root, needed):
    if shutil.disk_usage(root).free < needed + 16 * 1024**2:
        raise PackDownloadError("gamedata_space")


def _noop():
    pass


def _hash(src, check):
    acc, size = sha256(), 0
    while chunk := src.read(_CHUNK):
        check()
        size += len(chunk)
        acc.update(chunk)
    return size, acc.hexdigest()


@contextmanager
def _writer(root):
    _check_link(root)
    _mkdir(root)
    with _fs(_child(root, "download.lock").open, "a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise PackDownloadError("gamedata_busy") from None
        yield


def _manifest(doc):
    try:
        if (type(doc.get("schema")) is not int or doc["schema"] != 1
                or not _BUILD.fullmatch(doc["build"]) or doc["build"].endswith(".") or _dos(doc["build"])
                or not isinstance(doc["packs"], dict) or not isinstance(doc["maps"], dict)):
            raise ValueError
        packs = doc["packs"]
        for pid, meta in packs.items():
            if (not _ID.fullmatch(pid) or _dos(pid) or not isinstance(meta, dict)
                    or type(meta["size"]) is not int or not 22 <= meta["size"] <= _PACK
                    or ("files" in meta and (type(meta["files"]) is not int or not 0 <= meta["files"] <= _COUNT))
                    or not _DIGEST.fullmatch(meta["sha256"])):
                raise ValueError
            meta["sha256"] = meta["sha256"].lower()
            wire_meta(meta)  # validate optional wire variant; preserve legacy receipt identity
        if (len({p.casefold() for p in packs}) != len(packs)
                or any(not s or len(s) > 256 for s in doc["maps"])):
            raise ValueError
        for ids in (doc.get("data", []), doc["common"], *doc["maps"].values()):
            if (not isinstance(ids, list) or any(not isinstance(p, str) or p not in packs for p in ids)
                    or len(set(ids)) != len(ids)):
                raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise PackDownloadError("gamedata_manifest") from None
    return doc


def _selection(doc, purpose, scene):
    if purpose not in ("data", "online", "common", "map"):
        raise PackDownloadError("gamedata_manifest")
    selected = {}

    def add(ids, target):
        for pid in ids:
            selected.setdefault(pid, []).append(target)

    if purpose in ("data", "online"):
        ids = doc.get("data", [])
        if BOOT not in ids:
            raise PackDownloadError("bootstrap_package_missing")
        add(ids, "data")
    if purpose in ("online", "common", "map"):
        add(doc["common"], "common")
    if purpose == "online":
        # 上线前要下完全部地图的地形，游戏里不再临时下载。
        if HOME not in doc["maps"]:
            raise PackDownloadError("gamedata_map_missing")
        for ids in doc["maps"].values():
            add([pid for pid in ids if "map" not in selected.get(pid, ())], "map")
    elif purpose == "map":
        if not isinstance(scene, str) or scene not in doc["maps"]:
            raise PackDownloadError("gamedata_map_missing")
        add(doc["maps"][scene], "map")
    return selected


def _label(pid):
    return {
        BOOT: "开局资源", "common": "公共地形资源", "data-terrain-catalog": "地形目录",
        "data-textrules": "文字规则", "data-names": "基础名称",
        "data-icons": "动作与装扮图标", "data-scene-blobs": "场景资源", "map-CandleSpace": "遇境地形",
    }.get(pid, pid)


class PackStore:
    def __init__(self, root, base_url=None, token=None, *, opener=None, credentials=None):
        self.root = _long_path(root)
        self._url = base_url
        self._token = token
        self._credentials = credentials
        self._opener = opener if opener is not None else build_opener(ProxyHandler({}), _NoRedirect())

    def _session(self):
        url, token = self._url, self._token
        try:
            if self._credentials is not None:
                cfg = self._credentials()
                url, token = cfg["url"], cfg["token"]
            split = urlsplit(url)
            host, _ = split.hostname, split.port
            if (not host or (split.scheme != "https" and not (
                    split.scheme == "http" and host in {"localhost", "127.0.0.1", "::1"}))
                    or split.username is not None or split.password is not None or split.query or split.fragment
                    or not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token)):
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError, OSError):
            raise PackDownloadError("gamedata_auth") from None
        return url.rstrip("/"), token

    def _get(self, session, path, range_header=None):
        url, token = session
        headers = {"Authorization": "Bearer " + token, "Accept-Encoding": "identity"}
        if range_header:
            headers["Range"] = range_header
        try:
            return self._opener.open(Request(url + path, method="GET", headers=headers), timeout=_IDLE)
        except HTTPError as exc:
            status = exc.code
            value = (exc.headers or {}).get("Retry-After", "")
            after = int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value) else 0
            exc.close()
            if status in (401, 402, 403):
                raise PackDownloadError("gamedata_auth", reason=f"http_{status}") from None
            if status == 404:
                code = "gamedata_manifest" if path == "/v1/gamedata/manifest" else "gamedata_pack_missing"
                raise PackDownloadError(code, reason="http_404") from None
            if status == 416 and range_header:
                raise PackDownloadError("gamedata_range") from None
            if status in (408, 429) or 500 <= status < 600:
                raise _RetryTransfer(f"http_{status}", after) from None
            raise PackDownloadError("gamedata_network", reason=f"http_{status}") from None
        except (URLError, HTTPException, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise _RetryTransfer("header_timeout" if isinstance(reason, TimeoutError) else "network") from None

    def _live(self, session, check, *, executing=False, with_digest=False):
        pauses = _BACKOFF if executing else (1,)
        first_error = None
        for attempt in range(len(pauses) + 1):
            check()
            try:
                with Stream(lambda: self._get(session, "/v1/gamedata/manifest"), check,
                            _CHUNK, _LIVE, _LIVE, _LIVE) as response:
                    if (response.status != 200
                            or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                        raise PackDownloadError("gamedata_manifest")
                    raw = bytearray()
                    while chunk := response.read():
                        raw.extend(chunk)
                        if len(raw) > _META:
                            raise PackDownloadError("gamedata_manifest")
                check()
                doc = _manifest(_decode(raw))
                return (doc, sha256(raw).hexdigest()) if with_digest else doc
            except _RetryTransfer as exc:
                now = time.monotonic()
                if first_error is None:
                    first_error = now
                delay = _delay(pauses[attempt], exc) if attempt < len(pauses) else None
                budget = _RETRY_WINDOW if executing else _LIVE
                if delay is None or now + delay > first_error + budget:
                    raise PackDownloadError(_failed(exc.code, manifest=True), reason=exc.code) from None
                _pause(delay, check)
            except (UnicodeError, ValueError, RecursionError):
                raise PackDownloadError("gamedata_manifest") from None

    def _state(self):
        try:
            state = _read_index(_child(self.root, "index.json"))
            if not isinstance(state.get("records"), dict):
                raise ValueError
            _manifest(state["manifest"])
            return state
        except FileNotFoundError:
            return {"manifest": None, "records": {}}
        except (ValueError, AttributeError, KeyError, RecursionError, OSError, PackDownloadError):
            raise PackDownloadError("gamedata_storage") from None

    def _asset_root(self, blob):
        if not isinstance(blob, str) or not _BLOB.fullmatch(blob):
            raise PackDownloadError("gamedata_storage")
        return _child(self.root, "packs/" + blob)

    def _available(self, record, meta, check):
        if (not isinstance(record, dict) or record.get("sha256") != meta["sha256"]
                or record.get("size") != meta["size"] or not isinstance(record.get("paths"), dict)
                or ("files" in meta and len(record["paths"]) != meta["files"])):
            return None
        root = self._asset_root(record.get("blob"))
        if not root.is_dir():
            return None
        for name, asset in record["paths"].items():
            check()
            if (not isinstance(asset, list) or len(asset) != 2 or type(asset[0]) is not int or asset[0] < 0
                    or not isinstance(asset[1], str) or not _DIGEST.fullmatch(asset[1])):
                raise PackDownloadError("gamedata_storage")
            path = _child(root, name)
            try:
                info = _fs(path.stat)
                if not stat.S_ISREG(info.st_mode) or info.st_size != asset[0]:
                    return None
                with _fs(path.open, "rb") as src:
                    size, digest = _hash(src, check)
                if [size, digest] != asset:
                    return None
            except FileNotFoundError:
                return None
        return _public_path(root)

    def installed(self, purpose="online", scene=None, *, expected_build=None, target=None):
        """Return verified per-pack content directories, or {} if incomplete. Offline."""
        try:
            state = self._state()
            doc = state["manifest"]
            if doc is None or expected_build is not None and doc["build"] != str(expected_build):
                return {}
            try:
                selected = _selection(doc, purpose, scene)
            except PackDownloadError:
                return {}
            roots = {}
            for pid, targets in selected.items():
                path = self._available(state["records"].get(pid), doc["packs"][pid], _noop)
                if path is None:
                    return {}
                if target is None or target in targets:
                    roots[pid] = path
            return roots
        except OSError:
            raise PackDownloadError("gamedata_storage") from None

    def _stage_files(self, state, packs, pid, destination, *, prefix=""):
        """Copy only verified members into the outer bootstrap transaction.

        Do not hard-link the download cache to a mutable data tree: cache and
        cleanup guards must continue rejecting files with multiple links.
        """
        meta = state["manifest"]["packs"][pid]
        record = state["records"].get(pid)
        if (not isinstance(record, dict) or record.get("sha256") != meta["sha256"]
                or record.get("size") != meta["size"] or not isinstance(record.get("paths"), dict)
                or len(record["paths"]) != meta.get("files") or not packs.get(pid)):
            raise PackDownloadError("gamedata_integrity")
        source = self._asset_root(record.get("blob"))
        if source != _long_path(packs[pid]):
            raise PackDownloadError("gamedata_plan_changed")
        for name, proof in record["paths"].items():
            if (not name.startswith(prefix) or not isinstance(proof, list) or len(proof) != 2
                    or type(proof[0]) is not int or not 0 <= proof[0] <= _PACK
                    or not isinstance(proof[1], str) or not _DIGEST.fullmatch(proof[1])):
                raise PackDownloadError("gamedata_integrity")
            src = _child(source, name)
            dst = _child(destination, name.removeprefix(prefix))
            _mkdir(dst.parent)
            _space(self.root, proof[0])
            with _fs(src.open, "rb") as old, _fs(dst.open, "xb") as new:
                shutil.copyfileobj(old, new, _CHUNK)
            with _fs(dst.open, "rb") as copied:
                if _hash(copied, _noop) != tuple(proof):
                    raise PackDownloadError("gamedata_integrity")

    def stage_icons(self, stage, packs):
        from .common import GAME_VERSION
        from .terrain_packs import SOURCE_BUILD
        state = self._state()
        if not state["manifest"] or state["manifest"]["build"] != SOURCE_BUILD:
            raise PackDownloadError("gamedata_plan_changed")
        target = _child(_long_path(stage), f"game/{GAME_VERSION}/icons")
        self._stage_files(state, packs, "data-icons", target, prefix="game/0.16.8-421629/icons/")

    def stage_terrain(self, stage, packs):
        """Publish via bootstrap only after every map and the pinned catalog agree."""
        from .common import GAME_VERSION
        from .terrain_packs import CATALOG_ID, CATALOG_SHA256, SOURCE_BUILD, _read
        state = self._state()
        doc = state["manifest"]
        if not doc or doc["build"] != SOURCE_BUILD:
            raise PackDownloadError("gamedata_plan_changed")
        if (set(doc["common"]) != {"common", CATALOG_ID}
                or doc["packs"]["common"].get("files") != 0
                or doc["packs"][CATALOG_ID].get("files") != 1):
            raise PackDownloadError("gamedata_manifest")
        root = _child(_long_path(stage), f"game/{GAME_VERSION}/terrain")
        self._stage_files(state, packs, CATALOG_ID, root)
        try:
            raw = _read(_child(root, "multimap-catalog.json"), 8 * 1024**2)
        except (OSError, ValueError):
            raise PackDownloadError("gamedata_integrity") from None
        if sha256(raw).hexdigest() != CATALOG_SHA256:
            raise PackDownloadError("gamedata_integrity")
        rows = {row["scene_name"]: row for row in _decode(raw)["entries"] if row.get("asset_relpath")}
        if doc["maps"] != {name: ["map-" + name] for name in rows}:
            raise PackDownloadError("gamedata_manifest")
        assets = _child(root, "assets")
        for scene, row in rows.items():
            pid = "map-" + scene
            self._stage_files(state, packs, pid, assets)
            paths = state["records"][pid]["paths"]
            for rel, digest in (("asset_relpath", "asset_manifest_sha256"),
                                ("navigation_relpath", "navigation_sha256"),
                                ("navigation_report_relpath", "navigation_report_sha256")):
                if row.get(rel) and paths.get(row[rel], [None, None])[1] != row[digest]:
                    raise PackDownloadError("gamedata_integrity")

    def present(self, purpose="online", scene=None, *, expected_build=None):
        """快速判断是否已下齐（只看登记和目录，不逐文件校验；用于界面和上线前检查）。"""
        try:
            state = self._state()
            doc = state["manifest"]
            if doc is None or expected_build is not None and doc["build"] != str(expected_build):
                return False
            for pid in _selection(doc, purpose, scene):
                record, meta = state["records"].get(pid), doc["packs"][pid]
                if (not isinstance(record, dict) or record.get("sha256") != meta["sha256"]
                        or not self._asset_root(record.get("blob")).is_dir()):
                    return False
            return True
        except (OSError, PackDownloadError):
            return False

    def _transfer_choice(self, meta):
        wire = wire_meta(meta)
        if wire.get("_xz"):
            # A tf30 install can already have a mostly downloaded ZIP. Prefer
            # whichever immutable representation has fewer bytes left to GET.
            def left(m):
                n = self._partial_size(self._partial(m))
                return m["size"] - n if 0 <= n <= m["size"] else m["size"]
            if left(meta) < left(wire):
                return {k: meta[k] for k in ("sha256", "size", "files") if k in meta}
        return wire

    @staticmethod
    def _records_for(doc, state, purpose, selected):
        old = state["manifest"]
        if old is None:
            return {}
        if purpose != "online":
            return dict(state["records"]) if old["build"] == doc["build"] else {}
        # A complete, re-approved online selection may recycle the SAME immutable ZIP
        # identity across builds. Do not carry retired/unselected records forward.
        records = {}
        # The 0.17.1 terrain layout moved all shared files out of common.
        # Across this boundary only identical legacy data ZIPs may survive.
        reuse_data_only = doc["build"] == "433999" and old["build"] != doc["build"]
        for pid in selected:
            if reuse_data_only and selected[pid] != ["data"]:
                continue
            prev, new = old["packs"].get(pid), doc["packs"][pid]
            if (pid in state["records"] and prev and prev["sha256"] == new["sha256"]
                    and prev["size"] == new["size"]
                    and ("files" not in prev or "files" not in new or prev["files"] == new["files"])):
                records[pid] = state["records"][pid]
        return records

    def _plan(self, doc, state, purpose, scene, expected_build, check):
        selected = _selection(doc, purpose, scene)
        old = state["manifest"]
        if (expected_build is not None and doc["build"] != str(expected_build)
                or purpose in ("common", "map") and old is not None and old["build"] != doc["build"]):
            raise PackDownloadError("gamedata_plan_changed")
        records = self._records_for(doc, state, purpose, selected)
        packs = []
        for pid, targets in selected.items():
            check()
            meta = doc["packs"][pid]
            if self._available(records.get(pid), meta, check) is None:
                wire = self._transfer_choice(meta)
                packs.append({"id": pid, "name": _label(pid), "size": wire["size"],
                              "sha256": wire["sha256"], "format": "xz" if wire.get("_xz") else "zip", "targets": targets})
        signature = [doc["schema"], doc["build"], doc.get("version"), doc.get("revision"), purpose, scene,
                     [(p, doc["packs"][p], targets) for p, targets in selected.items()], [(p["id"], p["format"], p["size"], p["sha256"]) for p in packs]]
        needs_commit = purpose == "online" and (old != doc or state["records"].keys() != records.keys())
        if purpose == "online":
            signature.append(sha256(_encode(doc)).hexdigest())  # bind map->pack edges, not just selected IDs.
        return {"key": sha256(_encode(signature)).hexdigest(), "build": doc["build"], "count": len(packs),
                "needsCommit": needs_commit,
                "total": sum(p["size"] for p in packs), "packs": packs}, records

    def plan(self, purpose="online", scene=None, *, expected_build=None):
        """Fetch metadata only, returning exact full-download consent bytes."""
        try:
            doc = self._live(self._session(), _noop)
            return self._plan(doc, self._state(), purpose, scene, expected_build, _noop)[0]
        except OSError:
            raise PackDownloadError("gamedata_storage") from None

    def seed_bundle(self, path, *, purpose="online", progress=None, cancelled=None):
        """Stream local archives into the resumable cache, using ONLY authenticated live metadata."""
        from .bundle_import import seed
        return seed(self, path, purpose, progress, cancelled)

    def _partial(self, meta):
        return _child(self.root, "partial/" + meta["sha256"] + ".part")

    @staticmethod
    def _partial_size(path):
        try:
            return _fs(path.stat).st_size
        except FileNotFoundError:
            return 0

    def _log(self, event, pid, **fields):
        # Only locally selected fields and parser-validated IDs: no URLs,
        # request headers, exception reprs, token, account or filesystem path.
        row = {"ts": int(time.time()), "event": event, "pack": pid, **fields}
        with _LOG_LOCK:
            logs = _child(self.root.parent, "logs")
            _mkdir(logs)
            path = _child(logs, "gamedata-download.log")
            if self._partial_size(path) > 2 * 1024 * 1024:
                _fs(os.replace, path, _child(logs, "gamedata-download.log.1"))
            with _fs(path.open, "ab") as out:
                out.write(_encode(row) + b"\n")

    def _download(self, session, pid, meta, archive, progress, check, event, approved_network=None):
        total = meta["size"]
        endpoint = "/v1/gamedata/pack/" + pid + ("/xz" if meta.get("_xz") else "")
        first_error, full = None, False
        for attempt in range(1, len(_BACKOFF) + 2):
            check()
            offset = self._partial_size(archive)
            if offset > total:
                _unlink(archive)
                offset = 0
            progress(offset)
            event("download", attempt)
            if offset < total:
                if approved_network is not None and pid not in approved_network:
                    raise PackDownloadError("gamedata_plan_changed")
                try:
                    rng = f"bytes={offset}-" if offset and not full else None
                    with Stream(lambda: self._get(session, endpoint, rng), check,
                                _CHUNK, _IDLE, _HEADER) as response:
                        n = offset
                        if response.status == 200:
                            n = 0  # Legacy server: replay from zero, never append the prefix twice.
                        elif (response.status != 206 or not rng
                              or response.headers.get("Content-Range") != f"bytes {offset}-{total - 1}/{total}"):
                            raise PackDownloadError("gamedata_integrity")
                        length = response.headers.get("Content-Length")
                        if (response.headers.get("Content-Encoding", "identity").lower() != "identity"
                                or (length is not None and (not re.fullmatch(r"[0-9]{1,20}", length)
                                    or int(length) != total - n))):
                            raise PackDownloadError("gamedata_integrity")
                        _space(self.root, total - offset)
                        # Rewrite from the response's actual start without truncating
                        # a longer existing prefix if the 200 fallback drops again.
                        with _fs(archive.open, "r+b" if offset else "wb") as out:
                            out.seek(n)
                            while data := response.read():
                                n += len(data)
                                if n > total:
                                    raise PackDownloadError("gamedata_integrity")
                                out.write(data)
                                event("download", attempt, wire=len(data))
                                progress(max(offset, n))
                            out.flush()
                            os.fsync(out.fileno())
                        if n != total:
                            raise _RetryTransfer("short_read")
                except (PackDownloadError, _RetryTransfer) as err:
                    if isinstance(err, PackDownloadError):
                        if err.code != "gamedata_range":
                            raise
                        # Inconsistent 416 for a valid prefix; try a full GET,
                        # keeping the already saved prefix until success.
                        full = True
                        exc = _RetryTransfer("http_416")
                    else:
                        exc = err
                    now = time.monotonic()
                    if first_error is None:
                        first_error = now
                    wait = _delay(_BACKOFF[attempt - 1], exc) if attempt <= len(_BACKOFF) else None
                    if wait is None or now + wait > first_error + _RETRY_WINDOW:
                        raise PackDownloadError(_failed(exc.code), reason=exc.code) from None
                    saved = self._partial_size(archive)
                    self._log("retry", pid, attempt=attempt, reason=exc.code, waitSeconds=round(wait, 2), saved=saved)
                    event("retry", attempt, reason=exc.code, wait=wait)
                    _pause(wait, check)
                    continue
            event("verify", attempt)
            with _fs(archive.open, "rb") as src:
                size, digest = _hash(src, check)
            if size != total or digest != meta["sha256"]:
                _unlink(archive)
                raise PackDownloadError("gamedata_integrity")
            progress(total)
            return

    def _unpack(self, archive, stage, expected, check):
        if expected.get("_xz"):
            return unpack_xz(archive, stage, expected, check)
        try:
            with ZipFile(archive) as zip_src:
                entries = zip_src.infolist()
                if len(entries) > _COUNT:
                    raise PackDownloadError("gamedata_integrity")
                layout, files, explicit = {}, {}, set()
                expanded = 0
                for info in entries:
                    check()
                    directory = info.is_dir()
                    name = info.filename.removesuffix("/") if directory else info.filename
                    parts = _parts(name)
                    mode = stat.S_IFMT(info.external_attr >> 16)
                    if (info.orig_filename != info.filename or name in explicit or info.flag_bits & 1
                            or mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                            or info.create_system == 0 and info.external_attr & 0x400):
                        raise PackDownloadError("gamedata_archive")
                    explicit.add(name)
                    for i in range(1, len(parts) + 1):
                        prefix = "/".join(parts[:i])
                        record = (prefix, directory or i < len(parts))
                        if layout.setdefault(prefix.casefold(), record) != record:
                            raise PackDownloadError("gamedata_archive")
                    if not directory:
                        files[name] = info
                        expanded += info.file_size
                if expanded > _PACK or ("files" in expected and len(files) != expected["files"]):
                    raise PackDownloadError("gamedata_integrity")
                _space(self.root, expanded)
                metadata = {}
                for name, info in files.items():
                    check()
                    target = _child(stage, name)
                    _mkdir(target.parent)
                    calc, size = sha256(), 0
                    with zip_src.open(info) as src, _fs(target.open, "xb") as dst:
                        while chunk := src.read(_CHUNK):
                            check()
                            size += len(chunk)
                            if size > info.file_size:
                                raise PackDownloadError("gamedata_integrity")
                            calc.update(chunk)
                            dst.write(chunk)
                    if size != info.file_size:
                        raise PackDownloadError("gamedata_integrity")
                    metadata[name] = [size, calc.hexdigest()]
                return metadata
        except (BadZipFile, EOFError, NotImplementedError, zlib.error):
            raise PackDownloadError("gamedata_integrity") from None

    def _recover(self, state):
        journal = _child(self.root, "pending.json")
        try:
            pending = _read_index(journal)
            if not isinstance(pending, list) or len(pending) > _COUNT:
                raise ValueError
            kept = {rec.get("blob") for rec in state["records"].values() if isinstance(rec, dict)}
            for blob in pending:
                path = self._asset_root(blob)
                if blob not in kept and path.exists():
                    _fs(shutil.rmtree, path)
            _unlink(journal)
        except FileNotFoundError:
            pass
        except (ValueError, TypeError, RecursionError):
            raise PackDownloadError("gamedata_storage") from None
        for path in self.root.glob("stage-*"):
            if _STAGE.fullmatch(path.name):
                _fs(shutil.rmtree, _child(self.root, path.name))

    def execute(self, approved_key, *, purpose="online", scene=None, expected_build=None,
                progress=None, cancelled=None, transfer_event=None, defer_cleanup=False, approved_network=None):
        """Revalidate approval then stage and atomically commit the approved pack group."""
        if not isinstance(approved_key, str) or not _DIGEST.fullmatch(approved_key):
            raise PackDownloadError("gamedata_consent_required")

        def check():
            if cancelled and cancelled():
                raise PackDownloadError("gamedata_cancelled")

        check()
        session = self._session()
        try:
            with _writer(self.root):
                return self._execute(approved_key, session, purpose, scene, expected_build, progress, check,
                                     transfer_event, defer_cleanup,
                                     None if approved_network is None else frozenset(approved_network))
        except OSError:
            raise PackDownloadError("gamedata_storage") from None

    def _execute(self, key, session, purpose, scene, expected_build, progress, check, transfer_event, defer_cleanup, approved_network):
        state = self._state()
        self._recover(state)
        doc = self._live(session, check, executing=True)
        plan, records = self._plan(doc, state, purpose, scene, expected_build, check)
        if plan["key"] != key:
            raise PackDownloadError("gamedata_plan_changed")
        terrain_error = None
        if not plan["packs"]:
            if plan["needsCommit"]:
                try:
                    self._commit(state, doc, records, [], purpose, check)
                except BaseException:
                    self._recover(self._state())
                    raise
                try:
                    self._recover(self._state())
                except (OSError, PackDownloadError):
                    pass
            return {"build": plan["build"], "updated": [], "bytes": 0, "terrain_error": terrain_error}
        required = plan["packs"]
        saved = {i["id"]: self._partial_size(self._partial(i)) for i in required}
        saved = {i["id"]: n if 0 <= (n := saved[i["id"]]) <= i["size"] else 0 for i in required}
        credited = sum(saved.values())
        remaining = plan["total"] - credited
        # Exact payload for XZ; legacy ZIP has no manifest-side expanded size.
        # _unpack also checks the true expanded size against actual free space.
        expanded = sum(doc["packs"][i["id"]]["xz"]["expandedSize"] if i["format"] == "xz"
                       else 4 * i["size"] for i in required)
        _space(self.root, remaining + expanded)
        _mkdir(_child(self.root, "partial"))
        _mkdir(_child(self.root, "packs"))
        work = _child(self.root, "stage-" + uuid4().hex)
        _mkdir(work)
        ready = []
        done = 0
        wire_bytes = 0

        def prepare(item):
            nonlocal done, wire_bytes, credited
            check()
            pid = item["id"]
            legacy = doc["packs"][pid]
            meta = wire_meta(legacy) if item["format"] == "xz" else {
                k: legacy[k] for k in ("size", "sha256", "files") if k in legacy}
            archive = self._partial(meta)
            stage = _child(work, pid)
            _mkdir(stage)

            def report(n):
                if progress:
                    progress(item["name"], credited - saved[pid] + n, plan["total"])

            def event(phase, attempt, reason="", wait=0, wire=0):
                nonlocal wire_bytes
                wire_bytes += wire
                if transfer_event:
                    transfer_event(dict(phase=phase, pack=pid, label=item["name"], attempt=attempt,
                                        reason=reason, retryIn=wait, wireBytes=wire_bytes))

            initial_bytes, started = wire_bytes, time.monotonic()
            self._log("start", pid, size=meta["size"], saved=self._partial_size(archive))
            try:
                self._download(session, pid, meta, archive, report, check, event, approved_network)
                paths = self._unpack(archive, stage, meta, check)
                if pid == BOOT and not {"bootstrap/package.json", "bootstrap/rebind.json"} <= paths.keys():
                    raise PackDownloadError("gamedata_integrity")
            except PackDownloadError as exc:
                self._log("error", pid, code=exc.code, reason=exc.reason)
                if exc.code in {"gamedata_archive", "gamedata_integrity"} and self._partial_size(archive) == meta["size"]:
                    _unlink(archive)
                raise
            except OSError:
                self._log("error", pid, code="gamedata_storage")
                raise
            elapsed = max(.001, time.monotonic() - started)
            received = wire_bytes - initial_bytes
            self._log("finish", pid, bytes=received, elapsedSeconds=round(elapsed, 3), bytesPerSec=int(received / elapsed))
            blob = "blob-" + uuid4().hex
            ready.append((pid, stage, blob, archive,
                          {"sha256": legacy["sha256"], "size": legacy["size"], "paths": paths, "blob": blob}))
            done += item["size"]
            credited += item["size"] - saved[pid]

        try:
            for item in required:
                prepare(item)
            check()
            if ready:
                self._commit(state, doc, records, ready, purpose, check)
        except BaseException:
            self._recover(self._state())
            raise
        # A failed post-commit cleanup is recoverable; the receipt is already durable.
        try:
            self._recover(self._state())
            if not defer_cleanup:
                for _, _, _, archive, _ in ready:
                    _unlink(archive)
        except (OSError, PackDownloadError):
            pass
        result = {"build": plan["build"], "updated": [item[0] for item in ready],
                  "bytes": done, "terrain_error": terrain_error}
        if defer_cleanup:
            # Opaque to the launcher. No paths; an older/rolled-back index
            # cannot satisfy the freshly generated blob identity.
            result["_cleanup"] = [(pid, blob, archive.stem) for pid, _, blob, archive, _ in ready]
        return result

    def cleanup_downloads(self, result):
        """Best effort, only AFTER the surrounding account transaction commits."""
        entries = result.get("_cleanup") if isinstance(result, dict) else None
        if not entries:
            return
        try:
            with _writer(self.root):
                state = self._state()
                if not state["manifest"]:
                    return
                for pid, blob, digest in entries:
                    meta = state["manifest"]["packs"].get(pid)
                    rec = state["records"].get(pid)
                    if (not meta or not isinstance(rec, dict) or rec.get("blob") != blob
                            or rec.get("sha256") != meta["sha256"] or rec.get("size") != meta["size"]
                            or not self._asset_root(blob).is_dir()):
                        continue
                    for m in (meta, wire_meta(meta)):
                        if m["sha256"] == digest:
                            # Construct path from the revalidated index only. An
                            # incomplete file from another job must not be deleted.
                            archive = self._partial(m)
                            if self._partial_size(archive) == m["size"]:
                                _unlink(archive)
                            break
        except (OSError, PackDownloadError, TypeError, ValueError):
            pass  # Never turn a successfully committed install into an error.

    def _commit(self, state, doc, records, ready, purpose, check):
        if purpose in ("common", "map") and state["manifest"] is not None:
            # Terrain consent never updates or invalidates an already installed data group.
            old = state["manifest"]
            old_data = old.get("data", [])
            terrain = set(doc["common"]) | {p for ids in doc["maps"].values() for p in ids}
            for pid in old_data:
                if pid in terrain and doc["packs"][pid] != old["packs"][pid]:
                    raise PackDownloadError("gamedata_plan_changed")
                doc["packs"][pid] = old["packs"][pid]
            doc["data"] = old_data
        for pid, _, _, _, rec in ready:
            records[pid] = rec
        raw = _encode({"manifest": doc, "records": records})
        if len(raw) > _INDEX:
            raise PackDownloadError("gamedata_storage")
        _atomic(_child(self.root, "pending.json"), _encode([item[2] for item in ready]))
        for _, stage, blob, _, _ in ready:
            check()
            _fs(os.replace, stage, self._asset_root(blob))
        check()
        _atomic(_child(self.root, "index.json"), raw)


def service_store(root):
    """Resolve the existing service session on requests, not on offline reads."""
    def credentials():
        from xg_auth_client import AuthError, read_config
        try:
            return read_config()
        except AuthError:
            raise PackDownloadError("gamedata_auth") from None

    return PackStore(root, credentials=credentials)
