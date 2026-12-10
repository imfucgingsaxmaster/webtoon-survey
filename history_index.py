"""Incremental, deduplicated per-work history; archives are read only by the builder."""
import argparse
import gzip
import hashlib
import json
import logging
import zlib
from functools import lru_cache
from pathlib import Path
from threading import RLock
from radar import ROOT, utcnow

NAME='history_index.json.gz'
_read_lock=RLock()
_logger=logging.getLogger(__name__)

@lru_cache(maxsize=2)
def _read_index(path,version):
    try:
        # Read directly from gzip so compressed bytes and a second decompressed
        # byte buffer are not retained alongside the decoded JSON object.
        with gzip.open(path,'rt',encoding='utf-8') as stream:value=json.load(stream)
        if not isinstance(value,dict) or value.get('schema_version')!=1 or not isinstance(value.get('sources'),dict):
            raise ValueError('Invalid history schema')
        if any(not isinstance(metrics,dict) or any(not isinstance(points,list) for points in metrics.values())
               for metrics in value['sources'].values()):raise ValueError('Invalid history sources')
        return value
    except (OSError,ValueError,EOFError,zlib.error) as exc:
        # Cache failure for this file version too; retry when the file changes.
        # The current catalogue remains usable while an index is being repaired.
        _logger.warning('History index unavailable (%s)',type(exc).__name__)
        return None

def load_index(root=ROOT):
    path=(Path(root)/NAME).resolve()
    with _read_lock:
        try:stat=path.stat()
        except FileNotFoundError:return None
        # Replacement identity matters even when size and mtime were preserved.
        version=(stat.st_mtime_ns,stat.st_ctime_ns,stat.st_size,stat.st_ino)
        return _read_index(str(path),version)

def build_index(root=ROOT,persist=True):
    root=Path(root);previous=load_index(root) or {'schema_version':1,'sources':{},'indexed_files':{}}
    sources={source:{metric:{p[0]:p for p in points} for metric,points in metrics.items()}
             for source,metrics in previous['sources'].items()}
    ledger=dict(previous['indexed_files']);read_count=0
    def point(source,metric,stamp,value,display,approximate=False):
        if value is None or not stamp:return
        sources.setdefault(source,{}).setdefault(metric,{})[stamp]=[stamp,value,display,bool(approximate)]
    def details(value):
        for platform in ('webtoon','series'):
            for ident,row in value.get(platform,{}).items():
                for metric,data in row.get('metrics',{}).items():
                    point(f'{platform}:{ident}',metric,row.get('observed_at'),data.get('value'),data.get('display',''),data.get('approximate',False))
        # Profile-only recovery uses its own observation clock. Preserve these
        # missing-metric observations too, so the next daily comparison has a
        # baseline after the current profile is replaced by a newer one.
        for profile in value.get('profiles',{}).values():
            ident=profile.get('title_id')
            if profile.get('platform')!='네이버시리즈' or not ident:continue
            primary=value.get('series',{}).get(ident,{}).get('metrics',{}).get('downloads',{})
            recovered=profile.get('download_check',{})
            if primary.get('value') is None and recovered.get('value') is not None:
                point('series:'+ident,'downloads',profile.get('observed_at'),recovered['value'],
                      recovered.get('display',''),recovered.get('approximate',False))
    def catalogue(value):
        for row in value.get('titles',[]):
            count=row.get('public_views')
            if type(count) is int and count>0:
                point('webtoon:'+row['title_id'],'views',row.get('catalog_observed_at') or value['observed_at'],count,f'{count:,}')
    for folder,reader in [('metadata_history',details),('history',catalogue),('.radar_cache/observations',details)]:
        for path in sorted((root/folder).glob('*.json.gz')):
            key=path.relative_to(root).as_posix();size=path.stat().st_size
            if ledger.get(key)==size:continue
            reader(json.loads(gzip.decompress(path.read_bytes())));ledger[key]=size;read_count+=1
    for name,reader in [('metadata_latest.json',details),('detail_seeds.json',details),('catalog_latest.json',catalogue)]:
        if (root/name).exists():reader(json.loads((root/name).read_bytes()))
    result={'schema_version':1,'built_at':utcnow(),'indexed_files':ledger,
            'sources':{s:{m:[points[k] for k in sorted(points)] for m,points in metrics.items()} for s,metrics in sources.items()}}
    if persist:
        raw=gzip.compress(json.dumps(result,ensure_ascii=False,separators=(',',':')).encode(),mtime=0)
        temp=(root/NAME).with_suffix('.tmp');temp.write_bytes(raw);temp.replace(root/NAME)
        metadata=root/'metadata_latest.json'
        if metadata.exists():
            value=json.loads(metadata.read_bytes())
            value['history_index']={'path':NAME,'sha256':hashlib.sha256(raw).hexdigest(),'built_at':result['built_at']}
            temp=metadata.with_suffix('.tmp');temp.write_text(json.dumps(value,ensure_ascii=False,separators=(',',':')),encoding='utf-8');temp.replace(metadata)
        print(json.dumps({'history_files_read':read_count,'source_count':len(sources),'index_bytes':len(raw)}),flush=True)
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--root',default=str(ROOT))
    build_index(parser.parse_args().root)
