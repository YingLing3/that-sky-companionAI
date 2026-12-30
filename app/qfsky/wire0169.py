# -*- coding: utf-8 -*-
"""Wire adapter for 433999; wire selection does not change the JoinGame layout.
The archived catalogue and cache format remain 421629. Restart on selection change.
NV[2] retained provisionally, NV[3:5] never rewritten.
"""
from __future__ import annotations
import os

_WIRE = {
    '421629': (442, 5127, 421629, (49307, 23536), '0.16.8.421629'),
    '431979': (443, 5131, 431979, (22993, 23568), '0.16.9.431979'),
    '433999': (443, 5131, 433999, (10190, 23568), '0.17.1.433999'),
}
_selected = os.environ.get('SKY_WIRE_BUILD', '433999')
if _selected not in _WIRE:
    raise ValueError('unsupported_wire_build')
SERVER_VERSION, CLIENT_VERSION, BUILD, _NEW_NV, CN_VERSION = _WIRE[_selected]
NEW = BUILD != 421629
_OLD_NV = (49307, 23536)
_OLD = (442, 5127, 421629)
_NEW = (SERVER_VERSION, CLIENT_VERSION, BUILD)
_OUT = dict(zip(_OLD, _NEW))
_IN = {new: old for old, new in zip(_OLD, _NEW)}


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
