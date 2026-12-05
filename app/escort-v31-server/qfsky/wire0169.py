# -*- coding: utf-8 -*-
"""0.16.9 线上值（2026-12-03）：只在出站/回读口换值，内部仍按 421629 档案校验。

JoinGame/登记布局与 0.16.8 相同，变的只有 SV/CV/build 和 NetVersion 第 2、3 位
（sky-play r45 已实测进遇境）。各图资源 tag 由地图目录提供，这里不改。
SKY_WIRE_BUILD=421629 回退旧值（离线对照/旧录制）。
"""
from __future__ import annotations

import os

NEW = os.environ.get("SKY_WIRE_BUILD", "431979") != "421629"
SERVER_VERSION, CLIENT_VERSION, BUILD = (443, 5131, 431979) if NEW else (442, 5127, 421629)
_OLD = (442, 5127, 421629)
_NEW = (SERVER_VERSION, CLIENT_VERSION, BUILD)
_OUT = dict(zip(_OLD, _NEW))
_IN = {new: old for old, new in zip(_OLD, _NEW)}
_OLD_NV = (49307, 23536)
_NEW_NV = (22993, 23568) if NEW else _OLD_NV


def out(value):
    """内部档案值 → 线上值。"""
    return _OUT.get(value, value)


def back(value):
    """线上值 → 内部档案值（回读/校验用）。"""
    return _IN.get(value, value)


def nv_out(netversion):
    """内部六元 NetVersion → 线上六元（只换第 2、3 位）。"""
    values = list(netversion)
    if len(values) >= 3 and tuple(values[1:3]) == _OLD_NV:
        return [values[0], *_NEW_NV, *values[3:]]
    return values


def nv_back(netversion):
    """线上六元 NetVersion → 内部六元。"""
    values = list(netversion)
    if len(values) >= 3 and tuple(values[1:3]) == _NEW_NV:
        return [values[0], *_OLD_NV, *values[3:]]
    return values


# 回退环境下新旧相同，nv_out/nv_back 都保持幂等。
