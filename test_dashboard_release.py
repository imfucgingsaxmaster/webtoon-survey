import gzip
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dashboard_release as release


class DashboardReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix='dashboard-release-test-')
        self.root=Path(self.temporary.name).resolve()
        self.assertEqual(self.root.parent,Path(tempfile.gettempdir()).resolve())
        self.source=self.root/'source';self.source.mkdir()
        self.remote=self.root/'remote.git'
        self.git(self.source,'init','--quiet','--initial-branch=main')
        self.git(self.source,'config','user.name','Release test')
        self.git(self.source,'config','user.email','test@example.invalid')
        for name in release.REQUIRED:
            path=self.source/name;path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text('# runtime module\n' if name.endswith('.py') else '{}',encoding='utf-8')
        self.write_json('catalog_latest.json',{'titles':[],'memberships':[]})
        history=gzip.compress(json.dumps({'schema_version':1,'sources':{}}).encode(),mtime=0)
        (self.source/'history_index.json.gz').write_bytes(history)
        self.write_json('metadata_latest.json',{'history_index':{'sha256':hashlib.sha256(history).hexdigest()}})
        (self.source/'requirements.txt').write_text('streamlit>=1.40,<2\n')
        (self.source/'history').mkdir();(self.source/'history'/'archive.gz').write_bytes(b'old archive must remain')
        (self.source/'metadata_history').mkdir();(self.source/'metadata_history'/'archive.gz').write_bytes(b'old metadata must remain')
        (self.source/'account_private.txt').write_text('DO_NOT_COPY_TEST_SENTINEL')
        (self.source/'.gitignore').write_text('.env\n.radar_cache/\n')
        self.commit()
        self.git(self.root,'init','--bare','--quiet',str(self.remote))
        self.git(self.source,'remote','add','origin',str(self.remote))
        self.git(self.source,'push','--quiet','origin','main')

    def tearDown(self):
        # Cleanup is restricted to the independently created test directory.
        self.assertEqual(self.root.parent,Path(tempfile.gettempdir()).resolve())
        self.assertTrue(self.root.name.startswith('dashboard-release-test-'))
        self.temporary.cleanup()

    def git(self,root,*args,input=None):
        return release._git(root,*args,input=input).stdout

    def write_json(self,name,value):
        (self.source/name).write_text(json.dumps(value),encoding='utf-8')

    def commit(self):
        self.git(self.source,'add','--all')
        self.git(self.source,'commit','--quiet','-m','fixture')

    def source_state(self):
        return (self.git(self.source,'show-ref'),self.git(self.source,'status','--porcelain','-z'),
                (self.source/'.git'/'config').read_bytes(),
                {p.relative_to(self.source).as_posix():p.read_bytes() for p in self.source.rglob('*')
                 if p.is_file() and '.git' not in p.relative_to(self.source).parts})

    def test_plan_reads_committed_allowlist_not_dirty_or_ignored_files(self):
        (self.source/'app.py').write_text('raise Exception("uncommitted code")\n')
        (self.source/'.env').write_text('IGNORED_SECRET_TEST_SENTINEL')
        (self.source/'untracked.py').write_text('UNTRACKED_TEST_SENTINEL')
        before=self.source_state()
        plan=release.prepare_release(self.source)
        self.assertEqual(set(plan['files']),set(release.REQUIRED))
        self.assertEqual(plan['files']['app.py'].decode().splitlines(),['# runtime module'])
        self.assertFalse(any(b'TEST_SENTINEL' in data for data in plan['files'].values()))
        self.assertEqual(before,self.source_state())

    def test_optional_refresh_status_is_included_when_committed(self):
        self.write_json('refresh_status.json',{'state':'partial'});self.commit()
        plan=release.prepare_release(self.source)
        self.assertEqual(json.loads(plan['files']['refresh_status.json']),{'state':'partial'})

    def test_partial_clone_unavailable_archive_sizes_do_not_require_downloads(self):
        actual=release._git
        def partial(root,*args,**kwargs):
            result=actual(root,*args,**kwargs)
            if args[0]=='ls-tree':
                entries=result.stdout.split(b'\0')
                for i,entry in enumerate(entries):
                    if b'\thistory/' in entry:
                        header,path=entry.split(b'\t',1)
                        mode,kind,oid,size=header.split()
                        entries[i]=b' '.join((mode,kind,oid,b'BAD'))+b'\t'+path
                return SimpleNamespace(stdout=b'\0'.join(entries),returncode=0)
            return result
        with patch('dashboard_release._git',side_effect=partial):
            plan=release.prepare_release(self.source)
        self.assertEqual(set(plan['files']),set(release.REQUIRED))

    def test_partial_clone_unavailable_selected_blob_fails_explicitly(self):
        actual=release._tree
        def partial(root,revision):
            tree=actual(root,revision);tree['app.py']['size']=None
            return tree
        with patch('dashboard_release._tree',side_effect=partial):
            with self.assertRaisesRegex(release.ReleaseError,'unavailable locally: app.py'):
                release.prepare_release(self.source)

    def test_first_publish_has_no_parent_and_preserves_source_and_main(self):
        self.git(self.source,'tag','keep-original')
        self.git(self.source,'push','--quiet','origin','refs/tags/keep-original')
        before=self.source_state()
        main=self.git(self.remote,'rev-parse','refs/heads/main')
        tag=self.git(self.remote,'rev-parse','refs/tags/keep-original')
        result=release.publish_release(release.prepare_release(self.source))
        self.assertEqual(result['state'],'published')
        self.assertEqual(before,self.source_state())
        self.assertEqual(self.git(self.remote,'rev-parse','refs/heads/main'),main)
        self.assertEqual(self.git(self.remote,'rev-parse','refs/tags/keep-original'),tag)
        self.assertEqual(len(self.git(self.remote,'rev-list','--parents','-n','1',release.TARGET_REF).split()),1)
        names=set(self.git(self.remote,'ls-tree','-r','--name-only',release.TARGET_REF).decode().splitlines())
        self.assertEqual(names,set(release.REQUIRED)|{release.MANIFEST})
        self.assertEqual(self.git(self.remote,'rev-list','--count',release.TARGET_REF).strip(),b'1')

    def test_republish_is_idempotent_and_update_is_fast_forward_only(self):
        plan=release.prepare_release(self.source)
        first=release.publish_release(plan)
        self.assertEqual(release.publish_release(plan)['state'],'unchanged')
        (self.source/'app.py').write_text('# next committed version\n');self.commit()
        before=self.source_state();main=self.git(self.remote,'rev-parse','main')
        second=release.publish_release(release.prepare_release(self.source))
        self.assertEqual(second['state'],'published')
        parents=self.git(self.remote,'rev-list','--parents','-n','1',release.TARGET_REF).decode().split()
        self.assertEqual(parents[1:], [first['runtime_commit']])
        self.assertEqual(self.git(self.remote,'rev-parse','main'),main)
        self.assertEqual(self.source_state(),before)

    def test_unmanaged_existing_runtime_branch_is_preserved(self):
        self.git(self.source,'push','--quiet','origin','HEAD:'+release.TARGET_REF)
        original=self.git(self.remote,'rev-parse',release.TARGET_REF)
        with self.assertRaises(release.ReleaseError):
            release.publish_release(release.prepare_release(self.source))
        self.assertEqual(self.git(self.remote,'rev-parse',release.TARGET_REF),original)

    def test_rejected_push_does_not_retry_with_force_or_touch_source(self):
        release.publish_release(release.prepare_release(self.source))
        original=self.git(self.remote,'rev-parse',release.TARGET_REF)
        (self.source/'app.py').write_text('# next version\n');self.commit()
        plan=release.prepare_release(self.source);before=self.source_state()
        actual=release._git;commands=[]
        def reject(root,*args,**kwargs):
            commands.append(args)
            if args[0]=='push':raise release.ReleaseError('Simulated non-fast-forward rejection')
            return actual(root,*args,**kwargs)
        with patch('dashboard_release._git',side_effect=reject):
            with self.assertRaisesRegex(release.ReleaseError,'non-fast-forward'):
                release.publish_release(plan)
        self.assertEqual(sum(args[0]=='push' for args in commands),1)
        self.assertFalse(any(arg in ('--force','-f','reset','clean','--delete') or arg.startswith('+') for args in commands for arg in args))
        self.assertEqual(self.git(self.remote,'rev-parse',release.TARGET_REF),original)
        self.assertEqual(self.source_state(),before)

    def test_missing_dependency_and_symlink_are_rejected_before_publish(self):
        (self.source/'app.py').write_text('from omitted_module import helper\n')
        (self.source/'omitted_module.py').write_text('helper=1\n');self.commit()
        with self.assertRaisesRegex(release.ReleaseError,'omitted local modules'):
            release.prepare_release(self.source)
        oid=self.git(self.source,'hash-object','-w','--stdin',input=b'account_private.txt').decode().strip()
        self.git(self.source,'update-index','--cacheinfo','120000,'+oid+',app.py')
        self.git(self.source,'commit','--quiet','-m','symlink fixture')
        with self.assertRaisesRegex(release.ReleaseError,'regular committed files'):
            release.prepare_release(self.source)

    def test_bad_bootstrap_digest_and_uncommitted_required_file_are_rejected(self):
        self.write_json('metadata_latest.json',{'history_index':{'sha256':'0'*64}});self.commit()
        with self.assertRaisesRegex(release.ReleaseError,'bootstrap'):
            release.prepare_release(self.source)
        self.git(self.source,'rm','--cached','dashboard_views.py')
        self.git(self.source,'commit','--quiet','-m','missing required fixture')
        with self.assertRaisesRegex(release.ReleaseError,'missing'):
            release.prepare_release(self.source)

    def test_invalid_publish_allowlist_cannot_write_git_config(self):
        plan=release.prepare_release(self.source)
        plan['files']['.git/config']=b'unsafe'
        with self.assertRaisesRegex(release.ReleaseError,'allowlist'):
            release.publish_release(plan)

    def test_git_environment_cannot_redirect_writes_to_source(self):
        # On Windows, clearing/restoring os.environ can remove originally empty
        # native environment values. Never alter the process environment here.
        supplied=dict(os.environ,GIT_DIR=str(self.source/'.git'),GIT_WORK_TREE=str(self.source),
                      GIT_INDEX_FILE=str(self.source/'.git'/'index'),GIT_CONFIG_COUNT='1',
                      GIT_CONFIG_KEY_0='core.worktree',GIT_CONFIG_VALUE_0=str(self.source))
        before=supplied.copy()
        env=release._environment(supplied)
        self.assertEqual(supplied,before)
        for name in ('GIT_DIR','GIT_WORK_TREE','GIT_INDEX_FILE','GIT_CONFIG_COUNT','GIT_CONFIG_KEY_0','GIT_CONFIG_VALUE_0'):
            self.assertNotIn(name,env)


if __name__=='__main__':unittest.main()
