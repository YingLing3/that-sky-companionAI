# -*- coding: utf-8 -*-
"""T125：0.16.9 登录链路离线回归（全部假值，不联网、不读真实密钥）。

覆盖：
  * 旧缓存（无构建号 / 构建号不符）自动作废并重新向登录服务取；
  * 网关 418 → 作废缓存、重取一次、只重试一次；
  * 服务仍下发被拒的同一密钥 → 明确中文错误，不循环；
  * 密钥不出现在异常/日志/UI 状态里；
  * 登录版本串、UA、MPay gv/gvn 与出站换值。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import struct
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

FAKE_OLD = "fake-old-key-012345"
FAKE_NEW = "fake-new-key-012345"


def _workdir(tag):
    import tempfile; base = Path(tempfile.gettempdir()) / "t125-test-tmp"
    path = base / ("%s-%s" % (tag, uuid.uuid4().hex[:10]))
    path.mkdir(parents=True, exist_ok=True)
    return path


class _Response:
    def __init__(self, status, body=b"{}"):
        self.status_code = status
        self.ok = 200 <= status < 300
        self.content = body
        self.headers = {}


class _Session:
    """记录每次出站请求的假 Session。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, data=None, headers=None, timeout=None):
        self.calls.append(dict(headers or {}))
        if not self.responses:
            raise AssertionError("unexpected extra request")
        return self.responses.pop(0)

    def close(self):
        pass


