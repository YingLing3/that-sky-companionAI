"""Bounded, account-local file operations shared by desktop and Android."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time
import uuid

from xg_paths import long_path


class BootstrapError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _need(condition, code):
    if not condition:
        raise BootstrapError(code)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _canon(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _pairs(rows):
    doc = dict(rows)
    _need(len(doc) == len(rows), "bootstrap_duplicate_key")
    return doc


def _json(raw):
    doc = json.loads(raw, object_pairs_hook=_pairs)
    _need(type(doc) is dict, "bootstrap_json_shape")
    return doc


def _scope(path, root):
    path = Path(long_path(path))
    root = Path(long_path(root))
    real = os.path.normcase(os.path.normpath(long_path(path.resolve(), force=True)))
    here = os.path.normcase(os.path.normpath(long_path(path, force=True)))
    _need(path.is_relative_to(root) or here.startswith(os.path.normcase(long_path(root, force=True)) + os.sep),
          "bootstrap_path")
    _need(real == here and not path.is_symlink(), "bootstrap_path")
    return path


def _read(path, limit=4 * 1024 * 1024):
    p = Path(long_path(path))
    _need(not p.is_symlink() and p.is_file(), "bootstrap_file_missing")
    with p.open("rb") as fh:
        raw = fh.read(limit + 1)
    _need(len(raw) <= limit, "bootstrap_file_extent")
    return raw


def _load(path):
    return _json(_read(path))


def _optional(path):
    return _load(path) if path.exists() else {}


def _replace(source, dest, *, exclusive=False):
    operation = os.rename if exclusive else os.replace
    for attempt in range(6):
        try:
            operation(long_path(source), long_path(dest))
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 5:
                raise
            time.sleep(.04 * 2**attempt)


def _write(path, raw, *, exclusive=False):
    path = Path(long_path(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".xg-" + uuid.uuid4().hex + ".tmp")
    try:
        with open(long_path(tmp), "xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            # Atomic create, never replace an independently generated file.
            if os.name == "nt":
                _replace(tmp, path, exclusive=True)  # Windows rename fails if the target exists.
            else:
                os.link(long_path(tmp), long_path(path))
        else:
            _replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
