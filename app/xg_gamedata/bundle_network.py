"""Public bundle metadata and GitHub transfer. No service opener, cookies, credentials or global opener."""
from __future__ import annotations

import os
import re
import stat
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote_to_bytes, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from . import pack_download as pack
from .pack_stream import RetryTransfer, Stream

NOTICE_URL = "https://auth.dantarian.top/app/gamedata-latest.json"
REPO = "that-sky-project/that-sky-companionAI"
_ASSETS = {"objects.githubusercontent.com", "release-assets.githubusercontent.com"}
_LIMIT = 2 * 1024**3
_NOTICE_BYTES = 32 * 1024
_HOPS = 5
_IDLE, _HEADER, _LIVE = pack._IDLE, pack._HEADER, pack._LIVE
_BACKOFF = pack._BACKOFF[:3]        # one original attempt + three reconnects; other sources are always available
Error = pack.PackDownloadError


class _ManualRedirect(HTTPRedirectHandler):
    """Return the first response; don't let urllib follow Location with the parent request."""

    def http_error_302(self, req, fp, code, msg, headers):
        return fp

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _transport():
    # Empty proxy map, no password manager, NO CookieJar, no auth handler or app session.
    return build_opener(ProxyHandler({}), _ManualRedirect())


def _clean_uri(url, code):
    if (not isinstance(url, str) or len(url) > 16384 or
            any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in url) or
            re.search(r"%(?![0-9a-fA-F]{2})", url) or
            re.search(r"%(?:0[0-9a-f]|1[0-9a-f]|7f|5c)", url, re.I)):
        raise Error(code)
    try:
        u = urlsplit(url)
        if (not url.startswith("https://") or u.scheme != "https" or not u.hostname
                or u.netloc != u.hostname or u.fragment or "#" in url):
            raise ValueError
        return u
    except ValueError:
        raise Error(code) from None


def validate_quark_url(url):
    u = _clean_uri(url, "bundle_quark_url")
    if (u.netloc != "pan.quark.cn" or not re.fullmatch(r"/s/[A-Za-z0-9_-]{1,128}", u.path)
            or not re.fullmatch(r"pwd=[A-Za-z0-9_-]{1,32}", u.query)):
        raise Error("bundle_quark_url")
    return url


def _github(url, name, tag):
    code = "bundle_github_url"
    u = _clean_uri(url, code)
    prefix = "/" + REPO + "/releases/download/" + tag + "/"
    if u.netloc != "github.com" or u.query or "?" in url or not u.path.startswith(prefix):
        raise Error(code)
    try:
        leaf = unquote_to_bytes(u.path[len(prefix):]).decode("utf-8")
    except (UnicodeError, ValueError):
        raise Error(code) from None
    if leaf != name:
        raise Error(code)
    return "https://github.com" + prefix + quote(name, safe="")


def validate_notice(doc):
    code = "bundle_notice_invalid"
    try:
        if not isinstance(doc, dict) or type(doc["schema"]) is not int or doc["schema"] != 1:
            raise ValueError
        build = doc["build"]
        if not pack._BUILD.fullmatch(build) or build.endswith(".") or pack._dos(build):
            raise ValueError
        sha, manifest = doc["sha256"], doc["manifestSha256"]
        if not pack._DIGEST.fullmatch(sha) or not pack._DIGEST.fullmatch(manifest):
            raise ValueError
        name = f"XiaoGuang-gamedata-{build}-{manifest[:8].lower()}.zip"
        tag = f"gamedata-{build}-{manifest[:8].lower()}"
        if doc["fileName"] != name or type(doc["size"]) is not int or not 22 <= doc["size"] <= _LIMIT:
            raise ValueError
        published, notes = doc["published"], doc["notes"]
        if (not isinstance(published, str) or not 0 < len(published.strip()) <= 96 or len(published) > 96
                or any(ord(c) < 32 for c in published) or not isinstance(notes, str) or len(notes) > 2048
                or any(ord(c) < 32 and c not in "\n\r\t" for c in notes)):
            raise ValueError
        return dict(schema=1, build=build, manifestSha256=manifest.lower(), fileName=name, size=doc["size"],
                    sha256=sha.lower(), published=published, notes=notes,
                    url=validate_quark_url(doc["url"]), github=_github(doc["github"], name, tag))
    except (KeyError, ValueError, TypeError):
        raise Error(code) from None


def _request(opener, url, offset=0):
    # Each hop is newly constructed from an explicit header allowlist. Never forward any original request.
    headers = {"Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    try:
        return opener.open(Request(url, headers=headers, method="GET"), timeout=_IDLE)
    except HTTPError as exc:
        with exc:
            status = exc.code
            value = (exc.headers or {}).get("Retry-After", "")
        if status in (408, 429) or 500 <= status <= 599:
            after = int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]{1,8}", value) else 0
            raise RetryTransfer("http_" + str(status), after) from None
        if status == 416 and offset:
            raise RetryTransfer("http_416") from None
        raise Error("bundle_github_failed") from None
    except URLError as exc:
        raise RetryTransfer("header_timeout" if isinstance(exc.reason, TimeoutError) else "network") from None


def fetch_notice():
    opener = _transport()
    try:
        with Stream(lambda: _request(opener, NOTICE_URL), lambda: None, 16*1024, _LIVE, _LIVE, _LIVE) as src:
            if src.status != 200 or src.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise Error("bundle_notice_unavailable")
            raw = bytearray()
            while data := src.read():
                if len(raw) + len(data) > _NOTICE_BYTES:
                    raise Error("bundle_notice_invalid")
                raw.extend(data)
    except (OSError, RetryTransfer):
        raise Error("bundle_notice_unavailable") from None
    except Error as exc:
        if exc.code not in ("bundle_notice_invalid", "bundle_notice_unavailable"):
            raise Error("bundle_notice_unavailable") from None
        raise
    try:
        return validate_notice(pack._decode(raw))
    except (ValueError, UnicodeError, RecursionError):
        raise Error("bundle_notice_invalid") from None


