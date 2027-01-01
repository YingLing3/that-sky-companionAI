# -*- coding: utf-8 -*-
"""431979 ? 433999. CLI exports static inputs; ensure_catalog upgrades account archives."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
from uuid import uuid4

SCHEMA = "xg-static-inputs-0171-migration-v1"
TAGS_NAME = "map_tags_0171.json"
TAGS_ENTRIES_SHA256 = "5a20e2f67d0fa6c7ad79fbf8f6579596ab564e5097d809847b6942e69827d56f"
REFERENCE_SHA256 = "f9fc20f5b9571b42bbf9bb4262aed2394ddb5c6c3d806f72ae0aa8caaa07b3d1"
LIBS = {
    431979: "55437dfa2c01320b9783445e0c002b0698b9878d01506f13afdbc6c6cd0a6aa8",
    433999: "b9655ebd1c42d68ee95d6a4fbadfe1498e6f7137c69236e203797426434f124a",
}
FILES = {"wire": (".scene.bin", 0), "cache": (".cache.bin", 14), "native": (".native.bin", 16)}


class UpgradeError(ValueError):
    pass


def _check(ok, code):
    if not ok:
        raise UpgradeError(code)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _file(folder, name, limit):
    path = folder / name
    _check(not path.is_symlink() and path.resolve().parent == folder, "input_path")
    if not path.is_file():
        raise UpgradeError("missing:" + name)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    _check(len(raw) <= limit, "oversize:" + name)
    return raw


def _load_tags(tags_path):
    p = Path(tags_path or Path(__file__).with_name(TAGS_NAME)).resolve()
    doc = json.loads(_file(p.parent, p.name, 128 * 1024))
    _check(doc.get("schema") == "xg-map-tags-0171-v1"
           and _sha(_canon(doc["entries"])) == TAGS_ENTRIES_SHA256, "tag_table")
    return doc["entries"]


def _proof(folder, name, level, build, tag, pin=None):
    raw = _file(folder, name + ".json", 128 * 1024)
    if pin is not None:
        _check(_sha(raw) == pin["sha256"] and len(raw) == pin["bytes"], "new_proof_digest")
    doc = json.loads(raw)
    origin = doc["provenance"]
    _check(doc["schema"] == "sky-catalog-partial-scene-inputs-v32"
           and origin["kind"] == "apk_static_derived_v32"
           and origin["account_specific_data"] is False and origin["runtime_capture"] is False
           and doc["capture_generated"] is False and doc["full_connection_ready"] is False,
           "not_static")
    _check(doc["apk_build"] == build and doc["native_sha256"] == LIBS[build]
           and doc["map_id"] == int(level) and doc["scene"] == name
           and doc["netversion_u16"][0] == tag and doc["canonical_roundtrip"] is True,
           "proof_identity")
    return raw, doc["artifacts"]


def _one(level, row, old, reference, item):
    name, tag = row["scene"], row["new_tag"]
    _check(item["scene"] == name and item["level_id"] == int(level)
           and item["resource_tag"] == tag, "reference_identity")
    pins = item["files"]
    proof, target = _proof(reference, name, level, 433999, tag, pins["proof"])
    files = {name + ".json": proof}
    if old is None:
        folder, source, initial, action = reference, target, tag, "fresh"
    else:
        _check(row["body_changed"] is False, "body_changed")
        initial = row["old_tag"]
        _, source = _proof(old, name, level, 431979, initial)
        folder, action = old, "unchanged" if tag == initial else "retagged"
    for key, (suffix, pos) in FILES.items():
        filename = name + suffix
        raw = _file(folder, filename, 25536)
        meta = source[key]
        _check(meta["file"] == filename and len(raw) == meta["bytes"]
               and _sha(raw) == meta["sha256"], "source_digest:" + key)
        _check(len(raw) >= pos + 4 and struct.unpack_from("<I", raw, pos)[0] == initial,
               "source_header:" + key)
        # Replace exactly the static resource tag; never reuse older finite-group metadata.
        new = raw[:pos] + struct.pack("<I", tag) + raw[pos + 4:]
        _check(len(new) == pins[key]["bytes"] == target[key]["bytes"]
               and _sha(new) == pins[key]["sha256"] == target[key]["sha256"],
               "target_digest:" + key)
        files[filename] = new
    return files, action


def _verify(folder, contents):
    wanted = set(contents) | {"scene-inputs"}
    actual = {p.relative_to(folder).as_posix() for p in folder.rglob("*")}
    _check(actual == wanted, "output_file_set")
    for name, data in contents.items():
        p = folder / name
        _check(not p.is_symlink() and p.resolve().is_relative_to(folder)
               and p.stat().st_size == len(data) and p.read_bytes() == data, "output_mismatch")


def _write(path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def migrate_catalog(source, destination, *, reference, tags_path=None, dry_run=False):
    """Stage synthetic inputs under a NEW destination. source=None selects a fresh static build."""
    ref = Path(reference).resolve(strict=True)
    static = (ref / "scene-inputs").resolve(strict=True)
    old = None if source is None else Path(source).resolve(strict=True)
    dst = Path(destination)
    _check(not dst.is_symlink(), "destination_symlink")
    dst = dst.resolve()
    for path in (ref, static, old):
        if path is not None:
            _check(path.is_dir() and not dst.is_relative_to(path)
                   and not path.is_relative_to(dst), "directories_overlap")
    if old is not None:
        _check(not (old / "manifest.json").exists(), "expected_flat_static_inputs")
    rows = _load_tags(tags_path)
    raw = _file((ref / "catalog").resolve(), "manifest.json", 1 << 20)
    _check(_sha(raw) == REFERENCE_SHA256, "reference_digest")
    pins = json.loads(raw)["entries"]
    _check(rows.keys() == pins.keys(), "level_set")
    report = {
        "schema": SCHEMA, "migration_0171": True, "publishable": False,
        "from_static_build": 431979 if old is not None else None, "to_static_build": 433999,
        "reference_sha256": REFERENCE_SHA256, "tag_entries_sha256": TAGS_ENTRIES_SHA256,
        "pending_catalog_work": ["actor", "placement", "variants", "MPVar", "friend-join", "runtime validation"],
        "entries": {}, "needs_regeneration": [], "counts": {"unchanged": 0, "retagged": 0, "fresh": 0},
    }
    contents = {}
    for level, row in sorted(rows.items()):
        try:
            data, action = _one(level, row, old, static, pins[level])
        except (UpgradeError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            reason = str(exc) if isinstance(exc, UpgradeError) else type(exc).__name__
            report["needs_regeneration"].append({"level_id": int(level), "scene": row["scene"], "reason": reason})
            continue
        contents.update({"scene-inputs/" + key: value for key, value in data.items()})
        report["entries"][level] = {"scene": row["scene"], "action": action, "files": pins[level]["files"]}
        report["counts"][action] += 1
    report["status"] = "needs_regeneration" if report["needs_regeneration"] else "static_verified"
    contents["migration_0171.json"] = _canon(report) + b"\n"
    exists = dst.exists()
    if exists:
        _check(dst.is_dir(), "destination_exists")
        _verify(dst, contents)
    elif not dry_run:
        # Each run owns a fresh stage. An interrupted stage is never mistaken for a finished directory.
        dst.parent.mkdir(parents=True, exist_ok=True)
        stage = dst.parent / (".migration-0171-" + uuid4().hex)
        stage.mkdir()
        try:
            (stage / "scene-inputs").mkdir()
            for name, data in contents.items():
                _write(stage / name, data)
            _verify(stage, contents)
            _check(not dst.exists(), "destination_exists")
            os.rename(stage, dst)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
    return dict(report, dry_run=dry_run, already_applied=exists)


# Account catalogues use the 421629 archive schema, even on the new wire.
# Keep source evidence and placement pins immutable. Only the 15 changed scenes
# get new scene/cache/actor headers and a separate, pinned static overlay.
CATALOG_SCHEMA = "xg-catalog-0171-migration-v1"
# 2027-01-01 官方热更 79853：三图成员/标签证据更新后的摘要。
EVIDENCE_SHA = "d46ea1205e11251ae22743a00c2f8e994ee95ddf23546899c0a79e150f25c786"
# terrainfix.41（79853 热更前）已迁移目录里的旧摘要与旧 0171 标签；只用来识别旧目录并原地升级三图。
LEGACY_TAGS_ENTRIES_SHA256 = "4d5c6d66e282e2b0e83ce873f816609f1f610e5e783fb40cd8c6a2211c4ab285"
LEGACY_EVIDENCE_SHA = "a310988c450aca73bc1857de78599429d6a297189225c74735f8143158e9938e"
LEGACY_0171_TAGS = {"3526133726": 32702, "1509719447": 12677, "263580627": 26652}
ADDRESSES_SHA = "2210cf7748544563463e61e3f04433a5c0607e3a64dbf5b35c65ee3522cdfa1c"
FEAST = "194602929"
ARCHIVE_TAIL = [49307, 23536, 0, 0, 25536]


def _inputs():
    # Direct launcher calls need the same overlay resolution as the verifier.
    from .catalog_state import _ensure_qfsky_paths
    _ensure_qfsky_paths()
    from . import catalog_io as b, spawn_loader
    from qfsky.version_profile import profile_for_build
    rows = _load_tags(None)
    profile = profile_for_build(433999)
    files = []
    for name, digest in (("scene_evidence_433999.json", EVIDENCE_SHA),
                         ("native_addresses_433999.json", ADDRESSES_SHA)):
        data = b._read(Path(__file__).with_name(name))
        _check(_sha(data) == digest, "reference_pin")
        files.append(b._json(data))
    evidence, addresses = files
    _check(evidence["apk_build"] == profile["build"] == 433999
           and evidence["native_sha256"] == addresses["native_sha256"]
           == profile["native_sha256"] == LIBS[433999]
           and evidence["apk_archive_directory_sha256"] == profile["apk_directory_sha256"]
           and evidence["resource_revision"] == profile["apk_resource_revision"], "reference_version")
    pack = spawn_loader.load(build=433999)
    scenes = evidence["scenes"]
    _check(len(rows) == len(scenes) == 115 and set(scenes) == set(pack["placements"])
           and FEAST not in rows, "reference_scope")
    for key, row in rows.items():
        name = row["scene"]
        item = scenes[name]
        _check(row["body_changed"] is False and item["map_id"] == int(key)
               == pack["placements"][name]["map_id"]
               and item["netversion_u16"] == [row["new_tag"], 10190, 23568, 0, 0, 25536]
               and {g: len(ids) for g, ids in item["finite_group_indices"].items()}
               == item["finite_group_counts"], "reference_scene")
    return rows, scenes, pack


def _paths(catalog_dir):
    from xg_paths import long_path
    cat = Path(long_path(Path(catalog_dir).absolute(), force=True))
    _check(not cat.is_symlink() and cat.name not in ("", ".", ".."), "catalog_path")
    prefix = ".catalog-0171-" + cat.name
    return (cat, *(cat.with_name(prefix + suffix)
                   for suffix in (".journal.json", ".staging", ".backup")))


def _safe_tree(path):
    from .catalog_io import _scope
    _scope(path, path.parent)
    for parent, dirs, files in os.walk(path):
        for name in dirs + files:
            child = Path(parent) / name
            _check(not child.is_symlink() and not getattr(child, "is_junction", lambda: False)(),
                   "catalog_link")


def _read_registry(path):
    from .catalog_state import _ensure_qfsky_paths
    _ensure_qfsky_paths()
    from . import catalog_io as b
    from qfsky.map_long0167.catalog_account_pins import validate_registry
    raw = b._read(path)
    return raw, validate_registry(b._json(raw))


def _pin(m):
    return {"entries_sha256": _sha(_canon(m["entries"])), "variants": m["variants"],
            "source_actor_sha256": m["source_actor_sha256"],
            "source_metadata_sha256": m["source_metadata_sha256"]}


def _archive(cat, registry):
    from . import catalog_io as b
    from qfsky.join0167_profile import NATIVE_SHA256
    raw = b._read(cat / "manifest.json", 131072)
    m = b._json(raw)
    binding = m["source_account_binding_hash"]
    _check(m.get("apk_build") == 421629 and m.get("native_sha256") == NATIVE_SHA256,
           "archive_version")
    mark = m["migration_0169"]
    _check(mark.get("status") == "applied" and mark.get("to_resource_tags") == 431979
           and not mark["needs_regeneration"] and not mark["unresolved"], "incomplete_0169")
    _check(_canon(registry.get(binding)) == _canon(_pin(m)), "registry_pin")
    _check(_sha(_canon(b._load(cat / "source-metadata.json"))) == m["source_metadata_sha256"],
           "source_metadata")
    return raw, m


def _marker(old_sha, entries_sha, *, tag_entries=TAGS_ENTRIES_SHA256, evidence=EVIDENCE_SHA):
    return {"schema": CATALOG_SCHEMA, "status": "applied", "from_resource_tags": 431979,
            "to_resource_tags": 433999, "native_sha256": LIBS[433999],
            "tag_entries_sha256": tag_entries, "scene_evidence_sha256": evidence,
            "native_addresses_sha256": ADDRESSES_SHA, "before_manifest_sha256": old_sha,
            "before_entries_sha256": entries_sha, "retagged": 15, "unchanged": 100}


def _marker_state(m, *, legacy=False):
    from qfsky.join0167_profile import NATIVE_SHA256
    import re
    mark = m.get("migration_0171")
    if not isinstance(mark, dict):
        return False
    before = [mark.get(k) for k in ("before_manifest_sha256", "before_entries_sha256")]
    tag_entries = LEGACY_TAGS_ENTRIES_SHA256 if legacy else TAGS_ENTRIES_SHA256
    evidence = LEGACY_EVIDENCE_SHA if legacy else EVIDENCE_SHA
    return (m.get("apk_build") == 421629 and m.get("native_sha256") == NATIVE_SHA256
            and all(isinstance(s, str) and re.fullmatch("[0-9a-f]{64}", s) for s in before)
            and _canon(mark) == _canon(_marker(*before, tag_entries=tag_entries, evidence=evidence)))


def current(m):
    return _marker_state(m)


def legacy_0171(m):
    """terrainfix.41 迁移出的目录（热更 79853 前的三图标签/证据），可原地升级。"""
    return _marker_state(m, legacy=True)


def _overlay(item):
    return {"build": 433999, "evidence_sha256": EVIDENCE_SHA,
            "member_sha256": item["member_sha256"], "netversion_u16": item["netversion_u16"],
            "finite_group_indices": item["finite_group_indices"], "runtime_validated": False}


def _verify_one(folder, entry, tag, binding, item=None, *, changed=False, variants=None):
    from . import actor, catalog_io as b, upgrade0169 as prev
    from qfsky.join0167_profile import NATIVE_SHA256
    from qfsky.map_long0167 import asset_catalog_v32c as policy
    from qfsky.long0167.codec.scene_wire import inspect_scene_wire, reencode_scene_wire
    mid = entry["level_id"]
    _check(entry["netversion_u16"] == [tag, *ARCHIVE_TAIL], "archive_nv")
    wire = b._read(folder / "scene.bin", 8192)
    cache = b._read(folder / "cache.bin", prev.CACHE_SIZE)
    proof = b._load(folder / "scene-provenance.json")
    _check(_sha(wire) == entry["scene_sha256"] and _sha(cache) == entry["cache_sha256"]
           and wire[:4] == struct.pack("<I", tag) and prev._cache_from_wire(cache, wire) == cache,
           "scene_cache_pin")
    obs = inspect_scene_wire(wire, verified_profile_sha256=LIBS[433999] if item else NATIVE_SHA256,
                             check_zero_padding=True)
    _check(reencode_scene_wire(obs) == wire, "scene_roundtrip")
    if item:
        _check(all(dict(obs._counts).get(k) == count for k, count in item["finite_group_counts"].items()),
               "finite_counts")
        if changed:
            _check(proof.get("static_overlay_0171") == _overlay(item), "static_overlay")
            for name, indices in item["finite_group_indices"].items():
                group = proof["finite_groups"]["groups"][name]
                _check(group["count"] == len(indices)
                       and group["member_serialized_indices_unordered"] == indices, "finite_indices")
    for variant in (None, *(variants or {})):
        row = entry if variant is None else policy._entry_for(
            mid, variant, {str(mid): entry}, {str(mid): variants})
        path = folder if variant is None else folder / "variants" / variant
        placement = b._load(path / "placement.json")
        payload = b._read(path / "actor.bin", 16384)
        _check(_sha(_canon(placement)) == row["placement_sha256"]
               and _sha(payload) == row["actor_sha256"], "placement_actor_pin")
        state = actor.level_state(payload, NATIVE_SHA256)
        _check((state["level_id"], state["resource_tag"]) == (mid, tag), "actor_header")
        policy._placement(placement, row)
        if variant is None:
            policy._scene_proof(proof, row, obs, cache, wire, placement)
        else:
            annotation = placement["provenance"]["annotation"]
            _check(_sha(_canon(annotation)) == variants[variant]["annotation_sha256"], "variant_annotation")


def _verify_rows(cat, m, refs, *, target):
    rows, scenes, pack = refs
    entries = m["entries"]
    binding = m["source_account_binding_hash"]
    variants = {str(pack["placements"][s]["map_id"]): set(v) for s, v in pack["variants"].items()}
    _check({k: set(v) for k, v in m["variants"].items()} == variants, "variant_scope")
    if not target and set(entries) == set(rows) | {FEAST}:
        # android.17 carried one extra reviewed scene. Only retire that exact
        # entry after checking its old account pin and all five files.
        entry = entries[FEAST]
        _check(m.get("android_default_identity") is True and m.get("source_kind") == "android-default-identity"
               and entry["scene"] == "SunsetVillage_Feast" and entry["level_id"] == int(FEAST),
               "feast_scope")
        _verify_one(cat / entry["scene"], entry, 47637, binding)
    else:
        _check(set(entries) == set(rows), "catalog_scope")
    for key, row in rows.items():
        entry = entries[key]
        _check(entry["level_id"] == int(key) and entry["scene"] == row["scene"], "catalog_scene")
        _verify_one(cat / row["scene"], entry, row["new_tag" if target else "old_tag"], binding,
                    scenes[row["scene"]] if target else None,
                    changed=row["new_tag"] != row["old_tag"], variants=m["variants"].get(key))


def verify_template(catalog_dir, manifest):
    """Validate the source before 0169 can replace any of its digests."""
    from . import upgrade0169
    cat = _paths(catalog_dir)[0]
    _safe_tree(cat)
    rows = upgrade0169.load_tags()["entries"]
    _, scenes, pack = _inputs()
    _check(set(rows) == {str(v["map_id"]) for v in scenes.values()}, "template_scope")
    _verify_rows(cat, manifest, (rows, scenes, pack), target=False)


def verify_catalog(manifest_path, *, pins_path):
    cat = _paths(Path(manifest_path).parent)[0]
    _safe_tree(cat)
    _, registry = _read_registry(pins_path)
    _, m = _archive(cat, registry)
    _check(current(m), "catalog_version_stale")
    _verify_rows(cat, m, _inputs(), target=True)
    return m


def _apply_account(stage, m, refs, old_sha):
    from . import catalog_io as b, upgrade0169 as prev
    rows, scenes, _ = refs
    m["migration_0171"] = _marker(old_sha, _pin(m)["entries_sha256"])
    m["entries"].pop(FEAST, None)
    applied = []
    for key, row in rows.items():
        if row["new_tag"] == row["old_tag"]:
            continue
        folder = stage / row["scene"]
        entry = m["entries"][key]
        applied.append(prev._retag_scene(folder, entry, int(key), row["old_tag"], row["new_tag"]))
        path = folder / "scene-provenance.json"
        proof = b._load(path)
        item = scenes[row["scene"]]
        proof["static_overlay_0171"] = _overlay(item)
        # The original native artifact is not shipped. Do not relabel its hash
        # as a hash of a 433999 native record.
        if "native" in proof["artifacts"]:
            proof["archive_native_artifact"] = proof["artifacts"].pop("native")
        for name, indices in item["finite_group_indices"].items():
            group = proof["finite_groups"]["groups"][name]
            _check(group["count"] == len(indices), "finite_count_changed")
            group["member_serialized_indices_unordered"] = indices
        raw = _canon(proof)
        b._write(path, raw)
        entry["scene_provenance_sha256"] = _sha(raw)
    _check(len(applied) == 15 and len(m["entries"]) == 115, "retag_count")
    raw = _canon(m)
    _check(len(raw) <= 131072, "manifest_extent")
    b._write(stage / "manifest.json", raw)
    return applied

def _apply_legacy(stage, m, refs, old_sha):
    """把 terrainfix.41 迁移出的旧 0171 目录升级到热更 79853 的三图标签/证据（只在暂存副本上改动）。"""
    from . import catalog_io as b, upgrade0169 as prev
    rows, scenes, _ = refs
    mark = m["migration_0171"]
    before = [mark["before_manifest_sha256"], mark["before_entries_sha256"]]
    applied = []
    for key, row in sorted(rows.items()):
        if row["new_tag"] == row["old_tag"]:
            continue
        name, new_tag = row["scene"], row["new_tag"]
        _check(key in m["entries"] and scenes[name]["map_id"] == int(key), "legacy_tag_table")
        folder = stage / name
        entry = m["entries"][key]
        old_tag = LEGACY_0171_TAGS.get(key, new_tag)
        if old_tag != new_tag:
            # 只对旧目录里保管的文件做重标：先按旧清单核对原字节，任何改动都拒绝，不带着改过的字节升级。
            for filename, field, limit in (("scene.bin", "scene_sha256", 8192),
                                           ("cache.bin", "cache_sha256", 16384),
                                           ("actor.bin", "actor_sha256", 16384),
                                           ("scene-provenance.json", "scene_provenance_sha256", 128 * 1024)):
                _check(_sha(b._read(folder / filename, limit)) == entry.get(field), "legacy_source_pin")
            applied.append(prev._retag_scene(folder, entry, int(key), old_tag, new_tag))
        else:
            applied.append({"scene": entry.get("scene"), "map_id": int(key), "old_tag": new_tag,
                            "new_tag": new_tag, "evidence_refreshed": True})
        path = folder / "scene-provenance.json"
        proof = b._load(path)
        item = scenes[name]
        proof["static_overlay_0171"] = _overlay(item)
        for group_name, indices in item["finite_group_indices"].items():
            group = proof["finite_groups"]["groups"][group_name]
            _check(group["count"] == len(indices), "finite_count_changed")
            group["member_serialized_indices_unordered"] = indices
        raw = _canon(proof)
        b._write(path, raw)
        entry["scene_provenance_sha256"] = _sha(raw)
    _check(len(applied) == 15, "legacy_retag_count")
    m["migration_0171"] = _marker(*before)
    raw = _canon(m)
    _check(len(raw) <= 131072, "manifest_extent")
    b._write(stage / "manifest.json", raw)
    return applied


def _discard(path):
    if path.exists():
        _safe_tree(path)
        shutil.rmtree(path)


def recover_incomplete(catalog_dir, *, pins_path):
    """Registry replacement is the commit point. Never follow a journal path."""
    from . import catalog_io as b
    cat, journal, stage, backup = _paths(catalog_dir)
    if not journal.exists():
        _check(not backup.exists(), "orphan_backup")
        _discard(stage)
        return ""
    tx = b._load(journal)
    _check(tx.get("schema") == CATALOG_SCHEMA and tx.get("account") == cat.name
           and tx.get("phase") in ("prepared", "published"), "journal")
    pins, registry = _read_registry(pins_path)
    if _sha(pins) == tx["pins_after"]:
        raw, m = _archive(cat, registry)
        _check(current(m) and _sha(raw) == tx["after"], "recovery_target")
        _discard(backup)
        action = "finished_published"
    else:
        _check(_sha(pins) == tx["pins_before"], "registry_changed")
        old = backup if backup.exists() else cat
        _safe_tree(old)
        raw, _ = _archive(old, registry)
        _check(_sha(raw) == tx["before"], "recovery_source")
        if backup.exists():
            if cat.exists():
                _check(not stage.exists() and _sha(b._read(cat / "manifest.json")) == tx["after"],
                       "recovery_conflict")
                b._replace(cat, stage)
            b._replace(backup, cat)
        action = "restored_backup"
    _discard(stage)
    journal.unlink()
    return action


def migrate_account(catalog_dir, *, pins_path):
    """Caller serializes profile writers (profiles.lock / Android startup lock)."""
    from . import catalog_io as b
    cat, journal, stage, backup = _paths(catalog_dir)
    pins = Path(pins_path)
    recovered = recover_incomplete(cat, pins_path=pins)
    previous, registry = _read_registry(pins)
    _safe_tree(cat)
    raw, m = _archive(cat, registry)
    refs = _inputs()
    done = "migration_0171" in m
    legacy = done and not current(m) and legacy_0171(m)
    _check(not done or current(m) or legacy, "migration_marker")
    if not legacy:
        _verify_rows(cat, m, refs, target=done)
    if done and not legacy:
        return {"ok": True, "already_applied": True, "recovered": recovered}
    try:
        shutil.copytree(cat, stage)
        before = _sha(raw)
        applied = _apply_legacy(stage, m, refs, before) if legacy else _apply_account(stage, m, refs, before)
        registry[m["source_account_binding_hash"]] = _pin(m)
        update = _canon(registry)
        _check(len(update) <= 4 * 1024**2, "registry_extent")
        staged_raw, staged = _archive(stage, registry)
        _verify_rows(stage, staged, refs, target=True)
        _check(b._read(pins) == previous and b._read(cat / "manifest.json") == raw,
               "catalog_changed")
        tx = {"schema": CATALOG_SCHEMA, "phase": "prepared", "account": cat.name,
              "before": before, "after": _sha(staged_raw),
              "pins_before": _sha(previous), "pins_after": _sha(update)}
        b._write(journal, _canon(tx), exclusive=True)
        b._replace(cat, backup)
        b._replace(stage, cat)
        tx["phase"] = "published"
        b._write(journal, _canon(tx))
        _check(b._read(pins) == previous, "registry_changed")
        b._write(pins, update)
    except BaseException:
        recover_incomplete(cat, pins_path=pins)
        raise
    recover_incomplete(cat, pins_path=pins)
    report = {"ok": True, "already_applied": False, "applied": applied,
              "entries_sha256": _pin(m)["entries_sha256"], "registry_updated": True,
              "recovered": recovered}
    if legacy:
        report["legacy_upgraded"] = True
    return report


def ensure_catalog(manifest_path, *, pins_path):
    try:
        report = migrate_account(Path(manifest_path).parent, pins_path=pins_path)
        return "already_applied" if report["already_applied"] else "applied"
    except Exception as exc:
        code = str(exc) if isinstance(exc, UpgradeError) else getattr(exc, "code", type(exc).__name__)
        return "failed:" + str(code)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--source", help="flat 431979 static scene-inputs directory")
    choice.add_argument("--fresh", action="store_true", help="use 433999 static inputs directly")
    parser.add_argument("--reference", required=True, help="round4 root with catalog/manifest.json and scene-inputs")
    parser.add_argument("--destination", required=True)
    parser.add_argument("--tags", help="map_tags_0171.json (default: next to this module)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    res = migrate_catalog(args.source, args.destination, reference=args.reference,
                          tags_path=args.tags, dry_run=args.dry_run)
    summary = {k: res[k] for k in ("status", "counts", "dry_run", "already_applied", "publishable")}
    print(json.dumps(dict(summary, pending=len(res["needs_regeneration"])), sort_keys=True))
    return 2 if res["needs_regeneration"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
