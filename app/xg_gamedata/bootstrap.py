"""Install a reviewed, account-neutral local catalogue without replacing captures.

The store is immutable. Only one explicit profile row and two pin rows are
merged per account; the source is neither a real recording nor authentication.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hmac
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import threading
import uuid

from xg_lock import locked
from xg_paths import long_path
from .catalog_io import (BootstrapError, _canon, _json, _load, _need, _optional,
                         _pairs, _read, _replace, _scope, _sha, _write)
from .common import GAME_VERSION
from qfsky.version_profile import ARCHIVE_BUILD, CURRENT_GAME_VERSION, profile_for_build

KIND = "android-default-identity"
PACKAGE = "data-bootstrap"
RECEIPT = ".xg-bootstrap.json"
HOME = "3526133726"
BASE = Path("runtime/terrain-experimental-20261104/release-v20-hop-trial/asset-catalog-acct")
PRIVATE = Path("runtime/private")
PROFILES = PRIVATE / "connection0167_profiles.local.json"
SOURCES = PRIVATE / "catalog_sources.json"
PINS = PRIVATE / "catalog_account_pins.json"
CAPTURES = PRIVATE / "current_profiles"
DICTIONARY = Path("runtime/protocol_results/handshake/resources/CompressDictionary.zst")
# The verified data-bootstrap/data-names ZIPs and the captured source remain
# archive-format. Never relabel them as a new recording or change their pins.
_ARCHIVE = profile_for_build(ARCHIVE_BUILD)
_TEMPLATE_GAME = Path("game") / _ARCHIVE["game_version"]
GAME = Path("game") / GAME_VERSION
_NAMES = tuple(GAME / "names" / name for name in (
    "catalog.json", "destination-records-v25.json", "emotes.json",
    "gift_names.json", "outfit_names_zh.json", "scene_names.json"))
_PLAN = "f39288cea9fab68963955243f21d6248cbcaced29a40dfc4c8a7ce59d33800a7"
_RECORD = "39888fa13743b61ebfdfa105b0d490681a9bddccdcdc20e597355e02d932c8b1"
_ACTOR = "36d5d81af1d157a24bd50e24e5289e10a91f5380191d6b62576f98875f212944"
_META = "37772133bf74980c98fbcfd22bc717985e7afb801e5a4732ffc4dfbd2064def4"
_PLACEHOLDER = "__XG_ACCOUNT_BINDING__"
_UID = "__XG_USER_UUID__"
_DIR = "__XG_RECORD_DIR__"
_SOURCE_HASHES = {
    "actor.bin": _ACTOR,
    "scene.bin": "6c9052d42c5ac5274d4f24ff58ed7ec82572575bda8ddaacc964dc397d79f978",
    "cache.bin": "40a94c05fa8a9e7517cb78b71aff026c257f13941a7f79e4c2381706188c5caa",
}
_NV = tuple(_ARCHIVE["home_netversion"])


def _identity(account_id, user_uuid):
    regex = r"[A-Za-z0-9_-]{1,64}"
    _need(isinstance(account_id, str) and re.fullmatch(regex, account_id)
          and not account_id.upper().startswith("__XG_")
          and not PureWindowsPath(account_id).is_reserved(), "bootstrap_account_id")
    _need(isinstance(user_uuid, str) and re.fullmatch(
        r"(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})", user_uuid),
        "bootstrap_account_uuid")
    from qfsky.join0167_profile import account_binding
    binding = account_binding(user_uuid)
    return binding, "xg-start-" + binding


def _marked(doc):
    return type(doc) is dict and doc.get("source_kind") == KIND and doc.get("android_default_identity") is True


def _record(raw, binding):
    record = _json(raw)
    row = record.get("account_binding")
    _need(type(row) is dict and row.get("value") == binding, "bootstrap_record_owner")
    row["value"] = _PLACEHOLDER
    _need(_sha(_canon(record)) == _RECORD, "bootstrap_record_unreviewed")
    row["value"] = binding
    return record


def _paths(data_dir, account_id, user_uuid):
    binding, name = _identity(account_id, user_uuid)
    root = Path(data_dir).resolve()
    folder = _scope(root / BASE / account_id, root)
    record = _scope(root / CAPTURES / name, root)
    return root, folder, record, binding


def _check_receipt(root, record, binding, account_id, user_uuid):
    receipt = _load(_scope(record / RECEIPT, root))
    _need(receipt.get("schema") == 1 and receipt.get("package_id") == PACKAGE
          and receipt.get("account_id") == account_id and receipt.get("user_uuid") == user_uuid
          and receipt.get("account_binding") == binding and receipt.get("record_dir") == record.name,
          "bootstrap_receipt_owner")
    return receipt


def is_bound(data_dir, account_id, user_uuid):
    """Read-only readiness check; full integrity is checked by catalog_state."""
    try:
        root, folder, record, binding = _paths(data_dir, account_id, user_uuid)
        receipt = _check_receipt(root, record, binding, account_id, user_uuid)
        raw = _read(_scope(record / "record.json", root), 65536)
        manifest = _load(_scope(folder / "manifest.json", root))
        _record(raw, binding)
        return (_marked(manifest) and manifest.get("source_account_binding_hash") == binding
                and manifest.get("source_capture_record_sha256") == receipt.get("record_sha256") == _sha(raw)
                and manifest.get("source_actor_sha256") == _ACTOR
                and manifest.get("source_metadata_sha256") == _META)
    except (OSError, ValueError, TypeError, RuntimeError):
        return False


def _registered(profiles, user_uuid):
    for row in profiles.get("maps", {}).values():
        cap = row.get("current_capture") or {}
        if (user_uuid in (cap.get("by_account") or {})
                or cap.get("account") == user_uuid and cap.get("record_dir")):
            return True
    return False


def existing(data_dir, account_id, user_uuid):
    """Keep any discovered private data for this account, even if it is stale."""
    root, folder, record, binding = _paths(data_dir, account_id, user_uuid)
    if is_bound(root, account_id, user_uuid):
        return "already_bound"
    if folder.exists() or record.exists():
        return "existing_recording"
    if (user_uuid in _optional(_scope(root / SOURCES, root))
            or binding in _optional(_scope(root / PINS, root))
            or _registered(_optional(_scope(root / PROFILES, root)), user_uuid)):
        return "existing_recording"
    return None


def _pack_tree(path, destination):
    path = Path(path).resolve(strict=True)
    checked = Path(long_path(path, force=True))
    _need(checked.is_dir(), "bootstrap_pack_missing")
    def copy(src, dest):
        _scope(src, checked)
        shutil.copyfile(long_path(src), long_path(dest))
    shutil.copytree(checked, long_path(destination, force=True), copy_function=copy)


def _pack_file(log_root, source, relative):
    """Only pass fixed pack-relative constants here, never account paths or exception text."""
    path = _scope(source / relative, source)
    if not path.is_file():
        try:
            # Keep just the latest missing file, even if the failed stage is discarded.
            line = b"bootstrap_file_missing " + relative.as_posix().encode("ascii")[:224] + b"\n"
            _write(_scope(log_root / "logs/starter-missing.log", log_root), line)
        except (OSError, ValueError, RuntimeError):
            pass  # Logging must not mask the installation error.
        raise BootstrapError("bootstrap_file_missing")
    return path


def _copy_shared(root, packs, template, *, log_root=None, changed=None):
    log_root = log_root or root
    name_root = Path(packs.get("data-names", template)).resolve(strict=True)
    sources = []
    for rel in _NAMES:
        # Deduplicated bundles omit individual tables, not the whole names pack.
        member = _TEMPLATE_GAME / rel.relative_to(GAME)
        source = name_root if _scope(name_root / member, name_root).exists() else template
        sources.append((_pack_file(log_root, source, member), rel))
    _copy_support(root, packs, template, log_root)
    for source, rel in sources:
        raw = _read(source, 32 * 1024 * 1024)
        target = _scope(root / rel, root)
        old = _read(target, 32 * 1024 * 1024) if target.exists() else None
        if old != raw:
            _write(target, raw, exclusive=old is None)
            if changed is not None:
                changed.append((target, old))


def _copy_support(root, packs, template, log_root):
    paths = [(template, DICTIONARY)]
    for pack_id, files in (
        ("data-scene-blobs", (PRIVATE / "scene_blobs/2394719185.bin",)),
        ("data-textrules", tuple(Path("ref/textrules") / name for name in
            ("cached_patterns.jsonl", "sdk_subject.py", "t2s.json"))),
    ):
        if packs.get(pack_id):
            src = Path(packs[pack_id]).resolve(strict=True)
            paths.extend((src, rel) for rel in files if rel.suffix != ".py")  # data only, not executable
    for source, relative in paths:
        target = _scope(root / relative, root)
        if not target.exists():
            raw = _read(_pack_file(log_root, source, relative), 32 * 1024 * 1024)
            try:
                _write(target, raw, exclusive=True)
            except FileExistsError:
                pass


def _profiles_merge(live, base, user_uuid, source):
    if not live:
        live = base
        live["maps"][HOME].pop("current_capture", None)
    for config in (base, live):
        _need(config.get("apk_build") == ARCHIVE_BUILD
              and config.get("resource_revision") == _ARCHIVE["resource_revision"],
              "bootstrap_profiles_version")
    maps = live["maps"]
    for key, row in base["maps"].items():
        maps.setdefault(key, {k: v for k, v in row.items() if k != "current_capture"})
    if not live.get("dictionary_path"):
        live["dictionary_path"] = base["dictionary_path"]
    cap = maps[HOME].setdefault("current_capture", {})
    cap.setdefault("by_account", {})[user_uuid] = dict(source, synthesized=True)
    return live


def ensure(data_dir, account_id, user_uuid, packs, *, log_root=None):
    """Instantiate from read-only verified pack paths; never initiate a download."""
    from . import upgrade0169, upgrade0171
    _need(GAME_VERSION == CURRENT_GAME_VERSION, "bootstrap_target_version")
    root, folder, record, binding = _paths(data_dir, account_id, user_uuid)
    with locked(_scope(root / "control/profiles.lock", root), timeout=6):
        upgrade0171.recover_incomplete(folder, pins_path=root / PINS)
        state = existing(root, account_id, user_uuid)
        if state:
            if state == "already_bound":
                result = upgrade0171.ensure_catalog(folder / "manifest.json", pins_path=root / PINS)
                _need(result in ("applied", "already_applied"), "bootstrap_upgrade_" + result)
                if result == "applied" and packs.get(PACKAGE):
                    _copy_shared(root, packs, Path(packs[PACKAGE]).resolve(strict=True), log_root=log_root)
            return {"ok": True, "state": state}
        _need(bool(packs.get(PACKAGE)), "bootstrap_package_missing")
        template = Path(packs[PACKAGE]).resolve(strict=True)
        log_root = log_root or root

        def required(relative):
            return _pack_file(log_root, template, relative)

        metadata = _load(required(Path("bootstrap/package.json")))
        _need(metadata.get("schema") == 1 and metadata.get("package_id") == PACKAGE
              and metadata.get("apk_build") == ARCHIVE_BUILD and metadata.get("source_kind") == KIND
              and metadata.get("contains_real_account_info") is False
              and metadata.get("contains_capture_evidence") is False,
              "bootstrap_package_unreviewed")
        _need(_sha(_canon(_load(required(Path("bootstrap/rebind.json"))))) == _PLAN,
              "bootstrap_plan_unreviewed")
        _need(template != root and not root.is_relative_to(template), "bootstrap_template_scope")
        folder.parent.mkdir(parents=True, exist_ok=True)
        record.parent.mkdir(parents=True, exist_ok=True)
        staging = folder.with_name(".xgs-" + uuid.uuid4().hex[:12]); staged_record = record.with_name(staging.name)
        stage_reg = folder.with_name(staging.name + ".json")
        changed = []; published = []
        try:
            catalog = BASE / "__XG_ACCOUNT_ID__"
            for name in ("manifest.json", "source-metadata.json"):
                required(catalog / name)
            for name in ("record.json", *_SOURCE_HASHES):
                required(CAPTURES / _DIR / name)
            _pack_tree(_scope(template / catalog, template), staging)
            _pack_tree(_scope(template / CAPTURES / _DIR, template), staged_record)
            _need({p.name for p in staged_record.iterdir()} == {"record.json", *_SOURCE_HASHES},
                  "bootstrap_record_files")
            manifest_path = staging / "manifest.json"
            manifest = _load(manifest_path)
            raw = _read(staged_record / "record.json", 65536)
            record_doc = _record(raw, _PLACEHOLDER)
            for filename, expected in _SOURCE_HASHES.items():
                _need(_sha(_read(staged_record / filename, 16384)) == expected, "bootstrap_source_payload")
            _need(_marked(manifest) and manifest.get("source_account_binding_hash") == _PLACEHOLDER
                  and manifest.get("source_capture_record_sha256") == _sha(raw)
                  and manifest.get("source_actor_sha256") == _ACTOR
                  and manifest.get("source_metadata_sha256") == _META
                  and _sha(_canon(_load(staging / "source-metadata.json"))) == _META,
                  "bootstrap_template_manifest")
            record_doc["account_binding"]["value"] = binding
            record_raw = _canon(record_doc)
            manifest["source_capture_record_sha256"] = _sha(record_raw)
            manifest["source_account_binding_hash"] = binding
            _write(staged_record / "record.json", record_raw)
            _write(manifest_path, _canon(manifest))
            pin = _load(required(PINS))[_PLACEHOLDER]
            _need(pin == {"entries_sha256": _sha(_canon(manifest["entries"])), "variants": manifest["variants"],
                         "source_actor_sha256": _ACTOR, "source_metadata_sha256": _META}, "bootstrap_pins")
            _write(stage_reg, _canon({binding: pin}))
            upgrade0171.verify_template(staging, manifest)
            result = upgrade0169.ensure_catalog(Path(long_path(manifest_path, force=True)),
                                               pins_path=Path(long_path(stage_reg, force=True)))
            _need(result == "applied", "bootstrap_upgrade_" + result.replace(":", "_"))
            migrated = _load(manifest_path)
            mark = migrated["migration_0169"]
            _need(not mark["needs_regeneration"] and not mark["unresolved"]
                  and len(migrated["entries"]) == 115 and sum(map(len, migrated["variants"].values())) == 3,
                  "bootstrap_upgrade_incomplete")
            result = upgrade0171.ensure_catalog(manifest_path, pins_path=stage_reg)
            _need(result == "applied", "bootstrap_upgrade_0171_" + result.replace(":", "_"))
            migrated = _load(manifest_path)
            pin = _load(stage_reg)[binding]
            _need(pin == {"entries_sha256": _sha(_canon(migrated["entries"])),
                          "variants": migrated["variants"], "source_actor_sha256": _ACTOR,
                          "source_metadata_sha256": _META}, "bootstrap_migrated_pin")
            source = _load(required(SOURCES))[_UID]
            _need(source == {"record_dir": _DIR, "netversion_u16": list(_NV)}, "bootstrap_template_source")
            source["record_dir"] = record.name
            base_config = _load(required(PROFILES))
            live_configs = {rel: _scope(root / rel, root) for rel in (PROFILES, PINS, SOURCES)}
            docs = {rel: _optional(path) for rel, path in live_configs.items()}
            docs[PROFILES] = _profiles_merge(docs[PROFILES], base_config, user_uuid, source)
            docs[PINS][binding] = pin
            docs[SOURCES][user_uuid] = source
            _copy_shared(root, packs, template, log_root=log_root, changed=changed)
            _write(staged_record / RECEIPT, _canon({"schema": 1, "package_id": PACKAGE,
                  "account_id": account_id, "user_uuid": user_uuid, "account_binding": binding,
                  "record_dir": record.name, "record_sha256": _sha(record_raw),
                  "package_version": metadata.get("version")}))
            for rel, path in live_configs.items():
                old = _read(path) if path.exists() else None
                _write(path, _canon(docs[rel]))
                changed.append((path, old))
            for src, dest in ((staged_record, record), (staging, folder)):
                _need(not dest.exists(), "bootstrap_destination_present")
                _replace(src, dest); published.append(dest)
            return {"ok": True, "state": "bound", "maps": len(migrated["entries"]),
                    "variants": sum(map(len, migrated["variants"].values()))}
        except BaseException:
            for path in reversed(published):
                shutil.rmtree(long_path(path, force=True))
            for path, old in reversed(changed):
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    _write(path, old)
            raise
        finally:
            stage_reg.unlink(missing_ok=True)
            for path in (staging, staged_record):
                if path.exists():
                    shutil.rmtree(long_path(path, force=True))


MIGRATION = Path("control/starter-migration")
RETIRED = MIGRATION / "retired"
_INDEX = Path("gamedata-packs/index.json")


def generation(data_dir, account_id, user_uuid):
    """Return the exact new catalogue identity, never an old recording ID."""
    if is_bound(data_dir, account_id, user_uuid):
        try:
            root, folder, _, _ = _paths(data_dir, account_id, user_uuid)
            return _sha(_read(_scope(folder / "manifest.json", root)))
        except (OSError, ValueError, RuntimeError):
            pass
    return None


@lru_cache(maxsize=8)
def _index_generation(path, _size, _mtime, _ctime, _ino):
    return _sha(_read(Path(path), 64 * 1024**2))


def pack_generation(data_dir):
    """Identity of the exact installed pack index, without network access."""
    try:
        root = Path(data_dir).resolve()
        index = _scope(root / _INDEX, root)
        info = index.stat()
        return _index_generation(str(index), info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)
    except (OSError, ValueError, RuntimeError):
        return None


def ready_for_pack(data_dir, account_id, user_uuid, active_pack_generation):
    """New transactional install proof; older starter receipts must be checked again."""
    if not active_pack_generation:
        return False
    try:
        cat_generation = generation(data_dir, account_id, user_uuid)
        if not cat_generation:
            return False
        from .upgrade0171 import current
        root, _folder, record, binding = _paths(data_dir, account_id, user_uuid)
        if not current(_load(_scope(_folder / "manifest.json", root))):
            return False
        receipt = _check_receipt(root, record, binding, account_id, user_uuid)
        return receipt.get("runtime_verified") == {
            "catalog": cat_generation, "packs": active_pack_generation}
    except (OSError, ValueError, RuntimeError):
        return False


_LEGACY_UPGRADING = threading.Event()


def legacy_upgrade_running():
    """True while the one-time pre-hot79853 catalogue upgrade + runtime check is in progress."""
    return _LEGACY_UPGRADING.is_set()


def _legacy_receipts(root):
    caps = root / CAPTURES
    rows = []
    try:
        children = sorted(caps.iterdir()) if caps.is_dir() else []
    except OSError:
        return rows
    for child in children:
        try:
            if child.is_symlink() or not child.is_dir():
                continue
            receipt = child / RECEIPT
            if not receipt.is_file():
                continue
            doc = _load(_scope(receipt, root))
        except (OSError, ValueError, RuntimeError):
            continue
        aid, uid = doc.get("account_id"), doc.get("user_uuid")
        if (doc.get("schema") == 1 and doc.get("package_id") == PACKAGE
                and doc.get("record_dir") == child.name
                and isinstance(aid, str) and isinstance(uid, str)):
            rows.append((aid, uid))
    return rows


def upgrade_legacy_catalogs(data_dir, accounts=None, *, log_root=None):
    """Upgrade catalogues migrated by terrainfix.41 (pre-hot79853) in place and refresh their receipts.

    Every upgraded account is loaded through the real runtime loader before its receipt is
    updated, so ready_for_pack() becomes true without re-importing the starter bundle.
    Accounts that are already current and verified, or not bound, are left untouched.
    """
    from . import catalog_state, upgrade0171
    from qfsky.version_profile import CURRENT_BUILD

    root = Path(data_dir).resolve()
    if _LEGACY_UPGRADING.is_set():
        return []
    _LEGACY_UPGRADING.set()
    upgraded = []
    try:
        rows = _legacy_receipts(root) if accounts is None else list(accounts)
        for aid, uid in rows:
            try:
                _root, folder, record, binding = _paths(root, aid, uid)
                manifest = folder / "manifest.json"
                if not manifest.is_file() or not is_bound(root, aid, uid):
                    continue
                with locked(_scope(root / "control/profiles.lock", root), timeout=6):
                    doc = _load(_scope(manifest, root))
                    if upgrade0171.legacy_0171(doc) and not upgrade0171.current(doc):
                        result = upgrade0171.ensure_catalog(manifest, pins_path=root / PINS)
                        if result not in ("applied", "already_applied"):
                            continue
                    elif not upgrade0171.current(doc):
                        continue
                pack_gen, cat_gen = pack_generation(root), generation(root, aid, uid)
                if not pack_gen or not cat_gen:
                    continue
                try:
                    receipt = _check_receipt(root, record, binding, aid, uid)
                except (OSError, ValueError, RuntimeError):
                    continue
                if receipt.get("runtime_verified") == {"catalog": cat_gen, "packs": pack_gen}:
                    continue
                checked = catalog_state._runtime_check(
                    {"data": str(root), "account": aid, "uuid": uid, "build": CURRENT_BUILD})
                with locked(_scope(root / "control/profiles.lock", root), timeout=6):
                    live = _load(_scope(manifest, root))
                    now = generation(root, aid, uid)
                    if (not upgrade0171.current(live) or not now or pack_generation(root) != pack_gen
                            or checked != {"maps": len(live["entries"]),
                                           "variants": sum(map(len, live["variants"].values()))}):
                        continue
                    receipt = _check_receipt(root, record, binding, aid, uid)
                    if receipt.get("runtime_verified") == {"catalog": now, "packs": pack_gen}:
                        continue
                    receipt["runtime_verified"] = {"catalog": now, "packs": pack_gen}
                    _write(_scope(record / RECEIPT, root), _canon(receipt))
                    upgraded.append(aid)
            except Exception:
                continue
        return upgraded
    finally:
        _LEGACY_UPGRADING.clear()


def _old_records(docs, user_uuid):
    names = set()

    def add(row):
        if isinstance(row, dict):
            name = row.get("record_dir")
            if (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name)
                    and not name.endswith(".") and not name.startswith("xg-start-")
                    and not PureWindowsPath(name).is_reserved()):
                names.add(name)

    add(docs[SOURCES].get(user_uuid))
    for row in docs[PROFILES].get("maps", {}).values():
        if not isinstance(row, dict):
            continue
        cap = row.get("current_capture") or {}
        if not isinstance(cap, dict):
            continue
        add((cap.get("by_account") or {}).get(user_uuid))
        if cap.get("account") == user_uuid:
            add(cap)
    return sorted(names)


def _combine_registries(previous, fresh, accounts):
    """Preserve unrelated rows, but never reuse outdated shared protocol tables."""
    live = previous[PROFILES]
    base = fresh[PROFILES]
    if (live.get("apk_build"), live.get("resource_revision")) != (base["apk_build"], base["resource_revision"]):
        live = base
    else:
        for row in live.get("maps", {}).values():
            if not isinstance(row, dict):
                continue
            cap = row.get("current_capture")
            if not isinstance(cap, dict):
                continue
            own = cap.get("by_account") or {}
            for _aid, user_uuid in accounts:
                own.pop(user_uuid, None)
                if cap.get("account") == user_uuid:
                    for key in list(cap):
                        if key != "by_account":
                            cap.pop(key)
        for _aid, user_uuid in accounts:
            live = _profiles_merge(live, base, user_uuid, fresh[SOURCES][user_uuid])
    return {
        PROFILES: live,
        PINS: {**previous[PINS], **fresh[PINS]},
        SOURCES: {**previous[SOURCES], **fresh[SOURCES]},
    }


def _migration_targets(root, journal):
    """Reconstruct fixed targets from a journal; never trust paths from disk."""
    token = journal["transaction"]
    _need(isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token), "bootstrap_transaction")
    work = _scope(root / MIGRATION / ("work-" + token), root)
    items = []
    accounts = tuple(tuple(row) for row in journal["accounts"])
    for aid, uid in accounts:
        _root, folder, record, binding = _paths(root, aid, uid)
        retire = _scope(root / RETIRED / aid / token, root)
        items.extend(((folder, _scope(retire / "catalog", root), BASE / aid),
                      (record, _scope(retire / "starter-record", root), CAPTURES / ("xg-start-" + binding))))
    # Older pending journals have only the three registries. New installs also
    # publish the verified names from stage and roll back any previous tables.
    names = _NAMES if journal.get("publish_names") is True else ()
    # tf40 journals address the old version, including when recovered by tf41.
    if journal.get("target_game") is None:
        names = tuple(_TEMPLATE_GAME / p.relative_to(GAME) for p in names)
    else:
        _need(journal["target_game"] == GAME_VERSION == CURRENT_GAME_VERSION, "bootstrap_target_version")
    assets = [GAME / kind for kind in ("terrain", "icons")
              if journal.get("publish_" + kind + "_0171") is True]
    for rel in (PROFILES, SOURCES, PINS, *names, *assets):
        items.append((_scope(root / rel, root), _scope(work / "previous" / rel, root), rel))
    return work, accounts, items


def _discard_tree(path, root):
    path = _scope(path, root)
    if path.exists():
        shutil.rmtree(long_path(path, force=True))


def _recover_locked(root):
    pending = _scope(root / MIGRATION / "pending.json", root)
    if not pending.exists():
        return False
    journal = _load(pending)
    _need(journal.get("schema") == 1 and type(journal.get("committed")) is bool, "bootstrap_transaction")
    work, accounts, items = _migration_targets(root, journal)
    if not journal["committed"]:
        saved = journal.get("original")
        _need(saved is None or (isinstance(saved, list) and len(saved) == len(items)
              and all(type(item) is bool for item in saved)), "bootstrap_transaction")
        for original, (live, backup, rel) in reversed(tuple(zip(saved or (), items))):
            staged = _scope(work / "stage" / rel, root)
            if backup.exists():
                if live.exists():
                    staged.parent.mkdir(parents=True, exist_ok=True)
                    _need(not staged.exists(), "bootstrap_transaction_conflict")
                    _replace(live, staged)
                _replace(backup, live)
            elif not original and not staged.exists() and live.exists():
                staged.parent.mkdir(parents=True, exist_ok=True)
                _replace(live, staged)
        for aid, _uid in accounts:
            retire = _scope(root / RETIRED / aid / journal["transaction"], root)
            _scope(retire / "receipt.json", root).unlink(missing_ok=True)
            if retire.exists():
                retire.rmdir()  # Only the known emptied directory; leave unexpected files alone.
        if type(journal.get("index_existed")) is bool:
            index = _scope(root / _INDEX, root)
            if journal["index_existed"]:
                prior = _read(_scope(work / "pack-index.before", root), 64 * 1024**2)
                if not index.exists() or _read(index, 64 * 1024**2) != prior:
                    _write(index, prior)
            else:
                index.unlink(missing_ok=True)
    # Unlink the rollback record before discarding stage. A crash leaves an inert work directory.
    pending.unlink()
    try:
        _discard_tree(work, root)
    except OSError:
        pass
    return True


def recover_migration(data_dir):
    """Finish a committed journal, or restore previous catalogue/registry files."""
    root = Path(data_dir).resolve()
    pending = _scope(root / MIGRATION / "pending.json", root)
    if not pending.exists():
        return False
    with locked(_scope(root / "control/profiles.lock", root), timeout=6):
        return _recover_locked(root)


def migrate_all(data_dir, accounts, packs=None, *, prepare=None, can_commit=lambda: True,
                progress=lambda done, total: None):
    """Stage and run the offline runtime loader for every account before publishing any."""
    from . import catalog_state
    from qfsky.version_profile import CURRENT_BUILD

    root = Path(data_dir).resolve()
    accounts = tuple(accounts)
    _need(bool(accounts) and len({aid.lower() for aid, uid in accounts}) == len(accounts)
          and len({uid.lower().replace("-", "") for aid, uid in accounts}) == len(accounts),
          "bootstrap_migration_accounts")
    for aid, uid in accounts:
        _identity(aid, uid)
    token = uuid.uuid4().hex
    journal = {"schema": 1, "transaction": token, "accounts": accounts, "committed": False,
               "publish_names": True, "target_game": GAME_VERSION}
    work, accounts, items = _migration_targets(root, journal)
    stage = _scope(work / "stage", root)
    pending = _scope(root / MIGRATION / "pending.json", root)
    with locked(_scope(root / "control/profiles.lock", root), timeout=6):
        _recover_locked(root)
        stage.mkdir(parents=True, exist_ok=False)
        try:
            if prepare is not None:
                index = _scope(root / _INDEX, root)
                journal["index_existed"] = index.exists()
                if journal["index_existed"]:
                    _write(_scope(work / "pack-index.before", root), _read(index, 64 * 1024**2))
                _write(pending, _canon(journal), exclusive=True)
                packs = prepare()  # Uses PackStore's verified downloader and its own writer lock.
            if prepare is not None:
                from .pack_download import PackStore
                store = PackStore(root / "gamedata-packs")
                for kind, package, copy in (("terrain", "data-terrain-catalog", store.stage_terrain),
                                            ("icons", "data-icons", store.stage_icons)):
                    existing_dir = _scope(root / GAME / kind, root)
                    if package in packs and (not existing_dir.exists() or
                                             existing_dir.is_dir() and not any(existing_dir.iterdir())):
                        copy(stage, packs)
                        journal["publish_" + kind + "_0171"] = True
                work, accounts, items = _migration_targets(root, journal)
            index_generation = pack_generation(root)
            _need(prepare is None or bool(index_generation), "bootstrap_pack_index")
            for number, (aid, uid) in enumerate(accounts, 1):
                typed = ensure(stage, aid, uid, packs, log_root=root)
                _need(typed["state"] == "bound", "bootstrap_staging")
                checked = catalog_state._runtime_check(
                    {"data": str(stage), "account": aid, "uuid": uid, "build": CURRENT_BUILD})
                _need(checked == {"maps": typed["maps"], "variants": typed["variants"]}, "bootstrap_runtime_check")
                cat_generation = generation(stage, aid, uid)
                _need(bool(cat_generation), "bootstrap_staging")
                if index_generation:
                    st_root, _folder, record, bind = _paths(stage, aid, uid)
                    receipt = _check_receipt(st_root, record, bind, aid, uid)
                    receipt["runtime_verified"] = {"catalog": cat_generation, "packs": index_generation}
                    _write(_scope(record / RECEIPT, root), _canon(receipt))
                progress(number, len(accounts))
            docs = {rel: _optional(_scope(root / rel, root)) for rel in (PROFILES, SOURCES, PINS)}
            fresh = {rel: _load(_scope(stage / rel, root)) for rel in docs}
            retired = {}
            for aid, uid in accounts:
                active_generation = generation(stage, aid, uid)
                _need(bool(active_generation), "bootstrap_staging")
                retired[aid] = {"schema": 1, "generation": active_generation, "record_dirs": _old_records(docs, uid)}
            for rel, doc in _combine_registries(docs, fresh, accounts).items():
                _write(_scope(stage / rel, root), _canon(doc))
            _need(can_commit(), "bootstrap_account_changed")
            _need(index_generation == pack_generation(root), "bootstrap_pack_index_changed")
            journal["original"] = [live.exists() for live, _backup, _rel in items]
            _write(pending, _canon(journal), exclusive=prepare is None)
            for live, backup, rel in items:
                src = _scope(stage / rel, root)
                if rel in (GAME / "terrain", GAME / "icons"):
                    _need(not live.exists() or live.is_dir() and not any(live.iterdir()),
                          "bootstrap_assets_present")
                if live.exists():
                    # Never retire an unrelated directory as if it were an old table.
                    if rel in _NAMES:
                        _need(live.is_file(), "bootstrap_path")
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    _replace(live, backup)
                live.parent.mkdir(parents=True, exist_ok=True)
                if rel in (GAME / "terrain", GAME / "icons"):
                    _replace(src, live, exclusive=True)
                else:
                    _replace(src, live)
            for aid, uid in accounts:
                _need(can_commit() and generation(root, aid, uid) == retired[aid]["generation"], "bootstrap_commit")
                retire = _scope(root / RETIRED / aid / token, root)
                if retire.exists() or retired[aid]["record_dirs"]:
                    _write(_scope(retire / "receipt.json", root), _canon(retired[aid]))
            template = Path(packs[PACKAGE]).resolve(strict=True)
            _copy_support(root, packs, template, root)
            journal["committed"] = True
            _write(pending, _canon(journal))
            try:
                _recover_locked(root)
            except OSError:
                pass  # Commit succeeded; startup can retry removing its journal.
            return {"ok": True, "state": "bound", "accountCount": len(accounts)}
        except BaseException:
            if pending.exists():
                _recover_locked(root)
            else:
                _discard_tree(work, root)
            raise


def remove(data_dir, account_id, user_uuid):
    """Remove only the account-bound starter instance, keeping the shared pack."""
    if not user_uuid:
        return False
    root, folder, record, binding = _paths(data_dir, account_id, user_uuid)
    with locked(_scope(root / "control/profiles.lock", root), timeout=6):
        if not (record / RECEIPT).exists():
            return False
        receipt = _check_receipt(root, record, binding, account_id, user_uuid)
        raw = _read(_scope(record / "record.json", root), 65536)
        _record(raw, binding)
        _need(_sha(raw) == receipt.get("record_sha256"), "bootstrap_removal_scope")
        manifest = _optional(_scope(folder / "manifest.json", root))
        remove_catalog = (_marked(manifest) and manifest.get("source_account_binding_hash") == binding
                          and manifest.get("source_capture_record_sha256") == receipt.get("record_sha256"))
        expected = {"record_dir": record.name, "netversion_u16": list(_NV)}
        source = _scope(root / SOURCES, root); rows = _optional(source)
        if rows.get(user_uuid) == expected:
            del rows[user_uuid]; _write(source, _canon(rows))
        profile = _scope(root / PROFILES, root); doc = _optional(profile)
        cap = doc.get("maps", {}).get(HOME, {}).get("current_capture") or {}
        if (cap.get("by_account") or {}).get(user_uuid) == dict(expected, synthesized=True):
            del cap["by_account"][user_uuid]; _write(profile, _canon(doc))
        pins = _scope(root / PINS, root); rows = _optional(pins)
        pin = rows.get(binding)
        if type(pin) is dict and pin.get("source_actor_sha256") == _ACTOR and pin.get("source_metadata_sha256") == _META:
            del rows[binding]; _write(pins, _canon(rows))
        if remove_catalog:
            shutil.rmtree(long_path(folder, force=True))
        shutil.rmtree(long_path(record, force=True))
        return True


@dataclass(frozen=True)
class StarterScope:
    """Different from a stored capture: only a pinned local data package."""
    record_sha256: str


def catalog_input(data_dir, manifest_path, account_uuid):
    """Load the starter source for an explicitly marked account catalogue only."""
    folder = Path(manifest_path).parent
    root, expected, record, binding = _paths(data_dir, folder.name, account_uuid)
    _need(os.path.samefile(long_path(folder), long_path(expected)) and
          is_bound(root, folder.name, account_uuid), "bootstrap_manifest_scope")
    record_raw = _read(_scope(record / "record.json", root), 65536)
    _record(record_raw, binding)
    files = {name: _read(_scope(record / name, root), 16384) for name in _SOURCE_HASHES}
    _need(all(_sha(files[name]) == digest for name, digest in _SOURCE_HASHES.items()),
          "bootstrap_source_payload")
    from qfsky.map_long0167 import current_inputs as core
    from qfsky.map_long0167 import asset_bootstrap_v32 as adapter
    cache, scene, actor = (files[k] for k in ("cache.bin", "scene.bin", "actor.bin"))
    level = adapter._record(cache, scene, require_zero_padding=False)
    core.check_scene_record(level, resource_tag=_NV[0], native_record_size=_NV[5], account_hash=binding)
    observed = adapter._actor(actor, int(HOME))
    ctx = core.CurrentContext(binding, 0, StarterScope(_sha(record_raw)), "CandleSpace", _ARCHIVE["resource_revision"], int(HOME))
    return core.CurrentInputs(ctx, cache, level, actor, _NV, observed._counts)


def validate_catalog_source(source, meta, binding, manifest):
    """Separate strict validation. No native-capture flag or join evidence is synthesized."""
    from qfsky.map_long0167 import current_inputs as core
    from qfsky.map_long0167 import asset_bootstrap_v32 as adapter
    _need(type(source) is core.CurrentInputs and type(source._context) is core.CurrentContext,
          "bootstrap_source_context")
    ctx = source._context
    _need(_marked(manifest) and _marked(meta) and _sha(_canon(meta)) == _META
          and type(ctx.world_generation) is StarterScope and ctx.net_module_address == 0
          and ctx.scene == "CandleSpace" and ctx.level_id == int(HOME) and source._netversion == _NV
          and hmac.compare_digest(ctx.account_binding_hash, binding)
          and hmac.compare_digest(manifest["source_account_binding_hash"], binding)
          and hmac.compare_digest(ctx.world_generation.record_sha256, manifest["source_capture_record_sha256"])
          and _sha(source.actor_bytes()) == _SOURCE_HASHES["actor.bin"]
          and _sha(source.cache_bytes()) == _SOURCE_HASHES["cache.bin"]
          and _sha(source.scene_bytes()) == _SOURCE_HASHES["scene.bin"], "bootstrap_source_scope")
    observed = adapter._actor(source.actor_bytes(), int(HOME))
    _need(observed._counts == source._actor_counts and dict(observed._counts) == meta["variable_group_counts"],
          "bootstrap_source_structure")
    return observed
