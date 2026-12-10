import concurrent.futures
from datetime import datetime,timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dashboard_data as data
import dashboard_views
import refresh_health
import radar
import tests as fixtures
from works import build_works,filter_works


class DashboardCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.snapshot=radar.collect(fixtures.FakeClient())
        (self.root/'catalog_latest.json').write_text(json.dumps(self.snapshot),encoding='utf-8')
        data._dataset.cache_clear();data._sync_jobs.clear()

    def test_concurrent_cold_sessions_build_once(self):
        with patch.object(data,'build_works',wraps=build_works) as builder:
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
                results=list(executor.map(lambda _:data.dataset(self.root),range(16)))
        self.assertEqual(builder.call_count,1)
        self.assertTrue(all(result is results[0] for result in results))

    def test_new_generation_invalidates_views_and_keeps_old_values(self):
        first=data.dataset(self.root)
        original=first[2][0]['title']
        self.snapshot['titles'][0]['title']='변경된 작품'
        replacement=self.root/'next.json';replacement.write_text(json.dumps(self.snapshot),encoding='utf-8')
        replacement.replace(self.root/'catalog_latest.json')
        second=data.dataset(self.root)
        self.assertIsNot(first,second)
        self.assertEqual(first[2][0]['title'],original)
        a=dashboard_views.view_model(first[2],first[0],first[1])
        b=dashboard_views.view_model(second[2],second[0],second[1])
        self.assertIsNot(a,b)

    def test_sync_result_shared_by_sessions_and_roots_are_independent(self):
        def submit(fn,root,force):
            future=concurrent.futures.Future();future.set_result({'state':'ok','updated':True,'root':root});return future
        with patch.object(data._pool,'submit',side_effect=submit) as worker:
            data.background_sync(self.root)
            first=data.background_sync(self.root);second=data.background_sync(self.root)
            self.assertEqual(first,second);self.assertEqual(worker.call_count,1)
            data.background_sync(self.root/'other');self.assertEqual(worker.call_count,2)
            data.background_sync(self.root,force=True);self.assertEqual(worker.call_count,3)

    def test_sync_worker_error_does_not_break_ui_and_can_retry(self):
        future=concurrent.futures.Future();future.set_exception(ValueError('failure'))
        with patch.object(data._pool,'submit',return_value=future) as worker:
            data.background_sync(self.root)
            self.assertEqual(data.background_sync(self.root)['state'],'unavailable')
            data.background_sync(self.root,force=True);self.assertEqual(worker.call_count,2)

    def test_search_cache_matches_uncached_results_and_is_bounded(self):
        snapshot,metadata,works=data.dataset(self.root)
        views=dashboard_views.view_model(works,snapshot,metadata)
        args=('ongoing','', '',(),(),'all',(),(('interest',0),),False,'전체','title')
        first=views.search(*args);second=views.search(*args)
        self.assertIs(first,second)
        expected=sorted(filter_works(views.shelves['ongoing']),key=lambda w:w['title'])
        self.assertEqual(first,expected)
        for number in range(50):views.search(*tuple(str(number) if i==1 else v for i,v in enumerate(args)))
        self.assertEqual(views.search.cache_info().currsize,32)

    def test_run_start_never_becomes_success_time(self):
        status={'schema_version':1,'state':'running','refresh_since':'2026-12-11T00:00:00Z',
                'updated_at':'2026-12-11T00:00:00Z','last_success_at':'2026-12-09T00:00:00Z'}
        (self.root/'refresh_status.json').write_text(json.dumps(status),encoding='utf-8')
        result=refresh_health.refresh_health(self.root,{},datetime(2026,12,11,1,tzinfo=timezone.utc))
        self.assertIn('2026.12.09',result['label'])
        self.assertIn('진행 중',result['label']);self.assertIn('36시간',result['warning'])


if __name__=='__main__':unittest.main()
