"""T114 installation and device wiring: no external servers or actual emulator."""
import errno
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
for directory in (ROOT, APP, APP / "launcher", APP / "bot"):
    sys.path.insert(0, str(directory))

import desktop
import install_support


def windows_error(code):
    exc = OSError("fixture")
    exc.winerror = code
    return exc


class InstallationTests(unittest.TestCase):
    def test_os_diagnostics_match_cause_and_have_action(self):
        cases = [
            (windows_error(225), "", "security_blocked", "保护历史记录"),
            (windows_error(206), "", "path_too_long", "短路径"),
            (windows_error(112), "", "disk_full", "空间"),
            (windows_error(1455), "", "memory_low", "虚拟内存"),
            (windows_error(193), "", "runtime_arch", "64 位 Windows 10/11"),
            (windows_error(126), "webview", "webview2_unavailable", "Evergreen"),
            (PermissionError(errno.EACCES, "local"), "data", "data_write_denied", "%LOCALAPPDATA%"),
            (FileNotFoundError(), "", "runtime_missing", "重新解压"),
        ]
        for error, stage, expected, hint in cases:
            with self.subTest(expected):
                result = install_support.problem(error, stage=stage)
                self.assertEqual(result["code"], expected)
                self.assertIn(hint, result["message"])
                self.assertNotIn("fixture", result["message"])

    def test_low_disk_advisory(self):
        with mock.patch.object(install_support.shutil, "disk_usage", return_value=SimpleNamespace(free=128)):
            self.assertTrue(any("空间" in warning for warning in install_support.wizard_warnings(ROOT, ROOT)))

    def test_native_startup_retry_occurs_after_failed_attempt_finished(self):
        with mock.patch.object(desktop, "_run_desktop", side_effect=[(1, "先修复"), (0, False)]) as attempt, \
             mock.patch.object(desktop, "_retry_message", return_value=True) as retry, \
             mock.patch.object(sys, "argv", ["desktop.py", "--data-dir", str(ROOT / "中文 用户")]):
            self.assertEqual(desktop.main(), 0)
        self.assertEqual(attempt.call_count, 2)
        self.assertEqual(attempt.call_args.args[2], ROOT / "中文 用户")
        retry.assert_called_once_with("先修复")

    def test_bundled_backend_paths_with_chinese_and_space(self):
        root = ROOT / "中文 客户端"
        data = ROOT / "另一个 中文 用户"
        fake_proc = SimpleNamespace(pid=123, poll=lambda: None)
        with mock.patch.object(Path, "is_file", return_value=True), mock.patch.object(Path, "mkdir"), \
             mock.patch.object(Path, "read_text", return_value='{"pid":123,"port":55555}'), \
             mock.patch("builtins.open", mock.mock_open()), mock.patch.object(desktop, "_cleanup_stale_backends"), \
             mock.patch.object(desktop, "_assign_kill_on_close_job"), mock.patch.object(desktop, "_lifecycle_log"), \
             mock.patch.object(desktop.subprocess, "Popen", return_value=fake_proc) as spawn:
            desktop.Backend(root, data).start()
        argv, = spawn.call_args.args
        self.assertEqual(Path(argv[0]), root / "runtime/python/python.exe")
        self.assertEqual(Path(argv[2]), root / "app/bot/control_api.py")
        self.assertEqual(spawn.call_args.kwargs["env"]["XG_NODE"], str(root / "runtime/node/node.exe"))
        self.assertEqual(spawn.call_args.kwargs["env"]["XG_DATA_DIR"], str(data))


    @unittest.skipUnless((ROOT / "runtime/node/node.exe").is_file(), "portable Node absent")
    def test_wizard_retry_offline_frontend(self):
        result = subprocess.run([str(ROOT / "runtime/node/node.exe"),
                                 str(ROOT / "tests/wizard_retry114_scenarios.cjs")], cwd=ROOT,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