class BuildKeyCacheTests(unittest.TestCase):
    def setUp(self):
        self.data = _workdir("build-key")
        self.addCleanup(shutil.rmtree, self.data, True)
        self.env = patch.dict(os.environ, {"XG_DATA_DIR": str(self.data)}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("SKY_BUILD_ACCESS_KEY_NETEASE", None)
        self.cache = self.data / "runtime/private/build_access_key.cache.json"
        self.cache.parent.mkdir(parents=True, exist_ok=True)

    def _write_cache(self, **doc):
        self.cache.write_text(json.dumps(doc), encoding="utf-8")

    def test_legacy_cache_without_build_is_stale_and_refetched(self):
        from qfsky import build_key
        self._write_cache(key=FAKE_OLD, fetched_at=1)
        with patch.object(build_key, "fetch_from_service",
                          side_effect=lambda: build_key.store_downloaded(FAKE_NEW)) as fetch:
            self.assertEqual(build_key.resolve(), FAKE_NEW)
        fetch.assert_called_once_with()
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8"))["build"], 431979)

    def test_cache_for_another_build_is_stale(self):
        from qfsky import build_key
        self._write_cache(key=FAKE_OLD, build=421629, fetched_at=1)
        with patch.object(build_key, "fetch_from_service",
                          side_effect=lambda: build_key.store_downloaded(FAKE_NEW)) as fetch:
            self.assertEqual(build_key.resolve(), FAKE_NEW)
        fetch.assert_called_once_with()

    def test_current_build_cache_is_used_without_service(self):
        from qfsky import build_key
        build_key.store_downloaded(FAKE_OLD)
        with patch.object(build_key, "fetch_from_service") as fetch:
            self.assertEqual(build_key.resolve(), FAKE_OLD)
        fetch.assert_not_called()
        self.assertEqual(json.loads(build_key.cache_path().read_text(encoding="utf-8"))["build"], 431979)
        self.assertNotIn(FAKE_OLD, json.dumps(build_key.status()))

    def test_private_file_still_wins_over_service_cache(self):
        from qfsky import build_key
        build_key.store_downloaded(FAKE_OLD)
        build_key.private_path().write_text(FAKE_NEW + "\n", encoding="utf-8")
        with patch.object(build_key, "fetch_from_service") as fetch:
            self.assertEqual(build_key.resolve(), FAKE_NEW)
        fetch.assert_not_called()
        self.assertEqual(build_key.status()["source"], "private_file")

    def test_manual_sources_are_not_retried_and_hint_expiry(self):
        from qfsky import build_key
        with patch.dict(os.environ, {"SKY_BUILD_ACCESS_KEY_NETEASE": FAKE_OLD}, clear=False):
            with self.assertRaises(build_key.BuildAccessKeyRejected) as caught:
                build_key.recover_rejected(FAKE_OLD)
        text = str(caught.exception)
        self.assertIn("418", text)
        self.assertIn("过期", text)
        self.assertNotIn(FAKE_OLD, text)


class Gateway418Tests(unittest.TestCase):
    def setUp(self):
        self.data = _workdir("gateway")
        self.addCleanup(shutil.rmtree, self.data, True)
        self.env = patch.dict(os.environ, {"XG_DATA_DIR": str(self.data)}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("SKY_BUILD_ACCESS_KEY_NETEASE", None)

    def _client(self, responses):
        from qfsky.skyapi import SkyClient
        client = SkyClient("00000000-0000-0000-0000-000000000001", "0" * 32, "k" * 16)
        session = _Session(responses)
        client._local = session
        return client, session

    def test_418_invalidates_cache_refetches_and_retries_exactly_once(self):
        from qfsky import build_key
        build_key.store_downloaded(FAKE_OLD)
        client, session = self._client([_Response(418), _Response(200)])
        with patch.object(build_key, "fetch_from_service",
                          side_effect=lambda: build_key.store_downloaded(FAKE_NEW)) as fetch:
            self.assertEqual(client._post_once("/account/get_vars", {}, True, None, None, 1.0), {})
        fetch.assert_called_once_with()
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[0]["x-sky-build-access-key"], FAKE_OLD)
        self.assertEqual(session.calls[1]["x-sky-build-access-key"], FAKE_NEW)
        self.assertEqual(build_key.resolve(), FAKE_NEW)

    def test_same_old_key_is_not_retried_and_reports_clearly(self):
        from qfsky import build_key
        build_key.store_downloaded(FAKE_OLD)
        client, session = self._client([_Response(418)])
        with patch.object(build_key, "fetch_from_service", return_value=FAKE_OLD):
            from qfsky.skyapi import SkyApiError
            with self.assertRaises(SkyApiError) as caught:
                client._post_once("/account/get_vars", {}, True, None, None, 1.0)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(caught.exception.status, 418)   # 上层靠它触发自动续期
        text = str(caught.exception)
        self.assertIn("没有变化", text)
        self.assertIn("续期", text)
        self.assertNotIn(FAKE_OLD, text)

    def test_expired_session_keeps_418_and_cache_when_service_is_down(self):
        from qfsky import build_key
        from qfsky.skyapi import SkyApiError
        build_key.store_downloaded(FAKE_OLD)
        client, session = self._client([_Response(418)])
        with patch.object(build_key, "fetch_from_service", return_value=""):
            with self.assertRaises(SkyApiError) as caught:
                client._post_once("/account/get_vars", {}, True, None, None, 1.0)
        self.assertEqual((caught.exception.status, len(session.calls)), (418, 1))
        self.assertIn("重新取密钥", str(caught.exception))
        self.assertEqual(build_key.resolve(allow_service=False), FAKE_OLD)

    def test_manual_key_still_reports_418(self):
        from qfsky.skyapi import SkyApiError
        client, session = self._client([_Response(418)])
        with patch.dict(os.environ, {"SKY_BUILD_ACCESS_KEY_NETEASE": FAKE_OLD}, clear=False):
            with self.assertRaises(SkyApiError) as caught:
                client._post_once("/account/get_vars", {}, True, None, None, 1.0)
        self.assertEqual((caught.exception.status, len(session.calls)), (418, 1))
        self.assertIn("过期", str(caught.exception))

    def test_second_418_after_refresh_does_not_loop(self):
        from qfsky import build_key
        build_key.store_downloaded(FAKE_OLD)
        client, session = self._client([_Response(418), _Response(418)])
        with patch.object(build_key, "fetch_from_service", return_value=FAKE_NEW):
            from qfsky.skyapi import SkyApiError
            with self.assertRaises(SkyApiError) as caught:
                client._post_once("/account/get_vars", {}, True, None, None, 1.0)
        self.assertEqual(caught.exception.status, 418)
        self.assertEqual(len(session.calls), 2)

    def test_no_key_in_exception_or_log(self):
        from qfsky import build_key
        build_key.store_downloaded(FAKE_OLD)
        client, session = self._client([_Response(418)])
        records = []

        class _Capture(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        handler = _Capture()
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            with patch.object(build_key, "fetch_from_service", return_value=FAKE_OLD):
                from qfsky.skyapi import SkyApiError
                with self.assertRaises(SkyApiError) as caught:
                    client._post_once("/account/get_vars", {}, True, None, None, 1.0)
        finally:
            root.removeHandler(handler)
        self.assertNotIn(FAKE_OLD, str(caught.exception))
        self.assertFalse(any(FAKE_OLD in row for row in records))
        self.assertNotIn(FAKE_OLD, json.dumps(build_key.status()))


class VersionStringsTests(unittest.TestCase):
    def test_login_versions_are_0169(self):
        from qfsky import version
        self.assertEqual(version.CN_FALLBACK_VERSION, "0.16.9.431979")
        self.assertEqual(version.cn_version(), "0.16.9.431979")
        self.assertEqual(version.mpay_gv(), "431979")
        self.assertEqual(version.mpay_gvn(), "0.16.9")
        # 进房档案内部仍叫 421629。
        self.assertEqual(version.cn_build(), 421629)

    def test_ua_uses_0169(self):
        from qfsky import fp, skyapi
        ua = skyapi.cn_user_agent("", "t125-fake-account")
        self.assertTrue(ua.startswith("Sky-Live-"))
        self.assertIn("/0.16.9.431979 ", ua)
        mpay = fp.mpay_ua("t125-fake-account")
        self.assertIn("/431979 ", mpay)
        # 账号缓存里残留的 0.16.8 data_version 不能继续拼进登录 UA。
        stale = skyapi.cn_user_agent("0.16.8.421629", "t125-fake-account")
        self.assertIn("/0.16.9.431979 ", stale)
        self.assertNotIn("0.16.8.421629", stale)

    def test_wire_out_and_back(self):
        from qfsky import wire0169
        self.assertEqual((wire0169.SERVER_VERSION, wire0169.CLIENT_VERSION, wire0169.BUILD),
                         (443, 5131, 431979))
        self.assertEqual(wire0169.out(442), 443)
        self.assertEqual(wire0169.out(5127), 5131)
        self.assertEqual(wire0169.out(421629), 431979)
        self.assertEqual(wire0169.back(443), 442)
        self.assertEqual(wire0169.back(5131), 5127)
        self.assertEqual(wire0169.back(431979), 421629)
        self.assertEqual(wire0169.nv_out((21316, 49307, 23536, 0, 0, 25536)),
                         [21316, 22993, 23568, 0, 0, 25536])
        self.assertEqual(wire0169.nv_back((21316, 22993, 23568, 0, 0, 25536)),
                         [21316, 49307, 23536, 0, 0, 25536])

    def test_registration_body_writes_0169_but_decodes_internal(self):
        from qfsky import register0167_codec as codec
        nv = (21316, 49307, 23536, 0, 0, 25536)
        body = codec.encode(build=421629, field00=1, netversion=nv, level_flag=0,
                            level_id=3526133726, matrix=bytes(64), tail_flag=False)
        self.assertEqual(struct.unpack_from("<2H", body, 3), (22993, 23568))
        decoded = codec.decode(body, build=421629)
        self.assertEqual(tuple(decoded["netversion"]), nv)

    def test_join_codec_writes_0169_wire_and_keeps_internal_archive(self):
        from qfsky import join0167_codec as codec
        nv = (21316, 49307, 23536, 0, 0, 25536)
        value = {
            "uid": bytes(16), "session": bytes(16), "signature": bytes(32),
            "ticket_ipv4": bytes(4), "ticket_port": 1, "move_ts": 2, "ticket_flag": 0,
            "others": [], "ticket_extra_u32_a": 0, "ticket_extra_u8": 0,
            "ticket_extra_u32_b": 0, "spawn": bytes(16),
            "server_version": 442, "client_version": 5127, "build": 421629,
            "netversion": list(nv), "level_flag": 0, "level_id": 3526133726,
            "matrix": bytes(64), "state_extra_u32_a": 0, "state_extra_u32_b": 0,
            "blob": struct.pack("<I", nv[0]), "tail_bool_a": 0, "tail_bool_b": 0,
            "tail_u8": 0, "previous_address_tag": 0, "previous_address": b"",
            "previous_port": 0, "previous_level_id": 0,
        }
        body = codec.encode(value, frame=False)
        decoded = codec.decode(body, frame=False)
        self.assertEqual(decoded["build"], 421629)
        self.assertEqual(tuple(decoded["netversion"]), nv)
        off = decoded["_offsets"]["server_version"]
        self.assertEqual(struct.unpack_from("<HHI", body, off), (443, 5131, 431979))
        nv_off = decoded["_offsets"]["netversion"]
        self.assertEqual(struct.unpack_from("<2H", body, nv_off + 2), (22993, 23568))

    def test_0169_profile_is_recognizable_but_not_generating(self):
        from qfsky import version_profile
        profile = version_profile.profile_for_version("0.16.9.431979")
        self.assertIsNotNone(profile)
        self.assertEqual(profile["native_sha256"][:8], "55437dfa")
        self.assertEqual(profile["home_resource_tag"], version_profile.HOME_TAG_0169)
        self.assertTrue(profile["legacy"])
        self.assertIn(version_profile.HOME_TAG_0169,
                      version_profile.home_resource_tags(version_profile.CURRENT_BUILD))


if __name__ == "__main__":
    unittest.main()
