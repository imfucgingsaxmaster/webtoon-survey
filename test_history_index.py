import concurrent.futures
import gzip
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import history_index


class HistoryIndexTests(unittest.TestCase):
    def write(self,root,value,name=history_index.NAME):
        path=Path(root)/name
        path.write_bytes(gzip.compress(json.dumps(value).encode(),compresslevel=0,mtime=0))
        return path

    def data(self,value=1):
        return {'schema_version':1,'sources':{'series:1':{'downloads':[['2026-11-20T00:00:00Z',value,str(value),False]]}}}

    def test_same_revision_reads_once_even_with_simultaneous_sessions(self):
        with tempfile.TemporaryDirectory() as root:
            self.write(root,self.data())
            with patch('history_index.json.load',wraps=json.load) as decoder:
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    results=list(pool.map(lambda _:history_index.load_index(root),range(16)))
            self.assertEqual(decoder.call_count,1)
            self.assertTrue(all(result is results[0] for result in results))

    def test_replacement_with_preserved_size_and_mtime_invalidates_cache(self):
        with tempfile.TemporaryDirectory() as root:
            target=self.write(root,self.data(1));before=target.stat()
            first=history_index.load_index(root)
            replacement=self.write(root,self.data(2),'replacement.gz')
            self.assertEqual(replacement.stat().st_size,before.st_size)
            os.utime(replacement,ns=(before.st_atime_ns,before.st_mtime_ns))
            replacement.replace(target)
            second=history_index.load_index(root)
            self.assertIsNot(first,second)
            self.assertEqual(second['sources']['series:1']['downloads'][0][1],2)

    def test_missing_or_corrupt_index_does_not_break_app_and_recovers(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(history_index.load_index(root))
            path=Path(root)/history_index.NAME;path.write_bytes(b'not a gzip file')
            with self.assertLogs('history_index',level='WARNING') as logs:
                self.assertIsNone(history_index.load_index(root))
                self.assertIsNone(history_index.load_index(root))
            self.assertEqual(len(logs.records),1)
            self.write(root,self.data())
            self.assertEqual(history_index.load_index(root),self.data())

    def test_invalid_history_shapes_are_rejected(self):
        for value in ([],{'sources':{}},{'schema_version':1,'sources':[]},
                      {'schema_version':1,'sources':{'series:1':None}},
                      {'schema_version':1,'sources':{'series:1':{'downloads':None}}}):
            with self.subTest(value=value),tempfile.TemporaryDirectory() as root:
                self.write(root,value)
                with self.assertLogs('history_index',level='WARNING'):
                    self.assertIsNone(history_index.load_index(root))

    def test_same_named_files_in_separate_roots_do_not_share_data(self):
        with tempfile.TemporaryDirectory() as first,tempfile.TemporaryDirectory() as second:
            self.write(first,self.data(1));self.write(second,self.data(2))
            self.assertEqual(history_index.load_index(first),self.data(1))
            self.assertEqual(history_index.load_index(second),self.data(2))


if __name__=='__main__':unittest.main()
