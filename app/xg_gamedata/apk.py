# -*- coding: utf-8 -*-
"""APK 校验与从 MuMu 拉取（check-apk / pull-apk）。"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from .common import (APK_BUILD, APK_PACKAGE, APK_VERSION, GameDataError, Progress,
                     atomic_json, final, human_size, long_path, sha256_file)
from qfsky.version_profile import PROFILES as VERSION_PROFILES
from .apk_identity import validate_apk_members


# 国服 0.16.8 / 421629 与 0.16.7 / 421589 的资产身份。
# 旧值保留只用于识别旧 APK；生成数据仍以 0.16.8 为准。
NATIVE_SHA256 = VERSION_PROFILES[APK_BUILD]["native_sha256"]
APK_DIRECTORY_SHA256 = VERSION_PROFILES[APK_BUILD]["apk_directory_sha256"]
NATIVE_MEMBER = "lib/arm64-v8a/libBootloader.so"
SCENE_MEMBER = "assets/Data/Levels/CandleSpace/Objects.level.bin"


def archive_directory_sha(zf: zipfile.ZipFile) -> str:
    """APK 目录身份：成员名/大小/CRC 排序后的 sha256（不读 2GB 内容）。"""
    infos = zf.infolist()
    names = [i.filename for i in infos]
    if len(names) != len(set(names)):
        raise GameDataError("APK 里有重复文件成员，拒绝使用。", "apk_duplicate_member")
    payload = json.dumps(sorted((i.filename, i.file_size, i.CRC) for i in infos),
                         separators=(",", ":")).encode("utf-8")
    import hashlib
    return hashlib.sha256(payload).hexdigest()


def inspect_apk(apk: Path, progress: Progress | None = None, *, consumers=None, expected_build=None) -> dict:
    """Native 主识别；按实际生成用途校验资源子集，整包摘要只记录不作渠道门。"""
    apk = Path(apk).expanduser().resolve()
    if not apk.is_file():
        raise GameDataError("APK 不存在：%s" % apk, "apk_missing")
    if apk.stat().st_size < 1024 * 1024:
        raise GameDataError("这个文件太小，不像光遇安装包：%s" % apk, "apk_too_small")
    if progress:
        progress.emit("读取 APK 目录与关键资源…", done=0)
    try:
        with zipfile.ZipFile(apk) as zf:
            names = set(zf.namelist())
            if "AndroidManifest.xml" not in names:
                raise GameDataError("不是 Android 安装包（缺 AndroidManifest.xml）。", "apk_not_android")
            if "resources.arsc" not in names:
                raise GameDataError("安装包缺 resources.arsc，可能是 split 或损坏副本。", "apk_no_resources")
            if NATIVE_MEMBER not in names:
                raise GameDataError("安装包缺少 %s，请使用完整 base.apk。" % NATIVE_MEMBER, "apk_no_native")
            if SCENE_MEMBER not in names:
                raise GameDataError("安装包缺 CandleSpace 场景，请使用完整 base.apk。", "apk_no_scene")
            identity = validate_apk_members(zf, expected_build=expected_build,
                                            **({"consumers": consumers} if consumers is not None else {}))
    except zipfile.BadZipFile:
        raise GameDataError("APK 打不开（zip 结构损坏）：%s" % apk, "apk_bad_zip") from None
    except OSError as exc:
        raise GameDataError("读 APK 失败：%s" % exc, "apk_read_error") from exc
    if progress:
        progress.emit("记录整包 sha256（不作渠道身份限制）…", done=1)
    whole_sha = sha256_file(apk)
    return {
        "ok": True, "path": str(apk), "package": APK_PACKAGE,
        "version": identity["version"], "version_code": identity["build"],
        "build": identity["build"], "sha256": whole_sha,
        "bytes": apk.stat().st_size, "bytes_human": human_size(apk.stat().st_size),
        **identity,
        "identity_source": ("native ELF sha256 + legacy exact APK directory"
                            if identity["legacy"] else "native ELF sha256 + used resource member subsets"),
    }


def sha256_file_from_zip(zf: zipfile.ZipFile, member: str, chunk: int = 8 * 1024 * 1024) -> str:
    import hashlib
    h = hashlib.sha256()
    with zf.open(member) as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


# ------------------------------------------------------------------ pull-apk
def cmd_check(args) -> int:
    progress = Progress("check-apk", 3)
    try:
        info = inspect_apk(Path(args.apk), progress)
        progress.finish("校验通过")
        info.pop("ok", None)
        final(True, **info)
        return 0
    except GameDataError as exc:
        extra = {key: getattr(exc, key) for key in ("members", "difference_count") if hasattr(exc, key)}
        final(False, error=exc.message, code=exc.code, **extra)
        return 1
