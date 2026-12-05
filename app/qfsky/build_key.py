# -*- coding: utf-8 -*-
"""国服网关访问密钥（x-sky-build-access-key）的本机解析。

安全边界：
  * 密钥绝不写进仓库、日志、异常消息或界面。
  * 取值顺序：显式环境变量 → 本机私有文件 → 私有登录服务下发后缓存。
  * 三处都没有时抛 BuildAccessKeyMissing，中文提示怎么补。
  * 这里没有任何内置密钥。

缓存带游戏构建号：
  * 每个游戏版本都会换密钥，旧版缓存不能继续使用。
  * 没有 ``build`` 字段的旧缓存（0.16.8 以前写的）一律视为过期。
  * 构建号不等于当前游戏版本时视为过期，重新向登录服务取。

网关返回 418 时由 ``recover_rejected()`` 重新取一次，取到不同的新密钥才重试；
环境变量/私有文件是使用者手工维护的，仍优先使用，但会提示可能已过期。

私有文件（推荐给不想用登录服务的自建用户）：
  runtime/private/build_access_key      纯文本，一行，权限 0600
服务下发缓存（自动）：
  runtime/private/build_access_key.cache.json
      {"key": "...", "build": 431979, "fetched_at": ...}
"""
from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path

ENV_NAME = "SKY_BUILD_ACCESS_KEY_NETEASE"
SERVICE_PATH = "/v1/build-access-key"
MIN_LEN = 8
MAX_LEN = 512


class BuildAccessKeyMissing(RuntimeError):
    code = "build_access_key_missing"

    def __init__(self):
        super().__init__(
            "缺少当前游戏版本（0.16.9 / 431979）的网关访问密钥（x-sky-build-access-key）。"
            "请先在启动器登录并保持订阅有效，让私有登录服务下发；"
            "或把密钥写进 runtime/private/build_access_key（一行，勿提交仓库）；"
            "或设置环境变量 %s。" % ENV_NAME)


class BuildAccessKeyUnavailable(RuntimeError):
    code = "build_access_key_unavailable"


class BuildAccessKeyRejected(RuntimeError):
    """418 后无法自动恢复；消息里永远不含密钥原文。"""
    code = "build_access_key_rejected"


def _data_root():
    env = os.environ.get("XG_DATA_DIR")
    if env:
        return Path(env)
    try:
        import xg_paths
        return Path(xg_paths.DATA)
    except Exception:
        return Path(__file__).resolve().parents[2]


def private_path():
    return _data_root() / "runtime" / "private" / "build_access_key"


def cache_path():
    return _data_root() / "runtime" / "private" / "build_access_key.cache.json"


def game_build():
    """当前随包登录版本的真实构建号（0.16.9.431979 → 431979）。

    不能使用 ``version.cn_build()``：进房档案内部仍记 421629，
    缓存键必须跟登录/网关的真实构建号走。导入失败返回 None，
    此时缓存一律按过期处理（宁可重新取一次，也不拿旧版本的密钥硬闯）。
    """
    try:
        from . import version
        value = version.build_from_version(version.cn_version())
        return value if type(value) is int and value > 0 else None
    except Exception:
        return None


def _clean(value):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or value.startswith("<") or "REDACTED" in value.upper():
        return ""
    if not MIN_LEN <= len(value) <= MAX_LEN or any(c in value for c in "\r\n\t "):
        return ""
    return value


def _read_private(path):
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""
    return _clean(raw.splitlines()[0] if raw.splitlines() else "")


def _read_cache(path, build=None):
    """读服务下发缓存；构建号缺失或与当前版本不符 → 视为没有缓存。"""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(doc, dict):
        return ""
    expected = game_build() if build is None else build
    stored = doc.get("build")
    if type(stored) is not int or stored <= 0 or stored != expected:
        return ""
    return _clean(doc.get("key"))


