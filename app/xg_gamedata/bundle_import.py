"""Seed content-addressed pack archives from a local container. Only online metadata authorizes content."""
from contextlib import contextmanager, ExitStack
import errno
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import zipfile
from . import pack_download as d
from .pack_xz import wire_meta

NAME = re.compile(r"XiaoGuang-gamedata-([A-Za-z0-9_-][A-Za-z0-9_.-]{0,95})-([0-9a-f]{8})\.zip\Z")
MEMBER = re.compile(r"([A-Za-z0-9_-]{1,96})\.(zip|xz)\Z")

def error(code):
    raise d.PackDownloadError(code)

def safe_chain(path):
    for p in (*reversed(path.parents),path):
        s=p.lstat()
        if stat.S_ISLNK(s.st_mode) or getattr(s,"st_file_attributes",0)&0x400:error("bundle_unsafe")
    return s

def regular(path,directory=False):
    s=path.lstat()
    if (not (stat.S_ISDIR if directory else stat.S_ISREG)(s.st_mode)
            or getattr(s,"st_file_attributes",0)&0x400):error("bundle_unsafe")
    return s

def local_meta(raw):
    if len(raw)>d._META:error("bundle_unsafe")
    try:
        m=d._decode(raw)
        if (not isinstance(m,dict) or type(m.get("schema")) is not int or m["schema"]!=1
                or not d._BUILD.fullmatch(m.get("build","")) or not m["build"] or m["build"].endswith(".")
                or d._dos(m["build"]) or not isinstance(m.get("packs"),dict)):raise ValueError
    except (ValueError, UnicodeError, TypeError, RecursionError):error("bundle_manifest")
    # m['packs'] is deliberately NOT consulted for verification.
    return m["build"],sha256(raw).hexdigest()

def directory_root(path):
    if (path/"manifest.json").exists():return path
    sub=None
    for n,child in enumerate(path.iterdir()):
        if n>=d._COUNT:error("bundle_unsafe")
        if (NAME.fullmatch(child.name+".zip") or NAME.fullmatch(child.name)) and child.is_dir():
            regular(child,True)
            if (child/"manifest.json").is_file():
                if sub is not None:error("bundle_filename")
                sub=child
    if sub is None:error("bundle_incomplete")
    return sub

@contextmanager
def source(path):
    """Yield (path, build, manifestSHA, name -> size, opener). No extractall, no arbitrary paths."""
    path=Path(os.path.abspath(path))
    with ExitStack() as stack:
        s=safe_chain(path); sizes={}
        if stat.S_ISDIR(s.st_mode):
            path=directory_root(path)
            regular(path,True);manifest=path/"manifest.json";packs=path/"packs"
            regular(packs,True)
            if regular(manifest).st_size>d._META:error("bundle_unsafe")
            with manifest.open("rb") as f:build,digest=local_meta(f.read(d._META+1))
            if path.name.startswith("XiaoGuang-gamedata-") and path.name.removesuffix(".zip")!=f"XiaoGuang-gamedata-{build}-{digest[:8]}":
                error("bundle_filename")
            case=set();total=0
            for n,child in enumerate(packs.iterdir()):
                if n+3>d._COUNT:error("bundle_unsafe")
                if not MEMBER.fullmatch(child.name) or child.name.casefold() in case:error("bundle_unsafe")
                d._parts(child.name)
                size=regular(child).st_size;case.add(child.name.casefold())
                total+=size
                if size>d._PACK or total>d._PACK:error("bundle_unsafe")
                sizes[child.name]=size
            def opener(name):
                p=d._child(packs,name);regular(p)
                return p.open("rb")
        else:
            if not stat.S_ISREG(s.st_mode):error("bundle_unsafe")
            if not NAME.fullmatch(path.name):error("bundle_filename")
            if s.st_size>d._PACK:error("bundle_unsafe")
            f=stack.enter_context(path.open("rb"))
            # Check central directory budget BEFORE ZipFile allocates it; the
            # helper only reads the bounded EOCD tail / ZIP64 locator. Four MiB
            # cannot contain more than 100,000 minimum-sized central headers.
            end=zipfile._EndRecData(f)
            if not end:error("bundle_incomplete")
            if end[0] not in (b"PK\x05\x06",b"PK\x06\x06") or end[1] or end[2] or end[3]!=end[4]:error("bundle_unsafe")
            if end[4]>d._COUNT or not 0<end[5]<=4*1024**2:error("bundle_unsafe")
            z=stack.enter_context(zipfile.ZipFile(f));infos=z.infolist()
            if len(infos)!=end[4] or len(infos)>d._COUNT:error("bundle_unsafe")
            seen=set();total=0;manifest=None;members={}
            for i in infos:
                name=i.filename;fold=name.casefold()
                parts=d._parts(name[:-1] if i.is_dir() else name)
                kind=stat.S_IFMT(i.external_attr>>16)
                if (name!=i.orig_filename or fold in seen or i.flag_bits&1 or i.compress_type!=zipfile.ZIP_STORED
                        or i.compress_size!=i.file_size or kind not in (0,stat.S_IFDIR if i.is_dir() else stat.S_IFREG)
                        or i.create_system==0 and i.external_attr&0x400):error("bundle_unsafe")
                seen.add(fold);total+=i.file_size
                if total>d._PACK:error("bundle_unsafe")
                if name=="manifest.json":
                    if i.file_size>d._META:error("bundle_unsafe")
                    manifest=i
                elif name=="说明.txt":
                    if i.file_size>d._META:error("bundle_unsafe")
                elif name=="packs/" and not i.file_size:pass
                elif len(parts)==2 and parts[0]=="packs" and not i.is_dir() and MEMBER.fullmatch(parts[1]):
                    sizes[parts[1]]=i.file_size;members[parts[1]]=i
                else:error("bundle_unsafe")
            if manifest is None:error("bundle_incomplete")
            with z.open(manifest) as mf:build,digest=local_meta(mf.read(d._META+1))
            if path.name!=f"XiaoGuang-gamedata-{build}-{digest[:8]}.zip":error("bundle_filename")
            def opener(name):return z.open(members[name])
        yield build,digest,sizes,opener

