"""Trusted static recheck uses immutable retained work, never broker transport."""
from contextlib import ExitStack,closing
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import importlib.util,json,os

from rockingest_guide_observer import engineering_native_protocol as wire,engineering_consumer as consumer
import test_engineering_consumer as fixture

S=Path(__file__).resolve().parents[1]
def module(name,p):
    spec=importlib.util.spec_from_file_location(name,p);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
recheck=module('engineering_recheck_test',S/'engineering_recheck.py')

class StaticRecheck(TestCase):
    def test_future_static_rejection_retains_native_candidate_digest_and_precise_reason(self):
        f=fixture.ConsumerTests(methodName='test_one_legacy_invalid_response_migration_and_immutable_lineage')
        self.addCleanup(f.doCleanups);f.setUp();f.observe([f.hold(1)]);model=fixture.FakeBroker();propose=model.propose;replies=[]
        def rejected(request):
            value=propose(request);value['output']['edits'][0]['after']='threshold = compile("x", "file", "exec")';replies.append(value);return value
        with patch.object(model,'propose',side_effect=rejected):result=f.pump(model)
        self.assertEqual(result['reason'],recheck.STATIC)
        self.assertEqual(len(model.requests),1)
        run=f.db.execute('SELECT * FROM native_runs').fetchone();self.assertEqual(run['phase'],'static_rejected');self.assertEqual(run['result_sha'],wire.digest(replies[0]))
        self.assertTrue(f.gate.valid_oid(run['candidate']))
        event=f.db.execute("SELECT details FROM events WHERE kind='native_static_rejected'").fetchone();proof=json.loads(event['details'])
        self.assertEqual(proof['staticGate'],{'code':'dynamic_reader_or_embedded_payload','path':fixture.READER,'gateSha256':sha256(f.gate_path.read_bytes()).hexdigest()})
        self.assertEqual(fixture.run_git('--git-dir',str(f.bare),'for-each-ref','refs/heads/reader-engineering'),'')
        # The ordinary worker cannot pay again for a settled static refusal.
        self.assertIsNone(f.pump(model,shift=60));self.assertEqual(len(model.requests),1)
    def test_actual_retained_r3_recheck_idempotent_and_crossed_inputs_refused(self):
        directory=os.getenv('ENGINEERING_R3_RECHECK_INPUTS');result_dir=os.getenv('ENGINEERING_R3_RECHECK_OUTPUT')
        old_path=os.getenv('ENGINEERING_PREVIOUS_GATE_FILE')
        if not directory or not result_dir or not old_path:self.skipTest('actual retained R3 closed proof not configured')
        d=Path(directory);out=Path(result_dir);native=d.parent/'exact-native-reader-edit.json';hashfile=lambda p:sha256(p.read_bytes()).hexdigest()
        manifest=json.loads((d/'manifest.json').read_bytes());plan=json.loads((d/'worker/plan.json').read_bytes());answer=json.loads(native.read_bytes())
        old_path=Path(old_path);old=wire.gate_module(old_path,hashfile(old_path));gate=wire.gate_module(S/'engineering_gate.py',hashfile(S/'engineering_gate.py'))
        repo=consumer.CandidateRepo(out/'readers.git',plan['scope']['candidateRelease'],gate,out/'results');scopes=consumer.scope_registry(d/'scope-registry.json',gate)
        paths=('worker/work.sqlite','worker/observer.sqlite','journal/history.sqlite');sha=[manifest[n]['sha256'] for n in paths]
        receipt=json.loads((d.parent/'native-journal-readback.json').read_bytes())
        pins=dict(zip(('workSha256','ledgerSha256','brokerSha256'),sha),planSha256=manifest['worker/plan.json']['sha256'],scopeSha256=manifest['scope-registry.json']['sha256'],
                  nativeOutputSha256=hashfile(native),brokerReceiptSha256=receipt['newReceiptSha256'],previousGateSha256=hashfile(old_path),gateSha256=hashfile(S/'engineering_gate.py'))
        with ExitStack() as stack:
            databases=[stack.enter_context(closing(recheck.closed_db(d/n,h))) for n,h in zip(paths,sha)]
            a=recheck.evaluate(*databases,repo,scopes,old,plan,answer,pins);b=recheck.evaluate(*databases,repo,scopes,old,plan,answer,pins)
            self.assertEqual(a,b);self.assertEqual(a['decision'],'unreviewed_candidate');self.assertEqual(a['nativeDispatches'],0);self.assertEqual(a['priorGateIssue']['code'],'dynamic_reader_or_embedded_payload')
            self.assertFalse(a['promotionAuthorized']);self.assertFalse(a['workStateChanged']);self.assertEqual(a['candidate'],'165adc86880a29e692a68aa4644a92c2b8390661')
            self.assertEqual(recheck.persist(out/'results',a,gate),recheck.persist(out/'results',b,gate))
            # The normal independent review accepts the handoff shape only;
            # this is not a semantic gate or a claim of source correctness.
            review=module('review_shape_test',S/'engineering_review.py');self.assertEqual(review.validate_candidate(a['handoff']),a['handoff']['changes'])
            changes=deepcopy(answer);changes['edits'][0]['after']+='\n# changed'
            with self.assertRaisesRegex(recheck.RecheckError,'native_output_changed'):recheck.evaluate(*databases,repo,scopes,old,plan,changes,pins)
            bad={**plan,'requestSha256':'0'*64}
            with self.assertRaisesRegex(recheck.RecheckError,'request_bytes_changed'):recheck.evaluate(*databases,repo,scopes,old,bad,answer,pins)
            with self.assertRaisesRegex(recheck.RecheckError,'gate_version_unchanged'):recheck.evaluate(*databases,repo,scopes,old,plan,answer,{**pins,'previousGateSha256':pins['gateSha256']})
            with self.assertRaisesRegex(recheck.RecheckError,'broker_candidate_missing'):recheck.evaluate(*databases,repo,scopes,old,plan,answer,{**pins,'brokerReceiptSha256':'0'*64})
        self.assertEqual([hashfile(d/n) for n in paths],sha)
