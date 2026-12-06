"""Generate the static announcement locally from the exact asset distributed via BOTH mirrors."""
from __future__ import annotations
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.parse import quote
import uuid
import zipfile

# Run from the delivered out/ tree to use precisely the new client's validation rules.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "patch-client/app"))
from xg_gamedata.bundle_network import REPO, validate_notice
from xg_gamedata.pack_download import _decode, _manifest


def generate(bundle, url, target, notes="下载或导入开局数据，无需解压。"):
    bundle=Path(bundle); target=Path(target)
    if target.resolve() == bundle.resolve():
        raise ValueError("公告不可覆盖整包")
    with bundle.open('rb') as f:
        stat_before=os.fstat(f.fileno())
        with zipfile.ZipFile(f) as z:
            items=[i for i in z.infolist() if i.filename=="manifest.json"]
            if len(items)!=1 or items[0].file_size>4*1024**2 or items[0].compress_type!=zipfile.ZIP_STORED:
                raise ValueError("整包 manifest.json 不合格")
            raw=z.read(items[0])
        manifest=_manifest(_decode(raw))
        f.seek(0); digest=hashlib.file_digest(f,'sha256').hexdigest()
        st=os.fstat(f.fileno())
        if st.st_size!=stat_before.st_size or st.st_mtime_ns!=stat_before.st_mtime_ns:
            raise ValueError("整包在读取时发生变化")
    h=hashlib.sha256(raw).hexdigest();build=manifest['build']
    name=f'XiaoGuang-gamedata-{build}-{h[:8]}.zip';tag=f'gamedata-{build}-{h[:8]}'
    if bundle.name!=name:raise ValueError(f"整包必须使用原文件名：{name}")
    doc=validate_notice(dict(schema=1,build=build,manifestSha256=h,fileName=name,size=st.st_size,sha256=digest,
        url=url,github=f'https://github.com/{REPO}/releases/download/{tag}/'+quote(name,safe=''),
        published=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),notes=notes))
    target.parent.mkdir(parents=True,exist_ok=True);temp=target.with_name(target.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with temp.open('x',encoding='utf-8',newline='\n') as out:
            json.dump(doc,out,ensure_ascii=False,indent=2);out.write('\n');out.flush();os.fsync(out.fileno())
        os.replace(temp,target)
    finally:temp.unlink(missing_ok=True)
    return doc

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('bundle',type=Path)
    p.add_argument('quark_url');p.add_argument('output_json',type=Path);p.add_argument('--notes',default='下载或导入开局数据，无需解压。')
    a=p.parse_args()
    try:d=generate(a.bundle,a.quark_url,a.output_json,a.notes)
    except (ValueError,KeyError,RuntimeError,OSError,zipfile.BadZipFile) as exc:
        p.exit(2,f"公告未生成：{exc}\n")
    print('公告已生成：',a.output_json,'；',d['size'],'B；SHA-256',d['sha256'])

