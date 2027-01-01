"""Only fixed, user-visible bundle locations. No searches through profiles or arbitrary paths."""
from __future__ import annotations
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
import sys
import uuid

_NAME = re.compile(r"XiaoGuang-gamedata-[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}-[0-9a-f]{8}\.zip\Z")
_MAX_SCAN = 4096
# Release pins identify a local candidate, never a substitute for the service manifest.
BUNDLED_NAME = "XiaoGuang-gamedata-433999-71eede48.zip"
BUNDLED_SIZE = 506391165
BUNDLED_SHA256 = "c10373195c9c88f305075c4d1772bab3a50087e07fd0b6e8198738a05be8bb94"


def _install_dir():
    if getattr(sys, "frozen", False) and Path(sys.executable).name.casefold() == "xiaoguang.exe":
        return Path(sys.executable).resolve().parent
    from xg_paths import INSTALL_ROOT
    return Path(INSTALL_ROOT).resolve()  # installed app/ is alongside XiaoGuang.exe; not cwd or DATA


def _kind(path):
    try:
        s = path.lstat()
        if stat.S_ISLNK(s.st_mode) or getattr(s, "st_file_attributes", 0) & 0x400:
            return ""
        return "dir" if stat.S_ISDIR(s.st_mode) else "file" if stat.S_ISREG(s.st_mode) else ""
    except OSError:
        return ""


def inbox():
    root = _install_dir() / "开局数据"
    root.mkdir(exist_ok=True)
    if _kind(root) != "dir":
        raise OSError("unsafe bundle directory")
    return root


def ensure_at_startup():
    try:
        inbox()
        return True
    except OSError:
        return False  # startup stays usable; the UI displays the actual path and corrective action


def _downloads():
    if os.name != "nt":
        return None
    # FOLDERID_Downloads; respects redirection. Never substitute %USERPROFILE%\Downloads.
    dll = ctypes.WinDLL("shell32")
    resolve = dll.SHGetKnownFolderPath
    resolve.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_void_p)]
    resolve.restype = ctypes.c_int32
    guid = ctypes.create_string_buffer(uuid.UUID("374DE290-123F-4565-9164-39C4925E467B").bytes_le)
    result = ctypes.c_void_p()
    try:
        if resolve(ctypes.byref(guid), 0x4000, None, ctypes.byref(result)) != 0 or not result.value:
            return None
        return Path(ctypes.wstring_at(result))
    finally:
        if result.value:
            free = ctypes.WinDLL("ole32").CoTaskMemFree
            free.argtypes = [ctypes.c_void_p]; free.restype = None
            free(result)


def _expanded(folder):
    return (_kind(folder) == "dir" and _kind(folder / "manifest.json") == "file"
            and _kind(folder / "packs") == "dir")


def detect(file_name=None):
    """Quick probe (no archive reads, no network), intended for a background worker."""
    expected = file_name if isinstance(file_name, str) and _NAME.fullmatch(file_name) else None
    root = _install_dir() / "开局数据"
    result = dict(folder=str(root), path="", kind="", isCurrent=False, canDelete=False, wrongName=False)
    try:
        root = inbox()
    except OSError:
        result.update(code="bundle_folder_unavailable")
        root = None

    def hit(p, kind, current=False):
        return dict(result, path=str(p), kind=kind, isCurrent=current,
                    canDelete=kind == "zip" and root is not None and p.parent == root)
    # Only supersede known obsolete notices, not a future release.
    if root is not None and (not expected or expected == BUNDLED_NAME
                             or expected == "XiaoGuang-gamedata-433999-0244a289.zip"
                             or expected.startswith("XiaoGuang-gamedata-421629-")):
        candidate = root / BUNDLED_NAME
        try:
            if _kind(candidate) == "file" and candidate.lstat().st_size == BUNDLED_SIZE:
                return dict(hit(candidate, "zip", expected == BUNDLED_NAME), bundled=True)
        except OSError:
            pass
    if root is not None and expected:
        p = root / expected
        if _kind(p) == "file":
            return hit(p, "zip", True)
        for name in (p.stem, p.name):  # common "extract to <archive stem>" tools
            sub = root / name
            if _expanded(sub):
                return hit(sub, "directory", True)
    if root is not None and _expanded(root):
        return hit(root, "directory")  # embedded manifest, not directory name, identifies the version
    if expected:
        try:
            downloads = _downloads()
            if downloads and downloads.is_absolute() and _kind(downloads) == "dir":
                p = downloads / expected
                if _kind(p) == "file":
                    return hit(p, "zip", True)
        except OSError:
            pass
    if root is not None:
        # Only the inbox allows legacy candidates; never enumerate the user's Downloads.
        found = []
        partial_layout = _kind(root / "manifest.json") == "file" or _kind(root / "packs") == "dir"
        try:
            with os.scandir(root) as it:
                for i, entry in enumerate(it):
                    if i >= _MAX_SCAN:
                        result["code"] = "bundle_folder_crowded"
                        break
                    p = root / entry.name
                    if _NAME.fullmatch(p.name) and _kind(p) == "file":
                        found.append((p, "zip"))
                    elif (_NAME.fullmatch(p.name + ".zip") or _NAME.fullmatch(p.name)) and _expanded(p):
                        found.append((p, "directory"))
                    elif (_NAME.fullmatch(p.name + ".zip") or _NAME.fullmatch(p.name)) and _kind(p) == "dir":
                        partial_layout = True
                    elif p.suffix.lower() == ".zip" and _kind(p) == "file":
                        result["wrongName"] = True
            if found:
                def order(item):
                    try:
                        return (item[0].lstat().st_mtime_ns, item[0].name)
                    except OSError:
                        return (0, "")
                p, kind = max(found, key=order)
                return hit(p, kind)
            if partial_layout and not result.get("code"):
                result["code"] = "bundle_incomplete"
        except OSError:
            result["code"] = "bundle_folder_unavailable"
    return result


