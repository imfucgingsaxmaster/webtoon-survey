"""Small, dependency-free scheduling decisions; never collect or authenticate."""
import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST=timezone(timedelta(hours=9))
STATUS='refresh_status.json'


def instant(value):
    result=datetime.fromisoformat(value.replace('Z','+00:00'))
    if result.tzinfo is None:raise ValueError('Refresh boundary must include a timezone')
    return result


def read(root,name):
    path=Path(root)/name
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def due_day(now):
    local=now.astimezone(KST)
    return (local-timedelta(days=1)).date() if (local.hour,local.minute)<(9,17) else local.date()


def refresh_plan(root,event,requested='',now=None):
    now=now or datetime.now(timezone.utc)
    if requested:
        start=instant(requested)
        if start>now:raise ValueError('Refresh start cannot be in the future')
    else:start=now
    if event!='schedule':
        return {'run':True,'refresh_since':start.isoformat(timespec='seconds'),'reason':'manual'}
    status=read(root,STATUS);target=due_day(now)
    success=status.get('last_success_refresh_since')
    if status.get('state')=='complete':success=status.get('refresh_since') or success
    # Compatibility for the first scheduled run after installing this gate.
    # From then on, only the final workflow status proves end-to-end completion.
    if not status:
        runs=read(root,'metadata_latest.json').get('runs',{})
        verified=runs.get('weekly_verification',{});profiles=runs.get('profiles',{})
        if (verified.get('state')=='complete' and verified.get('catalogue_current') and
                profiles.get('state') in ('complete','partial') and not profiles.get('deferred',0) and
                verified.get('started_at') and profiles.get('refresh_since') and
                instant(verified['started_at'])==instant(profiles['refresh_since'])):
            success=verified.get('started_at')
    if success and due_day(instant(success))>=target:
        return {'run':False,'refresh_since':success,'reason':'already_complete'}
    previous=status.get('refresh_since')
    if status.get('state') in ('running','failed') and previous:
        boundary=instant(previous)
        if boundary<=now and due_day(boundary)==target:
            return {'run':True,'refresh_since':previous,'reason':'resume_incomplete'}
    return {'run':True,'refresh_since':now.isoformat(timespec='seconds'),'reason':'due'}


def save_status(root,boundary,state,now=None,run_id=''):
    instant(boundary)
    now=now or datetime.now(timezone.utc)
    old=read(root,STATUS)
    successful=old.get('last_success_refresh_since')
    successful_at=old.get('last_success_at')
    if old.get('state')=='complete':
        successful=old.get('refresh_since') or successful
        successful_at=old.get('completed_at') or old.get('updated_at') or successful_at
    value={'schema_version':1,'state':state,'refresh_since':boundary,
           'updated_at':now.isoformat(timespec='seconds'),'run_id':str(run_id)}
    if state=='complete':
        successful=boundary;successful_at=value['updated_at']
        value['completed_at']=successful_at
    if successful:value['last_success_refresh_since']=successful
    if successful_at:value['last_success_at']=successful_at
    target=Path(root)/STATUS
    temp=target.with_suffix('.tmp');temp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(target)
    return value


def account_plan(root,event,upstream_run_id=''):
    if event!='workflow_dispatch' and upstream_run_id:
        # A successful scheduled no-op also emits workflow_run. It must not
        # start a second account supplement for the same completed data cycle.
        status=read(root,STATUS)
        if str(status.get('run_id',''))!=str(upstream_run_id):
            return {'run':False,'reason':'public_cycle_not_refreshed'}
    previous=read(root,'metadata_latest.json').get('runs',{}).get('series_account',{})
    if event!='workflow_dispatch' and previous.get('state')=='needs_attention':
        return {'run':False,'reason':'owner_attention_required'}
    return {'run':True,'reason':'manual' if event=='workflow_dispatch' else 'ready'}


def emit(value):
    print(json.dumps(value,ensure_ascii=False))
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'],'a',encoding='utf-8') as output:
            for key,item in value.items():
                if isinstance(item,(bool,str,int)):
                    output.write(f'{key}={str(item).lower() if isinstance(item,bool) else item}\n')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=('plan','begin','finish','account','updated'))
    parser.add_argument('--root',default='.')
    parser.add_argument('--event',default=os.environ.get('GITHUB_EVENT_NAME','workflow_dispatch'))
    parser.add_argument('--refresh-since',default=os.environ.get('RADAR_REFRESH_SINCE',''))
    parser.add_argument('--result',choices=('success','failure','cancelled'),default='failure')
    args=parser.parse_args()
    if args.command=='plan':emit(refresh_plan(args.root,args.event,args.refresh_since))
    elif args.command=='account':emit(account_plan(args.root,args.event,os.environ.get('UPSTREAM_RUN_ID','')))
    elif args.command=='updated':
        run=read(args.root,'metadata_latest.json').get('runs',{}).get('series_account',{})
        emit({'updated':run.get('updated',0)>0})
    else:
        state='running' if args.command=='begin' else ('complete' if args.result=='success' else 'failed')
        emit(save_status(args.root,args.refresh_since,state,run_id=os.environ.get('GITHUB_RUN_ID','')))