def _open_asset(opener, start, offset):
    url = start
    for hop in range(_HOPS + 1):
        r = _request(opener, url, offset)
        if r.status not in (301, 302, 303, 307, 308):
            return r
        with r:
            # Reject ambiguous/missing locations as well as http, userinfo, ports and deceptive names.
            locations = r.headers.get_all("Location", []) if hasattr(r.headers, "get_all") else [r.headers.get("Location")]
            if hop == _HOPS or len(locations) != 1:
                raise Error("bundle_github_url")
            loc = locations[0]
            if not isinstance(loc, str) or not loc or any(ord(c) <= 32 or c == "\\" for c in loc):
                raise Error("bundle_github_url")
            try:
                nxt = urljoin(url, loc)
            except ValueError:
                raise Error("bundle_github_url") from None
            if _clean_uri(nxt, "bundle_github_url").netloc not in _ASSETS or not nxt.isascii():
                raise Error("bundle_github_url")
            url = nxt
    raise Error("bundle_github_url")


def _regular_size(path, *, private=False):
    pack._check_link(path)
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or (private and st.st_nlink != 1):
        raise Error("gamedata_storage")
    return st.st_size


def _publish(part, final):
    # Never replace a manually supplied ZIP if it appeared in the meantime.
    try:
        if os.name == "nt":
            os.rename(part, final)
        else:
            os.link(part, final)
            part.unlink()
    except FileExistsError:
        raise Error("bundle_github_conflict") from None


def download_github(notice, folder, *, progress=None, transfer_event=None, cancelled=None):
    doc = validate_notice(notice)      # don't trust stale/UI-supplied metadata; caller separately pins it to the approval
    root = pack._long_path(folder)
    try:
        with pack._writer(root):
            return _download(doc, root, progress, transfer_event, cancelled)
    except OSError:
        raise Error("gamedata_storage") from None


def _download(doc, root, progress, transfer_event, cancelled):
    name, total, digest = doc["fileName"], doc["size"], doc["sha256"]
    final = pack._child(root, name)
    part = pack._child(root, ".github-" + digest + ".part")
    opener = _transport()
    wire = 0
    hint = False
    def check():
        if cancelled and cancelled():
            raise Error("gamedata_cancelled")
    def event(phase, attempt, reason="", wait=0.0):
        if transfer_event:
            transfer_event(dict(phase=phase, pack=name, label="GitHub 开局数据", attempt=attempt,
                                reason=reason, retryIn=wait, wireBytes=wire, suggestQuark=hint))
    def report(n):
        if progress:
            progress(name, n, total)
    def valid(path):
        with path.open("rb") as f:
            return pack._hash(f, check) == (total, digest)
    check()
    existing = _regular_size(final)
    if existing is not None:
        event("verify", 1)
        if existing != total or not valid(final):
            raise Error("bundle_github_conflict")
        report(total)
        return pack._public_path(final)

    full = False
    started_retry = None
    for attempt in range(1, len(_BACKOFF) + 2):
        check()
        size = _regular_size(part, private=True)
        offset = size or 0
        if offset > total:
            part.unlink()   # private part of this exact immutable digest, not the user's download
            offset = 0
            size = None
        event("download", attempt)
        report(offset)
        if offset < total:
            try:
                rng = 0 if full else offset
                with Stream(lambda: _open_asset(opener, doc["github"], rng), check, pack._CHUNK, _IDLE, _HEADER) as src:
                    if src.status == 200:
                        n = 0
                    elif (src.status == 206 and rng and
                          src.headers.get("Content-Range") == f"bytes {offset}-{total-1}/{total}"):
                        n = offset
                    else:
                        raise Error("bundle_github_digest")
                    length = src.headers.get("Content-Length")
                    if (src.headers.get("Content-Encoding", "identity").lower() != "identity"
                            or length is not None and (not re.fullmatch(r"[0-9]{1,20}", length) or int(length) != total-n)):
                        raise Error("bundle_github_digest")
                    pack._space(root, total - offset)
                    with part.open("r+b" if size is not None else "xb") as dst:
                        st = os.fstat(dst.fileno())
                        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size != offset:
                            raise Error("gamedata_storage")
                        dst.seek(n)
                        while chunk := src.read():
                            if n + len(chunk) > total:
                                raise Error("bundle_github_digest")
                            dst.write(chunk); n += len(chunk); wire += len(chunk)
                            report(max(n, offset)); event("download", attempt)
                        dst.flush(); os.fsync(dst.fileno())
                    if n != total:
                        raise RetryTransfer("short_read")
            except RetryTransfer as exc:
                if exc.code == "http_416":
                    full = True     # anomalous range response; do not destroy prefix if full retry fails
                now = time.monotonic()
                if started_retry is None:
                    started_retry = now
                hint = hint or exc.code in ("stall", "header_timeout") or attempt >= 2
                wait = pack._delay(_BACKOFF[attempt-1], exc) if attempt <= len(_BACKOFF) else None
                if wait is None or now + wait > started_retry + pack._RETRY_WINDOW:
                    hint = True; event("retry", attempt, exc.code)
                    raise Error("bundle_github_failed") from None
                event("retry", attempt, exc.code, wait)
                pack._pause(wait, check)
                continue
        event("verify", attempt)
        if not valid(part):
            part.unlink()
            raise Error("bundle_github_digest")
        check()
        _publish(part, final)
        report(total)
        return pack._public_path(final)
    raise Error("bundle_github_failed")

