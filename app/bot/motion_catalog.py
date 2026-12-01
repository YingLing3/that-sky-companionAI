"""小光的动作、站姿名称解析（Python 3.12 标准库）。

只匹配完整名称、别名或本模块列出的包装格式，不把任意聊天子串当指令。
目录位于本文件旁，读取路径不依赖调用者的当前工作目录。

catalog.json 的 seconds 是每级总时长；resolve_emote 的 seconds 是与 anims
逐段对应的估计时长。多段按等时分配，最后一段吸收浮点余数，总时长保持不变。
这些值只是播放调度估计，不是从游戏资源测得的动画长度。

`levels` / `level` 仍指动画素材变体，`ui_levels` / `ui_level` 则是菜单等级。
"""

from __future__ import annotations

from functools import lru_cache
import json
import os
from pathlib import Path

import xg_paths
import re
import unicodedata
from typing import Any
_NORMAL_EMOTE_FX = "kParticleFlags_Emote2"

_CATALOG_PATH = xg_paths.name_table("catalog.json")
_NUMBER = r"[+-]?\d+|[零〇一二两三四五六七八九十百千万]+"
_PREFIX_LEVEL = re.compile(rf"^(?:第)?(?P<number>{_NUMBER})\s*级\s*[·・.：:]?\s*(?P<name>.+)$")
_SUFFIX_LEVEL = re.compile(rf"^(?P<name>.+?)\s*[·・.：:]?\s*(?P<number>{_NUMBER})\s*(?:级)?$")
_TAG = re.compile(r"^\[\s*(?P<kind>动作|站姿|姿势)\s*:\s*(?P<value>.*?)\s*\]$")
_STANCE_PREFIXES = (
    "请帮我切换成", "请帮我切换为", "请帮我切换到", "请帮我换成", "请帮我换为",
    "帮我切换成", "帮我切换为", "帮我切换到", "帮我换成", "帮我换为",
    "请切换成", "请切换为", "请切换到", "请换成", "请换为", "请使用",
    "切换成", "切换为", "切换到", "换成", "换为", "使用",
)
_STANCE_SUFFIXES = ("的站姿", "的姿势", "站姿", "姿势")
_DIGITS = dict(zip("零〇一二两三四五六七八九", (0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))
_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def ground_sit_enabled() -> bool:
    return os.environ.get("CLAUDEWORK_GROUND_SIT", "1") != "0"


def _normalise(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip().casefold()


def _lookup_emote(index, spelling):
    # The pre-T116 primary name 躺平 meant Wallow/打滚, not reclining.
    if spelling == "躺平" and not ground_sit_enabled():
        return index.get("wallow")
    return index.get(spelling)


def _input_text(text: Any, kind: str) -> str | None:
    if not isinstance(text, str):
        return None
    value = _normalise(text)
    if not value:
        return None
    tag = _TAG.fullmatch(value)
    if tag:
        accepted = {"动作"} if kind == "emotes" else {"站姿", "姿势"}
        if tag["kind"] not in accepted:
            return None
        value = tag["value"].strip()
    return value or None


@lru_cache(maxsize=1)
def _load_catalog() -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
    try:
        with _CATALOG_PATH.open("r", encoding="utf-8-sig") as handle:
            catalog = json.load(handle)
    except (OSError, ValueError):
        catalog = {"emotes": {}, "stances": {}}
    else:
        from t116_catalog import merge_catalog
        catalog = merge_catalog(catalog)  # merge with THIS installed Android data pack
    indexes: dict[str, dict[str, str]] = {"emotes": {}, "stances": {}}
    used: dict[str, tuple[str, str]] = {}
    for kind, index in indexes.items():
        for name, entry in catalog[kind].items():
            for spelling in (name, *entry.get("aliases", [])):
                key = _normalise(spelling)
                if not key:
                    raise ValueError(f"目录存在空名称：{kind}/{name}")
                owner = (kind, name)
                if key in used and used[key] != owner:
                    raise ValueError(f"目录名称或别名冲突：{spelling}")
                used[key] = owner
                index[key] = name
    return catalog, indexes


def _integer(token: str) -> int | None:
    """解析阿拉伯数字及常见中文整数；过长数字饱和为大数用于最高级夹取。"""
    if re.fullmatch(r"[+-]?\d+", token):
        negative = token.startswith("-")
        digits = token.lstrip("+-").lstrip("0") or "0"
        if len(digits) > 12:
            return -10**12 if negative else 10**12
        value = int(digits)
        return -value if negative else value
    if all(char in _DIGITS for char in token):
        result = 0
        for char in token:
            result = result * 10 + _DIGITS[char]
            if result > 10**12:
                return 10**12
        return result
    # 递减位权形式，如十三、一百零二、一万二千；拒绝十十、百十百等错序。
    total = section = digit = 0
    previous_unit = 10000
    seen_wan = False
    have_digit = False
    for char in token:
        if char in _DIGITS:
            number = _DIGITS[char]
            if have_digit and digit != 0:
                return None
            digit = number
            have_digit = True
            continue
        unit = _UNITS.get(char)
        if unit is None:
            return None
        if unit == 10000:
            if seen_wan:
                return None
            section += digit
            total += (section or 1) * unit
            section = digit = 0
            previous_unit = 10000
            seen_wan = True
            have_digit = False
        else:
            if unit >= previous_unit:
                return None
            section += (digit if have_digit else 1) * unit
            digit = 0
            previous_unit = unit
            have_digit = False
    return total + section + digit


def _segment_seconds(total: int | float, count: int) -> list[int | float]:
    if count == 1:
        return [total]
    share = total / count
    return [share] * (count - 1) + [total - share * (count - 1)]


def _ui_rows(entry: dict[str, Any]) -> dict[int, dict[str, Any]]:
    if entry.get("ui_levels"):
        return {int(level): row for level, row in entry["ui_levels"].items()}
    # 回滚目录文件或新增未标定的动作时也能工作；只对动画变体作兜底。
    variants = entry["levels"]
    rows = {}
    for level in (1, 2, 3, 4):
        variant = "1" if level <= 2 else "2"
        if variant not in variants:
            variant = str(entry["default"])
        rows[level] = {
            "variant": variant, "effect": _NORMAL_EMOTE_FX if level in (2, 4) else None,
            "source": "fallback_single_variant" if len(variants) == 1 else "fallback",
        }
    return rows


def emote_ui_levels(entry: dict[str, Any]) -> list[int]:
    """供 Android 等列表接口使用，不再从动画变体键猜测菜单档位。"""
    if entry.get("ground_sit") and not ground_sit_enabled():
        return []
    return sorted(_ui_rows(entry))


def _result(name, entry, variant, ui_level, row=None, *, explicit_ui_level=False):
    anims = list(entry["levels"][variant])
    effect_id = row.get("effect") if row else None
    return {
        **({"pose": "ground_sit"} if entry.get("ground_sit") else {}),
        "name": name, "level": variant, "variant": variant, "ui_level": ui_level,
        "effect": {
            "enabled": effect_id is not None, "id": effect_id,
            "source": row.get("source", "fallback") if row else "legacy_variant",
        },
        "explicit_ui_level": explicit_ui_level,
        "anims": anims,
        "seconds": _segment_seconds(entry["seconds"][variant], len(anims)),
    }


def resolve_emote_variant(name: str, variant: str) -> dict[str, Any] | None:
    """仅用于旧系统的显式素材键（如“磕头”），绝不据此隐式启用特效。"""
    value = _input_text(name, "emotes")
    catalog, indexes = _load_catalog()
    canonical = _lookup_emote(indexes["emotes"], value)
    if canonical is None:
        return None
    entry = catalog["emotes"][canonical]
    if entry.get("ground_sit") and not ground_sit_enabled():
        return None
    variant = str(variant)
    if variant not in entry["levels"]:
        return None
    candidates = [(level, row) for level, row in sorted(_ui_rows(entry).items())
                  if row["variant"] == variant and row.get("effect") is None]
    if candidates:
        level, row = candidates[0]
        return _result(canonical, entry, variant, level, row)
    return _result(canonical, entry, variant, None)


@lru_cache(maxsize=1)
def _t116_ground_fallback():
    from t116_catalog import merge_catalog
    doc = merge_catalog({"emotes": {}, "stances": {}})
    return doc, {_normalise(n): "坐姿" for n in ("坐姿", *doc["emotes"]["坐姿"]["aliases"])}


def ground_sit_menu_entry():
    """Return the same row used by emote resolution, even without a downloaded name table."""
    catalog, _ = _load_catalog()
    if "坐姿" not in catalog["emotes"]:
        catalog, _ = _t116_ground_fallback()
    return catalog["emotes"]["坐姿"]


def resolve_emote(text: str) -> dict[str, Any] | None:
    """解析名称/别名及前后缀等级；未知输入返回 None。

    支持：鞠躬、弯腰、鞠躬3、鞠躬3级、鞠躬·2级、三级鞠躬、
    [动作:鞠躬]。等级是菜单级；`level` 和 `variant` 仍返回动画变体键。
    """
    value = _input_text(text, "emotes")
    if value is None:
        return None
    catalog, indexes = _load_catalog()
    index = indexes["emotes"]
    if not index and ground_sit_enabled():
        catalog, index = _t116_ground_fallback()
    name = _lookup_emote(index, value)
    requested: int | None = None
    if name is None:
        for pattern in (_PREFIX_LEVEL, _SUFFIX_LEVEL):
            match = pattern.fullmatch(value)
            if not match:
                continue
            candidate = _lookup_emote(index, match["name"].strip())
            number = _integer(match["number"])
            if candidate is not None and number is not None:
                name, requested = candidate, number
                break
    if name is None:
        return None
    entry = catalog["emotes"][name]
    if entry.get("ground_sit"):
        if not ground_sit_enabled():
            return None
        if requested is None:
            requested = entry.get("alias_ui_levels", {}).get(value)
    rows = _ui_rows(entry)
    levels = sorted(rows)
    if requested is None:
        preferred = next((i for i in levels if rows[i]["variant"] == str(entry["default"])
                          and rows[i].get("effect") is None), levels[0])
        level = int(entry.get("ui_default", preferred))
    else:
        level = max((i for i in levels if i <= requested), default=levels[0])
    row = rows[level]
    return _result(name, entry, row["variant"], level, row, explicit_ui_level=requested is not None)


def emote_command(result: dict[str, Any], index: int = 0, *, src: str | None = None) -> dict[str, Any]:
    """构造原 pose=anim 文件命令；一次动作的菜单特效只挂在第一段。"""
    if result.get("pose") == "ground_sit":
        # Neither the material name nor its hash identifies this persistent state.
        cmd = {"pose": "ground_sit", "ui_level": result["ui_level"]}
        if src is not None:
            cmd["src"] = src
        return cmd
    cmd = {"pose": "anim", "name": result["anims"][index], "seconds": float(result["seconds"][index])}
    if index == 0 and result.get("ui_level") is not None:
        cmd.update(ui_level=result["ui_level"], variant=result["variant"], effect=dict(result["effect"]))
    if src is not None:
        cmd["src"] = src
    return cmd


def resolve_stance(text: str) -> dict[str, Any] | None:
    """解析完整站姿名/别名，允许“换成…”和“…的姿势”等限定包装。"""
    value = _input_text(text, "stances")
    if value is None:
        return None
    catalog, indexes = _load_catalog()
    index = indexes["stances"]
    name = index.get(value)
    if name is None:
        candidates = [value]
        for prefix in _STANCE_PREFIXES:
            if value.startswith(prefix):
                candidates.append(value[len(prefix):].strip())
                break
        for candidate in candidates:
            name = index.get(candidate)
            if name is not None:
                break
            for suffix in _STANCE_SUFFIXES:
                if candidate.endswith(suffix):
                    stem = candidate[:-len(suffix)].strip()
                    name = index.get(stem)
                    if name is None and suffix.startswith("的"):
                        # “害羞”可能是动作名；仅借用已有“害羞姿势”等站姿别名，
                        # 接受“害羞的姿势”，不把裸“害羞”新增为站姿别名。
                        name = index.get(stem + suffix[1:])
                    if name is not None:
                        break
            if name is not None:
                break
    if name is None:
        return None
    return {"name": name, "id": catalog["stances"][name]["id"]}


def prompt_lists() -> tuple[str, str]:
    """返回仅含主名的动作/站姿提示词列表（英文逗号分隔）。"""
    catalog, _ = _load_catalog()
    on = ground_sit_enabled()
    names = ((n if on or e.get("en") != "Wallow" else "躺平") for n, e in catalog["emotes"].items()
             if not e.get("ground_sit") or on)
    return ",".join(names), ",".join(catalog["stances"])
