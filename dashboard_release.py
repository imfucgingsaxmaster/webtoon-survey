"""Build a separate dashboard branch without changing the source checkout.

Default: validate the selected commit and print a release plan, with no network.
Publish: python dashboard_release.py --source . --revision HEAD --publish

Only refs/heads/dashboard-runtime may be created/fast-forwarded. Its first commit
has no parent, so main's collector archives are not part of the runtime history.
The existing main branch, files, tags and deployed app are never changed here.
"""
from __future__ import annotations
import argparse
import ast
import base64
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
from urllib.parse import urlsplit
import zlib

TARGET_REF='refs/heads/dashboard-runtime'
MANIFEST='DASHBOARD_RELEASE.json'
REQUIRED=(
    'app.py','catalog_ui.py','dashboard_data.py','dashboard_views.py','live_data.py',
    'ranking_ui.py','rankings.py','history_index.py','works.py','publishers.py',
    'trends.py','radar.py','metadata.py','work_profiles.py','notion_export.py',
    'collection_policy.py','refresh_health.py','requirements.txt','catalog_latest.json',
    'metadata_latest.json','history_index.json.gz','detail_seeds.json',
)
OPTIONAL=('.streamlit/config.toml','outputs/summary.pdf','refresh_status.json')
ALLOWED=frozenset((*REQUIRED,*OPTIONAL))
MAX_FILE_BYTES=32_000_000
MAX_RELEASE_BYTES=64_000_000


class ReleaseError(RuntimeError):pass


def _environment(environ=None):
    env=dict(os.environ if environ is None else environ)
    for name in tuple(env):
        if name in ('GIT_DIR','GIT_WORK_TREE','GIT_INDEX_FILE','GIT_OBJECT_DIRECTORY',
                    'GIT_ALTERNATE_OBJECT_DIRECTORIES','GIT_COMMON_DIR','GIT_NAMESPACE',
                    'GIT_SHALLOW_FILE','GIT_CONFIG_COUNT','GIT_CONFIG_PARAMETERS','GIT_CURL_VERBOSE') or name.startswith(('GIT_CONFIG_KEY_','GIT_CONFIG_VALUE_','GIT_TRACE')):
            del env[name]
    env['GIT_CONFIG_NOSYSTEM']='1'
    env['GIT_CONFIG_GLOBAL']=os.devnull
    env['GIT_ALLOW_PROTOCOL']='https:ssh:file'
    # Inspect only local commit objects; a dry run must not fetch missing blobs.
    env['GIT_NO_LAZY_FETCH']='1'
    env['GIT_TERMINAL_PROMPT']='0'
    return env


def _git(root,*args,env=None,check=True,input=None):
    executable=os.environ.get('RADAR_GIT_EXECUTABLE','git')
    result=subprocess.run([executable,*args],cwd=root,input=input,capture_output=True,
                          env=env if env is not None else _environment())
    if check and result.returncode:
        # Do not echo command arguments, credential-bearing URLs or server logs.
        raise ReleaseError(f'Git {args[0]} failed (exit {result.returncode}); no source refs were modified')
    return result


def _tree(root,revision):
    raw=_git(root,'ls-tree','-r','-l','-z','--full-tree',revision).stdout
    result={}
    for entry in raw.split(b'\0'):
        if not entry:continue
        header,path=entry.split(b'\t',1)
        mode,kind,oid,size=header.decode('ascii').split()
        # Partial clones can report BAD for promisor blobs that are deliberately
        # not downloaded. Archive sizes outside the runtime allowlist are unused.
        result[path.decode('utf-8')]={'mode':mode,'kind':kind,'oid':oid,'size':int(size) if size.isdecimal() else None}
    return result


def _safe_name(name):
    path=PurePosixPath(name)
    return not path.is_absolute() and '..' not in path.parts and '\\' not in name and ':' not in name


