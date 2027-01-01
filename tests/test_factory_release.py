import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from datetime import timedelta

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import factory_release as release
from factory_worktree import FactoryError
import factory_scheduler as scheduler


def sample(**changes):
    p = dict(id='r1', repository='owner/game', platform='ios', app_id='app1', workflow_id='factory-ios-testflight',
             tag='factory-release/1.2.3-12', commit='a'*40, workflow_sha256='b'*64,
             version='1.2.3', build_number=12, release_notes='Test release')
    p.update(changes)
    return p


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'release'
        release.initialize(self.root, sample())
        self.state = scheduler.read_json(self.root / 'state.json')
        self.record = self.state['releases']['r1']
        self.api = Mock()
        self.api.start.return_value = 'build1'

    def approve(self):
        release.approve(self.state, self.record, 'review receipt')

    def start(self):
        with patch.object(release, 'verify_source'):
            release.start(self.root, self.state, self.record, Path('/repo'), self.api)

    def test_invalid_plan(self):
        for p in [sample(workflow_id='production'), sample(tag='main'), sample(build_number=True), sample(commit='abc'), sample(workflow_sha256='abc'), sample(platform='web'), sample(extra='key')]:
            with self.subTest(p=p), self.assertRaises(FactoryError): release.plan(p)

    def test_android_plan(self):
        self.assertEqual(release.plan(sample(platform='android', workflow_id='factory-android-internal'))['platform'], 'android')

    def test_no_unapproved_dispatch(self):
        with self.assertRaises(FactoryError): self.start()
        self.api.start.assert_not_called()

    def test_expired(self):
        self.approve(); self.record['approved_until'] = (release.now()-timedelta(seconds=1)).isoformat()
        with self.assertRaises(FactoryError): self.start()
        self.api.start.assert_not_called()

    def test_source_drift(self):
        self.approve()
        with patch.object(release, 'verify_source', side_effect=FactoryError('tag drift')), self.assertRaises(FactoryError):
            release.start(self.root, self.state, self.record, Path('/repo'), self.api)
        self.api.start.assert_not_called()
        self.assertEqual(self.record['state'], 'approved')

    def test_intent_before_network_and_duplicate_refusal(self):
        self.approve()
        def check(p):
            self.assertEqual(scheduler.read_json(self.root/'state.json')['releases']['r1']['state'], 'starting')
            return 'build1'
        self.api.start.side_effect = check
        self.start()
        with self.assertRaises(FactoryError): self.start()
        self.api.start.assert_called_once()

    def test_ambiguous_no_retry(self):
        self.approve(); self.api.start.side_effect=FactoryError('timeout')
        with self.assertRaises(FactoryError): self.start()
        self.assertEqual(scheduler.read_json(self.root/'state.json')['releases']['r1']['state'], 'start_uncertain')
        with self.assertRaises(FactoryError): self.start()
        release.reconcile(self.record, 'actual-build', 'operator matched tag, commit, app, workflow and release ID')
        self.assertEqual(self.record['state'], 'running')

    def test_confirmed_no_build_consumes_reservation(self):
        self.approve(); self.api.start.side_effect = FactoryError('timeout')
        with self.assertRaises(FactoryError): self.start()
        release.reconcile_no_build(self.record, 'operator verified no remote build or upload')
        self.assertEqual(self.record['state'], 'withdrawn')
        with self.assertRaises(FactoryError): self.start()
        with self.assertRaises(FactoryError): release.add(self.state, sample(id='r2', tag='factory-release/r2'))

    def test_real_shell_guard_refuses_wrong_pin_and_track(self):
        repo=Path(self.temp.name)/'repo'; repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git','-C',str(repo),*args],text=True,stderr=subprocess.DEVNULL).strip()
        git('init'); git('config','user.name','Test'); git('config','user.email','test@example.invalid')
        git('commit','--allow-empty','-m','fixture')
        sha=git('rev-parse','HEAD')
        guard=Path(__file__).resolve().parents[1]/'templates/factory/release-guard.sh'
        env=dict(os.environ, CM_TRIGGER_SOURCE='api', FACTORY_COMMIT=sha, FACTORY_RELEASE_ID='fixture',
                 FACTORY_VERSION='1.2.3', FACTORY_BUILD_NUMBER='12', GOOGLE_PLAY_TRACK='internal')
        def call(**overrides):
            return subprocess.run(['bash',str(guard),'android'],cwd=repo,env=dict(env,**overrides),capture_output=True).returncode
        self.assertEqual(call(),0)
        self.assertNotEqual(call(FACTORY_COMMIT='0'*40),0)
        self.assertNotEqual(call(GOOGLE_PLAY_TRACK='production'),0)
        self.assertNotEqual(call(CM_TRIGGER_SOURCE='webhook'),0)

    def test_build_finished_not_distribution_or_release(self):
        self.approve(); self.start(); self.api.status.return_value='finished'; release.poll(self.record,self.api)
        self.assertEqual(self.record['state'],'build_finished')
        with self.assertRaises(FactoryError): release.approve_production(self.record,'approval')
        with self.assertRaises(FactoryError): release.record_store(self.record,'released','receipt')
        release.confirm_test(self.record,'actual exact build distributed and device tests passed')
        release.approve_production(self.record,'human approval of exact tested build')
        release.record_store(self.record,'store_submitted','observed in store')
        release.record_store(self.record,'released','observed public release')
        self.assertEqual(self.record['state'],'released')

    def test_cancel_not_confirmed_until_polled(self):
        self.approve(); self.start(); release.cancel(self.root,self.state,self.record,self.api)
        self.assertEqual(self.record['state'],'cancel_requested')
        self.api.status.return_value='canceled'; release.poll(self.record,self.api)
        self.assertEqual(self.record['state'],'build_failed')
        with self.assertRaises(FactoryError): release.confirm_test(self.record,'evidence')

    def test_unknown_status_refused(self):
        self.approve(); self.start(); self.api.status.return_value='success'
        with self.assertRaises(FactoryError): release.poll(self.record,self.api)
        self.assertEqual(self.record['state'],'running')

    def test_version_and_concurrency(self):
        with self.assertRaises(FactoryError): release.add(self.state,sample(id='r2',tag='factory-release/r2'))
        self.approve(); release.add(self.state,sample(id='r2',tag='factory-release/r2',build_number=13))
        with self.assertRaises(FactoryError): release.approve(self.state,self.state['releases']['r2'],'receipt')
        release.withdraw(self.record,'withdrawn before dispatch')
        release.approve(self.state,self.state['releases']['r2'],'receipt')

    def test_ledger_detects_plan_drift(self):
        self.record['plan']['release_notes']='changed'; scheduler.write_state(self.root,self.state)
        with self.assertRaises(FactoryError):
            with release.ledger(self.root): pass

    def test_codmagic_request_exact_payload(self):
        api=release.Codemagic('fake-token'); api.request=Mock(return_value={'id':'b1'})
        self.assertEqual(api.start(sample()),'b1')
        method,path,expected,body=api.request.call_args.args
        self.assertEqual((method,path,expected),('POST','apps/app1/builds',202))
        self.assertEqual(body['workflow_id'],'factory-ios-testflight'); self.assertNotIn('branch',body)
        self.assertEqual(body['environment']['variables']['FACTORY_COMMIT'],'a'*40)
        self.assertNotIn('GOOGLE_PLAY_TRACK',json.dumps(body))
        api.request.return_value={'id':'wrong','status':'finished'}
        with self.assertRaises(FactoryError): api.status('b1')

    def test_verify_source_pin_and_remote_tag(self):
        p=sample(workflow_sha256=hashlib.sha256(b'workflow').hexdigest())
        ref='refs/tags/'+p['tag']
        def git_text(repo,*args,agent=False):
            if args[0]=='remote': return 'git@github.com:owner/game.git'
            if args[0]=='rev-parse': return p['commit']
            if args[0]=='ls-remote':
                self.assertTrue(agent)  # an SSH key may live only in the agent
                return p['commit']+'\t'+ref
            raise AssertionError(args)
        with patch.object(release.wt,'verify_repo'), patch.object(release.wt,'clean',return_value=True), patch.object(release.wt,'git',return_value=b'workflow'), patch.object(release.wt,'git_text',side_effect=git_text):
            release.verify_source(Path('/repo'),self.root,p)
            with self.assertRaises(FactoryError): release.verify_source(Path('/repo'),self.root,sample())

    def test_wrong_build_id_does_not_block_all_later_releases(self):
        self.approve(); self.start(); self.api.status.side_effect=FactoryError('HTTP 404')
        with self.assertRaises(FactoryError): release.poll(self.record,self.api)
        with self.assertRaises(FactoryError): release.reconcile(self.record,'build2','')
        release.reconcile(self.record,'build2','operator found the typo')
        self.assertEqual((self.record['state'],self.record['build_id']),('running','build2'))
        last=self.record['events'][-1]; self.assertTrue(last['previous_build_id']); self.assertNotEqual(last['previous_build_id'],'build2'); self.assertEqual(last['build_id'],'build2')
        release.withdraw(self.record,'operator confirmed the build was deleted')
        self.assertEqual(self.record['state'],'withdrawn')
        self.assertEqual(self.record['events'][-1]['action'],'operator_withdrew_confirmed_no_active_build')


if __name__ == '__main__': unittest.main()