def seed(store,path,purpose,progress,cancelled):
    def check():
        if cancelled and cancelled():error("gamedata_cancelled")
    def emit(label,n):
        if progress:progress(label,n,total)
    try:
        check()
        doc,live_digest=store._live(store._session(),check,with_digest=True)
        selected=d._selection(doc,purpose,None)
        with d._writer(store.root), source(path) as (build,digest,sizes,opener):
            state=store._state()
            d._mkdir(d._child(store.root,"partial"))
            # One writer, fixed staging basename, recover an interrupted copy on next try.
            tmp=d._child(store.root,"partial/bundle-import.tmp")
            d._unlink(tmp)
            try:
                records=store._records_for(doc,state,purpose,selected)
                want={pid for pid in selected if store._available(records.get(pid),doc["packs"][pid],check) is None}
                def variants(pid):
                    legacy=doc["packs"][pid];alt=wire_meta(legacy)
                    return ([("xz",alt)] if alt.get("_xz") else []) + [("zip",legacy)]
                # Scanned local import bytes; never mix estimated network or untrusted metadata in this counter.
                total=sum(sum(meta["size"] for ext,meta in variants(pid) if sizes.get(pid+"."+ext)==meta["size"]) for pid in want)
                done=0
                imported=[];reused=[];bad=[];missing=[]
                for pid in selected:
                    if pid not in want:continue
                    check();emit(pid,done);options=variants(pid)
                    complete=False
                    for ext,meta in options:
                        part=store._partial(meta)
                        if store._partial_size(part)==meta["size"]:
                            with d._fs(part.open,"rb") as f:size,actual=d._hash(f,check)
                            if size==meta["size"] and actual==meta["sha256"]:
                                complete=True;reused.append(pid);break
                            d._unlink(part)
                    budget=sum(meta["size"] for ext,meta in options if sizes.get(pid+"."+ext)==meta["size"])
                    if complete:
                        done+=budget;emit(pid,done);continue
                    suspect=False;start=done
                    for ext,meta in options:
                        name=pid+"."+ext
                        if name not in sizes:continue
                        if sizes[name]!=meta["size"]:
                            suspect=True;continue
                        part=store._partial(meta);d._space(store.root,meta["size"])
                        h=sha256();n=0
                        try:
                            with opener(name) as src,d._fs(tmp.open,"xb") as dst:
                                while block:=src.read(d._CHUNK):
                                    check()
                                    n+=len(block)
                                    if n>meta["size"]:break
                                    dst.write(block);h.update(block);emit(pid,done+n)
                                if n==meta["size"] and h.hexdigest()==meta["sha256"]:
                                    dst.flush();os.fsync(dst.fileno())
                                else:suspect=True
                            if n==meta["size"] and h.hexdigest()==meta["sha256"]:
                                d._fs(os.replace,tmp,part);complete=True;imported.append(pid)
                        except (zipfile.BadZipFile,EOFError,FileNotFoundError):suspect=True
                        finally:d._unlink(tmp)
                        done+=meta["size"]
                        if complete:break
                    done=start+budget;emit(pid,done)
                    if not complete:
                        missing.append(pid)
                        if suspect:bad.append(pid)
                check()
                plan=store._plan(doc,state,purpose,None,None,check)[0]
                by_id={i["id"]:i for i in plan["packs"]}
                missing_bytes=0;pending=[];wire_seen=set()
                for pid in missing:
                    item=by_id.get(pid)
                    if item is None:continue
                    part=store._partial(item);cached=store._partial_size(part)
                    # A later local member may have supplied this exact archive under another ID.
                    if cached==item["size"]:
                        with d._fs(part.open,"rb") as src:n,actual=d._hash(src,check)
                        if n==item["size"] and actual==item["sha256"]:
                            reused.append(pid);continue
                    pending.append(pid)
                    if item["sha256"] not in wire_seen:
                        missing_bytes+=item["size"]-(cached if 0<=cached<item["size"] else 0)
                        wire_seen.add(item["sha256"])
                missing=pending
                return dict(build=doc["build"],bundleBuild=build,stale=digest!=live_digest,
                            imported=imported,reused=reused,missing=missing,mismatch=bad,missingBytes=missing_bytes,
                            plan=plan,manifestSha256=live_digest,bundleManifestSha256=digest)
            finally:d._unlink(tmp)
    except d.PackDownloadError as e:
        if e.code=="gamedata_archive":error("bundle_unsafe")
        raise
    except (zipfile.BadZipFile,EOFError,FileNotFoundError):error("bundle_incomplete")
    except (UnicodeError,ValueError,NotImplementedError,OverflowError):error("bundle_unsafe")
    except OSError as e:
        if e.errno==errno.ENOSPC or getattr(e,"winerror",0) in (39,112):error("gamedata_space")
        error("gamedata_storage")