def prepare_release(source,revision='HEAD'):
    """Read the pinned Git tree, never working/ignored/untracked file contents."""
    source=Path(source).resolve()
    commit=_git(source,'rev-parse','--verify','--end-of-options',revision+'^{commit}').stdout.decode().strip()
    if not re.fullmatch(r'[0-9a-f]{40,64}',commit):raise ReleaseError('Invalid source commit')
    tree=_tree(source,commit)
    missing=[name for name in REQUIRED if name not in tree]
    if missing:raise ReleaseError('Required committed runtime files are missing: '+', '.join(missing))
    selected=[name for name in (*REQUIRED,*OPTIONAL) if name in tree]
    if any(not _safe_name(name) for name in selected):raise ReleaseError('Unsafe runtime path')
    if any(tree[name]['kind']!='blob' or tree[name]['mode'] not in ('100644','100755') for name in selected):
        raise ReleaseError('Runtime files must be regular committed files; links are not allowed')
    unavailable=[name for name in selected if tree[name]['size'] is None]
    if unavailable:raise ReleaseError('Required runtime blobs are unavailable locally: '+', '.join(unavailable))
    total=sum(tree[name]['size'] for name in selected)
    if total>MAX_RELEASE_BYTES or any(tree[name]['size']>MAX_FILE_BYTES for name in selected):
        raise ReleaseError('Runtime release exceeds its size limit')
    files={name:_git(source,'cat-file','blob',tree[name]['oid']).stdout for name in selected}
    local_modules={Path(name).stem for name in tree if '/' not in name and name.endswith('.py')}
    included_modules={Path(name).stem for name in files if name.endswith('.py')}
    for name,data in files.items():
        if not name.endswith('.py'):continue
        try:parsed=ast.parse(data,filename=name)
        except (SyntaxError,ValueError) as exc:raise ReleaseError('Invalid Python source: '+name) from exc
        for node in ast.walk(parsed):
            imported=([alias.name.split('.')[0] for alias in node.names] if isinstance(node,ast.Import)
                      else [(node.module or '').split('.')[0]] if isinstance(node,ast.ImportFrom) else [])
            missing_modules=(set(imported)&local_modules)-included_modules
            if missing_modules:raise ReleaseError(f'{name} imports omitted local modules: '+', '.join(sorted(missing_modules)))
    try:
        catalogue=json.loads(files['catalog_latest.json'])
        metadata=json.loads(files['metadata_latest.json'])
        with gzip.GzipFile(fileobj=io.BytesIO(files['history_index.json.gz'])) as stream:
            history_bytes=stream.read(128_000_001)
        if len(history_bytes)>128_000_000:raise ValueError()
        history=json.loads(history_bytes)
        if not isinstance(catalogue,dict) or not isinstance(catalogue.get('titles'),list):raise ValueError()
        if not isinstance(metadata,dict) or not isinstance(history,dict) or history.get('schema_version')!=1 or not isinstance(history.get('sources'),dict):raise ValueError()
        digest=metadata.get('history_index',{}).get('sha256')
        if digest and hashlib.sha256(files['history_index.json.gz']).hexdigest()!=digest:raise ValueError()
        for name in ('detail_seeds.json','refresh_status.json'):
            if name in files and not isinstance(json.loads(files[name]),dict):raise ValueError()
    except (ValueError,OSError,EOFError,TypeError,zlib.error) as exc:
        raise ReleaseError('Runtime bootstrap data or history digest is invalid') from exc
    manifest={'schema_version':1,'kind':'webtoon-radar-dashboard','target_ref':TARGET_REF,'source_commit':commit,
              'files':{name:{'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()} for name,data in sorted(files.items())}}
    return {'source':source,'commit':commit,'files':files,'manifest':manifest,'total_bytes':total}


def _publish_environment(remote):
    env=_environment()
    token=env.get('GITHUB_TOKEN')
    # Auth is scoped to HTTPS GitHub in process memory; never written to config.
    if token and remote.startswith('https://github.com/'):
        count=int(env.get('GIT_CONFIG_COUNT','0'))
        env[f'GIT_CONFIG_KEY_{count}']='http.https://github.com/.extraheader'
        encoded=base64.b64encode(('x-access-token:'+token).encode()).decode()
        env[f'GIT_CONFIG_VALUE_{count}']='AUTHORIZATION: basic '+encoded
        env['GIT_CONFIG_COUNT']=str(count+1)
    return env


def publish_release(plan,remote=None):
    """Publish only the managed runtime ref, with no force/reset/delete commands."""
    source=plan['source']
    if set(plan['files'])-ALLOWED or not set(REQUIRED)<=set(plan['files']):raise ReleaseError('Invalid runtime file allowlist')
    if remote is None:remote=_git(source,'remote','get-url','origin').stdout.decode().strip()
    if not remote or remote.startswith('-'):raise ReleaseError('Invalid destination remote')
    parsed=urlsplit(remote)
    if parsed.scheme in ('http','https') and (parsed.username or parsed.password):
        raise ReleaseError('Use GITHUB_TOKEN instead of credentials in the remote URL')
    env=_publish_environment(remote)
    temporary_base=Path(tempfile.gettempdir()).resolve()
    with tempfile.TemporaryDirectory(prefix='webtoon-dashboard-release-',dir=temporary_base) as folder:
        root=Path(folder).resolve()
        # The only recursively cleaned directory is this newly created temp root.
        if root.parent!=temporary_base or not root.name.startswith('webtoon-dashboard-release-'):
            raise ReleaseError('Unsafe temporary release directory')
        _git(root,'init','--quiet',env=env)
        _git(root,'remote','add','origin',remote,env=env)
        existing=_git(root,'ls-remote','--refs','origin',TARGET_REF,env=env).stdout.decode().strip()
        if existing:
            records=[line.split() for line in existing.splitlines()]
            if len(records)!=1 or len(records[0])!=2 or records[0][1]!=TARGET_REF:
                raise ReleaseError('Unexpected runtime branch response')
            _git(root,'fetch','--quiet','--no-tags','--depth=1','origin',TARGET_REF,env=env)
            remote_tree=_tree(root,'FETCH_HEAD')
            if set(remote_tree)-set(plan['files'])-{MANIFEST}:
                raise ReleaseError('Existing runtime branch contains unexpected files; nothing will be removed')
            if any(entry['kind']!='blob' or entry['mode'] not in ('100644','100755') for entry in remote_tree.values()):
                raise ReleaseError('Existing runtime branch contains nonregular files')
            previous=_git(root,'show','FETCH_HEAD:'+MANIFEST,env=env,check=False)
            try:marker=json.loads(previous.stdout)
            except ValueError:marker={}
            if not isinstance(marker,dict) or marker.get('kind')!='webtoon-radar-dashboard' or marker.get('target_ref')!=TARGET_REF:
                raise ReleaseError('Existing runtime branch is not managed by this publisher')
            _git(root,'checkout','--quiet','--detach','FETCH_HEAD',env=env)
        else:
            # This new repository has no source history or parent commit.
            _git(root,'symbolic-ref','HEAD',TARGET_REF,env=env)
        files=dict(plan['files'])
        files[MANIFEST]=(json.dumps(plan['manifest'],ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode()
        for name,data in files.items():
            destination=root/PurePosixPath(name)
            if not destination.resolve().is_relative_to(root):raise ReleaseError('Unsafe runtime destination')
            destination.parent.mkdir(parents=True,exist_ok=True)
            destination.write_bytes(data)
        _git(root,'add','--',*files,env=env)
        difference=_git(root,'diff','--cached','--quiet',env=env,check=False)
        if difference.returncode==0:return {'state':'unchanged','target_ref':TARGET_REF,'source_commit':plan['commit']}
        if difference.returncode!=1:raise ReleaseError('Unable to inspect runtime changes')
        _git(root,'-c','user.name=Webtoon Radar','-c','user.email=webtoon-radar@users.noreply.github.com',
             'commit','--quiet','-m','Build dashboard from '+plan['commit'][:12],env=env)
        commit=_git(root,'rev-parse','HEAD',env=env).stdout.decode().strip()
        # Explicit one-ref refspec. Concurrent updates are rejected, never forced.
        _git(root,'push','--quiet','origin','HEAD:'+TARGET_REF,env=env)
        return {'state':'published','target_ref':TARGET_REF,'source_commit':plan['commit'],'runtime_commit':commit}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',default='.')
    parser.add_argument('--revision',default='HEAD')
    parser.add_argument('--publish',action='store_true')
    args=parser.parse_args()
    try:
        plan=prepare_release(args.source,args.revision)
        result=publish_release(plan) if args.publish else {'state':'ready','target_ref':TARGET_REF,
                 'source_commit':plan['commit'],'file_count':len(plan['files']),'total_bytes':plan['total_bytes'],
                 'files':plan['manifest']['files']}
    except ReleaseError as exc:
        parser.exit(1,str(exc)+'\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