def _atomic_private(path, body):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(body, encoding="utf-8", newline="\n")
    try:
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def store_downloaded(key, build=None):
    """保存服务下发的密钥，并写入它对应的游戏构建号。"""
    value = _clean(key)
    if not value:
        raise BuildAccessKeyUnavailable("登录服务返回的网关密钥形状不对")
    stamp = game_build() if build is None else build
    if type(stamp) is not int or stamp <= 0:
        raise BuildAccessKeyUnavailable("无法确定当前游戏构建号，拒绝写入无版本标记的密钥缓存")
    _atomic_private(cache_path(), json.dumps(
        {"key": value, "build": stamp, "fetched_at": int(time.time())}, ensure_ascii=False))
    return value


def invalidate_cache():
    """删除服务下发缓存；私有文件与环境变量不受影响。"""
    try:
        cache_path().unlink()
        return True
    except OSError:
        return False


def fetch_from_service():
    """用已配置的私有登录服务取密钥；失败返回空串（不吞掉本机已有值）。"""
    try:
        import xg_auth_client
        reply = xg_auth_client.Client().request("GET", SERVICE_PATH, timeout=20)
    except Exception:
        return ""
    value = _clean(reply.get("build_access_key") if isinstance(reply, dict) else "")
    if not value:
        return ""
    try:
        return store_downloaded(value)
    except BuildAccessKeyUnavailable:
        return ""


def resolve(*, allow_service=True, refresh=False):
    """返回可用密钥；没有就抛 BuildAccessKeyMissing。

    refresh=True 时跳过服务缓存（仍尊重环境变量/私有文件），用于 418 后重取。
    """
    value = _clean(os.environ.get(ENV_NAME, ""))
    if value:
        return value
    value = _read_private(private_path())
    if value:
        return value
    if not refresh:
        value = _read_cache(cache_path())
        if value:
            return value
    if allow_service:
        value = fetch_from_service()
        if value:
            return value
    raise BuildAccessKeyMissing()


def recover_rejected(rejected):
    """网关 418 后恢复一次；返回新密钥或抛中文错误（绝不反复重试）。

    * 环境变量 / 私有文件：使用者手工维护，仍优先，只提示可能已过期。
    * 服务缓存：作废 → 重新取一次。
    * 取回与刚才被拒的同一个密钥：明确提示登录服务还没更新，不再重试。
    """
    rejected = _clean(rejected)
    if _clean(os.environ.get(ENV_NAME, "")):
        raise BuildAccessKeyRejected(
            "网关拒绝了当前密钥（HTTP 418）。密钥来自环境变量 %s，"
            "它可能已随 0.16.9 版本过期；请更新为当前版本下发的密钥后重试。" % ENV_NAME)
    if _read_private(private_path()):
        raise BuildAccessKeyRejected(
            "网关拒绝了当前密钥（HTTP 418）。密钥来自 runtime/private/build_access_key，"
            "它可能已随 0.16.9 版本过期；请换成当前版本下发的密钥后重试。")
    # 先取新再覆盖：登录服务暂时连不上时，不能把可能仍有效的缓存删掉。
    fresh = fetch_from_service()
    if not fresh:
        raise BuildAccessKeyUnavailable(
            "网关拒绝了请求（HTTP 418），向登录服务重新取密钥也没有成功。"
            "请先续期登录，并确认订阅有效后重试。")
    if rejected and fresh == rejected:
        raise BuildAccessKeyRejected(
            "网关拒绝了请求（HTTP 418），登录服务下发的密钥没有变化。"
            "多半是登录已过期，请续期；续期后仍被拒，才是登录服务还没更新到当前版本的密钥。")
    return fresh


def status():
    """给界面/诊断看的脱敏状态：只有来源与布尔，不含密钥。"""
    if _clean(os.environ.get(ENV_NAME, "")):
        return {"configured": True, "source": "environment"}
    if _read_private(private_path()):
        return {"configured": True, "source": "private_file"}
    if _read_cache(cache_path()):
        return {"configured": True, "source": "service_cache"}
    return {"configured": False, "source": "none"}
