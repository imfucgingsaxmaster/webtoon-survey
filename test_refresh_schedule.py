import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from refresh_schedule import account_plan,refresh_plan,save_status


class RefreshScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.now=datetime.fromisoformat('2026-12-11T10:17:00+09:00')

    def write(self,name,value):
        (self.root/name).write_text(json.dumps(value),encoding='utf-8')

    def test_completed_today_skips_but_next_day_runs(self):
        save_status(self.root,'2026-12-11T09:20:00+09:00','complete',now=self.now)
        self.assertFalse(refresh_plan(self.root,'schedule',now=self.now)['run'])
        tomorrow=datetime.fromisoformat('2026-12-12T09:17:00+09:00')
        self.assertTrue(refresh_plan(self.root,'schedule',now=tomorrow)['run'])

    def test_failed_attempt_reuses_its_boundary_and_preserves_prior_success(self):
        save_status(self.root,'2026-12-10T10:00:00+09:00','complete',now=self.now)
        save_status(self.root,'2026-12-11T09:20:00+09:00','failed',now=self.now)
        plan=refresh_plan(self.root,'schedule',now=self.now)
        self.assertEqual(plan['reason'],'resume_incomplete')
        self.assertEqual(plan['refresh_since'],'2026-12-11T09:20:00+09:00')
        self.assertEqual(json.loads((self.root/'refresh_status.json').read_text())['last_success_refresh_since'],
                         '2026-12-10T10:00:00+09:00')

    def test_failed_older_cycle_does_not_relabel_old_data_as_today(self):
        save_status(self.root,'2026-12-10T09:20:00+09:00','failed',now=self.now)
        plan=refresh_plan(self.root,'schedule',now=self.now)
        self.assertEqual(plan['reason'],'due')
        self.assertEqual(plan['refresh_since'],self.now.isoformat(timespec='seconds'))

    def test_before_morning_boundary_uses_previous_cycle(self):
        save_status(self.root,'2026-12-10T23:39:08+09:00','complete',now=self.now)
        early=datetime.fromisoformat('2026-12-11T02:30:00+09:00')
        self.assertFalse(refresh_plan(self.root,'schedule',now=early)['run'])
        self.assertTrue(refresh_plan(self.root,'schedule',now=self.now)['run'])

    def test_manual_run_and_explicit_resume_are_not_skipped(self):
        save_status(self.root,'2026-12-11T09:20:00+09:00','complete',now=self.now)
        self.assertTrue(refresh_plan(self.root,'workflow_dispatch',now=self.now)['run'])
        plan=refresh_plan(self.root,'workflow_dispatch','2026-12-11T00:20:00Z',now=self.now)
        self.assertEqual(plan['refresh_since'],'2026-12-11T00:20:00+00:00')
        with self.assertRaises(ValueError):refresh_plan(self.root,'workflow_dispatch','2027-01-01T00:00:00Z',now=self.now)
        with self.assertRaises(ValueError):refresh_plan(self.root,'workflow_dispatch','2026-12-11T00:00:00',now=self.now)

    def test_legacy_audit_is_accepted_only_before_status_manifest_exists(self):
        self.write('metadata_latest.json',{'runs':{'weekly_verification':{
            'state':'complete','catalogue_current':True,'started_at':'2026-12-11T09:20:00+09:00'},
            'profiles':{'state':'partial','deferred':0,'refresh_since':'2026-12-11T00:20:00Z'}}})
        self.assertFalse(refresh_plan(self.root,'schedule',now=self.now)['run'])
        save_status(self.root,'2026-12-11T09:20:00+09:00','failed',now=self.now)
        self.assertTrue(refresh_plan(self.root,'schedule',now=self.now)['run'])

    def test_automatic_account_retry_stops_until_manual_owner_action(self):
        for reason in ('captcha_required','security_check_required','credentials_rejected','login_requires_attention'):
            self.write('metadata_latest.json',{'runs':{'series_account':{'state':'needs_attention','reason_code':reason}}})
            self.assertFalse(account_plan(self.root,'workflow_run')['run'])
            self.assertTrue(account_plan(self.root,'workflow_dispatch')['run'])

    def test_completed_noop_workflow_does_not_repeat_account_supplement(self):
        save_status(self.root,'2026-12-11T09:20:00+09:00','complete',now=self.now,run_id='100')
        self.assertFalse(account_plan(self.root,'workflow_run','101')['run'])
        self.assertTrue(account_plan(self.root,'workflow_run','100')['run'])
        self.assertTrue(account_plan(self.root,'workflow_dispatch','101')['run'])

    def test_failed_cycle_keeps_the_previous_completion_clock(self):
        save_status(self.root,'2026-12-10T09:20:00+09:00','complete',now=self.now)
        later=datetime.fromisoformat('2026-12-11T11:00:00+09:00')
        state=save_status(self.root,'2026-12-11T09:20:00+09:00','failed',now=later)
        self.assertEqual(state['last_success_at'],self.now.isoformat(timespec='seconds'))
        self.assertNotIn('completed_at',state)
        self.assertEqual(state['updated_at'],later.isoformat(timespec='seconds'))


if __name__=='__main__':unittest.main()
