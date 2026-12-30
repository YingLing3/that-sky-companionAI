"""Small offline starter fixtures: exercise the real file selection, journal and rollback."""
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path[:0] = [str(APP), str(APP / "bot"), str(APP / "launcher")]

import starter_setup
from xg_gamedata import bootstrap as b, catalog_state, upgrade0169, upgrade0171

NAMES = ("catalog.json", "destination-records-v25.json", "emotes.json",
         "gift_names.json", "outfit_names_zh.json", "scene_names.json")
TABLES = b.GAME / "names"
MEMBERS = b._TEMPLATE_GAME / "names"
ACCOUNT = ("private-test-account", "a" * 32)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value if isinstance(value, bytes) else b._canon(value))


class StarterFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.data = root / "data"
        self.template = root / b.PACKAGE
        self.names = root / "data-names"
        self.packs = {b.PACKAGE: self.template, "data-names": self.names}
        for name in NAMES:
            write(self.template / MEMBERS / name, {"from": "template", "name": name})
        for name in NAMES[2:]:
            write(self.names / MEMBERS / name, {"from": "names", "name": name})
        write(self.template / b.DICTIONARY, b"dictionary")
        self.make_template()

    def make_template(self):
        # Pin only these synthetic bytes. The optional bundle test uses the real
        # pins, upgrade and verifier without mocks.
        template = self.template
        write(template / "bootstrap/package.json", dict(schema=1, package_id=b.PACKAGE,
              apk_build=421629, source_kind=b.KIND, contains_real_account_info=False,
              contains_capture_evidence=False))
        write(template / "bootstrap/rebind.json", {})
        folder = template / b.BASE / "__XG_ACCOUNT_ID__"
        record = template / b.CAPTURES / b._DIR
        raw = b._canon({"account_binding": {"value": b._PLACEHOLDER}})
        write(record / "record.json", raw)
        hashes = {}
        for name in ("actor.bin", "cache.bin", "scene.bin"):
            write(record / name, name.encode())
            hashes[name] = b._sha(name.encode())
        empty = b._sha(b._canon({}))
        self.enterContext(patch.multiple(b, _SOURCE_HASHES=hashes, _ACTOR=hashes["actor.bin"],
                                         _META=empty, _PLAN=empty, _RECORD=b._sha(raw)))
        write(folder / "source-metadata.json", {})
        entries = {str(i): {} for i in range(115)}
        pin = dict(entries_sha256=b._sha(b._canon(entries)), variants={"1": [{}, {}, {}]},
                   source_actor_sha256=b._ACTOR, source_metadata_sha256=b._META)
        write(folder / "manifest.json", dict(pin, source_kind=b.KIND, android_default_identity=True,
              source_account_binding_hash=b._PLACEHOLDER, source_capture_record_sha256=b._sha(raw),
              entries=entries, migration_0169={"needs_regeneration": False, "unresolved": []}))
        write(template / b.PINS, {b._PLACEHOLDER: pin})
        write(template / b.SOURCES, {b._UID: {"record_dir": b._DIR, "netversion_u16": list(b._NV)}})
        write(template / b.PROFILES, dict(apk_build=421629, resource_revision="V76318", maps={b.HOME: {}},
                                          dictionary_path=b.DICTIONARY.as_posix()))
        # This name-table fixture contains no scenes. Keep the same seam for
        # both migration stages; test_t235_catalog exercises the real chain.
        self.enterContext(patch.object(upgrade0171, "verify_template", return_value=None))
        self.enterContext(patch.object(upgrade0171, "ensure_catalog", return_value="applied"))
        self.enterContext(patch.object(upgrade0171, "current", return_value=True))
        self.enterContext(patch.object(upgrade0169, "ensure_catalog", return_value="applied"))
        self.enterContext(patch.object(catalog_state, "_runtime_check", return_value={"maps": 115, "variants": 3}))

    def install(self):
        def prepare():
            write(self.data / b._INDEX, b"new-index")
            return self.packs
        return b.migrate_all(self.data, [ACCOUNT], prepare=prepare)

    def check_tables(self, from_names):
        self.assertEqual({p.name for p in (self.data / TABLES).iterdir()}, set(NAMES))
        for name in NAMES:
            src = self.names if name in from_names else self.template
            self.assertEqual((self.data / TABLES / name).read_bytes(), (src / MEMBERS / name).read_bytes())
        self.assertTrue(b.ready_for_pack(self.data, *ACCOUNT, b.pack_generation(self.data)))

    def test_four_names(self):
        self.assertTrue(self.install()["ok"])
        self.check_tables(NAMES[2:])

    def test_six_names_override_template(self):
        for name in NAMES[:2]:
            write(self.names / MEMBERS / name, {"from": "names", "name": name})
        self.assertTrue(self.install()["ok"])
        self.check_tables(NAMES)

    def test_split_is_per_file_not_per_release(self):
        write(self.names / MEMBERS / NAMES[0], {"from": "names"})
        (self.template / MEMBERS / NAMES[0]).unlink()
        (self.names / MEMBERS / NAMES[-1]).unlink()
        self.assertTrue(self.install()["ok"])
        self.check_tables((NAMES[0], *NAMES[2:-1]))

    def test_existing_directory_is_not_retired_as_a_table(self):
        unexpected = self.data / TABLES / NAMES[0] / "keep"
        write(unexpected, b"unrelated")
        with self.assertRaisesRegex(b.BootstrapError, "bootstrap_path"):
            self.install()
        self.assertEqual(unexpected.read_bytes(), b"unrelated")
        self.assertFalse((self.data / b._INDEX).exists())

    def test_missing_not_masked_by_old_data_then_retry(self):
        old = {b._INDEX: b"old-index", b.BASE / ACCOUNT[0] / "manifest.json": b"old-catalog",
               b.PROFILES: b'{"maps":{}}', b.SOURCES: b'{}', b.PINS: b'{}', TABLES / NAMES[0]: b"old-table"}
        for rel, raw in old.items():
            write(self.data / rel, raw)
        missing = self.template / MEMBERS / NAMES[0]
        saved = missing.read_bytes()
        missing.unlink()
        log = self.data / "logs/starter-missing.log"
        write(log, b"x" * 4096)
        for _ in range(2):
            with self.assertRaisesRegex(b.BootstrapError, "^bootstrap_file_missing$"):
                self.install()
            for rel, raw in old.items():
                self.assertEqual((self.data / rel).read_bytes(), raw)
            self.assertFalse((self.data / b.MIGRATION / "pending.json").exists())
            self.assertEqual(log.read_bytes(), b"bootstrap_file_missing game/0.16.8-421629/names/catalog.json\n")
        write(missing, saved)
        self.assertTrue(self.install()["ok"])
        self.check_tables(NAMES[2:])

    def test_interrupted_table_publish_restores_previous_files(self):
        write(self.data / TABLES / NAMES[0], b"previous")
        replace = b._replace

        def interrupt(src, dst, **kwargs):
            if dst == self.data / TABLES / NAMES[2]:
                raise OSError("publish failed")
            return replace(src, dst, **kwargs)

        with patch.object(b, "_replace", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "publish failed"):
                self.install()
        self.assertEqual((self.data / TABLES / NAMES[0]).read_bytes(), b"previous")
        self.assertFalse((self.data / TABLES / NAMES[1]).exists())
        self.assertFalse((self.data / b._INDEX).exists())
        self.assertFalse((self.data / b.BASE / ACCOUNT[0]).exists())
        self.assertTrue(self.install()["ok"])
        self.check_tables(NAMES[2:])

    def test_missing_support_file_and_log_write_failure(self):
        (self.template / b.DICTIONARY).unlink()
        with self.assertRaisesRegex(b.BootstrapError, "bootstrap_file_missing"):
            self.install()
        log = self.data / "logs/starter-missing.log"
        self.assertEqual(log.read_text("ascii"), "bootstrap_file_missing " + b.DICTIONARY.as_posix() + "\n")
        log.unlink()
        log.mkdir()
        with self.assertRaisesRegex(b.BootstrapError, "bootstrap_file_missing"):
            self.install()

    def test_worker_message_contains_no_identity_path_or_exception(self):
        error = b.BootstrapError("bootstrap_file_missing")
        error.args = ("test-token " + str(self.data),)
        with patch.object(starter_setup, "_task", {"account": ACCOUNT[0]}), \
                patch.object(b, "migrate_all", side_effect=error):
            starter_setup._run(ACCOUNT, (ACCOUNT,), "test-token", threading.Event())
            state = starter_setup.state()
        self.assertEqual(state["code"], "bootstrap_file_missing")
        self.assertIn("缺少", state["message"])
        self.assertNotIn(state["code"], state["message"])
        for value in (*ACCOUNT, str(self.data), "test-token"):
            self.assertNotIn(value, str(state))


if __name__ == "__main__":
    unittest.main()
