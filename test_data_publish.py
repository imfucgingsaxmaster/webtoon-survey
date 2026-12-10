import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from data_publish import publish_data


@unittest.skipUnless(shutil.which('git'), 'git is required')
class PublishTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name)
        self.remote=self.base/'remote.git'
        self.writer=self.base/'writer'
        self.editor=self.base/'editor'
        self.git(self.base,'init','--bare','--initial-branch=main',str(self.remote))
        self.git(self.base,'clone',str(self.remote),str(self.writer))
        self.configure(self.writer)
        (self.writer/'metadata_latest.json').write_text('{}')
        self.git(self.writer,'add','.')
        self.git(self.writer,'commit','-m','initial')
        self.git(self.writer,'push','origin','main')
        self.git(self.base,'clone',str(self.remote),str(self.editor))
        self.configure(self.editor)

    @staticmethod
    def git(root,*args):
        try:return subprocess.run(['git',*args],cwd=root,check=True,capture_output=True,text=True)
        except subprocess.CalledProcessError as exc:
            raise AssertionError('Local Git fixture failed: '+exc.stderr) from exc

    def configure(self,root):
        self.git(root,'config','user.name','Test')
        self.git(root,'config','user.email','test@example.com')

    def test_retries_remote_advance_without_losing_code_or_observations(self):
        (self.writer/'metadata_latest.json').write_text('{"fresh": 1}')
        original_run=subprocess.run
        raced=False
        def race(args,**kwargs):
            nonlocal raced
            if args[:2]==['git','push'] and Path(kwargs.get('cwd',''))==self.writer and not raced:
                raced=True
                (self.editor/'app.py').write_text('# concurrent code edit')
                for command in [('add','app.py'),('commit','-m','code edit'),('push','origin','main')]:
                    original_run(['git',*command],cwd=self.editor,check=True,capture_output=True)
            return original_run(args,**kwargs)
        with patch('data_publish.subprocess.run',side_effect=race),patch('data_publish.time.sleep'):
            publish_data(self.writer,'data update')
        self.assertTrue(raced)
        self.git(self.editor,'pull','--ff-only')
        self.assertEqual(json.loads((self.editor/'metadata_latest.json').read_text()),{'fresh':1})
        self.assertEqual((self.writer/'app.py').read_text(),'# concurrent code edit')

    def test_final_save_publishes_already_committed_checkpoint(self):
        (self.writer/'metadata_latest.json').write_text('{"fresh": 2}')
        self.git(self.writer,'add','metadata_latest.json')
        self.git(self.writer,'commit','-m','previous unpushed checkpoint')
        publish_data(self.writer,'final save')
        self.git(self.editor,'pull','--ff-only')
        self.assertEqual(json.loads((self.editor/'metadata_latest.json').read_text()),{'fresh':2})

    def test_throttle_coalesces_checkpoints_but_forced_final_save_preserves_every_archive(self):
        archive=self.writer/'metadata_history';archive.mkdir()
        (archive/'first.json.gz').write_bytes(b'first historical record')
        (self.writer/'metadata_latest.json').write_text('{"fresh": 1}')
        with patch('data_publish.time.time',return_value=1000) as clock:
            publish_data(self.writer,'first',minimum_interval=900)
            clock.return_value=1010
            (archive/'second.json.gz').write_bytes(b'second historical record')
            (self.writer/'metadata_latest.json').write_text('{"fresh": 2}')
            result=publish_data(self.writer,'second',minimum_interval=900)
            self.assertEqual(result['state'],'deferred')
            self.git(self.editor,'pull','--ff-only')
            self.assertEqual(json.loads((self.editor/'metadata_latest.json').read_text()),{'fresh':1})
            self.assertTrue((archive/'second.json.gz').exists())
            publish_data(self.writer,'final',force=True,minimum_interval=900)
        self.git(self.editor,'pull','--ff-only')
        self.assertEqual(json.loads((self.editor/'metadata_latest.json').read_text()),{'fresh':2})
        self.assertEqual((self.editor/'metadata_history'/'first.json.gz').read_bytes(),b'first historical record')
        self.assertEqual((self.editor/'metadata_history'/'second.json.gz').read_bytes(),b'second historical record')

    def test_failed_push_does_not_start_a_throttle_window_or_lose_pending_commit(self):
        (self.writer/'metadata_latest.json').write_text('{"fresh": 3}')
        original_run=subprocess.run
        def failure(args,**kwargs):
            if args[:2]==['git','push']:raise subprocess.CalledProcessError(1,args)
            return original_run(args,**kwargs)
        with patch('data_publish.subprocess.run',side_effect=failure),patch('data_publish.time.sleep'):
            with self.assertRaises(subprocess.CalledProcessError):
                publish_data(self.writer,'temporarily unavailable',minimum_interval=900)
        self.assertFalse((self.writer/'.radar_cache'/'last_publish.json').exists())
        self.assertEqual(publish_data(self.writer,'retry',minimum_interval=900)['state'],'published')
        self.git(self.editor,'pull','--ff-only')
        self.assertEqual(json.loads((self.editor/'metadata_latest.json').read_text()),{'fresh':3})

    def test_sparse_publisher_keeps_unmaterialized_history_and_adds_new_archive(self):
        archive=self.writer/'metadata_history';archive.mkdir()
        (archive/'preserved.json.gz').write_bytes(b'preserved')
        self.git(self.writer,'add','metadata_history')
        self.git(self.writer,'commit','-m','preserved history')
        self.git(self.writer,'push','origin','main')
        self.git(self.writer,'sparse-checkout','set','--cone','.github')
        self.assertFalse((archive/'preserved.json.gz').exists())
        archive.mkdir(exist_ok=True)
        (archive/'new.json.gz').write_bytes(b'new')
        publish_data(self.writer,'sparse checkpoint')
        self.git(self.editor,'pull','--ff-only')
        self.assertEqual((self.editor/'metadata_history'/'preserved.json.gz').read_bytes(),b'preserved')
        self.assertEqual((self.editor/'metadata_history'/'new.json.gz').read_bytes(),b'new')


if __name__=='__main__':unittest.main()
