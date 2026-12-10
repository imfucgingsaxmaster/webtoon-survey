import unittest
import json
import tempfile
import copy
from pathlib import Path
from unittest.mock import patch
from rankings import daily_points,growth_rankings,available_dates,prepare_rankings,RankingData
from datetime import date

def work(ident,status='연재',source=None):
    return {'work_id':'webtoon:'+ident,'title':'작품 '+ident,'status':status,'metrics':{},
            'metric_sources':{'downloads':{'platform':'네이버시리즈','title_id':source or ident}}}

def point(day,value,approximate=False):
    return [f'2026-11-{day:02}T01:00:00+00:00',value,str(value),approximate]

class RankingTests(unittest.TestCase):
    def test_cached_rankings_match_all_uncached_periods_metrics_and_dates(self):
        works=[work('1'),work('2'),work('3','완결'),work('4')]
        index={'sources':{'series:1':{'downloads':[point(12,10),point(13,20),point(19,25),point(20,30)]},
                          'series:2':{'downloads':[point(13,0),point(20,10)]}}}
        prepared=RankingData(works,index)
        for metric in ('downloads','interest'):
            for days in (1,7):
                for latest in (date(2026,11,19),date(2026,11,20)):
                    with self.subTest(metric=metric,days=days,latest=latest):
                        self.assertEqual(prepared.available_dates(latest,metric,days),
                                         available_dates(works,index,latest,metric,days))
                        self.assertEqual(prepared.growth_rankings(latest,metric,days),
                                         growth_rankings(works,index,latest,metric,days))

    def test_rerun_period_and_date_changes_do_not_reparse_history(self):
        works=[work('1'),work('2'),work('3','완결')]
        index={'sources':{'series:1':{'downloads':[point(13,100),point(19,130),point(20,160)]}}}
        with patch('rankings.daily_points',wraps=daily_points) as parsed:
            prepared=prepare_rankings(works,index)
            prepared.available_dates(date(2026,11,20),'downloads',7)
            first=prepared.growth_rankings('2026-11-20')
            self.assertEqual(parsed.call_count,2)
            self.assertIs(prepare_rankings(works,index),prepared)
            self.assertIs(prepared.growth_rankings('2026-11-20'),first)
            prepared.available_dates(date(2026,11,20),'downloads',1)
            prepared.growth_rankings('2026-11-20',days=1)
            prepared.growth_rankings('2026-11-19')
            self.assertEqual(parsed.call_count,2)
            prepared.growth_rankings('2026-11-20','interest')
            self.assertEqual(parsed.call_count,4)

    def test_new_current_metadata_or_source_edition_invalidates_prepared_rankings(self):
        works=[work('1')]
        index={'sources':{'series:1':{'downloads':[point(13,100),point(20,150)]},
                          'series:2':{'downloads':[point(13,200),point(20,300)]}}}
        original=prepare_rankings(works,index)
        self.assertEqual(original.growth_rankings('2026-11-20')['rows'][0]['comparison']['delta'],50)
        current=copy.deepcopy(works)
        current[0]['metric_sources']['downloads']['observed_at']='2026-11-20T03:00:00Z'
        current[0]['metrics']['downloads']={'value':170,'display':'170'}
        updated=prepare_rankings(current,index)
        self.assertIsNot(updated,original)
        self.assertEqual(updated.growth_rankings('2026-11-20')['rows'][0]['comparison']['delta'],70)
        switched=[work('1',source='2')]
        self.assertEqual(prepare_rankings(switched,index).growth_rankings('2026-11-20')['rows'][0]['comparison']['delta'],100)

    def test_new_history_object_invalidates_even_with_same_build_label(self):
        works=[work('1')]
        index={'built_at':'same','sources':{'series:1':{'downloads':[point(13,100),point(20,150)]}}}
        original=prepare_rankings(works,index)
        changed=copy.deepcopy(index);changed['sources']['series:1']['downloads'][-1]=point(20,180)
        updated=prepare_rankings(works,changed)
        self.assertIsNot(original,updated)
        self.assertEqual(updated.growth_rankings('2026-11-20')['rows'][0]['comparison']['delta'],80)

    def test_invalid_individual_observations_do_not_break_valid_rankings(self):
        rows=daily_points([None,[],['broken',1,'1',False],[None,2,'2',False],
                           ['2026-11-20T00:00:00',3,'3',False],point(20,-1),point(20,True),point(20,7)])
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[date(2026,11,20)]['value'],7)

    def test_profile_only_downloads_survive_the_next_daily_refresh(self):
        from history_index import build_index
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for day,value in [(19,100),(20,130)]:
                data={'series':{'1':{'metrics':{}}},'profiles':{'webtoon:1':{'platform':'네이버시리즈',
                      'title_id':'1','observed_at':point(day,value)[0],
                      'download_check':{'value':value,'display':str(value),'approximate':False}}}}
                (root/'metadata_latest.json').write_text(json.dumps(data))
                index=build_index(root)
            result=growth_rankings([work('1')],index,'2026-11-20',days=1)
            self.assertEqual(result['rows'][0]['daily']['delta'],30)
    def test_latest_comparable_date_is_explicit_without_filling_missing_days(self):
        index={'sources':{'series:1':{'downloads':[point(9,100),point(16,120),point(20,130)]}}}
        self.assertEqual(available_dates([work('1')],index,date(2026,11,20),'downloads',7),[date(2026,11,16)])
        self.assertEqual(available_dates([work('1')],index,date(2026,11,20),'downloads',1),[])
    def test_daily_and_weekly_are_endpoint_deltas_not_sum_of_snapshots(self):
        index={'sources':{'series:1':{'downloads':[point(13,100),point(19,130),point(20,150),
            ['2026-11-20T02:00:00.123Z',160,'160',False]]}}}
        result=growth_rankings([work('1')],index,'2026-11-20')
        row=result['rows'][0]
        self.assertEqual((row['daily']['delta'],row['weekly']['delta']),(30,60))
        self.assertEqual(row['weekly']['growth'],60)

    def test_missing_exact_day_and_stale_current_never_become_zero(self):
        index={'sources':{'series:1':{'downloads':[point(16,100),point(20,150)]},
                          'series:2':{'downloads':[point(12,100),point(19,150)]}}}
        result=growth_rankings([work('1'),work('2')],index,'2026-11-20')
        self.assertEqual(result['rows'],[])
        self.assertEqual([r['comparison']['state'] for r in result['missing']],['missing_baseline','missing_current'])

    def test_korean_dates_and_offsets_pick_actual_latest_observation(self):
        rows=daily_points([['2026-11-19T16:00:00Z',10,'10',False],
                           ['2026-11-20T00:30:00+09:00',9,'9',False],
                           ['2026-11-20T01:10:00.001+09:00',11,'11',False]])
        self.assertEqual(len(rows),1)
        self.assertEqual(next(iter(rows.values()))['value'],11)

    def test_same_source_only_completed_excluded_zero_negative_and_ties_retained(self):
        source={f'series:{i}':{'downloads':[point(13,a),point(20,b)]}
                for i,a,b in [('1',100,120),('2',0,20),('3',50,45),('4',10,1000),('old',10,1000)]}
        result=growth_rankings([work('1'),work('2'),work('3'),work('4','완결'),work('5',source='new')],
                               {'sources':source},'2026-11-20')
        self.assertEqual([r['rank'] for r in result['rows']],[1,1,3])
        self.assertIsNone(result['rows'][1]['comparison']['growth'])
        self.assertEqual(result['rows'][2]['comparison']['delta'],-5)
        self.assertEqual(len(result['missing']),1)

    def test_current_metadata_fills_index_lag_and_keeps_approximation(self):
        w=work('1');w['metric_sources']['downloads']['observed_at']='2026-11-20T03:00:00Z'
        w['metrics']['downloads']={'value':12000,'display':'1.2만','approximate':True}
        result=growth_rankings([w],{'sources':{'series:1':{'downloads':[point(13,11000)]}}},'2026-11-20')
        self.assertEqual(result['rows'][0]['weekly']['delta'],1000)
        self.assertTrue(result['rows'][0]['weekly']['approximate'])
        self.assertIsNone(result['rows'][0]['daily']['delta'])

if __name__=='__main__':unittest.main()
