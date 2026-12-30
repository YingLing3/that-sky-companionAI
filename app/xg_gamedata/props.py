"""Restore reviewed collision candidates after checking a user-selected local APK.

A versioned, read-only generated catalog and its geometry shards ship with the app.
The APK, original source meshes and account data are not bundled.
Unknown APK identities fail closed; generated data belongs to the user's versioned data directory.
"""
from __future__ import annotations
from pathlib import Path
import hashlib
import json
import os
import shutil
import tempfile
import uuid
import zipfile

BUILD = 433999
VERSION = '0.17.1'
REVIEWED_CATALOG = '1741619557bc57ff44bd006c26087089f486dc2c763914054de012dfad982a2d'
REVIEWED_MARKER = 'd5bec02fc068331b9d9ef2e92d5102a46f5c6c308e2c913012a03b21ee11eac3'
# T232 validates all 7,300 props-related members; T233 used a distinct 452-member
# subset for its own source audit. Never replace either digest with the other.
REVIEWED_MEMBERS = '157e1aec5397ceeb75bfea6d0ce66ba7f80cd43463eeee4d0726ebc59b2bfa12'
SCHEMA = 'xg-props-generation-v1'

class PropGenerationError(RuntimeError):
    def __init__(self, code, message=None):
        self.code = str(code)
        super().__init__(message or self.code)

def _sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        while block:=stream.read(8*1024*1024):h.update(block)
    return h.hexdigest()

def _local(path):
    raw=Path(path).absolute()
    if str(raw).startswith(('\\\\','//')):
        raise PropGenerationError('props_local_path_required')
    for component in (raw,*raw.parents):
        if component.is_symlink() or (hasattr(component,'is_junction') and component.is_junction()):
            raise PropGenerationError('props_link_rejected')
    return raw.resolve()

