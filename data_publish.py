"""Publish a consistent data checkpoint, including earlier collector outputs."""
from pathlib import Path
import json
import os
import subprocess
import time

DATA_PATHS=('catalog_latest.json','history','metadata_latest.json','metadata_history','history_index.json.gz','refresh_status.json')

def publish_data(root,message,*,force=False,minimum_interval=None):
    root=Path(root)
    interval=float(os.environ.get('RADAR_PUBLISH_INTERVAL_SECONDS','0')) if minimum_interval is None else minimum_interval
    if interval<0:raise ValueError('Publish interval cannot be negative')
    stamp=root/'.radar_cache'/'last_publish.json'
    try:previous=json.loads(stamp.read_text(encoding='utf-8')).get('published_at',0)
    except (FileNotFoundError,ValueError):previous=0
    now=time.time()
    # Keep every checkpoint locally. Scheduled jobs force a final publication,
    # including on failure; only successful pushes start the throttle window.
    if not force and interval and previous and 0<=now-previous<interval:
        return {'state':'deferred','retry_after_seconds':interval-(now-previous)}
    def git(*args):return subprocess.run(['git',*args],cwd=root,check=True)
    paths=[p for p in DATA_PATHS if (root/p).exists()]
    if not paths:return
    # Account jobs start with a sparse checkout; their newly generated archive
    # files must still be staged without deleting any older, unmaterialized file.
    git('add','--sparse','--',*paths)
    changed=subprocess.run(['git','diff','--cached','--quiet'],cwd=root).returncode
    if changed==1:
        git('commit','-m',message)
    elif changed:raise RuntimeError('Unable to inspect data checkpoint')
    # A previous push may have failed after its commit was created. Even with
    # no new staged files, publish that pending commit. Concurrent code edits
    # can advance main between pull and push; rebase and retry without force.
    for attempt in range(3):
        git('pull','--rebase','origin','main')
        try:
            git('push','origin','HEAD:main')
            stamp.parent.mkdir(parents=True,exist_ok=True)
            stamp.write_text(json.dumps({'published_at':time.time()}),encoding='utf-8')
            return {'state':'published'}
        except subprocess.CalledProcessError:
            if attempt==2:raise
            time.sleep(attempt+1)
