"""Optional starter terrain: local runtime reads and an explicit desktop consent broker."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

from .common import long_path

CATALOG_ID = "data-terrain-catalog"
SOURCE_BUILD = '433999'  # 0.17.1 地形包；旧模板内部的 421629 不是下载 build。
CATALOG_SHA256 = 'd3d1925ffec436a4c76b61c7a3929e299aee9c491cf88cdace99fadc8a4311a8'
REQUEST_TTL = 20
_SCENE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_ID = re.compile(r"[0-9a-f]{32}")


def _read(path, limit):
    with open(long_path(path), "rb") as stream:
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError("terrain_file_budget")
    return data


def _receipt(data, account, user_uuid):
    from .bootstrap import is_bound
    return bool(account and user_uuid and is_bound(data, account, user_uuid))


def _store(data, *, service=False):
    from .pack_download import PackStore, service_store
    root = Path(data) / "gamedata-packs"
    return service_store(root) if service else PackStore(root)


def _catalog(paths):
    root = paths.get(CATALOG_ID)
    if root is None:
        raise ValueError("terrain_catalog_unavailable")
    path = Path(root).absolute() / "multimap-catalog.json"
    digest = hashlib.sha256(_read(path, 8 * 1024**2)).hexdigest()
    if digest != CATALOG_SHA256:
        raise ValueError("terrain_catalog_pin")
    return path, digest


def _request_path(data):
    return Path(data) / "control" / "starter-terrain-request.json"


def pending_request(data, account, *, now=time.time):
    try:
        path = _request_path(data)
        if path.is_symlink() or not path.is_file():
            return None
        request = json.loads(_read(path, 2048))
        if (type(request) is dict and request.get("account") == account
                and type(request.get("at")) is int and -1 <= now() - request["at"] <= REQUEST_TTL
                and type(request.get("scene")) is str and _SCENE.fullmatch(request["scene"])
                and type(request.get("id")) is str and _ID.fullmatch(request["id"])
                and type(request.get("catalog")) is str and re.fullmatch(r"[0-9a-f]{64}", request["catalog"])):
            return request
    except (OSError, ValueError, UnicodeError):
        pass
    return None


class StarterTerrain:
    """Immutable catalog pin plus per-scene roots. No network on the runtime side."""
    def __init__(self, data, account, user_uuid, *, store=None, now=time.time):
        self.data, self.account, self.user_uuid = Path(data), account, user_uuid
        self.store = _store(data) if store is None else store
        self.now = now
        # Home navigation is optional. The verified common catalog is enough
        # to identify a confirmed home room and request a fresh download there.
        self.catalog, self.sha = _catalog(self.store.installed(
            purpose="common", expected_build=SOURCE_BUILD))
        self._request = None

    def config(self, config):
        return dict(config, catalogPath=str(self.catalog), catalogSHA256=self.sha)

    def clear(self):
        """Retire the pending request; the TTL also handles forced runner exits."""
        previous, self._request = self._request, None
        if previous is None:
            return
        try:
            request = pending_request(self.data, self.account, now=self.now)
            if request and request['id'] == previous[1]:
                os.unlink(long_path(_request_path(self.data)))
        except OSError:
            pass  # TTL still expires the request if Windows holds the file open.

    def _publish(self, scene, scope, stopped):
        if stopped():
            return
        if self._request is None or self._request[0] != scope:
            self._request = scope, uuid.uuid4().hex, 0
        key, ident, last = self._request
        at = int(self.now())
        if last and (at - last) < 4:
            return
        path = _request_path(self.data)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        body = dict(id=ident, account=self.account, scene=scene, at=at, catalog=self.sha)
        try:
            with open(long_path(tmp), "x", encoding="utf-8") as stream:
                json.dump(body, stream, separators=(",", ":"))
            if not stopped():
                os.replace(long_path(tmp), long_path(path))
                self._request = key, ident, at
        finally:
            try:
                os.unlink(long_path(tmp))
            except FileNotFoundError:
                pass

    def scene_root(self, row, scope, *, stopped=lambda: False):
        name = row["scene_name"]
        if not _SCENE.fullmatch(name) or stopped():
            return None
        paths = self.store.installed(purpose="map", scene=name, expected_build=SOURCE_BUILD)
        if not paths:
            self._publish(name, scope, stopped)
            return None
        if _catalog(paths) != (self.catalog, self.sha):
            return None  # A running hook must never mix a newer pack and older catalog.
        # The Windows reader pins every referenced collision/navigation file again.
        # Select by actual catalog-relative asset rather than assuming the pack ID.
        parts = Path(row["asset_relpath"])
        if parts.is_absolute() or ".." in parts.parts:
            return None
        roots = [Path(p).absolute() for p in paths.values()
                 if os.path.isfile(long_path(Path(p) / parts))]
        if len(roots) != 1:
            return None
        self.clear()
        return roots[0]


def try_starter(data, account, user_uuid):
    try:
        if _receipt(data, account, user_uuid):
            return StarterTerrain(data, account, user_uuid)
    except (OSError, ValueError, RuntimeError):
        pass  # Terrain is optional, including a corrupt or absent cache.
    return None


class MapDownloads:
    """Desktop-only, one job at a time. Plans and approval do not survive restart."""
    def __init__(self, data, account_lookup, *, service=None, verifier=None):
        self.data = Path(data)
        self.account_lookup = account_lookup
        self.service = service or (lambda: _store(self.data, service=True))
        self.verifier = verifier or _receipt
        self._lock = threading.Lock()
        self._plan = self._job = self._cancel = None

    def _request(self):
        account, user_uuid = self.account_lookup()
        req = pending_request(self.data, account) if account else None
        if req and self.verifier(self.data, account, user_uuid):
            return req
        return None

    @staticmethod
    def _key(req):
        return req['id'], req['account'], req['scene'], req['catalog']

    def _is_current(self, key):
        req = self._request()
        return req is not None and self._key(req) == key

    def busy(self):
        with self._lock:
            return bool(self._job and self._job[1].get("state") == "running")

    def status(self):
        req = self._request()
        if not req:
            return {"ok": True, "request": None}
        key = self._key(req)
        public = {"id": req['id'], "scene": req['scene']}
        with self._lock:
            plan = self._plan[1] if self._plan and self._plan[0] == key else None
            job = dict(self._job[1]) if self._job and self._job[0] == key else None
        return {"ok": True, "request": public, "plan": plan, "job": job}

    def act(self, operation, payload):
        if operation not in ('plan', 'start', 'cancel'):
            return 404, {"ok": False, "message": "未知地形操作。"}
        request = self._request()
        if not request or payload.get('id') != request['id']:
            return 409, {"ok": False, "message": "当前房间的地形请求已失效。"}
        key = self._key(request)
        scene = request['scene']
        if operation == 'plan':
            try:
                # First check the runtime's installed catalog before fetching new metadata.
                service = self.service()
                _, sha = _catalog(service.installed(purpose="common", expected_build=SOURCE_BUILD))
                plan = service.plan(purpose="map", scene=scene, expected_build=SOURCE_BUILD)
                _, after = _catalog(service.installed(purpose="common", expected_build=SOURCE_BUILD))
                if sha != request['catalog'] or after != sha or not self._is_current(key):
                    raise ValueError('terrain_plan_changed')
                public = {"key": plan['key'], "total": plan['total']}
            except (OSError, ValueError, RuntimeError, KeyError):
                return 409, {"ok": False, "message": "暂时无法获取这张图的下载大小；可重试，仍可正常在线。"}
            with self._lock:
                self._plan = key, public
            return 200, {"ok": True, "plan": public}
        with self._lock:
            if operation == 'cancel':
                if self._job and self._job[0] == key and self._job[1]['state'] == 'running':
                    self._cancel.set()
                return 200, {"ok": True}
            if self._job and self._job[1]['state'] == 'running':
                return 409, {"ok": False, "message": "已有地图地形正在下载，请稍后重试。"}
            if (payload.get('confirm') is not True or not self._plan or self._plan[0] != key
                    or payload.get('key') != self._plan[1]['key']):
                return 409, {"ok": False, "message": "请先查看下载大小并确认。"}
            approved = self._plan[1]
            state = {"state": "running", "done": 0, "total": approved['total']}
            cancel = self._cancel = threading.Event()
            self._job = key, state
            self._plan = None
            threading.Thread(target=self._run, args=(key, scene, approved['key'], state, cancel),
                             name="starter-terrain-download", daemon=True).start()
        return 202, {"ok": True}

    def _run(self, key, scene, approved_key, status, cancel):
        def cancelled():
            return cancel.is_set() or not self._is_current(key)

        def progress(_label, done, total):
            with self._lock:
                status.update(done=done, total=total)

        try:
            self.service().execute(approved_key, purpose="map", scene=scene,
                                   expected_build=SOURCE_BUILD, progress=progress, cancelled=cancelled)
            state = 'done'
        except (OSError, ValueError, RuntimeError, KeyError):
            state = 'cancelled' if cancelled() else 'failed'
        with self._lock:
            status['state'] = state
