# -*- coding: utf-8 -*-
"""国服资源档 0.17.1 / 433999，目录与录制归档格式仍是 421629。

这里只放静态身份与资源版本，不做网络访问。账号绑定域刻意不在这里：
录制/目录的账号绑定域仍是 421589（见 STAGING-NOTES 第 2 条），不能跟着
协议 build 一起改，否则旧录制会全部失配。
"""
from __future__ import annotations

CURRENT_VERSION = "0.17.1"
CURRENT_BUILD = 433999
CURRENT_GAME_VERSION = "0.17.1-433999"
ARCHIVE_BUILD = 421629
# 运行时 V 号未确认：等哥哥游戏里看到回填，只需改这一处。
CURRENT_RESOURCE_REVISION = "V0171_UNCONFIRMED"
CURRENT_APK_RESOURCE_REVISION = "apk-v79436-433999"
CURRENT_NATIVE_SHA256 = "b9655ebd1c42d68ee95d6a4fbadfe1498e6f7137c69236e203797426434f124a"
CURRENT_APK_DIRECTORY_SHA256 = "dad7e25255670ea99cc192d1688b9f766c73ef6452dd96a73306fd8781da3330"

# 当前资源身份按实际生成用途分组；整包目录摘要仅保留为参考证据。
CURRENT_RESOURCE_IDENTITY_SCHEMA = "xg-apk-resource-members-v1"
CURRENT_RESOURCE_IDENTITY_SHA256 = {
    "catalog": "4f71df3178d7a1316daf28b2198bdb65d9e08965a7d62fea980f7682c409e914",
    "names": "b25ff3836828c33f7367cc9c190afe68005ce359d9f6fc603feb2451572e8a6e",
    "props": "157e1aec5397ceeb75bfea6d0ce66ba7f80cd43463eeee4d0726ebc59b2bfa12",
    "terrain": "ceb2803837e4ea78d9d27be8cf4ed2c3391b573b267dc8efeb3845e1730ee657",
}

HOME_SCENE = "CandleSpace"
HOME_LEVEL_ID = 3526133726
HOME_TAG_0169 = 21316
# 2027-01-01 官方热更 79853：遇境 tag 32702 → 6621（云巢/落日竞技场见 map_tags_0171.json）。
HOME_TAG_0171 = 6621
CURRENT_HOME_RESOURCE_TAG = HOME_TAG_0171
# 出站档与内部六元组分列。NV[2..4] 是沿用的候选值，未实测。
CURRENT_HOME_NETVERSION = (CURRENT_HOME_RESOURCE_TAG, 10190, 23568, 0, 0, 25536)
ARCHIVE_HOME_NETVERSION = (CURRENT_HOME_RESOURCE_TAG, 49307, 23536, 0, 0, 25536)

# 账号绑定域固定为 421589；这是历史录制/目录的兼容契约，不是版本号。
ACCOUNT_BINDING_DOMAIN = "sky-cn-421589-level-cache-account-v1"
ACCOUNT_BINDING_ALGORITHM = "sha256-domain-sky-cn-421589-level-cache-account-v1"

LEGACY_VERSION = "0.16.7"
LEGACY_BUILD = 421589
LEGACY_GAME_VERSION = "0.16.7-421589"
LEGACY_RESOURCE_REVISION = "V75885"
LEGACY_APK_RESOURCE_REVISION = "apk-v75506-421589"
LEGACY_NATIVE_SHA256 = "0b81f1da54d9c6f28c08746b2ec19519d8eb78c4f1b3c5e4e420ff726dc25321"
LEGACY_APK_DIRECTORY_SHA256 = "b26db74613f606fd60b942ff58f00d0c41b12a6d83303228a1143d683adefb14"
LEGACY_HOME_RESOURCE_TAG = 36851
LEGACY_HOME_NETVERSION = (36851, 49307, 23536, 0, 0, 25536)

