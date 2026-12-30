"""T235: synthetic source, real v32c validators, 115 actual placement policies.

No distributable server ZIP is required. Only the synthetic input digests and
the two template-specific 0169 byte-deltas are fixture-local. No verifier,
catalogue function, publication step or 0171 pin is mocked in the roundtrip.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path[:0] = [str(APP / "escort-v31-server"), str(APP), str(APP / "bot")]
from xg_gamedata import actor, bootstrap as b, catalog, catalog_io, catalog_state
from xg_gamedata import upgrade0169 as old, upgrade0171 as new
from qfsky.join0167_profile import NATIVE_SHA256, account_binding
from qfsky.long0167.codec.scene_wire import inspect_scene_wire
from qfsky.map_long0167 import asset_catalog_v32c as policy

UID = "01234567-1234-4000-8000-000000000235"
G = APP / "xg_gamedata"
sha, canon = b._sha, b._canon


def put(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(value if isinstance(value, bytes) else canon(value))


def scene(tag, groups):
    # Zero-valued canonical scene with the real finite-group cardinalities.
    m, f, r = (groups[k] for k in ("move_rails", "floaty", "rotations"))
    buf = bytearray(4134 + 9*m + 8*f + 2*r + bool(f))
    struct.pack_into("<I", buf, 0, tag)
    buf[4] = m << 3
    pos = 5 + 9*m
    if f:
        buf[pos] = f
        buf[pos + 1 + 8*f] = r
    else:
        struct.pack_into("<H", buf, pos, r << 5)
    return bytes(buf)


def fixture(template):
    folder = template / b.BASE / "__XG_ACCOUNT_ID__"
    source = (APP.parent / "tests/fixtures/actor_0168_candle.bin").read_bytes()
    counts = actor.inspect_bytes(source, NATIVE_SHA256)["counts"]
    evidence = b._load(G / "scene_evidence.json")
    target = b._load(G / "scene_evidence_433999.json")["scenes"]
    placements = b._load(G / "spawn_pack_0168.json")
    entries, variants = {}, {}
    tags = old.load_tags()
    for key, row in tags["entries"].items():
        name, tag, mid = row["scene"], row["old_tag"], int(key)
        p = placements["placements"][name]
        info = evidence["scenes"][name]
        wire = scene(tag, info["finite_group_counts"])
        cache = catalog._cache_from_wire(wire)
        obs = inspect_scene_wire(wire, verified_profile_sha256=NATIVE_SHA256)
        if row["body_changed"]:
            target_wire = scene(row["new_tag"], target[name]["finite_group_counts"])
            row["scene_patch"].update(old_sha256=sha(wire), new_sha256=sha(target_wire),
                                      ops=[[0, len(wire), target_wire.hex()]])
        proof = dict(schema="sky-catalog-partial-scene-inputs-v32", scene=name, map_id=mid,
            phase="finite_initializers_only_before_first_event_update",
            native_sha256=NATIVE_SHA256, netversion_u16=info["netversion_u16"],
            resource_revision=evidence["resource_revision"], canonical_roundtrip=True,
            complete_scene_initialization=False, loaded_scene_snapshot=False,
            full_connection_ready=False, capture_generated=False, transport_used=False,
            missing_scene_inputs=["synthetic fixture"], wire_variable_group_counts=dict(obs._counts),
            finite_groups={"groups": {k: {"count": n, "member_serialized_indices_unordered": list(range(n))}
                                      for k, n in info["finite_group_counts"].items()}},
            artifacts={k: {"sha256": sha(v), "bytes": len(v)} for k, v in
                       (("wire", wire), ("cache", cache), ("native", bytes(25536)))},
            provenance=dict(native_sha256=NATIVE_SHA256, apk_build=421629,
                apk_archive_directory_sha256=evidence["apk_archive_directory_sha256"],
                scene_member=info["member"], scene_member_sha256=info["member_sha256"],
                runtime_capture=False, native_record_comparison=False))
        body, _ = actor.project(source, mid, p["wire_position"], tag, NATIVE_SHA256)
        entries[key] = dict(scene=name, level_id=mid, label=name, netversion_u16=info["netversion_u16"],
            resource_revision=proof["resource_revision"], scene_sha256=sha(wire),
            cache_sha256=sha(cache), placement_sha256=sha(canon(p)),
            actor_sha256=sha(body), scene_provenance_sha256=sha(canon(proof)))
        for filename, data in (("scene.bin", wire), ("cache.bin", cache), ("actor.bin", body),
                               ("scene-provenance.json", proof), ("placement.json", p)):
            put(folder / name / filename, data)
        for variant, place in placements["variants"].get(name, {}).items():
            sub = folder / name / "variants" / variant
            raw, _ = actor.project(source, mid, place["wire_position"], tag, NATIVE_SHA256)
            put(sub / "placement.json", place)
            put(sub / "actor.bin", raw)
            variants.setdefault(key, {})[variant] = dict(policy.EXPECTED_VARIANTS[key][variant],
                                                        actor_sha256=sha(raw))
    source_wire = (folder / "CandleSpace/scene.bin").read_bytes()
    parts = {"actor.bin": source, "scene.bin": source_wire, "cache.bin": catalog._cache_from_wire(source_wire)}
    record = {"account_binding": {"value": b._PLACEHOLDER}, "fixture": True}
    recdir = template / b.CAPTURES / b._DIR
    for filename, part in parts.items():
        put(recdir / filename, part)
    put(recdir / "record.json", record)
    meta = dict(source_kind=b.KIND, android_default_identity=True, variable_group_counts=counts)
    put(folder / "source-metadata.json", meta)
    manifest = dict(schema=policy.MANIFEST_SCHEMA, kind=policy.KIND, classification=policy.KIND,
        enabled=True, deadline_utc="2099-01-01T00:00:00Z", apk_build=421629, native_sha256=NATIVE_SHA256,
        source_kind=b.KIND, android_default_identity=True, source_account_binding_hash=b._PLACEHOLDER,
        source_capture_record_sha256=sha(canon(record)), source_metadata_sha256=sha(canon(meta)),
        source_actor_sha256=sha(source), complete_scene_initialization=False, loaded_scene_snapshot=False,
        full_connection_ready=False, capture_generated=False, trial_validated=False,
        entries=entries, variants=variants)
    put(folder / "manifest.json", manifest)
    put(template / b.PINS, {b._PLACEHOLDER: new._pin(manifest)})
    put(template / b.PROFILES, dict(apk_build=421629, resource_revision="V76318",
        maps={b.HOME: {"scene": "CandleSpace"}}, dictionary_path=b.DICTIONARY.as_posix()))
    put(template / b.SOURCES, {b._UID: dict(record_dir=b._DIR, netversion_u16=list(b._NV))})
    put(template / "bootstrap/package.json", dict(schema=1, package_id=b.PACKAGE,
        apk_build=421629, source_kind=b.KIND, contains_real_account_info=False, contains_capture_evidence=False))
    put(template / "bootstrap/rebind.json", {"fixture": True})
    put(template / b.DICTIONARY, b"fixture")
    for name in b._NAMES:
        put(template / b._TEMPLATE_GAME / "names" / name.name, {"fixture": name.name})
    return tags, dict(_ACTOR=sha(source), _META=sha(canon(meta)), _RECORD=sha(canon(record)),
                      _PLAN=sha(canon({"fixture": True})), _SOURCE_HASHES={k: sha(v) for k, v in parts.items()})


class Catalog0171(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name)
        cls.template = cls.base / "template"
        tags, pins = fixture(cls.template)
        cls.enterClassContext(patch.multiple(b, **pins))
        cls.enterClassContext(patch.object(old, "load_tags", return_value=tags))
        # A second, independent pre-existing 0169 account tree for negative tests.
        cls.src = cls.base / "previous"
        shutil.copytree(cls.template / b.BASE / "__XG_ACCOUNT_ID__", cls.src)
        path = cls.src / "manifest.json"
        manifest = b._load(path)
        manifest["source_account_binding_hash"] = account_binding(UID)
        put(path, manifest)
        cls.reg = cls.base / "pins.json"
        put(cls.reg, {account_binding(UID): new._pin(manifest)})
        if old.ensure_catalog(path, pins_path=cls.reg) != "applied":
            raise AssertionError("0169 fixture")
        oldmark = b._load(path)["migration_0169"]
        if oldmark["unresolved"] or oldmark["needs_regeneration"]:
            raise AssertionError(oldmark)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.cat = self.data / "old"
        self.pins = self.data / "pins.json"
        shutil.copytree(self.src, self.cat)
        shutil.copyfile(self.reg, self.pins)

    def test_bootstrap_runtime_roundtrip(self):
        result = b.ensure(self.data, "alpha", UID, {b.PACKAGE: self.template})
        self.assertEqual(result, {"ok": True, "state": "bound", "maps": 115, "variants": 3})
        path = self.data / b.BASE / "alpha/manifest.json"
        m = b._load(path)
        self.assertEqual(m["apk_build"], 421629)
        self.assertEqual(m["entries"][b.HOME]["netversion_u16"], [32702, 49307, 23536, 0, 0, 25536])
        self.assertTrue(new.current(m))
        self.assertTrue(all((self.data / name).is_file() for name in b._NAMES))
        self.assertFalse((self.data / b._TEMPLATE_GAME).exists())
        with patch.dict(os.environ, {"XG_DATA_DIR": str(self.data)}):
            req = dict(data=str(self.data), account="alpha", uuid=UID, build=433999)
            self.assertEqual(catalog_state._verify_request(req), {"maps": 115, "variants": 3})
            with self.assertRaisesRegex(ValueError, "catalog_current_build_required"):
                catalog_state._verify_request(dict(req, build=421629))
            put(self.data / b.SOURCES, {})
            with self.assertRaisesRegex(ValueError, "catalog_starter_source_changed"):
                catalog_state._verify_request(req)

    def test_account_idempotent(self):
        res = new.migrate_account(self.cat, pins_path=self.pins)
        self.assertEqual(len(res["applied"]), 15)
        before = b._load(self.src / "manifest.json")
        path = self.cat / "manifest.json"
        raw, pin = path.read_bytes(), self.pins.read_bytes()
        m = b._json(raw)
        self.assertEqual(m["variants"], before["variants"])
        self.assertEqual(sum(v == before["entries"][k] for k, v in m["entries"].items()), 100)
        self.assertEqual(b._load(self.pins)[account_binding(UID)], new._pin(m))
        self.assertEqual(new.ensure_catalog(path, pins_path=self.pins), "already_applied")
        self.assertEqual((path.read_bytes(), self.pins.read_bytes()), (raw, pin))
        put(self.cat / "CandleSpace/actor.bin", b"x")
        self.assertEqual(new.ensure_catalog(path, pins_path=self.pins), "failed:placement_actor_pin")

    def test_missing_or_changed_fails_closed(self):
        before = self.pins.read_bytes()
        path = self.cat / "manifest.json"
        put(self.pins, {})
        self.assertEqual(new.ensure_catalog(path, pins_path=self.pins), "failed:registry_pin")
        put(self.pins, before)
        actor_path = self.cat / "CandleSpace/actor.bin"
        original = actor_path.read_bytes()
        actor_path.unlink()
        self.assertEqual(new.ensure_catalog(path, pins_path=self.pins), "failed:bootstrap_file_missing")
        put(actor_path, original)
        put(self.cat / "Rain/cache.bin", b"x")
        self.assertEqual(new.ensure_catalog(path, pins_path=self.pins), "failed:scene_cache_pin")
        self.assertEqual(self.pins.read_bytes(), before)
        self.assertEqual(path.read_bytes(), (self.src / "manifest.json").read_bytes())

    def test_registry_failure_rolls_back_and_retries(self):
        write = catalog_io._write

        def fail(path, raw, **kw):
            if path == self.pins:
                raise OSError("fixture registry failure")
            return write(path, raw, **kw)

        with patch.object(catalog_io, "_write", side_effect=fail):
            with self.assertRaisesRegex(OSError, "fixture registry failure"):
                new.migrate_account(self.cat, pins_path=self.pins)
        self.assertEqual(self.pins.read_bytes(), self.reg.read_bytes())
        self.assertEqual((self.cat / "manifest.json").read_bytes(), (self.src / "manifest.json").read_bytes())
        self.assertFalse(any(p.exists() for p in new._paths(self.cat)[1:]))
        self.assertEqual(new.ensure_catalog(self.cat / "manifest.json", pins_path=self.pins), "applied")

    def test_interrupted_rename_and_stale_marker(self):
        cat, journal, stage, backup = new._paths(self.cat)
        raw = (self.cat / "manifest.json").read_bytes()
        put(journal, dict(schema=new.CATALOG_SCHEMA, phase="prepared", account=cat.name,
                          pins_before=sha(self.pins.read_bytes()), pins_after="1"*64,
                          before=sha(raw), after="2"*64))
        stage.mkdir()
        os.replace(cat, backup)
        self.assertEqual(new.recover_incomplete(cat, pins_path=self.pins), "restored_backup")
        self.assertEqual((cat / "manifest.json").read_bytes(), raw)
        self.assertFalse(any(p.exists() for p in (journal, stage, backup)))
        manifest = b._json(raw)
        manifest["migration_0171"] = {"status": "applied"}
        put(cat / "manifest.json", manifest)
        self.assertEqual(new.ensure_catalog(cat / "manifest.json", pins_path=self.pins), "failed:migration_marker")
        self.assertEqual(self.pins.read_bytes(), self.reg.read_bytes())

    def test_app_only_import_finds_registry(self):
        # A launcher may have imported qfsky before adding the escort overlay.
        import qfsky
        import qfsky.map_long0167 as maps
        registry = "qfsky.map_long0167.catalog_account_pins"
        with patch.object(sys, "path", [str(APP), *[p for p in sys.path if "escort-v31-server" not in p]]), \
                patch.object(qfsky, "__path__", [str(APP / "qfsky")]), \
                patch.object(maps, "__path__", [str(APP / "qfsky/map_long0167")]), \
                patch.dict(sys.modules):
            sys.modules.pop(registry, None)
            raw, rows = new._read_registry(self.pins)
            self.assertIn(account_binding(UID), rows)
            self.assertEqual(raw, self.reg.read_bytes())
