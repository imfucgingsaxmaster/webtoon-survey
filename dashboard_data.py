"""Immutable cached view models and nonblocking public synchronization."""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from radar import ROOT,validate_snapshot
from live_data import load_live_metadata,sync_public_observations,data_read_lock
from works import build_works

def signature(root=ROOT):
    root=Path(root);result=[]
    for name in ('catalog_latest.json','metadata_latest.json','detail_seeds.json','.radar_cache/details.json','refresh_status.json'):
        p=root/name
        try:
            s=p.stat();result.append((name,s.st_mtime_ns,s.st_size,s.st_ino,s.st_ctime_ns))
        except FileNotFoundError:result.append((name,0,0,0,0))
    return tuple(result)

@lru_cache(maxsize=2)
def _dataset(root,version):
    root=Path(root);snapshot=json.loads((root/'catalog_latest.json').read_bytes());validate_snapshot(snapshot)
    metadata=load_live_metadata(root)
    return snapshot,metadata,build_works(snapshot,metadata)

def dataset(root=ROOT):
    # Serialize cold construction, not network I/O. All sessions share one
    # immutable generation, including derived ranking/search caches.
    with data_read_lock:
        return _dataset(str(Path(root).resolve()),signature(root))

_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='radar-sync')
_guard=threading.Lock()
_sync_jobs={}

def background_sync(root=ROOT,force=False):
    root=str(Path(root).resolve())
    with _guard:
        job=_sync_jobs.get(root)
        if job and job.get('future') is not None:
            future=job['future']
            if not future.done():return {'state':'pending','updated':False}
            try:result=future.result()
            except Exception:result={'state':'unavailable','updated':False}
            job.update(future=None,result=result,finished=time.monotonic())
        if job and not force and time.monotonic()-job.get('finished',0)<30:
            return dict(job['result'])
        if len(_sync_jobs)>=4:
            for key,old in list(_sync_jobs.items()):
                if key!=root and old.get('future') is None:_sync_jobs.pop(key)
        _sync_jobs[root]={'future':_pool.submit(sync_public_observations,root,force)}
        return {'state':'pending','updated':False}