PROFILES = {
    ARCHIVE_BUILD: {
        "build": ARCHIVE_BUILD,
        "version": "0.16.8",
        "game_version": "0.16.8-421629",
        "resource_revision": "V76318",
        "apk_resource_revision": "apk-v76318-421629",
        "native_sha256": "0b18ecc44e873f6caa181e6bc49f14b7e07058888523e47db52a14b32077a7ed",
        "apk_directory_sha256": "b3bab17209ddacc225daa2eef932eefc6230ebaf7102331da523b7d95fc87555",
        "home_scene": HOME_SCENE,
        "home_level_id": HOME_LEVEL_ID,
        "home_resource_tag": 63789,
        "home_netversion": (63789, 49307, 23536, 0, 0, 25536),
        "resource_identity_schema": "xg-apk-resource-members-v1",
        "resource_identity_sha256": {
            "catalog": "6365964fc49adeaf7d940220748504cf882e35bd3e7b42b275f49548dd5e0ae9",
            "names": "369635c28191dbd42e514b81dd64e280e5f38a07c3fa6cab8eb30c9a75293c0b",
            "props": "cb54911cca3b57fa86236a4d195d289a76b97e27db076baa4d3e93381b5560f1",
            "terrain": "aa6ef26e793a4079d65c4abf70f2dd9041161fa73b97add8c373f10a9563eec2",
        },
        "legacy": True,
        "resource_manifest": True,
        "generation_supported": True,
    },
    LEGACY_BUILD: {
        "build": LEGACY_BUILD,
        "version": LEGACY_VERSION,
        "game_version": LEGACY_GAME_VERSION,
        "resource_revision": LEGACY_RESOURCE_REVISION,
        "apk_resource_revision": LEGACY_APK_RESOURCE_REVISION,
        "native_sha256": LEGACY_NATIVE_SHA256,
        "apk_directory_sha256": LEGACY_APK_DIRECTORY_SHA256,
        "home_scene": HOME_SCENE,
        "home_level_id": HOME_LEVEL_ID,
        "home_resource_tag": LEGACY_HOME_RESOURCE_TAG,
        "home_netversion": LEGACY_HOME_NETVERSION,
        "resource_identity_schema": None,
        "resource_identity_sha256": {},
        "legacy": True,
    },
    CURRENT_BUILD: {
        "build": CURRENT_BUILD,
        "version": CURRENT_VERSION,
        "game_version": CURRENT_GAME_VERSION,
        "resource_revision": CURRENT_RESOURCE_REVISION,
        "apk_resource_revision": CURRENT_APK_RESOURCE_REVISION,
        "native_sha256": CURRENT_NATIVE_SHA256,
        "apk_directory_sha256": CURRENT_APK_DIRECTORY_SHA256,
        "home_scene": HOME_SCENE,
        "home_level_id": HOME_LEVEL_ID,
        "home_resource_tag": CURRENT_HOME_RESOURCE_TAG,
        "home_netversion": CURRENT_HOME_NETVERSION,
        "resource_identity_schema": CURRENT_RESOURCE_IDENTITY_SCHEMA,
        "resource_identity_sha256": dict(CURRENT_RESOURCE_IDENTITY_SHA256),
        "legacy": False,
        "candidate_only": False,
        "runtime_verified": False,
        "runtime_resource_revision": CURRENT_RESOURCE_REVISION,
        "archive_home_netversion": ARCHIVE_HOME_NETVERSION,
        "unconfirmed_nv_indices": (2, 3, 4),
        "resource_manifest": True,
        "generation_supported": True,
    },
    # 0.16.9 / 431979：native + APK 资源成员清单（apk_members_431979.json）与
    # consumer pin 已从 0.16.9 APK 现场生成；场景证据见 scene_evidence_431979.json。
    431979: {
        "build": 431979,
        "version": "0.16.9",
        "game_version": "0.16.9-431979",
        "resource_revision": "apk-v77158-431979",
        "apk_resource_revision": "apk-v77158-431979",
        "runtime_resource_revision": "V77614",
        "native_sha256": "55437dfa2c01320b9783445e0c002b0698b9878d01506f13afdbc6c6cd0a6aa8",
        "apk_directory_sha256": "3f33ad207f5d0bb6648dfa8c9448227e6e4b27b6e194c85b76885cb437a0b4dd",
        "home_scene": HOME_SCENE,
        "home_level_id": HOME_LEVEL_ID,
        "home_resource_tag": HOME_TAG_0169,
        "home_netversion": (HOME_TAG_0169, 49307, 23536, 0, 0, 25536),
        "resource_identity_schema": "xg-apk-resource-members-v1",
        "resource_identity_sha256": {
            "catalog": "e89ab6034cda8464948e8f9e0ee4955ba5d2187bc6b2d0b4a7daca843f7f111a",
            "names": "24e566aeb3f1349648b869b4a80355f7153c87235a580f36e021b3bfdc1a75a3",
            "props": "c1c3c16a0c15dee2ad07a2899399fbfba9b7bec774fc0b2a6bdfee8448047d04",
            "terrain": "f29ca94d05357bf8c8a7d60a304b30d2fa28d85b01e83d81d7e0a081cf4a3c65",
        },
        "legacy": True,
        # 兼容旧识别契约（legacy=True），但有成员清单/入口证据，可以生成 0.16.9 场景输入。
        "resource_manifest": True,
        "generation_supported": True,
    },
}


