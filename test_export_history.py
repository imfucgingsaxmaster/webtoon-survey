import copy
from contextlib import closing
import gzip
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import metadata
import radar


class ExportHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / 'outputs' / 'catalogue.sqlite'

    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        # Uncompressed DEFLATE makes same-length content replacement tests exact.
        path.write_bytes(gzip.compress(json.dumps(value, ensure_ascii=False).encode(), compresslevel=0, mtime=0))
        return path

    def row(self, ident='1', stamp='2026-12-01T00:00:00+00:00', count=12345):
        row = metadata.parse_webtoon({'titleId': int(ident), 'titleName': '작품 ' + ident,
                                      'favoriteCount': count,
                                      'curationTagList': [{'tagName': '판타지', 'curationType': 'GENRE_FANTASY'}]},
                                     ident, stamp)
        row['official_tags'].append('원문 태그')
        return row

    def cache(self, *rows):
        return {'webtoon': {str(i): row for i, row in enumerate(rows)}, 'series': {}}

    def snapshot(self, day):
        return {'schema_version': 2, 'collection_status': 'complete', 'snapshot_id': 'snapshot-' + day,
                'observed_at': f'2026-12-{day}T00:00:00+00:00', 'scope': '테스트', 'series_status': '테스트',
                'titles': [{'title_id': '1', 'platform': '네이버웹툰', 'title': '작품', 'author': '작가',
                            'rating': 9.9, 'status': '연재', 'url': 'https://comic.naver.com/webtoon/list?titleId=1'}],
                'memberships': [{'title_id': '1', 'group': '월', 'position': 1}],
                'coverage': [{'group': '월', 'expected': 1, 'items': 1, 'pages': 1}]}

    def rows(self, db, table):
        with closing(sqlite3.connect(db)) as con:
            return sorted(con.execute('SELECT * FROM ' + table).fetchall())

    def test_exact_sqlite_equivalence_with_duplicate_observations_and_original_payload(self):
        old = self.row()
        changed_same_stamp = dict(copy.deepcopy(old), source_url='https://example.test/new-source', genres=['액션'])
        latest = self.row(stamp='2026-12-02T00:00:00Z', count=13000)
        series = self.row(ident='9')
        series.update(platform='네이버시리즈', source_url='https://series.naver.com/comic/detail.series?productNo=9')
        series['metrics']['interest'] = metadata.parse_count('')
        series['metrics']['downloads'] = metadata.parse_count('1.2만')
        series['metrics']['comments'] = metadata.parse_count('0')
        archives = [self.cache(old), self.cache(changed_same_stamp, old, latest)]
        archives[1]['series'] = {'9': series}
        for i, cache in enumerate(archives):
            self.write(f'metadata_history/{i}.json.gz', cache)
        snapshots = [self.snapshot('01'), self.snapshot('02')]
        for i, snapshot in enumerate(snapshots):
            self.write(f'history/{i}.json.gz', snapshot)
        reference = self.root / 'reference.sqlite'
        for snapshot in snapshots:
            radar.ingest(snapshot, reference)
        for archive in archives:
            metadata.export_metadata(archive, reference)
        result = radar.export_history(self.root, self.db)
        self.assertEqual(result, {'archives_imported': 4, 'archives_reused': 0, 'metric_rows_added': 3})
        for table in ('catalogue_snapshots', 'catalogue_titles', 'catalogue_memberships', 'title_metrics'):
            self.assertEqual(self.rows(self.db, table), self.rows(reference, table), table)
        with closing(sqlite3.connect(self.db)) as con:
            actual = con.execute('SELECT source_url, payload FROM title_metrics WHERE observed_at=? AND title_id=?',
                                 (old['observed_at'], old['title_id'])).fetchone()
        self.assertEqual(actual[0], old['source_url'])
        self.assertEqual(json.loads(actual[1]), old)

    def test_cached_database_reuses_archives_without_json_decoding(self):
        for i in range(3):
            self.write(f'metadata_history/{i}.json.gz', self.cache(self.row()))
        radar.export_history(self.root, self.db)
        restored = self.root / 'restored.sqlite'
        shutil.copyfile(self.db, restored)
        for path in (self.root / 'metadata_history').glob('*'):
            os.utime(path, (1, 1))  # Fresh checkouts have different filesystem times.
        with patch.object(radar, '_read_archive', side_effect=AssertionError('already imported')):
            result = radar.export_history(self.root, restored)
        self.assertEqual(result['archives_reused'], 3)
        self.assertEqual(result['archives_imported'], 0)
        self.assertEqual(self.rows(restored, 'title_metrics'), self.rows(self.db, 'title_metrics'))

    def test_only_new_observations_are_serialized_even_in_new_database(self):
        old, new = self.row(), self.row(stamp='2026-12-02T00:00:00Z')
        for i in range(10):
            self.write(f'metadata_history/{i:02d}.json.gz', self.cache(old))
        self.write('metadata_history/11.json.gz', self.cache(old, new))
        with patch.object(metadata, 'search_tags', wraps=metadata.search_tags) as serialize:
            radar.export_history(self.root, self.db)
        self.assertEqual(serialize.call_count, 2)
        self.assertEqual(len(self.rows(self.db, 'title_metrics')), 2)

    def test_appended_archive_only_adds_its_new_record(self):
        self.write('metadata_history/1.json.gz', self.cache(self.row()))
        radar.export_history(self.root, self.db)
        self.write('metadata_history/2.json.gz', self.cache(self.row(), self.row(ident='2')))
        with patch.object(radar, '_read_archive', wraps=radar._read_archive) as reader:
            result = radar.export_history(self.root, self.db)
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(result, {'archives_imported': 1, 'archives_reused': 1, 'metric_rows_added': 1})

    def test_replaced_archive_same_size_and_mtime_is_not_skipped(self):
        path = self.write('metadata_history/1.json.gz', self.cache(self.row(ident='1')))
        before = path.stat()
        radar.export_history(self.root, self.db)
        self.write('metadata_history/1.json.gz', self.cache(self.row(ident='2')))
        self.assertEqual(path.stat().st_size, before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        result = radar.export_history(self.root, self.db)
        self.assertEqual(result['archives_imported'], 1)
        self.assertEqual(len(self.rows(self.db, 'title_metrics')), 2)

    def test_failed_import_is_not_marked_completed_and_can_resume(self):
        self.write('metadata_history/1.json.gz', self.cache(self.row()))
        original = metadata.export_metadata
        def interrupted(cache, db):
            original(cache, db)
            if cache.get('webtoon'):
                raise RuntimeError('interruption after data commit')
        with patch.object(metadata, 'export_metadata', side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError, 'interruption'):
                radar.export_history(self.root, self.db)
        self.assertEqual(self.rows(self.db, 'export_archive_ledger'), [])
        result = radar.export_history(self.root, self.db)
        self.assertEqual(result['archives_imported'], 1)
        self.assertEqual(len(self.rows(self.db, 'title_metrics')), 1)

    def test_corrupt_archive_never_gets_a_completed_ledger_entry(self):
        path = self.root / 'metadata_history' / 'broken.json.gz'
        path.parent.mkdir()
        path.write_bytes(b'not gzip')
        with self.assertRaises(gzip.BadGzipFile):
            radar.export_history(self.root, self.db)
        self.assertEqual(self.rows(self.db, 'export_archive_ledger'), [])

    def test_compact_index_cannot_silently_replace_missing_original_payloads(self):
        self.write('history_index.json.gz', {'indexed_files': {'metadata_history/missing.json.gz': 100},
                                           'sources': {'webtoon:1': {'interest': [['2026-12-01T00:00:00Z', 100, '100', False]]}}})
        with self.assertRaisesRegex(RuntimeError, 'full archive checkout'):
            radar.export_history(self.root, self.db)
        self.assertFalse(self.db.exists())

    def test_dropped_metrics_table_invalidates_its_archive_ledger(self):
        self.write('metadata_history/1.json.gz', self.cache(self.row()))
        radar.export_history(self.root, self.db)
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute('DROP TABLE title_metrics')
        result = radar.export_history(self.root, self.db)
        self.assertEqual(result['archives_imported'], 1)
        self.assertEqual(len(self.rows(self.db, 'title_metrics')), 1)

    def test_catalogue_only_saves_validated_snapshot_without_exporting(self):
        old, latest = self.snapshot('01'), self.snapshot('02')
        (self.root / 'catalog_latest.json').write_text(json.dumps(old), encoding='utf-8')
        with patch.object(radar, 'PublicClient'), \
             patch.object(radar, 'collect_active_catalogue', return_value=latest), \
             patch.object(radar, 'export_history', side_effect=AssertionError('no export')), \
             patch.object(radar, 'export_excel', side_effect=AssertionError('no workbook')):
            result = radar.run(root=self.root, catalogue_only=True)
        self.assertEqual(result, latest)
        self.assertEqual(json.loads((self.root / 'catalog_latest.json').read_text(encoding='utf-8')), latest)
        self.assertEqual(radar._read_archive(self.root / 'history' / 'snapshot-02.json.gz'), latest)
        self.assertFalse(self.db.exists())


if __name__ == '__main__':
    unittest.main()
