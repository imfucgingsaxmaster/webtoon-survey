import os
from pathlib import Path
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from test_rankings import point
from rankings import daily_points,prepare_rankings,growth_rankings
from ranking_ui import ranking_csv,_csv_bytes

def ranking_app(works,snapshot):
    from ranking_ui import show_rankings
    show_rankings(works,snapshot)

class RankingUITests(unittest.TestCase):
    def test_display_limit_rerun_reuses_daily_endpoints_and_csv(self):
        work={'work_id':'webtoon:1','title':'작품','status':'연재','cover_url':'','metrics':{},
              'metric_sources':{'downloads':{'platform':'네이버시리즈','title_id':'2'}}}
        works=[work];snapshot={'observed_at':'2026-11-20T01:00:00Z'}
        index={'sources':{'series:2':{'downloads':[point(13,100),point(19,130),point(20,160)]}}}
        _csv_bytes.cache_clear()
        with patch('ranking_ui.load_index',return_value=index),patch('rankings.daily_points',wraps=daily_points) as parsed:
            app=AppTest.from_function(ranking_app,args=(works,snapshot),default_timeout=30).run()
            self.assertFalse(app.exception,str(app.exception))
            self.assertEqual(parsed.call_count,1)
            self.assertEqual(_csv_bytes.cache_info().misses,1)
            app.selectbox(key='rank_limit').set_value(100).run()
            self.assertFalse(app.exception,str(app.exception))
            self.assertEqual(parsed.call_count,1)
            self.assertEqual(_csv_bytes.cache_info().misses,1)
            self.assertEqual(_csv_bytes.cache_info().hits,1)
            self.assertNotIn('date_selection',prepare_rankings(works,index).growth_rankings('2026-11-20'))

    def test_csv_cache_includes_changed_values_and_metric_labels(self):
        work={'work_id':'webtoon:1','title':'작품','status':'연재','metrics':{},
              'metric_sources':{'downloads':{'platform':'네이버시리즈','title_id':'2'}}}
        index={'sources':{'series:2':{'downloads':[point(13,100),point(20,160)]}}}
        first=growth_rankings([work],index,'2026-11-20')
        old_csv=ranking_csv(first,'다운로드 증가량')
        self.assertIs(ranking_csv(first,'다운로드 증가량'),old_csv)
        self.assertNotEqual(ranking_csv(first,'관심 수 증가량'),old_csv)
        index['sources']['series:2']['downloads'][-1]=point(20,180)
        updated=growth_rankings([work],index,'2026-11-20')
        self.assertNotEqual(ranking_csv(updated,'다운로드 증가량'),old_csv)

    def test_period_metric_switch_and_escaped_detail_link(self):
        work={'work_id':'webtoon:1','title':'작품 <안전>','status':'연재','cover_url':'','metrics':{},
              'metric_sources':{'downloads':{'platform':'네이버시리즈','title_id':'2'},
                                'interest':{'platform':'네이버웹툰','title_id':'1'}}}
        snapshot={'titles':[],'observed_at':'2026-11-20T01:00:00Z'}
        metadata={'webtoon':{},'series':{}}
        index={'sources':{'series:2':{'downloads':[point(13,100),point(19,130),point(20,160)]},
                          'webtoon:1':{'interest':[point(13,1000),point(19,1005),point(20,1010)]}}}
        with patch.dict(os.environ,{'WEBTOON_RADAR_OFFLINE':'1'}),\
             patch('dashboard_data.dataset',return_value=(snapshot,metadata,[work])),\
             patch('dashboard_data.background_sync',return_value={'state':'offline','updated':False}),\
             patch('ranking_ui.load_index',return_value=index):
            app=AppTest.from_file(str(Path(__file__).with_name('app.py')),default_timeout=30)
            app.query_params['shelf']='rankings';app.run()
            self.assertFalse(app.exception,str(app.exception))
            self.assertEqual(app.metric[0].value,'1개')
            table=next(m.value for m in app.markdown if '<table>' in m.value)
            self.assertIn('작품 &lt;안전&gt;',table);self.assertIn('work=webtoon%3A1',table)
            self.assertIn('+60',table)
            app.radio(key='rank_period').set_value('일일').run()
            self.assertFalse(app.exception,str(app.exception))
            self.assertEqual(app.query_params['rank_period'],'1')
            app.radio(key='rank_metric').set_value('관심 수 증가량').run()
            self.assertFalse(app.exception,str(app.exception))
            table=next(m.value for m in app.markdown if '<table>' in m.value)
            self.assertIn('+5',table);self.assertIn('+10',table)
            self.assertEqual(app.query_params['rank_metric'],'interest')

if __name__=='__main__':unittest.main()
