"""Schema-1 optional alternative transfer representation. The legacy ZIP is the cache identity."""
import hashlib
import lzma
import re
import struct

_MAGIC = b"XGFILES1"
_HEADER = struct.Struct(">HQ")
_MEMLIMIT = 96 * 1024**2  # permits an LZMA2 64 MiB dictionary, not arbitrary decoder allocations


def wire_meta(meta):
    from .pack_download import _COUNT, _PACK, PackDownloadError
    legacy = {k: meta[k] for k in ("size", "sha256", "files") if k in meta}
    if "xz" not in meta:
        return legacy
    x = meta["xz"]
    if (not isinstance(x, dict) or x.get("format") != "xg-files-v1"
            or type(x.get("size")) is not int or not 32 <= x["size"] <= _PACK
            or type(x.get("expandedSize")) is not int or not 0 <= x["expandedSize"] <= _PACK
            or type(legacy.get("files")) is not int or not 0 <= legacy["files"] <= _COUNT
            or not isinstance(x.get("sha256"), str) or not re.fullmatch("[0-9a-fA-F]{64}", x["sha256"])):
        raise PackDownloadError("gamedata_manifest")
    if x["size"] >= legacy["size"]:
        return legacy
    return {"_xz": True, "size": x["size"], "sha256": x["sha256"].lower(), "files": legacy["files"],
            "expandedSize": x["expandedSize"]}


class _Reader:
    """Single member only. Never allocate an unbounded plaintext buffer."""
    def __init__(self, stream, check):
        self.stream = stream
        self.check = check
        self.dec = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=_MEMLIMIT)

    def read(self, limit):
        from .pack_download import _CHUNK, PackDownloadError
        while not self.dec.eof:
            self.check()
            block = b""
            if self.dec.needs_input:
                block = self.stream.read(_CHUNK)
                if not block:
                    raise PackDownloadError("gamedata_integrity")
            out = self.dec.decompress(block, max_length=min(_CHUNK, limit))
            if out:
                return out
        return b""

    def exact(self, n):
        from .pack_download import PackDownloadError
        answer = bytearray()
        while len(answer) < n:
            block = self.read(n - len(answer))
            if not block:
                raise PackDownloadError("gamedata_integrity")
            answer.extend(block)
        return answer

    def finish(self):
        from .pack_download import PackDownloadError
        if self.read(1) or self.dec.unused_data or self.stream.read(1):
            raise PackDownloadError("gamedata_integrity")


def unpack_xz(archive, stage, wire, check):
    from .pack_download import (_COUNT, _CHUNK, _PACK, _child, _fs, _mkdir, _parts, _space,
                                PackDownloadError)
    count, cap = wire["files"], wire["expandedSize"]
    if not 0 <= count <= _COUNT or not 0 <= cap <= _PACK:
        raise PackDownloadError("gamedata_integrity")
    _space(stage, cap)
    paths, tree = {}, {}
    total = nodes = name_bytes = 0
    try:
        with _fs(archive.open, "rb") as f:
            src = _Reader(f, check)
            if src.exact(len(_MAGIC)) != _MAGIC:
                raise PackDownloadError("gamedata_archive")
            for _ in range(count):
                check()
                n, size = _HEADER.unpack(src.exact(_HEADER.size))
                total += size
                name_bytes += n
                if not 0 < n <= 4096 or total > cap or name_bytes > 12 * 1024**2:
                    raise PackDownloadError("gamedata_integrity")
                name = src.exact(n).decode("utf-8")
                parts = _parts(name)  # same DOS names, traversal, ADS and Unicode checks as the ZIP reader
                parent = tree
                for i, part in enumerate(parts):
                    key = part.casefold()
                    directory = i < len(parts) - 1
                    if key not in parent:
                        nodes += 1
                        if nodes > _COUNT * 2:
                            raise PackDownloadError("gamedata_archive")
                        parent[key] = (part, {} if directory else None)
                    else:
                        spelling, children = parent[key]
                        if spelling != part or not directory or children is None:
                            raise PackDownloadError("gamedata_archive")
                    parent = parent[key][1]
                target = _child(stage, name)  # also rejects reparse points
                _mkdir(target.parent)
                digest, remaining = hashlib.sha256(), size
                with _fs(target.open, "xb") as dst:
                    while remaining:
                        check()
                        block = src.read(min(_CHUNK, remaining))
                        if not block:
                            raise PackDownloadError("gamedata_integrity")
                        remaining -= len(block)
                        digest.update(block)
                        dst.write(block)
                if digest.digest() != src.exact(32):
                    raise PackDownloadError("gamedata_integrity")
                paths[name] = [size, digest.hexdigest()]
            if total != cap:
                raise PackDownloadError("gamedata_integrity")
            src.finish()  # reject extra files, extra plaintext, padding and concatenated XZ streams
    except (lzma.LZMAError, UnicodeError, EOFError, struct.error):
        raise PackDownloadError("gamedata_integrity") from None
    return paths
