"""terrainfix.22：长连接的延迟导入及录制 NetVersion 解析（离线）。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from qfsky import connection0167, map_long0167, version_profile as version  # noqa: E402
from qfsky.join0167_profile import account_binding  # noqa: E402
from qfsky.map_long0167.load_current_capture import expected_netversion_for_capture  # noqa: E402


class HomeNetVersionTests(unittest.TestCase):
    def test_current_build_candidates_prefer_current_profile(self):
        build = 421629
        candidates = version.home_netversion_candidates(build)
        tags = version.home_resource_tags(build)
        self.assertEqual(candidates[0], version.home_netversion(build))
        self.assertEqual(tags[0], version.home_resource_tag(build))
        for other in version.PROFILES:
            if other != build:
                with self.subTest(build=other):
                    profile = version.profile_for_build(other)
                    self.assertIn(profile.get("archive_home_netversion", version.home_netversion(other)), candidates)
                    self.assertIn(version.home_resource_tag(other), tags)

    def test_unknown_build(self):
        for lookup in (version.home_netversion_candidates, version.home_resource_tags):
            with self.subTest(lookup=lookup.__name__):
                with self.assertRaisesRegex(ValueError, "^unsupported_home_build$"):
                    lookup(-1)
        self.assertFalse(version.is_known_home_netversion(version.home_netversion(), -1))

    def test_known_netversion_shape_and_values(self):
        value = version.home_netversion()
        self.assertTrue(version.is_known_home_netversion(value))
        self.assertTrue(version.is_known_home_netversion(list(value)))
        self.assertFalse(version.is_known_home_netversion((0,) * 6))
        for invalid in (None, str(value), bytes(6), dict(enumerate(value)), iter(value)):
            with self.subTest(type=type(invalid).__name__):
                self.assertFalse(version.is_known_home_netversion(invalid))


class CaptureNetVersionTests(unittest.TestCase):
    RECORD_DIR = "capture_22"
    UUID = "10000000-0000-4000-8000-000000000022"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.record_dir = self.root / self.RECORD_DIR
        self.record_dir.mkdir()
        (self.record_dir / "capture_evidence.json").write_text("{}", encoding="utf-8")
        self.current = version.home_netversion(version.ARCHIVE_BUILD)
        self.legacy = version.home_netversion(version.LEGACY_BUILD)
        self.record = {
            "schema": 1,
            "kind": "sky-current-scene-actor-pair",
            "apk_build": version.ARCHIVE_BUILD,
            "scene": version.HOME_SCENE,
            "level_id": version.HOME_LEVEL_ID,
            "netversion_u16": list(self.current),
            "account_binding": {"value": account_binding(self.UUID)},
        }

    def _write_record(self, **changes):
        self.record.update(changes)
        (self.record_dir / "record.json").write_text(
            json.dumps(self.record), encoding="utf-8"
        )

    def _resolve(self, expected=None, record_dir=RECORD_DIR):
        return expected_netversion_for_capture(
            self.root,
            record_dir,
            expected_netversion=self.current if expected is None else expected,
            expected_scene=self.record["scene"],
            expected_level_id=self.record["level_id"],
            apk_build=version.ARCHIVE_BUILD,
            expected_account_binding=account_binding(self.UUID),
        )

    def test_matching_record_uses_its_value(self):
        self._write_record()
        actual = self._resolve(list(self.current))
        self.assertIsInstance(actual, tuple)
        self.assertEqual(actual, self.current)

    def test_home_accepts_a_known_legacy_stamp(self):
        self._write_record(netversion_u16=list(self.legacy))
        self.assertEqual(self._resolve(), self.legacy)

    def test_home_rejects_an_unknown_stamp(self):
        self._write_record(netversion_u16=[0] * 6)
        with self.assertRaisesRegex(ValueError, "^stored_capture_scene_or_version_mismatch$"):
            self._resolve()

    def test_non_home_does_not_relax_the_version_check(self):
        self._write_record(scene="OtherScene", level_id=1, netversion_u16=list(self.legacy))
        with self.assertRaisesRegex(ValueError, "^stored_capture_scene_or_version_mismatch$"):
            self._resolve()

    def test_wrong_apk_build_is_rejected(self):
        self._write_record(apk_build=version.LEGACY_BUILD)
        with self.assertRaisesRegex(ValueError, "^stored_capture_current_native_required$"):
            self._resolve()

    def test_illegal_record_dir_is_rejected_before_reading(self):
        self._write_record()
        self.record_dir.rename(self.root / "capture.with-dot")
        for record_dir in ("capture.with-dot", "capture/22", "../capture_22"):
            with self.subTest(record_dir=record_dir):
                with self.assertRaisesRegex(ValueError, "^stored_capture_private_location$"):
                    self._resolve(record_dir=record_dir)

    def test_prepare_current_long_imports_resolver_and_forwards_record_value(self):
        self._write_record(netversion_u16=list(self.legacy))
        account = {"user_uuid": self.UUID}
        map_id = version.HOME_LEVEL_ID
        config = {"maps": {str(map_id): {
            "scene": version.HOME_SCENE,
            "current_capture": {
                "record_dir": self.RECORD_DIR,
                "netversion_u16": list(self.current),
            },
        }}}
        loaded = SimpleNamespace(profile=object(), inputs=object())
        with (
            patch.object(connection0167, "_validate_account"),
            patch.object(connection0167.current_join, "config",
                         return_value=(config, self.root, version.profile_for_build(version.ARCHIVE_BUILD)["resource_revision"])),
            patch.object(connection0167, "_dictionary", return_value=object()),
            patch.object(connection0167.fp, "device"),
            patch.object(map_long0167, "prepare_current_capture", return_value=loaded) as load,
        ):
            result = connection0167.prepare_current_long(account, map_id=map_id)
        load.assert_called_once_with(
            self.root, self.RECORD_DIR,
            expected_account_uuid=self.UUID,
            expected_scene=version.HOME_SCENE,
            expected_resource_revision=version.profile_for_build(version.ARCHIVE_BUILD)["resource_revision"],
            expected_level_id=map_id,
            expected_netversion=self.legacy,
            apk_build=version.ARCHIVE_BUILD,
        )
        self.assertIs(result.current_inputs, loaded.inputs)


if __name__ == "__main__":
    unittest.main()
