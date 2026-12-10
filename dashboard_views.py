"""Bounded read-only view caches, shared by sessions for one data generation."""
from functools import lru_cache
import threading
from catalog_ui import shelf_works
from live_data import series_coverage
from publishers import publisher_rankings
from works import filter_works,search_text


class Views:
    def __init__(self,works,snapshot,metadata):
        self.works,self.snapshot,self.metadata=works,snapshot,metadata
        self.shelves={name:shelf_works(works,name) for name in ('ongoing','finished')}
        self.options={name:(sorted({g for w in pool for g in w.get('genres',[])}),
                           sorted({t for w in pool for t in w.get('tags',[]) if not t.startswith('장르:')}),
                           sum(bool(w.get('is_new')) for w in pool)) for name,pool in self.shelves.items()}
        self.days={}
        for item in snapshot.get('memberships',[]):self.days.setdefault(item['group'],set()).add(item['title_id'])
        self.search=lru_cache(maxsize=32)(self._search)
        self.publishers=lru_cache(maxsize=2)(lambda order:publisher_rankings(works,order))
        self.coverage=lru_cache(maxsize=1)(lambda:series_coverage(snapshot,metadata))

    def _search(self,shelf,query,author,tags,genres,genre_mode,venues,minimums,new_only,day,sortkey):
        rows=filter_works(self.shelves[shelf],query,tags,minimums=dict(minimums),venues=venues,
                          genres=genres,genre_mode=genre_mode)
        if author:
            name=search_text(author);rows=[w for w in rows if name in search_text(w['author'])]
        if new_only:rows=[w for w in rows if w['is_new']]
        if day!='전체':rows=[w for w in rows if w['webtoon_id'] in self.days.get(day,set())]
        return sorted(rows,key=lambda w:w['title'] if sortkey=='title' else
                      (w[sortkey] is None,-(w[sortkey] or 0),w['title']))


_guard=threading.Lock()
_current=None

def view_model(works,snapshot,metadata):
    global _current
    with _guard:
        if (_current is None or _current.works is not works or _current.snapshot is not snapshot
                or _current.metadata is not metadata):_current=Views(works,snapshot,metadata)
        return _current
