"""Calendar-day growth from actual observations of the same source edition."""
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from itertools import chain
from threading import RLock

KST=timezone(timedelta(hours=9))
METRICS=('downloads','interest')

def local_day(stamp):
    return datetime.fromisoformat(stamp.replace('Z','+00:00')).astimezone(KST).date()

def daily_points(points):
    result={}
    for point in points:
        if not isinstance(point,(list,tuple)) or len(point)!=4:continue
        stamp,value,display,approximate=point
        if type(value) is not int or value<0:continue
        if not isinstance(stamp,str):continue
        try:moment=datetime.fromisoformat(stamp.replace('Z','+00:00'))
        except ValueError:continue
        if moment.tzinfo is None:continue
        day=moment.astimezone(KST).date()
        if day not in result or moment>result[day]['moment']:
            result[day]={'moment':moment,'observed_at':stamp,'value':value,
                         'display':display,'approximate':bool(approximate)}
    return result

def compare_days(points,as_of,days):
    start=points.get(as_of-timedelta(days=days));end=points.get(as_of)
    if start is None or end is None:
        return {'state':'missing_current' if end is None else 'missing_baseline','delta':None,
                'start':start,'end':end,'growth':None,'approximate':False}
    delta=end['value']-start['value']
    return {'state':'ready','delta':delta,'start':start,'end':end,
            'growth':delta/start['value']*100 if start['value'] else None,
            'approximate':start['approximate'] or end['approximate']}

def _growth_rankings(works,get_points,as_of,metric,days):
    if metric not in METRICS or days not in (1,7):raise ValueError('Unsupported ranking')
    if isinstance(as_of,str):as_of=date.fromisoformat(as_of)
    rows=[];missing=[]
    for work in works:
        if work.get('status')=='완결':continue
        source=work.get('metric_sources',{}).get(metric,{})
        points=get_points(work,metric)
        daily=compare_days(points,as_of,1);weekly=compare_days(points,as_of,7)
        comparison=daily if days==1 else weekly
        row={'work':work,'daily':daily,'weekly':weekly,'comparison':comparison,'source':source}
        (rows if comparison['state']=='ready' else missing).append(row)
    rows.sort(key=lambda r:(-r['comparison']['delta'],r['work']['title'],r['work']['work_id']))
    previous=None;rank=0
    for position,row in enumerate(rows,1):
        value=row['comparison']['delta']
        if value!=previous:rank=position
        row['rank']=rank;previous=value
    return {'as_of':as_of,'start_day':as_of-timedelta(days=days),'metric':metric,'days':days,
            'rows':rows,'missing':missing}

def growth_rankings(works,index,as_of,metric='downloads',days=7):
    """Uncached calculation, also useful for independent exports and validation."""
    return _growth_rankings(works,lambda work,key:work_points(work,index,key),as_of,metric,days)

def work_points(work,index,metric):
    source=work.get('metric_sources',{}).get(metric,{})
    platform={'네이버웹툰':'webtoon','네이버시리즈':'series'}.get(source.get('platform'))
    ident=source.get('title_id')
    raw=(index or {}).get('sources',{}).get(f'{platform}:{ident}',{}).get(metric,[]) if platform and ident else []
    current=work.get('metrics',{}).get(metric,{})
    if platform and ident and source.get('observed_at') and current.get('value') is not None:
        raw=chain(raw,[[source['observed_at'],current['value'],current.get('display',''),current.get('approximate',False)]])
    return daily_points(raw)

def _available_dates(works,get_points,latest,metric,days):
    if metric not in METRICS or days not in (1,7):raise ValueError('Unsupported ranking')
    ready=set()
    interval=timedelta(days=days)
    for work in works:
        if work.get('status')=='완결':continue
        points=get_points(work,metric)
        ready.update(day for day in points if day<=latest and day-interval in points)
    return sorted(ready,reverse=True)

def available_dates(works,index,latest,metric,days):
    return _available_dates(works,lambda work,key:work_points(work,index,key),latest,metric,days)


class RankingData:
    """Reuse daily endpoints for one immutable dataset/history revision.

    Only a requested metric is prepared. A date or display-limit change therefore
    does not parse every timestamp again. Returned results are read-only to callers.
    """
    def __init__(self,works,index):
        self.works=works
        self.index=index
        self._active=tuple(work for work in works if work.get('status')!='완결')
        self._daily={}
        self._dates={}
        self._results=OrderedDict()
        self._lock=RLock()

    def _points(self,work,metric):
        key=(id(work),metric)
        if key not in self._daily:self._daily[key]=work_points(work,self.index,metric)
        return self._daily[key]

    def available_dates(self,latest,metric,days):
        key=(latest,metric,days)
        with self._lock:
            if key not in self._dates:
                self._dates[key]=_available_dates(self._active,self._points,latest,metric,days)
            return self._dates[key]

    def growth_rankings(self,as_of,metric='downloads',days=7):
        if isinstance(as_of,str):as_of=date.fromisoformat(as_of)
        key=(as_of,metric,days)
        with self._lock:
            if key not in self._results:
                self._results[key]=_growth_rankings(self._active,self._points,as_of,metric,days)
                if len(self._results)>12:self._results.popitem(last=False)
            self._results.move_to_end(key)
            return self._results[key]


_prepared=[]
_prepared_lock=RLock()

def prepare_rankings(works,index):
    """Cache by immutable object identity without hashing the full history.

    dataset() and load_index() return a new object after their source files change.
    Keeping the two referenced generations prevents id reuse and bounds memory.
    Standalone callers that mutate their input should use the uncached functions.
    """
    with _prepared_lock:
        for position,prepared in enumerate(_prepared):
            if prepared.works is works and prepared.index is index:
                _prepared.append(_prepared.pop(position))
                return prepared
        prepared=RankingData(works,index)
        _prepared.append(prepared)
        if len(_prepared)>2:del _prepared[0]
        return prepared
