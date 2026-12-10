import copy
from contextlib import closing
import gzip
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from types import SimpleNamespace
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

    def test_missing_tracked_archive_is_rejected_even_if_not_in_chart_index(self):
        self.write('history_index.json.gz', {'indexed_files': {}, 'sources': {}})
        with patch.object(radar, '_tracked_history_files', return_value=['metadata_history/tracked.json.gz']):
            with self.assertRaisesRegex(RuntimeError, 'full archive checkout.*1 missing tracked'):
                radar.export_history(self.root, self.db)
        self.assertFalse(self.db.exists())

    def test_published_archives_export_despite_48_unpublished_index_references(self):
        # Representative real production filenames: published raw snapshots and
        # older local-only entries coexist in the cumulative chart index.
        published = ['history/2026-10-15T221710Z.json.gz', 'metadata_history/2026-12-10T160000Z.json.gz']
        self.write(published[0], self.snapshot('01'))
        self.write(published[1], self.cache(self.row()))
        local_only = ['history/2026-10-15T221040Z.json.gz', 'metadata_history/2026-10-15T225209Z.json.gz']
        local_only += [f'metadata_history/old-local-{i:02d}.json.gz' for i in range(46)]
        ledger = {name: 100 for name in [*published, *local_only]}
        index = self.write('history_index.json.gz', {'indexed_files': ledger, 'sources': {
            'series:999': {'downloads': [['2026-10-15T00:00:00Z', 999, '999', False]]}}})
        original_index = index.read_bytes()
        with patch.object(radar, '_tracked_history_files', return_value=published):
            result = radar.export_history(self.root, self.db)
        self.assertEqual(result['archives_imported'], 2)
        self.assertEqual(len(self.rows(self.db, 'title_metrics')), 1)
        self.assertEqual(index.read_bytes(), original_index)
        self.assertEqual(len(self.rows(self.db, 'export_archive_ledger')), 2)

    def test_non_git_directory_exports_supplied_originals_without_fabricating_index_rows(self):
        self.write('metadata_history/available.json.gz', self.cache(self.row()))
        self.write('history_index.json.gz', {'indexed_files': {'metadata_history/unpublished.json.gz': 100},
                                           'sources': {'series:99': {'downloads': [['2026-12-01T00:00:00Z', 100, '100', False]]}}})
        with patch('subprocess.run', side_effect=AssertionError('no Git directory')):
            result = radar.export_history(self.root, self.db)
        self.assertEqual(result['metric_rows_added'], 1)
        self.assertEqual(len(self.rows(self.db, 'title_metrics')), 1)

    def test_git_inventory_uses_committed_tree_not_sparse_worktree_or_chart_ledger(self):
        (self.root / '.git').mkdir()
        inventory = b'history/published.json.gz\0metadata_history/published.json.gz\0history/README.md\0'
        with patch('subprocess.run', return_value=SimpleNamespace(stdout=inventory)) as command:
            self.assertEqual(radar._tracked_history_files(self.root),
                             ['history/published.json.gz', 'metadata_history/published.json.gz'])
        self.assertEqual(command.call_args.args[0][3:],
                         ['ls-tree', '-r', '-z', '--name-only', 'HEAD', '--', 'history', 'metadata_history'])

    def test_git_inventory_failure_does_not_silently_export_a_partial_checkout(self):
        (self.root / '.git').mkdir()
        with patch('subprocess.run', side_effect=OSError('Git unavailable')):
            with self.assertRaisesRegex(RuntimeError, 'Cannot verify the Git archive inventory'):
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
