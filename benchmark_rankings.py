"""Offline benchmark: python benchmark_rankings.py --output ranking_benchmark.json.

Compares the uncached reference with cached ranking preparation on the exact same
local snapshot. These are Python calculation timings, not browser loading times.
No collectors or network requests run here.
"""
import argparse
import json
import platform
from pathlib import Path
from statistics import median
from time import perf_counter

from dashboard_data import dataset
from history_index import load_index
from rankings import RankingData,available_dates,growth_rankings,local_day


def timed(function,repeats=5):
    times=[]
    for _ in range(repeats):
        start=perf_counter();result=function();times.append(perf_counter()-start)
    return result,median(times)


def run():
    start=perf_counter();snapshot,metadata,works=dataset();dataset_seconds=perf_counter()-start
    start=perf_counter();index=load_index();index_seconds=perf_counter()-start
    latest=local_day(snapshot['observed_at'])
    report={'python':platform.python_version(),'scope':'offline Python calculation; excludes browser, images and network',
            'works':len(works),'active_works':sum(w.get('status')!='완결' for w in works),
            'history_sources':len((index or {}).get('sources',{})),
            'dataset_initial_seconds':dataset_seconds,'history_initial_seconds':index_seconds,'cases':[]}
    for metric in ('downloads','interest'):
        for days in (7,1):
            def reference():
                ready=available_dates(works,index,latest,metric,days)
                return ready,growth_rankings(works,index,ready[0] if ready else latest,metric,days)
            def prepared_case(prepared):
                ready=prepared.available_dates(latest,metric,days)
                return ready,prepared.growth_rankings(ready[0] if ready else latest,metric,days)
            expected,reference_seconds=timed(reference)
            first,cold_seconds=timed(lambda:prepared_case(RankingData(works,index)))
            prepared=RankingData(works,index);prepared_case(prepared)
            warm,warm_seconds=timed(lambda:prepared_case(prepared),repeats=100)
            if first!=expected or warm!=expected:raise AssertionError('Cached ranking differs from reference')
            report['cases'].append({'metric':metric,'days':days,'ranked':len(expected[1]['rows']),
                                    'missing':len(expected[1]['missing']),'same_results':True,
                                    'uncached_seconds_median':reference_seconds,
                                    'prepared_initial_seconds_median':cold_seconds,
                                    'prepared_repeat_seconds_median':warm_seconds})
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path)
    args=parser.parse_args();result=run();rendered=json.dumps(result,ensure_ascii=False,indent=2)
    if args.output:args.output.write_text(rendered+'\n',encoding='utf-8')
    print(rendered)
