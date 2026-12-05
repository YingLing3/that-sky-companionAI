# -*- coding: utf-8 -*-
"""国服客户端版本档位：0.16.8 / 421629（默认）与 0.16.7 / 421589、0.16.9 / 431979（只读识别）。

这里只放静态身份与资源版本，不做网络访问。账号绑定域刻意不在这里：
录制/目录的账号绑定域仍是 421589（见 STAGING-NOTES 第 2 条），不能跟着
协议 build 一起改，否则旧录制会全部失配。
"""
from __future__ import annotations

CURRENT_VERSION = "0.16.8"
CURRENT_BUILD = 421629
CURRENT_GAME_VERSION = "0.16.8-421629"
# 用户从 0.16.8 客户端读到的资源版本。
CURRENT_RESOURCE_REVISION = "V76318"
# asset catalog / bootstrap 里使用的 APK 资源版本（不是运行时 V 号）。
CURRENT_APK_RESOURCE_REVISION = "apk-v76318-421629"
CURRENT_NATIVE_SHA256 = "0b18ecc44e873f6caa181e6bc49f14b7e07058888523e47db52a14b32077a7ed"
CURRENT_APK_DIRECTORY_SHA256 = "b3bab17209ddacc225daa2eef932eefc6230ebaf7102331da523b7d95fc87555"

# 当前资源身份按实际生成用途分组；整包目录摘要仅保留为参考证据。
CURRENT_RESOURCE_IDENTITY_SCHEMA = 'xg-apk-resource-members-v1'
CURRENT_RESOURCE_IDENTITY_SHA256 = {'catalog': '6365964fc49adeaf7d940220748504cf882e35bd3e7b42b275f49548dd5e0ae9', 'names': '369635c28191dbd42e514b81dd64e280e5f38a07c3fa6cab8eb30c9a75293c0b', 'props': 'cb54911cca3b57fa86236a4d195d289a76b97e27db076baa4d3e93381b5560f1', 'terrain': 'aa6ef26e793a4079d65c4abf70f2dd9041161fa73b97add8c373f10a9563eec2'}

# 遇境（CandleSpace）的 map_id 不随版本变，但 0.16.8 重做了场景，
# resource tag / NetVersion[0] 从 36851 变成 63789。它是版本档案的一部分，
# 不允许在协议/目录代码里再写死。
HOME_SCENE = "CandleSpace"
HOME_LEVEL_ID = 3526133726
CURRENT_HOME_RESOURCE_TAG = 63789
CURRENT_HOME_NETVERSION = (63789, 49307, 23536, 0, 0, 25536)
# 2026-12-03：0.16.9 遇境的 tag（APK fold16 算出，ref/0.16.9-431979.json）。
# 当前内部档案仍以 421629 为默认；21316 先作为「可识别/可接受」的候选，
# 等 0.16.9 全图资源 tag 与 native 地址到齐后再切成主档。
HOME_TAG_0169 = 21316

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
    """该 build 允许出现的遇境 tag。

    421629 额外接受 36851：线上还有一份只改了版本戳的 0.16.7 录制，
    重录完成前不能让它开不了局。新录制应使用 home_resource_tag() 的 63789。
    """
    profile = home_profile(build)
    if profile is None:
        raise ValueError("unsupported_home_build")
    tags = [profile["home_resource_tag"]]
    if profile["build"] == CURRENT_BUILD:
        for row in PROFILES.values():
            tag = row["home_resource_tag"]
            if tag not in tags:
                tags.append(tag)
    return tuple(tags)


def home_netversion_candidates(build=CURRENT_BUILD):
    """该 build 的加载器可接受的遇境 NetVersion（新值优先，旧戳兼容）。"""
    profile = home_profile(build)
    if profile is None:
        raise ValueError("unsupported_home_build")
    values = [tuple(profile["home_netversion"])]
    if profile["build"] == CURRENT_BUILD:
        for row in PROFILES.values():
            value = tuple(row["home_netversion"])
            if value not in values:
                values.append(value)
    return tuple(values)


def is_known_home_netversion(value, build=CURRENT_BUILD):
    if type(value) not in (tuple, list):
        return False
    try:
        return tuple(value) in home_netversion_candidates(build)
    except ValueError:
        return False
