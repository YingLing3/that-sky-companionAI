# -*- coding: utf-8 -*-
"""把使用者本机已生成的 0.16.8 目录迁移到 0.16.9 资源 tag（一次性、可重入）。

背景
----
0.16.9 的 115 张图里有 77 张完全不变、36 张只差 resource tag、2 张场景内容也变了
（SunsetVillage / Dusk_CrabField）。已有使用者不必重新录图：只差 tag 的图可以原地
改 tag；内容变了的图必须重新生成，不能用旧场景硬进。

迁移对象
--------
`<ASSET_RELEASE>/asset-catalog-acct/<账号>/`（含 manifest.json 的目录）。只改
tag 相关字节和摘要，不动坐标/账号绑定/场景结构。

安全
----
* 先整目录复制到同级 staging，全部改完才发布；
* 发布采用“原目录 → backup、staging → 原目录”的两次 rename；
* 有 journal 记录阶段。中途断电/异常后再次运行会先恢复：
  - 原目录不在、backup 在 → 还原 backup；
  - staging 残留 → 删除；
  - 已发布但 registry 未写 → 重写 registry 后收尾。
* 同一目录重复执行会识别 migration_0169 标记并直接返回 already_applied。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import time
from pathlib import Path

SCHEMA = "xg-catalog-0169-migration-v1"
TAGS_NAME = "map_tags_0169.json"
CACHE_HEADER = bytes.fromhex("c063000000000000000005007d00")
CACHE_SIZE = 8208
JOURNAL_PREFIX = ".catalog-0169-"


class UpgradeError(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".0169.tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def load_tags():
    path = Path(__file__).with_name(TAGS_NAME)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UpgradeError("tag_table", "0.16.9 tag 表缺失或损坏：%s" % path) from exc
    if doc.get("schema") != "xg-map-tags-0169-v1" or not isinstance(doc.get("entries"), dict):
        raise UpgradeError("tag_table", "0.16.9 tag 表格式不对")
    return doc


def _paths(catalog_dir):
    catalog = Path(catalog_dir)
    parent = catalog.parent
    account = catalog.name
    journal = parent / (JOURNAL_PREFIX + account + ".journal.json")
    staging = parent / (JOURNAL_PREFIX + account + ".staging")
    backup = parent / (JOURNAL_PREFIX + account + ".backup")
    return catalog, journal, staging, backup


def _read_journal(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_journal(path, doc):
    _atomic_write(path, json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8") + b"\n")


def _update_registry(pins_path, binding, entries_sha, variants):
    if pins_path is None or not Path(pins_path).is_file():
        return False
    doc = json.loads(Path(pins_path).read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise UpgradeError("pins_shape", "catalog_account_pins.json 格式不对")
    row = doc.get(binding)
    if not isinstance(row, dict):
        return False
    row["entries_sha256"] = entries_sha
    if variants is not None:
        row["variants"] = variants
    _atomic_write(pins_path, json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))
    return True


def recover_incomplete(catalog_dir):
    """清理/恢复上一次中断留下的状态。返回恢复动作说明（可为空串）。"""
    catalog, journal, staging, backup = _paths(catalog_dir)
    action = ""
    doc = _read_journal(journal)
    # prepared 阶段也可能已经完成两次 rename（journal 写 published 之前断电）；
    # 原目录的 entries 与 journal 记录的新摘要一致，才算“已发布”（补丁会让同一目录迁移两次，
    # 光看 migration 标记会误判）。
    published_marker = False
    if catalog.exists() and (catalog / "manifest.json").is_file():
        try:
            mark = json.loads((catalog / "manifest.json").read_text(encoding="utf-8"))
            published_marker = bool(doc) and _sha(_canon(mark.get("entries"))) == doc.get("entries_sha256")
        except (OSError, ValueError):
            published_marker = False
    if doc and doc.get("phase") in ("prepared", "published", "done") and published_marker:
        # 目录已经换成新版本，只差 registry 收尾；保留 backup，删除 journal。
        try:
            _update_registry(doc.get("pins_path"), doc.get("binding"),
                             doc.get("entries_sha256"), doc.get("variants"))
        except (OSError, ValueError, UpgradeError):
            pass
        journal.unlink(missing_ok=True)
        return "finished_published"
    if not catalog.exists():
        if backup.exists():
            os.replace(backup, catalog)
            action = "restored_backup"
    if staging.exists():
        shutil.rmtree(staging)
        action = action or "removed_staging"
    if journal.exists():
        journal.unlink(missing_ok=True)
    return action


def _retag_actor(raw, map_id, old_tag, new_tag):
    pat = struct.pack("<II", int(map_id), int(old_tag))
    count = raw.count(pat)
    if count != 1:
        raise UpgradeError("actor_tag", "actor 里的关卡状态头不唯一：map=%s count=%d" % (map_id, count))
    return raw.replace(pat, struct.pack("<II", int(map_id), int(new_tag)))


def _cache_from_wire(old_cache, wire):
    if len(wire) < 4 or len(wire) >= 0x2000:
        raise UpgradeError("scene_extent", "scene.bin 长度不合法")
    header = bytes(old_cache[:14])
    if header != CACHE_HEADER:
        raise UpgradeError("cache_header", "cache.bin 头不是规范值")
    cache = bytearray(CACHE_SIZE)
    cache[:14] = header
    cache[14:14 + len(wire)] = wire
    struct.pack_into("<H", cache, 0x200E, len(wire))
    return bytes(cache)


def _patched_scene(folder, row):
    """场景内容也变了的图：旧内容与已核对的旧版一致时，打补丁得到 0.16.9 内容；否则返回 None。"""
    patch = row.get("scene_patch")
    path = folder / "scene.bin"
    if not isinstance(patch, dict) or not path.is_file():
        return None
    old = path.read_bytes()
    if _sha(old) != patch["old_sha256"]:
        return None
    out, pos = bytearray(), 0
    for start, end, text in patch["ops"]:
        out += old[pos:start] + bytes.fromhex(text)
        pos = end
    out += old[pos:]
    return bytes(out) if _sha(bytes(out)) == patch["new_sha256"] else None


def _patchable(catalog, mark, tags):
    """上次没能升级的图里，有没有现在能打补丁的（按磁盘内容判断，避免每次上线都重跑）。"""
    for item in mark.get("needs_regeneration") or []:
        row = tags["entries"].get(str(item.get("map_id"))) if isinstance(item, dict) else None
        if row and _patched_scene(Path(catalog) / row["scene"], row) is not None:
            return True
    return False


def _retag_scene(folder, entry, map_id, old_tag, new_tag, new_scene=None, patch=None):
    scene_path = folder / "scene.bin"
    cache_path = folder / "cache.bin"
    actor_path = folder / "actor.bin"
    prov_path = folder / "scene-provenance.json"
    for path in (scene_path, cache_path, actor_path, prov_path):
        if not path.is_file():
            raise UpgradeError("catalog_missing", "目录缺文件：%s" % path.name)
    scene = scene_path.read_bytes()
    if len(scene) < 4 or struct.unpack_from("<I", scene)[0] != old_tag:
        raise UpgradeError("scene_tag", "%s 的 scene tag 不是旧值 %s" % (entry.get("scene"), old_tag))
    if new_scene is None:
        new_scene = struct.pack("<I", new_tag) + scene[4:]
    cache = _cache_from_wire(cache_path.read_bytes(), new_scene)
    actor = _retag_actor(actor_path.read_bytes(), map_id, old_tag, new_tag)
    try:
        prov = json.loads(prov_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UpgradeError("provenance", "%s 的 scene-provenance 读不出来" % entry.get("scene")) from exc
    if not isinstance(prov, dict):
        raise UpgradeError("provenance", "%s 的 scene-provenance 不是对象" % entry.get("scene"))
    nv = prov.get("netversion_u16")
    if not isinstance(nv, list) or len(nv) != 6 or nv[0] != old_tag:
        raise UpgradeError("provenance", "%s 的 provenance netversion 不是旧 tag" % entry.get("scene"))
    nv[0] = new_tag
    prov["netversion_u16"] = nv
    if patch:
        prov["wire_variable_group_counts"] = {
            key: patch["wire_variable_group_counts"].get(key, 0)
            for key in prov["wire_variable_group_counts"]}
    artifacts = prov.get("artifacts")
    if isinstance(artifacts, dict):
        if patch and isinstance(artifacts.get("native"), dict):
            artifacts["native"].update(patch["native"])
        for kind, body in (("wire", new_scene), ("cache", cache)):
            item = artifacts.get(kind)
            if isinstance(item, dict):
                item["sha256"] = _sha(body)
                item["bytes"] = len(body)
    _atomic_write(scene_path, new_scene)
    _atomic_write(cache_path, cache)
    _atomic_write(actor_path, actor)
    _atomic_write(prov_path, _canon(prov))
    entry.update(scene_sha256=_sha(new_scene), cache_sha256=_sha(cache),
                 actor_sha256=_sha(actor), scene_provenance_sha256=_sha(_canon(prov)),
                 netversion_u16=list(nv))
    return {"scene": entry.get("scene"), "map_id": map_id, "old_tag": old_tag, "new_tag": new_tag}


def _variant_retag(folder, map_id, old_tag, new_tag):
    changed = {}
    base = folder / "variants"
    if not base.is_dir():
        return changed
    for child in sorted(base.iterdir()):
        actor = child / "actor.bin"
        if not actor.is_file():
            continue
        raw = _retag_actor(actor.read_bytes(), map_id, old_tag, new_tag)
        _atomic_write(actor, raw)
        changed[child.name] = _sha(raw)
    return changed


def _apply(staging, tags, now):
    manifest_path = staging / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UpgradeError("manifest", "manifest.json 读不出来") from exc
    entries = manifest.get("entries")
    if not isinstance(entries, dict):
        raise UpgradeError("manifest", "manifest.entries 形状不对")
    applied, already, needs, unresolved = [], [], [], []
    variants = manifest.get("variants") if isinstance(manifest.get("variants"), dict) else {}
    for key in sorted(entries, key=lambda value: int(value) if str(value).isdigit() else 0):
        entry = entries[key]
        if not isinstance(entry, dict):
            raise UpgradeError("manifest", "manifest entry 形状不对：%s" % key)
        row = tags["entries"].get(str(key))
        if row is None:
            unresolved.append({"map_id": str(key), "scene": entry.get("scene"), "reason": "tag_table_missing"})
            continue
        if entry.get("scene") != row["scene"]:
            raise UpgradeError("manifest", "map %s 的场景名 %r 与 tag 表 %r 不一致"
                               % (key, entry.get("scene"), row["scene"]))
        current = (entry.get("netversion_u16") or [None])[0]
        map_id = int(key)
        if current == row["new_tag"]:
            already.append(map_id)
            continue
        if current != row["old_tag"]:
            raise UpgradeError("manifest", "map %s 的当前 tag=%r，既不是旧值 %r 也不是新值 %r"
                               % (key, current, row["old_tag"], row["new_tag"]))
        folder = staging / str(entry.get("scene"))
        body = patch = None
        if row["body_changed"]:
            body, patch = _patched_scene(folder, row), row.get("scene_patch")
            if body is None:
                needs.append({"map_id": str(key), "scene": row["scene"], "reason": "scene_body_changed"})
                continue
        if not folder.is_dir():
            raise UpgradeError("catalog_missing", "缺场景目录：%s" % entry.get("scene"))
        item = _retag_scene(folder, entry, map_id, row["old_tag"], row["new_tag"], body, patch)
        applied.append(item)
        changed = _variant_retag(folder, map_id, row["old_tag"], row["new_tag"])
        for name, digest in changed.items():
            target = (variants.get(str(key)) or {}).get(name)
            if isinstance(target, dict):
                target["actor_sha256"] = digest
    manifest["variants"] = variants
    manifest["migration_0169"] = {
        "schema": SCHEMA,
        "status": "applied",
        "from_archive_build": 421629,
        "to_resource_tags": 431979,
        "applied_at_utc": now,
        "tag_table_sha256": tags.get("source_sha256"),
        "applied": applied,
        "already_applied": already,
        "needs_regeneration": needs,
        "unresolved": unresolved,
    }
    entries_sha = _sha(_canon(entries))
    variants_sha = _sha(_canon(variants))
    _atomic_write(manifest_path, _canon(manifest))
    return {"manifest": manifest, "entries_sha256": entries_sha,
            "variants": variants, "variants_sha256": variants_sha,
            "applied": applied, "already": already, "needs": needs, "unresolved": unresolved}


def migrate_catalog(catalog_dir, *, pins_path=None, dry_run=False, now=None):
    """迁移一个账号目录；返回报告。dry_run=True 只计算不发布、不写 registry。"""
    catalog, journal, staging, backup = _paths(catalog_dir)
    recovered = recover_incomplete(catalog)
    if not catalog.is_dir() or not (catalog / "manifest.json").is_file():
        raise UpgradeError("catalog_dir", "不是账号目录（缺 manifest.json）：%s" % catalog)
    tags = load_tags()
    now = now or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        manifest = json.loads((catalog / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UpgradeError("manifest", "manifest.json 读不出来") from exc
    mark = manifest.get("migration_0169")
    if isinstance(mark, dict) and mark.get("status") == "applied" and not _patchable(catalog, mark, tags):
        if mark.get("needs_regeneration"):
            return {"ok": True, "already_applied": True, "needs_regeneration": mark["needs_regeneration"],
                    "recovered": recovered, "catalog": str(catalog)}
        return {"ok": True, "already_applied": True, "recovered": recovered, "catalog": str(catalog)}

    if staging.exists():
        shutil.rmtree(staging)
    shutil.copytree(catalog, staging)
    try:
        result = _apply(staging, tags, now)
        if dry_run:
            return {"ok": True, "dry_run": True, "applied": result["applied"],
                    "needs_regeneration": result["needs"], "unresolved": result["unresolved"],
                    "catalog": str(catalog)}
        binding = result["manifest"].get("source_account_binding_hash")
        if not isinstance(binding, str) or len(binding) != 64:
            raise UpgradeError("manifest", "manifest 缺 source_account_binding_hash")
        doc = {"schema": SCHEMA, "account": catalog.name, "phase": "prepared",
               "pins_path": str(pins_path) if pins_path else None, "binding": binding,
               "entries_sha256": result["entries_sha256"], "variants": result["variants"],
               "started_at_utc": now}
        _write_journal(journal, doc)
        if backup.exists():
            shutil.rmtree(backup)
        os.replace(catalog, backup)
        try:
            os.replace(staging, catalog)
        except BaseException:
            os.replace(backup, catalog)
            raise
        doc["phase"] = "published"
        _write_journal(journal, doc)
        try:
            registry_updated = _update_registry(pins_path, binding,
                                                result["entries_sha256"], result["variants"])
        except BaseException:
            # 发布后 registry 失败：整目录回滚，保证旧版本仍可用。
            if catalog.exists():
                shutil.rmtree(catalog)
            os.replace(backup, catalog)
            journal.unlink(missing_ok=True)
            raise
        doc["phase"] = "done"
        _write_journal(journal, doc)
        journal.unlink(missing_ok=True)
        return {"ok": True, "already_applied": False, "recovered": recovered,
                "catalog": str(catalog), "backup": str(backup),
                "applied": result["applied"], "already": result["already"],
                "needs_regeneration": result["needs"], "unresolved": result["unresolved"],
                "entries_sha256": result["entries_sha256"],
                "variants_sha256": result["variants_sha256"],
                "registry_updated": registry_updated,
                "home_retagged": any(item["map_id"] == 3526133726 for item in result["applied"])}
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise


def ensure_catalog(manifest_path, *, pins_path):
    """上线前自动迁移一个账号目录；绝不抛错，失败时旧目录保持原样。返回状态字符串。"""
    catalog = Path(manifest_path).parent
    _, journal, _, backup = _paths(catalog)
    try:
        if not journal.exists():
            doc = json.loads((catalog / "manifest.json").read_text(encoding="utf-8"))
            if doc.get("apk_build") != 421629:
                return "not_0168_catalog"
            mark = doc.get("migration_0169") or {}
            if mark.get("status") == "applied" and not _patchable(catalog, mark, load_tags()):
                return "already_applied"
        report = migrate_catalog(catalog, pins_path=pins_path)
        if report.get("already_applied"):
            return "already_applied"
        if not report.get("registry_updated"):
            # 没有这个号的校验登记，新目录会被拒绝：退回旧目录。
            shutil.rmtree(catalog)
            os.replace(backup, catalog)
            return "registry_missing"
        shutil.rmtree(backup, ignore_errors=True)   # 里面有账号外观数据，不留副本
        return "applied"
    except Exception as exc:
        return "failed:" + str(getattr(exc, "code", type(exc).__name__))


def migrate_all(catalog_root, *, pins_path=None, dry_run=False, now=None):
    root = Path(catalog_root)
    reports = []
    if not root.is_dir():
        return reports
    for child in sorted(root.iterdir()):
        if child.is_dir() and not child.name.startswith(".") and (child / "manifest.json").is_file():
            reports.append(migrate_catalog(child, pins_path=pins_path, dry_run=dry_run, now=now))
    return reports


def main(argv=None):
    parser = argparse.ArgumentParser(description="迁移本机 0.16.8 地图目录到 0.16.9 tag")
    parser.add_argument("catalog", help="账号目录，或包含多个账号目录的根目录")
    parser.add_argument("--pins", default=None, help="catalog_account_pins.json 路径")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    path = Path(args.catalog)
    if (path / "manifest.json").is_file():
        reports = [migrate_catalog(path, pins_path=args.pins, dry_run=args.dry_run)]
    else:
        reports = migrate_all(path, pins_path=args.pins, dry_run=args.dry_run)
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
