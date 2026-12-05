"""Checker collector controls; fixtures never represent actual guide replay."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import unittest
import sys

from test_engineering_expanded import ExpandedGate, gate
# The checker modules are standalone executables, not installed observer packages.
# Match ordinary test discovery without requiring its directory in PYTHONPATH.
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
try:
    import engineering_full_replay as full
    import engineering_replay_admission as admission
finally:
    sys.path.pop(0)


class Collector(unittest.TestCase):
    def setUp(self):
        x=ExpandedGate('test_full_corpus_exact_six_artifacts_and_tamper')
        x.setUp();self.addCleanup(x.doCleanups);self.f=f=x.full_fixture()
        self.trust=deepcopy(f.trust)
        self.inputs=[]; self.results=[]
        affected=self.trust['sectors'][0]
        identity='c'*64
        self.handoff={'contract':full.review.HANDOFF_CONTRACT,'outcome':'candidate','reviewStatus':'unreviewed','workId':identity,
            'submissionSha256':'d'*64,'gateRequestSha256':gate.digest(f.request),'changes':f.request,
            'branch':f"reader-engineering/{identity}/{f.request['candidate']}",'affected':[{
                **{k:affected[k] for k in ('sourceId','editionId','originalSha256','section','format')},
                'scope':affected['id'],'workId':identity,'holdKey':'e'*64,'itemKey':'f'*64}]}
        for sector in self.trust['sectors']:
            assets=sector['baseline']; replay=full.load_checked(f.trusted,assets['replay'])
            checkpoint=full.load_checked(f.trusted,replay['admissionCheckpoint'])
            bind={k:sector[k] for k in ('sourceId','editionId','originalSha256')};name=sector['id']
            raw_body=gate.canonical({'capture':{'id':bind['sourceId'],'state':'accepted'},'preparation':{'status':'queued'},
                                     'verifiedSha256':bind['originalSha256']})
            intake=f.artifact(name+'-raw-bound-intake.json',{'contract':'rockingest.independent-original-intake-http.v1',
                'bind':bind,'method':'ordinary_upload','status':200,'bodySha256':sha256(raw_body).hexdigest(),
                'admittedState':'queued_before_reader'})
            raw_http=f.artifact(name+'-http.json',{'originalSha256':bind['originalSha256'],'raw':{'finalBodyUtf8':raw_body.decode(),
                'finalBodySha256':sha256(raw_body).hexdigest(),'finalStatus':200,'captureReply':gate.json_bytes(raw_body)}})
            owner={'sourceId':bind['sourceId'],'heads':[],'records':[]}; owner_bytes=gate.canonical(owner)
            owner_before=f.artifact(name+'-owner-before.json',{'status':200,'body':owner,'bodyUtf8':owner_bytes.decode(),
                 'bodySha256':sha256(owner_bytes).hexdigest()})
            census=f.artifact(name+'-zero.json',{'bind':bind,'admission':intake,'derived':full.ZERO,'current':True,
                'rawHttp':raw_http,'ownerBefore':owner_before,'census':{'editionId':bind['editionId'],'paused':True,'counts':full.ZERO}})
            snapshots={}
            for kind in ('producer','receiver','storage'):
                spec=f.artifact(name+'-'+kind+'-state.json',{'onlySyntheticControl':True,'component':kind})
                snapshots[kind]=f.artifact(name+'-'+kind+'-snapshot.json',{'contract':'rockingest.independent-quiesced-snapshot.v1',
                    'bind':bind,'component':kind,'quiesced':True,'zeroCensusSha256':census['sha256'],'snapshotId':name+'-'+kind,
                    'stateManifest':spec,'stateManifestSha256':spec['sha256']})
            checkpoint.update(intakeHttpSha256=intake['sha256'],**{k+'StateSha256':spec['sha256'] for k,spec in snapshots.items()})
            checkpoint=full.put(f.trusted,name+'-new-checkpoint',checkpoint)
            self.inputs.append({'originalSha256':bind['originalSha256'],'admission':intake,'checkpoint':checkpoint,
                                'zeroCensus':census,'snapshots':snapshots})
            del sector['baseline'],sector['candidate']
        self.plan=full.prepare(f.trusted,f.repo/'.git',self.handoff,self.trust,self.inputs)
        for case in self.plan['cases']:
            scope=next(s for s in f.trust['sectors'] if s['id']==case['scopes'][0])
            assets=scope[case['side']]; witness=full.load_checked(f.trusted,assets['replay'])
            fork=full.load_checked(f.trusted,witness['fork'])
            checkpoint=full.load_checked(f.trusted,case['checkpoint'])
            fork.update(admissionCheckpointSha256=case['checkpoint']['sha256'],**{k:checkpoint[k] for k in full.STATE})
            intake=full.load_checked(f.trusted,witness['intake']['receipt'])
            intake.update(originalAdmission=case['admission'],originalAdmissionHttpSha256=case['admission']['sha256'])
            check=full.load_checked(f.trusted,assets['checks']);del check['bind']['replaySha256']
            name=case['caseId']
            result={'contract':full.RESULT,'caseId':name,'runnerId':self.trust['runnerId'],
                'startedAt':witness['startedAt'],'finishedAt':witness['finishedAt'],
                'fork':full.put(f.trusted,name+'-fork',fork),'intake':full.put(f.trusted,name+'-intake',intake),
                'readback':witness['readback']['receipt'],
                **{k:assets[k] for k in ('ledger','owner','receipts')},'checks':{scope['id']:full.put(f.trusted,name+'-checks',check)}}
            self.results.append({'caseId':name,'result':full.put(f.trusted,name+'-result',result)})

    def test_six_cases_are_bound_to_existing_stock_gate(self):
        f=self.f
        pin=full.seal(f.trusted,f.repo/'.git',self.handoff,self.trust,self.inputs,self.plan,self.results)
        trust=full.load_checked(f.trusted,pin['trust'])
        f.trust=trust
        self.assertEqual(len(f.run_gate(0)['fullReplay']),6)
        with self.assertRaisesRegex(full.review.ReviewError,'execution_set_incomplete'):
            full.seal(f.trusted,f.repo/'.git',self.handoff,self.trust,self.inputs,self.plan,self.results[:-1])

    def test_post_reader_checkpoint_and_unbound_raw_rejected(self):
        f=self.f
        wrong=deepcopy(self.inputs); checkpoint=full.load_checked(f.trusted,wrong[0]['checkpoint'])
        checkpoint['derived']['ownerReceipts']=1
        wrong[0]['checkpoint']=full.put(f.trusted,'post-read-refusal',checkpoint)
        with self.assertRaisesRegex(full.review.ReviewError,'not_pre_reader_admission'):
            full.prepare(f.trusted,f.repo/'.git',self.handoff,self.trust,wrong)

    def test_actual_historic_intake_is_not_itself_a_checkpoint(self):
        # A genuine old ordinary HTTP witness is useful source lineage but
        # cannot stand in for zero-derived physical receiver/producer forks.
        import os
        path=os.getenv('ROCKINGEST_ACTUAL_HISTORIC_INTAKE')
        if not path:self.skipTest('optional genuine ordinary Baia HTTP intake')
        value=json.loads(Path(path).read_bytes())
        self.assertIn(value['sha256'],gate.FULL_ORIGINALS)
        self.assertEqual(value['reply']['preparation']['status'],'queued')
        with self.assertRaisesRegex(full.review.ReviewError,'admission_descriptor_invalid'):
            full.prepare(self.f.trusted,self.f.repo/'.git',self.handoff,self.trust,[value,*self.inputs[1:]])