@dataclass(frozen=True)
class _DeleteReceipt:
    name: str
    identity: tuple


def _identity(s):
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)


def deletion_receipt(path):
    """Capture BEFORE import. Only a regular standalone ZIP immediately in the inbox is eligible."""
    try:
        p = Path(path)
        root = inbox()
        if not _NAME.fullmatch(p.name) or not p.is_absolute():
            return None
        if p.parent != root:
            if not str(p).startswith("\\\\?\\") or not p.parent.samefile(root):
                return None
        p = root / p.name
        if _kind(p) != "file":
            return None
        s = p.lstat()
        if s.st_nlink != 1 or not s.st_ino:
            return None
        return _DeleteReceipt(p.name, _identity(s))
    except (OSError, ValueError, TypeError):
        return None


def _unlink_verified_windows(path, receipt):
    # Delete the checked handle, not a potentially swapped filename. Share read only;
    # check all receipt coordinates using fstat before marking for deletion on close.
    import msvcrt
    from ctypes import wintypes as w
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    create = dll.CreateFileW
    create.argtypes = [w.LPCWSTR,w.DWORD,w.DWORD,w.LPVOID,w.DWORD,w.DWORD,w.HANDLE]
    create.restype = w.HANDLE
    h = create(str(path), 0x80010000, 1, None, 3, 0x00200000, None)
    if h is None or h == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        dll.CloseHandle.argtypes=[w.HANDLE]; dll.CloseHandle(h); raise
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                or info.st_nlink != 1 or _identity(info) != receipt.identity):
            raise ValueError("changed")
        flag = ctypes.c_byte(1)  # FILE_DISPOSITION_INFO.DeleteFile is BOOLEAN (one byte)
        mark = dll.SetFileInformationByHandle
        mark.argtypes=[w.HANDLE,ctypes.c_int,w.LPVOID,w.DWORD];mark.restype=w.BOOL
        if not mark(h, 4, ctypes.byref(flag), ctypes.sizeof(flag)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        os.close(fd)


def delete_bundle(receipt):
    """Caller requires explicit post-success confirmation; never accept a path from the request."""
    if not isinstance(receipt, _DeleteReceipt) or not _NAME.fullmatch(receipt.name):
        return {"ok":False,"code":"bundle_delete_invalid","message":"没有可删除的已导入整包。"}
    try:
        p = inbox() / receipt.name
        if deletion_receipt(p) != receipt:
            raise ValueError("changed")
        if os.name == "nt":
            _unlink_verified_windows(p, receipt)
        else:
            p.unlink()
        return {"ok":True,"message":"已删除开局数据整包，已导入的数据不受影响。"}
    except (ValueError, OSError):
        return {"ok":False,"code":"bundle_delete_changed","message":"文件已变化、正被占用或不可写，未删除。可在文件夹中检查。"}


def open_folder():
    try:
        path = inbox()
        if os.name != "nt":
            raise OSError
        from xg_exec import popen
        buffer = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetWindowsDirectoryW(buffer, len(buffer))
        if not 0 < size < len(buffer):
            raise OSError
        popen([str(Path(buffer.value) / "explorer.exe"), str(path)], shell=False)
        return {"ok":True}
    except OSError:
        return {"ok":False,"code":"bundle_folder_unavailable","message":"资源管理器未能打开目录，请复制上方的完整路径。"}


def open_quark(url):
    from .bundle_network import validate_quark_url
    from .pack_download import PackDownloadError
    try:
        safe = validate_quark_url(url)
        if os.name != "nt":
            raise OSError
        os.startfile(safe, "open")  # user-initiated and validated again at dispatch
        return {"ok":True}
    except (PackDownloadError, ValueError, OSError):
        return {"ok":False,"code":"bundle_quark_url","message":"夸克分享链接无效或浏览器未能打开，请刷新公告。"}

