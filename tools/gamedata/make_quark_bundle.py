"""Build ONE stored ZIP from a saved /v1/gamedata/manifest response and its immutable pack files.
Usage: python make_quark_bundle.py MANIFEST PACKS OUTPUT
Writes the archive and a .release.txt for the operator. Never phones home / uploads.
"""
from __future__ import annotations
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import quote
from uuid import uuid4
from zipfile import ZipFile, ZipInfo, ZIP_STORED

LIMIT = 2 * 1024**3
CHUNK = 128 * 1024
REPO = "that-sky-project/that-sky-companionAI"
HELP = ("开局数据\r\n不用解压。把完整下载的 .zip 放在小光安装目录（XiaoGuang.exe 所在目录）"
        "下的“开局数据”文件夹。准确位置请在第四步查看或复制。\r\n"
        "然后点击“我放好了，开始导入”。已解压时，保留 manifest.json 和 packs 文件夹在一起。\r\n").encode("utf-8")
DOS = {"CON","PRN","NUL","AUX","CONIN$","CONOUT$"} | {f"{p}{n}" for p in ("COM","LPT") for n in range(1,10)}

def ordinary(path, directory=False):
    s=path.lstat()
    if getattr(s,"st_file_attributes",0)&0x400 or not (stat.S_ISDIR if directory else stat.S_ISREG)(s.st_mode):
        raise ValueError(f"not a regular {'directory' if directory else 'file'}: {path.name}")
    return s

def members(raw):
    def unique(pairs):
        obj={}
        for k,v in pairs:
            if k in obj:raise ValueError("duplicate JSON key")
            obj[k]=v
        return obj
    doc=json.loads(raw,object_pairs_hook=unique)
    b=doc.get("build")
    if (type(doc.get("schema")) is not int or doc["schema"]!=1 or not isinstance(b,str)
        or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}",b) or b.endswith(".")
        or b.split(".")[0].upper() in DOS or not isinstance(doc.get("packs"),dict)):
        raise ValueError("unsupported manifest")
    files={}
    seen=set()
    for pid,m in doc["packs"].items():
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,96}",pid) or pid.upper() in DOS
                or pid.lower() in seen or not isinstance(m,dict)):raise ValueError("invalid pack ID")
        seen.add(pid.lower())
        for ext,rep in [("zip",m)]+([("xz",m["xz"])] if "xz" in m else []):
            if (not isinstance(rep,dict) or type(rep.get("size")) is not int or not 0<rep["size"]<=LIMIT
                    or not isinstance(rep.get("sha256"),str) or not re.fullmatch(r"[0-9a-fA-F]{64}",rep["sha256"])):
                raise ValueError("invalid representation of "+pid)
            files[pid+"."+ext]=(rep["size"],rep["sha256"].lower())
    if not files or len(files)+2>100_000 or sum(x[0] for x in files.values())+len(raw)+len(HELP)>LIMIT:
        raise ValueError("bundle limit (2 GiB / 100,000 entries)")
    for group in [doc.get("data",[]),doc["common"],*doc["maps"].values()]:
        if not isinstance(group,list) or any(p not in doc["packs"] for p in group):raise ValueError("invalid selection")
    return b,files

def info(name):
    # Fixed metadata: reproducible ZIP/SHA even if SCP changed source mtimes.
    i=ZipInfo(name,date_time=(1980,1,1,0,0,0));i.compress_type=ZIP_STORED;i.create_system=3
    i.external_attr=(stat.S_IFREG|0o644)<<16
    return i

def digest(path):
    h=sha256()
    with path.open("rb") as f:
        while chunk:=f.read(CHUNK):h.update(chunk)
    return h.hexdigest()

def make(manifest,packs,out):
    manifest,packs,out=map(Path,(manifest,packs,out))
    if ordinary(manifest).st_size>4*1024**2:raise ValueError("manifest size limit")
    with manifest.open("rb") as f:raw=f.read(4*1024**2+1)
    if len(raw)>4*1024**2:raise ValueError("manifest size limit")
    build,files=members(raw);mp=sha256(raw).hexdigest()
    predicted=json.dumps(json.loads(raw),ensure_ascii=False,allow_nan=False).encode("utf-8")
    note="" if raw==predicted else ("发布前核实：输入字节与材料中服务代码的响应序列化不同。"
         "只有确认此 manifest.json 是服务器实际 HTTP 响应体，才可发布；若来源于磁盘目录，请重取响应体后打包。"
         "本工具保留原字节，不代替线上核验。")
    if note:print(note,file=sys.stderr)
    ordinary(packs,True)
    names=set()
    for p in packs.iterdir():
        if p.name not in files:raise ValueError("unpublished file in packs directory: "+p.name)
        if ordinary(p).st_size!=files[p.name][0]:raise ValueError("wrong pack size: "+p.name)
        names.add(p.name)
    if names!=files.keys():raise ValueError("missing pack(s): "+", ".join(sorted(files.keys()-names)[:16]))
    if out.resolve().is_relative_to(packs.resolve()):raise ValueError("choose an output directory outside packs")
    out.mkdir(parents=True,exist_ok=True);ordinary(out,True)
    stem=f"XiaoGuang-gamedata-{build}-{mp[:8]}";filename=stem+".zip";target=out/filename
    tmp=out/(".bundle-"+uuid4().hex+".tmp");txttmp=out/(".release-"+uuid4().hex+".tmp")
    try:
        with ZipFile(tmp,"x",compression=ZIP_STORED) as dst:
            dst.writestr(info("manifest.json"),raw)
            for name,(size,expected) in sorted(files.items()):
                h=sha256();n=0
                with (packs/name).open("rb") as src,dst.open(info("packs/"+name),"w") as item:
                    while block:=src.read(CHUNK):
                        n+=len(block)
                        if n>size:raise ValueError("pack changed: "+name)
                        h.update(block);item.write(block)
                if n!=size or h.hexdigest()!=expected:raise ValueError("pack SHA/size mismatch: "+name)
            dst.writestr(info("说明.txt"),HELP)
        size=tmp.stat().st_size
        if size>LIMIT:raise ValueError("stored ZIP exceeds 2 GiB limit")
        sha=digest(tmp)
        if target.exists():
            if ordinary(target).st_size!=size or digest(target)!=sha:raise ValueError("output already exists with different SHA")
        else:os.replace(tmp,target)
        tag=f"gamedata-{build}-{mp[:8]}"
        gh=f'gh release create "{tag}" "./{filename}" --repo {REPO} --title "开局数据 {build}" --notes "开局数据整包" --latest=false'
        result=dict(schema=1,build=build,manifestSha256=mp,fileName=filename,size=size,sha256=sha,
                    github=f"https://github.com/{REPO}/releases/download/{tag}/{quote(filename)}")
        txttmp.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n"+note+"\n\n# 在输出目录运行（本工具未执行）：\n"+gh+"\n",encoding="utf-8")
        os.replace(txttmp,out/(stem+".release.txt"))
        return result,gh
    finally:tmp.unlink(missing_ok=True);txttmp.unlink(missing_ok=True)

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument("manifest");parser.add_argument("packs");parser.add_argument("output")
    a=parser.parse_args()
    try:d,command=make(a.manifest,a.packs,a.output)
    except (OSError,ValueError,KeyError,TypeError) as e:parser.exit(1,f"整包未生成或未更新：{e}\n")
    print(json.dumps(d,ensure_ascii=False,indent=2),"\n"+command)