def profile_for_build(build):
    """按 build 取档位；未知 build 返回 None（调用方 fail-closed）。"""
    if type(build) is int and build in PROFILES:
        return dict(PROFILES[build])
    return None


def profile_for_version(version):
    text = str(version or "").strip()
    for build, row in PROFILES.items():
        if text in (row["version"], str(build), "%s.%s" % (row["version"], build)):
            return dict(row)
    return None


def profile_for_native_sha256(sha256):
    """按 native_sha256 反查档位；未知摘要返回 None（调用方 fail-closed）。"""
    if type(sha256) is not str:
        return None
    for row in PROFILES.values():
        if row["native_sha256"] == sha256:
            return dict(row)
    return None


def home_profile(build=CURRENT_BUILD):
    """遇境所属版本档案；未知 build 返回 None。"""
    return profile_for_build(build)


def home_resource_tag(build=CURRENT_BUILD):
    profile = home_profile(build)
    if profile is None:
        raise ValueError("unsupported_home_build")
    return profile["home_resource_tag"]


def home_netversion(build=CURRENT_BUILD):
    profile = home_profile(build)
    if profile is None:
        raise ValueError("unsupported_home_build")
    return tuple(profile["home_netversion"])


def supported_builds():
    return tuple(sorted(PROFILES))


# 2026-12-01 Claude：从服务器版补回（tf19 起 connection0167 依赖 expected_netversion_for_capture → 需要这些）
def home_resource_tags(build=CURRENT_BUILD):
    """只接受显式登记的遇境 tag，所选档位排在第一位。"""
    return tuple(dict.fromkeys(row[0] for row in home_netversion_candidates(build)))


def home_netversion_candidates(build=CURRENT_BUILD):
    """当前档与 421629 归档可读旧遇境录制；旧档独立识别，未知组合不放行。"""
    profile = home_profile(build)
    if profile is None:
        raise ValueError("unsupported_home_build")
    values = [tuple(profile["home_netversion"])]
    if build in (ARCHIVE_BUILD, CURRENT_BUILD):
        from . import wire0169
        for row in PROFILES.values():
            if row["build"] == CURRENT_BUILD and build == ARCHIVE_BUILD:
                # 归档解析器只认适配前的内部尾值，不能把线上 NV 写回旧录制。
                if wire0169.BUILD == CURRENT_BUILD:
                    values.append(tuple(row["archive_home_netversion"]))
                continue
            values.append(tuple(row["home_netversion"]))
            if "archive_home_netversion" in row:
                values.append(tuple(row["archive_home_netversion"]))
    return tuple(dict.fromkeys(values))


def is_known_home_netversion(value, build=CURRENT_BUILD):
    if type(value) not in (tuple, list):
        return False
    try:
        return tuple(value) in home_netversion_candidates(build)
    except ValueError:
        return False
