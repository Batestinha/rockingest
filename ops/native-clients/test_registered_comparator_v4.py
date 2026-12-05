"""No-spend tests on exact retained V3->V4 runtime (private input optional)."""
import ast,copy,importlib.util,json,os,sqlite3,tarfile,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
import native_comparison as c
from test_native_comparison import account,native_route,bound_quota,S,T
from registered_select import selection

class TestV4(unittest.TestCase):
    def test_actual_registered_runtime_turn_meter(self):
        original=os.environ.get('ROCKINGEST_REGISTERED_V3_TEST_ARCHIVE')
        if not original:self.skipTest('exact privately retained V3 archive not supplied')
        p=Path(__file__).with_name('build-registered-comparator-v4.py')
        spec=importlib.util.spec_from_file_location('builder',p);b=importlib.util.module_from_spec(spec);spec.loader.exec_module(b)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'v4.tar.gz';result=b.build(Path(original),p,'1'*40)
            with tarfile.open(p) as t:
                src=t.extractfile('daily-runtime/runtime/operator/controlled_meter.py').read()
                m=json.loads(t.extractfile('daily-runtime/runtime.json').read())
                self.assertEqual(m['commit'],'9649cd91aac06825692cef68c3d47e877f8d588a')
                self.assertEqual(len(m['files']),731)
                self.assertEqual(len(result['overlays']),10)
                tree=ast.parse(src)
            node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='quota_before_reservation')
            from types import SimpleNamespace
            env={'r':SimpleNamespace(need=c.need,canonical=c.canonical),'time':time}
            exec(compile(ast.Module(body=[node],type_ignores=[]),'meter','exec'),env)
            meter=env['quota_before_reservation']
            db=sqlite3.connect(':memory:')
            db.executescript('CREATE TABLE calls(job text);CREATE TABLE controlled_quota_checks(arm_id text,call_count int,observed_at int,receipt text,observation_id integer primary key)')
            for provider in ('openai','anthropic'):
                a=account(provider);a['capabilities']['nativeComparisonProfileSha256']=S
                r=native_route(a,'gpt-6.2-astra' if provider=='openai' else 'claude-opus-5-5',{'reasoning.effort':'ultra'} if provider=='openai' else {'effort':'high'})
                r={**r,'credential':a,'connectionId':a['id'],'settings':r['reasoningSettings']}
                arm={'armId':provider,'quotaBlockCalls':1,'quotaPercentCeiling':70,'budget':{'modelPin':{'provider':provider,'model':r['model'],'connectionId':a['id'],'reasoningSettings':r['settings']}}}
                authority={'arms':[arm]};permit={'armId':provider}
                observations=[]
                def read(a,r,role,*,require_reserve):
                    observations.append(1)
                    return bound_quota(a,r,role,percent=20 if len(observations)==1 else 75,now=int(time.time()))
                self.assertTrue(meter(db,authority,permit,r,provider,read_quota=read,now=int(time.time()))['allowed'])
                # No new call was recorded: even the very same count cannot reuse old allowance.
                with self.assertRaisesRegex(ValueError,'historical_controlled_quota_bound'):
                    meter(db,authority,permit,r,provider,read_quota=read,now=int(time.time()))
                self.assertEqual(len(observations),2)
            self.assertEqual(db.execute('SELECT count(*) FROM controlled_quota_checks').fetchone()[0],4)
            db.close()

if __name__=='__main__':unittest.main()
