import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import factory_deployment as d
import factory_compose_deploy as c
import factory_common as common
import factory_modules as modules
from factory_worktree import FactoryError

OLD='ghcr.io/owner/game@sha256:'+'a'*64
NEW='ghcr.io/owner/game@sha256:'+'b'*64
COMMIT='c'*40


def sample(**kw):
    p=dict(id='deploy1', repository='owner/game', target='on-premise', tag='factory-deploy/r1', commit=COMMIT,
           workflow_sha256='d'*64, image=NEW)
    p.update(kw); return p


def evidence(env='staging', rid=123, **kw):
    p=dict(deployment_id='deploy1', environment=env, commit=COMMIT, image=NEW, status='healthy', run_id=rid, previous_image=OLD)
    p.update(kw); return p


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name).resolve(); self.root=self.path/'state'; d.init(self.root,sample())
        self.record=common.read_json(self.root/'state.json'); self.api=Mock(); self.api.start.return_value=123

    def approve(self): d.approve(self.record,'reviewed fixture')
    def dispatch(self):
        with patch.object(d,'verify_source'): d.dispatch(self.root,self.record,Path('/repo'),self.api)

    def test_invalid_plans(self):
        for value in (sample(image='ghcr.io/owner/game:latest'),sample(image='ghcr.io/other/game@sha256:'+'a'*64),sample(tag='main'),sample(target='production'),sample(commit='abc'),sample(extra='secret')):
            with self.assertRaises(FactoryError): d.plan(value)
        self.assertEqual(d.plan(sample(target='cloud'))['target'],'cloud')

    def test_approval_expiry_and_no_call(self):
        with self.assertRaises(FactoryError): self.dispatch()
        self.approve();self.record['approved_until']=(d.now()-timedelta(seconds=1)).isoformat()
        with self.assertRaises(FactoryError): self.dispatch()
        self.api.start.assert_not_called()

    def test_dispatch_durable_and_duplicate(self):
        self.approve()
        def check(value):
            self.assertEqual(common.read_json(self.root/'state.json')['state'],'dispatching'); return 123
        self.api.start.side_effect=check; self.dispatch()
        with self.assertRaises(FactoryError): self.dispatch()
        self.api.start.assert_called_once()

    def test_uncertain_no_retry(self):
        self.approve(); self.api.start.side_effect=FactoryError('unknown result')
        with self.assertRaises(FactoryError): self.dispatch()
        self.assertEqual(common.read_json(self.root/'state.json')['state'],'dispatch_uncertain')
        with self.assertRaises(FactoryError): self.dispatch()
        d.reconcile(self.record,123,'operator matched exact run'); self.assertEqual(self.record['state'],'running')

    def test_tag_drift_refuses_network(self):
        self.approve()
        with patch.object(d,'verify_source',side_effect=FactoryError('drift')),self.assertRaises(FactoryError):
            d.dispatch(self.root,self.record,Path('/repo'),self.api)
        self.api.start.assert_not_called()

    def test_exact_success_and_production_handoff(self):
        self.approve(); self.dispatch(); self.api.status.return_value=('completed','success'); d.poll(self.record,self.api)
        self.assertEqual(self.record['state'],'workflow_succeeded')
        with self.assertRaises(FactoryError): d.approve_production(self.record,'not verified')
        for r in (evidence(status='rolled_back'),evidence(image=OLD),evidence(rid=124),evidence(commit='0'*40)):
            with self.assertRaises(FactoryError): d.receipt(self.record,'staging',r,'bad')
        d.receipt(self.record,'staging',evidence(),'observed exact staged health')
        d.approve_production(self.record,'same digest review')
        with self.assertRaises(FactoryError): d.receipt(self.record,'production',evidence(env='production'),'same run forbidden')
        d.receipt(self.record,'production',evidence(env='production',rid=456),'observed production health')
        self.assertEqual(self.record['state'],'production_verified')

    def test_wrong_run_id_can_be_corrected_or_withdrawn(self):
        self.approve();self.dispatch();self.api.status.side_effect=FactoryError('HTTP 404')
        with self.assertRaises(FactoryError): d.poll(self.record,self.api)
        d.reconcile(self.record,456,'operator found the typo');self.assertEqual(self.record['run_id'],456)
        last=self.record['events'][-1];self.assertEqual((last['previous_run_id'],last['run_id']),(123,456))
        d.withdraw(self.record,'operator confirmed no active run');self.assertEqual(self.record['state'],'withdrawn')

    def test_cancel_is_not_rollback(self):
        self.approve();self.dispatch();self.api.status.return_value=('in_progress',None)
        d.cancel(self.root,self.record,self.api); self.assertEqual(self.record['state'],'cancel_requested')
        self.api.status.return_value=('completed','cancelled'); d.poll(self.record,self.api)
        self.assertEqual(self.record['state'],'workflow_failed')
        with self.assertRaises(FactoryError): d.receipt(self.record,'staging',evidence(),'bad')

    def test_api_exact_v3_shape_and_identity(self):
        api=d.GitHub('fake-token');api.request=Mock(return_value={'workflow_run_id':123})
        self.assertEqual(api.start(sample()),123)
        method,path,status,payload=api.request.call_args.args
        self.assertEqual((method,path,status),('POST','repos/owner/game/actions/workflows/factory-deploy-staging.yml/dispatches',200))
        self.assertEqual(payload,{'ref':'factory-deploy/r1','inputs':{'deployment_id':'deploy1','expected_commit':COMMIT,'image':NEW}})
        valid=dict(id=123,head_sha=COMMIT,event='workflow_dispatch',run_attempt=1,path=d.WORKFLOW_PATH,display_title='factory-deploy:deploy1',status='completed',conclusion='success')
        api.request.return_value=valid;self.assertEqual(api.status(sample(),123),('completed','success'))
        for field,value in [('run_attempt',2),('head_sha','0'*40),('display_title','other'),('path','production.yml'),('conclusion','unknown')]:
            api.request.return_value=dict(valid,**{field:value})
            with self.assertRaises(FactoryError): api.status(sample(),123)

    def test_ledger_drift(self):
        self.record['plan']['image']=OLD;common.write_state(self.root,self.record)
        with self.assertRaises(FactoryError):
            with d.locked(self.root): pass

    def test_module_is_independent(self):
        bundle=self.path/'bundle';modules.install(modules.SOURCE,bundle,modules.configuration('deployment',[],[]))
        self.assertEqual(modules.verify(bundle)['enabled'],['core','deployment_manager'])
        self.assertFalse((bundle/'scripts/factory_launcher.py').exists())
        for cmd in ('deploy','compose-deploy'):
            out=subprocess.run([sys.executable,'-B',str(bundle/'scripts/factory_modules.py'),'run','--bundle',str(bundle),cmd,'--','--help'],capture_output=True,timeout=10)
            self.assertEqual(out.returncode,0,out.stderr)


class ComposeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.path=Path(self.tmp.name).resolve()
        file=self.path/'compose.yaml';file.write_text('services: {}\n')
        self.cfg=dict(repository='owner/game',environment='staging',compose_file=str(file),compose_sha256=hashlib.sha256(file.read_bytes()).hexdigest(),project='game-staging',service='api',image_repository='ghcr.io/owner/game',health_seconds=5)
        self.root=self.path/'state'; self.docker=Mock();self.docker.image_id.return_value='sha256:'+'0'*64;self.docker.healthy.return_value=True;self.docker.pull.return_value='sha256:'+'1'*64
        c.init(self.root,self.cfg,OLD,self.docker);self.state=common.read_json(self.root/'state.json');self.docker.reset_mock()
        self.candidate=evidence();del self.candidate['previous_image'];del self.candidate['status']

    def apply(self): return c.apply(self.root,self.state,self.cfg,self.candidate,self.docker)
    def test_config_rejects_prod_and_hash_drift(self):
        with self.assertRaises(FactoryError): c.config(dict(self.cfg,environment='production'))
        Path(self.cfg['compose_file']).write_text('changed')
        with self.assertRaises(FactoryError): c.config(self.cfg)

    def test_success_and_duplicate(self):
        def pull(image,commit):
            self.assertEqual(common.read_json(self.root/'state.json')['phase'],'applying');return 'sha256:'+'1'*64
        self.docker.pull.side_effect=pull;result=self.apply();self.assertEqual(result['status'],'healthy');self.assertEqual(self.state['current_image'],NEW)
        self.docker.up.assert_called_once_with(NEW)
        with self.assertRaises(FactoryError): self.apply()

    def test_health_failure_rollback(self):
        self.docker.wait_healthy.side_effect=[FactoryError('unhealthy'),None]
        result=self.apply();self.assertEqual(result['status'],'rolled_back');self.assertEqual(self.state['current_image'],OLD)
        self.assertEqual([x.args[0] for x in self.docker.up.call_args_list],[NEW,OLD])

    def test_rollback_failure_holds(self):
        self.docker.wait_healthy.side_effect=FactoryError('failed')
        self.assertEqual(self.apply()['status'],'recovery_required');self.assertEqual(self.state['phase'],'recovery_required')
        self.candidate['deployment_id']='new-id'
        with self.assertRaises(FactoryError): self.apply()

    def test_uncertain_does_not_race_daemon(self):
        self.docker.up.side_effect=c.UncertainDocker('timeout')
        self.assertEqual(self.apply()['status'],'recovery_required');self.docker.up.assert_called_once_with(NEW)

    def test_slow_download_does_not_lock_the_host(self):
        self.docker.pull.side_effect=c.UncertainDocker('timeout')
        self.assertEqual(self.apply()['status'],'unchanged');self.docker.up.assert_not_called()
        self.assertEqual((self.state['phase'],self.state['current_image']),('ready',OLD))
        self.candidate['deployment_id']='deploy2';self.docker.healthy.side_effect=[True,c.UncertainDocker('timeout')]
        with patch('builtins.print'): self.assertEqual(self.apply()['status'],'recovery_required')

    def test_operator_reconciles_only_observed_known_image(self):
        self.docker.up.side_effect=c.UncertainDocker('timeout');self.apply()
        def reconcile(image,evidence='host inspected'): return c.reconcile(self.root,self.state,self.cfg,image,evidence,self.docker)
        for image,evidence in (('ghcr.io/owner/game@sha256:'+'9'*64,'x'),(NEW,'')):
            with self.assertRaises(FactoryError): reconcile(image,evidence)
        self.docker.healthy.return_value=False
        with self.assertRaises(FactoryError): reconcile(NEW)
        self.assertEqual(self.state['phase'],'recovery_required')
        self.docker.healthy.return_value=True
        self.assertEqual(reconcile(NEW)['status'],'reconciled')
        saved=common.read_json(self.root/'state.json');self.assertEqual((saved['phase'],saved['current_image']),('ready',NEW))
        with self.assertRaises(FactoryError): reconcile(NEW)

    def test_pull_failure_preserves_baseline(self):
        self.docker.pull.side_effect=FactoryError('revision mismatch')
        self.assertEqual(self.apply()['status'],'unchanged');self.docker.up.assert_not_called()

    def test_actual_compose_command_flags(self):
        docker=c.Docker(self.cfg);docker.compose=Mock();docker.up(NEW)
        docker.compose.assert_called_once_with(NEW,'up','--detach','--no-deps','--no-build','--pull','never','api')
        docker.run=Mock(side_effect=['',COMMIT,'https://github.com/owner/game','sha256:'+'1'*64]);self.assertEqual(docker.pull(NEW,COMMIT),'sha256:'+'1'*64)


if __name__=='__main__': unittest.main()