def _write(path,doc):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.tmp')
    raw=(json.dumps(doc,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n').encode('utf8')
    with temporary.open('wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
    os.replace(temporary,path)
    return hashlib.sha256(raw).hexdigest()

def load_runtime_catalog(local, *, expected_build=None):
    """冷加载：整份验收，绝不拼接两个来源，也不把随包目录用作生成目标。"""
    import xg_paths
    from skyterrain.props import load_generated_catalog

    if expected_build is None:
        from qfsky.version_profile import CURRENT_BUILD
        build = xg_paths.GAME_VERSION.rsplit('-', 1)[-1]
        expected_build = int(build) if build.isdecimal() else CURRENT_BUILD
    try:
        return local, load_generated_catalog(local, expected_build=expected_build)
    except (OSError, ValueError, TypeError, OverflowError):
        bundled = xg_paths.BUNDLED_PROP_ASSETS
        if expected_build == BUILD:
            return bundled, _reviewed_bundle(bundled)
        return bundled, load_generated_catalog(bundled, expected_build=expected_build)


def _reviewed_bundle(bundled):
    """Reject a coherent but unreviewed replacement of the bundled export."""
    from skyterrain.props import load_generated_catalog
    catalog = load_generated_catalog(bundled, expected_build=BUILD)
    if (_sha(bundled / 'generation.json') != REVIEWED_MARKER
            or _sha(bundled / 'catalog.json') != REVIEWED_CATALOG):
        raise ValueError('props_bundle_pin')
    return catalog


def validate_generated(output_dir, expected_build=None):
    """Read-only validation shared with the runtime, including every shard pin."""
    result=dict(ready=False,count=0,known=0,code='props_missing',message='尚未生成本版本道具',warnings=[])
    try:
        root=_local(output_dir)
        from skyterrain.props import load_generated_catalog
        catalog=load_generated_catalog(root,expected_build=BUILD if expected_build is None else expected_build)
        marker=json.loads((root/'generation.json').read_text(encoding='utf8'))
        # load_catalog returns an internal store, not the public index.
        index=json.loads((root/'catalog.json').read_text(encoding='utf8'))
        known=len(index['props']);count=sum(v.get('status')=='ready' for v in index['props'].values())
        counts=marker.get('counts',{})
        if (type(counts.get('ready')) is not int or type(counts.get('known')) is not int
                or counts['ready']!=count or counts['known']!=known):
            raise ValueError('props_generated_counts_mismatch')
        result.update(ready=True,count=count,known=known,code='ready',message='本机道具目录已生成并校验',warnings=marker.get('warnings',[]))
    except (OSError,ValueError,TypeError,KeyError,PropGenerationError) as exc:
        result.update(code=getattr(exc,'code',str(exc)),message='道具尚未完成或已损坏，需从本机 APK 重新生成')
    return result

def _build(apk, scratch, progress):
    from .apk_identity import validate_apk_members
    progress(dict(stage='validate',message='正在校验 APK 原生库与道具资源子集'))
    stat=apk.stat()
    checked=validate_apk_members(apk, consumers=('props',), expected_build=BUILD)
    progress(dict(stage='hash',message='正在记录 APK 来源指纹（不作渠道准入条件）'))
    identity=dict(sha256=_sha(apk),bytes=stat.st_size,native_sha256=checked['native_sha256'],
        build=checked['build'],version=checked['version'],identity_mode=checked['identity_mode'],
        resource_identity_sha256=checked['resource_identity_sha256'],consumer_sha256=checked['consumer_sha256'],
        apk_archive_directory_sha256=checked['apk_archive_directory_sha256'],
        reference_apk_archive_directory_sha256=checked['reference_apk_archive_directory_sha256'])
    if BUILD == 421629 and VERSION == '0.16.8':
        return _extract_archive(apk, scratch, progress, identity, stat)
    # T233 did not release a 433999 native extraction policy. Use its exact
    # reviewed static export after validating the local APK rather than applying
    # 421629 native contracts to a new build or re-enabling quarantined meshes.
    import xg_paths
    if (identity['build'] != BUILD or identity['version'] != VERSION
            or identity['identity_mode'] != 'native-and-resource-members'
            or identity['resource_identity_sha256'] != REVIEWED_MEMBERS
            or identity['consumer_sha256'].get('props') != REVIEWED_MEMBERS):
        raise PropGenerationError('unsupported_apk_geometry_policy')
    with zipfile.ZipFile(apk) as z:
        if len(z.infolist())>100000:raise PropGenerationError('apk_entry_budget')
    progress(dict(stage='restore',message='本机 APK 已匹配，正在恢复已审核的随包道具几何（非重新提取）'))
    source=xg_paths.BUNDLED_PROP_ASSETS
    _reviewed_bundle(source)
    raw=(source/'catalog.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=REVIEWED_CATALOG:
        raise PropGenerationError('props_bundle_pin')
    index=json.loads(raw)
    if index['apk']['native_sha256']!=identity['native_sha256']:
        raise PropGenerationError('unsupported_apk_geometry_policy')
    rows=index['props']
    ready={name:row for name,row in rows.items() if row['status']=='ready'}
    if len(ready)!=171 or len(rows)!=527:
        raise PropGenerationError('reviewed_ready_set_count_mismatch')
    for name,row in ready.items():
        rel=row['shard']
        if rel!=f'all/runtime/{name}.json':
            raise PropGenerationError('props_generated_shard_path')
        target=scratch/rel
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source/rel,target)
    if apk.stat().st_size!=stat.st_size or apk.stat().st_mtime_ns!=stat.st_mtime_ns:
        raise PropGenerationError('apk_changed_during_generation')
    identity['reviewed_catalog_sha256']=REVIEWED_CATALOG
    return index,identity


def _extract_archive(apk, scratch, progress, identity, stat):
    """Original extraction policy, never selected by the 433999 build."""
    from collections import Counter
    from .prop_build.extract import build_all_index
    from .prop_build.budget import extend
    if identity['build'] != 421629 or identity['version'] != '0.16.8':
        raise PropGenerationError('unsupported_apk_geometry_policy')
    with zipfile.ZipFile(apk) as z:
        if len(z.infolist())>100000:raise PropGenerationError('apk_entry_budget')
        build_all_index(z,identity,scratch/'all',primary_index=scratch/'catalog.json',progress=progress)
    if apk.stat().st_size!=stat.st_size or apk.stat().st_mtime_ns!=stat.st_mtime_ns:
        raise PropGenerationError('apk_changed_during_generation')
    index=json.loads((scratch/'catalog.json').read_text(encoding='utf8'))
    index=extend(scratch,index,progress=progress)
    statuses=dict(Counter(row['status'] for row in index['props'].values()))
    ready=statuses.get('ready',0);known=len(index['props'])
    if ready!=174 or known!=522:
        raise PropGenerationError('reviewed_ready_set_count_mismatch')
    # Only runtime shards and public index are promoted. Never promote raw/review arrays.
    index.pop('manifest',None)
    index['counts'].update(ready=ready,known=known,runtime_status=statuses,runtime_eligible_names=ready,
        runtime_shard_bytes=sum(r['byte_length'] for r in index['props'].values()),
        runtime_vertices=sum(r['vertex_count'] for r in index['props'].values()),
        runtime_triangles=sum(r['triangle_count'] for r in index['props'].values()))
    index['generation_scope']='local APK render-main candidates, not native physics or live placement proof'
    return index,identity

def _remove_tree(path,parent):
    path=_local(path);parent=_local(parent)
    if path==parent or not path.is_relative_to(parent):raise PropGenerationError('props_cleanup_scope')
    if path.exists():shutil.rmtree(path)

def _target_token(target):
    """Only a managed artifact directory may be replaced; detect intervening edits."""
    _local(target)
    if not target.exists():return None
    if not target.is_dir():raise PropGenerationError('props_output_not_directory')
    entries=list(target.rglob('*'))
    if not entries:return 'empty'
    try:managed=json.loads((target/'generation.json').read_text(encoding='utf8')).get('schema')==SCHEMA
    except (OSError,ValueError,AttributeError):managed=False
    if not managed:raise PropGenerationError('props_unmanaged_output_rejected')
    try:
        index=json.loads((target/'catalog.json').read_text(encoding='utf8'))
        allowed={'catalog.json','generation.json'}
        for name,row in index['props'].items():
            if row.get('status')=='ready':
                rel=row.get('shard')
                if rel!=f'all/runtime/{name}.json':raise ValueError('unmanaged shard')
                allowed.add(rel)
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        raise PropGenerationError('props_unmanaged_output_rejected','道具索引已损坏或目录含非托管文件，请先清理道具后重建') from None
    records=[]
    for path in entries:
        _local(path)
        rel=path.relative_to(target).as_posix()
        if path.is_dir():
            if rel not in ('all','all/runtime'):raise PropGenerationError('props_unmanaged_output_rejected')
            continue
        if rel not in allowed:
            raise PropGenerationError('props_unmanaged_output_rejected')
        stat=path.stat();records.append((rel,stat.st_size,stat.st_mtime_ns))
    return hashlib.sha256(json.dumps(sorted(records)).encode()).hexdigest()

def _publish(stage,target,*,expected_target=None):
    """Validate before calling. Rename old/new directories; rollback on any failed promotion."""
    parent=target.parent;backup=parent/(target.name+'.previous-'+uuid.uuid4().hex)
    old=False
    try:
        _local(target);_local(stage)
        if _target_token(target)!=expected_target:raise PropGenerationError('props_output_changed_during_generation')
        if target.exists():os.replace(target,backup);old=True
        os.replace(stage,target)
    except BaseException:
        if old and not target.exists():os.replace(backup,target)
        raise
    if old:
        try:_remove_tree(backup,parent)
        except Exception:return '旧道具目录备份清理失败：'+backup.name+'；新完整目录已提交。'
    return None

def _acquire_lock(lock, workspace):
    # A terminated task must not permanently poison generation. An unreadable or
    # live owner remains busy; never signal/terminate a process from this helper.
    import psutil
    token=uuid.uuid4().hex
    body=dict(pid=os.getpid(),create_time=psutil.Process().create_time(),token=token,workspace=workspace.name)
    for attempt in range(2):
        try:
            fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
        except FileExistsError:
            try:
                with lock.open('rb') as f:raw=f.read(4097)
                if len(raw)>4096:raise ValueError('lock budget')
                old=json.loads(raw);pid=old['pid'];created=old['create_time']
                if type(pid) is not int or pid<=0 or type(created) not in (int,float):raise ValueError('lock identity')
                try:stale=abs(psutil.Process(pid).create_time()-created)>.01
                except psutil.NoSuchProcess:stale=True
                except (psutil.AccessDenied,OSError):stale=False
                if not stale or lock.read_bytes()!=raw:raise ValueError('live or changed')
                previous=old.get('workspace','')
                if (isinstance(previous,str) and Path(previous).name==previous
                        and previous.startswith('.'+lock.name.removesuffix('.generation.lock')+'-build-')):
                    _remove_tree(lock.parent/previous,lock.parent)
                lock.unlink()
            except (OSError,ValueError,KeyError,TypeError):
                raise PropGenerationError('props_generation_busy') from None
            continue
        else:
            with os.fdopen(fd,'w',encoding='utf8') as f:
                json.dump(body,f);f.flush();os.fsync(f.fileno())
            return token
    raise PropGenerationError('props_generation_busy')

def generate(apk_path,output_dir=None,*,progress=None):
    """Build in a sibling staging directory and publish only a complete checked catalog."""
    if output_dir is None:
        import xg_paths
        output_dir=xg_paths.PROP_ASSETS
    import xg_paths
    apk=_local(apk_path);target=_local(output_dir)
    if target.is_relative_to(_local(xg_paths.BUNDLED_PROP_ASSETS)):
        raise PropGenerationError('props_output_is_bundle')
    if not apk.is_file():raise PropGenerationError('apk_not_found')
    if apk==target or apk.is_relative_to(target):raise PropGenerationError('props_output_contains_input')
    target.parent.mkdir(parents=True,exist_ok=True)
    _local(target.parent)
    expected_target=_target_token(target)
    lock=target.parent/(target.name+'.generation.lock')
    workspace_path=target.parent/('.'+target.name+'-build-'+uuid.uuid4().hex)
    token=_acquire_lock(lock,workspace_path)
    workspace=None
    cleanup_warnings=[]
    callback=progress if callable(progress) else lambda event:None
    try:
        workspace=workspace_path;workspace.mkdir()
        scratch=workspace/'scratch';scratch.mkdir()
        index,identity=_build(apk,scratch,callback)
        publish=workspace/'publish';publish.mkdir()
        for name,row in index['props'].items():
            if row['status']!='ready':continue
            path=Path(row['shard'])
            if path.is_absolute() or '..' in path.parts or path.as_posix()!=f'all/runtime/{name}.json':
                raise PropGenerationError('props_generated_shard_path')
            dest=publish/path;dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(scratch/path,dest)
        catalog_sha=_write(publish/'catalog.json',index)
        counts=dict(ready=sum(r['status']=='ready' for r in index['props'].values()),known=len(index['props']))
        warnings=cleanup_warnings
        warnings.extend(['仅渲染主网格候选；非原生碰撞认证，运行时仍受姿态、缩放、误差和总预算门限制。',
            '其余道具按歧义、动画、未验证部件或几何预算等原因保持禁用。'])
        marker=dict(schema=SCHEMA,status='complete',build=BUILD,version=VERSION,apk_sha256=identity['sha256'],
            counts=counts,ready=counts['ready'],known=counts['known'],catalog_sha256=catalog_sha,warnings=warnings,
            native_sha256=identity.get('native_sha256'),resource_identity_sha256=identity.get('resource_identity_sha256'),
            apk_archive_directory_sha256=identity.get('apk_archive_directory_sha256'),
            reference_apk_archive_directory_sha256=identity.get('reference_apk_archive_directory_sha256'),
            identity_mode=identity.get('identity_mode'))
        if 'reviewed_catalog_sha256' in identity:
            if catalog_sha != identity['reviewed_catalog_sha256']:
                raise PropGenerationError('props_bundle_pin')
            marker['generation_mode']='restored-reviewed-bundle-after-apk-validation'
            warnings.append('本机 APK 已核验；几何恢复自随包审核目录，未重新提取。')
        _write(publish/'generation.json',marker)
        callback(dict(stage='verify',message='正在校验全部运行时分片'))
        checked=validate_generated(publish,expected_build=BUILD)
        if not checked['ready']:raise PropGenerationError(checked['code'])
        backup_warning=_publish(publish,target,expected_target=expected_target)
        if backup_warning:warnings.append(backup_warning)
        try:callback(dict(stage='complete',**counts))
        except Exception:warnings.append('完成进度回调失败；完整目录已成功提交。')
        return dict(ok=True,catalog=str(target/'catalog.json'),schema=index['schema'],**counts,counts=counts,
            source_apk_sha256=identity['sha256'],resource_identity_sha256=identity.get('resource_identity_sha256'),
            native_sha256=identity.get('native_sha256'),identity_mode=identity.get('identity_mode'),warnings=warnings)
    except PropGenerationError:raise
    except Exception as exc:
        raise PropGenerationError(getattr(exc,'code','props_generation_failed'),str(exc)) from exc
    finally:
        try:
            if workspace is not None:_remove_tree(workspace,target.parent)
        except Exception:
            warning='临时提取目录清理失败：'+workspace.name+'；完整目录提交状态不变。'
            cleanup_warnings.append(warning)
            try:callback(dict(stage='cleanup_warning',message=warning))
            except Exception:pass
        finally:
            try:
                if json.loads(lock.read_text(encoding='utf8')).get('token')==token:lock.unlink()
            except (OSError,ValueError):pass
