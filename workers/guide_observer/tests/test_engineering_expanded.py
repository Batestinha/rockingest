"""Synthetic protocol controls only; no real qualification or provider dispatch."""
from copy import deepcopy
import json
from hashlib import sha256
import unittest

from test_engineering_gate import Fixture as ExistingFixture, gate


class ExpandedGate(unittest.TestCase):
    def setUp(self):
        self.f=ExistingFixture('test_exact_target_clearance_and_preserved_verified_owner_pass')
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def changed(self,path,before,after):
        f=self.f
        f.git('reset','--hard',f.baseline)
        target=f.repo/path;target.parent.mkdir(parents=True,exist_ok=True)
        if before is not None:
            target.write_text(before)
            f.baseline=f.commit();f.request['baseline']=f.baseline
        target.write_text(after)
        f.request['candidate']=f.commit()
        return f.request['candidate']

    def test_read_only_real_repository_roots_and_protected_material(self):
        import os
        from pathlib import Path
        for path in ('apps/api/src/approvedDelivery.ts','apps/web/src/EvidenceWorkspace.tsx',
              'db/migrations/054_unattended_agents_and_fact_decisions.sql','ops/database/provision-runtime-access.sql',
              'workers/guide_observer/engineering_gate.py','package.json','.github/dependabot.yml','root_tool.py'):
            with self.subTest(path=path):self.assertTrue(gate.code_path(path))
        for path in ('reference.json','scripts/qualification/gold/baia.jsonl','docs/evidence/internal-engineering-six-inputs-2026-12-05.json',
             'workers/guide_observer/tests/test_engineering_gate.py','ops/private/credentials.json','ops/release/commissioning-receipt.json',
             'data/account.json','ops/keys/secret.pem'):
            with self.subTest(path=path):self.assertFalse(gate.code_path(path))
        repo=os.getenv('ROCKINGEST_ACTUAL_CODE_REPOSITORY')
        commit=os.getenv('ROCKINGEST_ACTUAL_CODE_BASELINE')
        if repo and commit:
            content=gate.git(Path(repo),'ls-tree','-r','-l','-z',commit).split(b'\0')
            rows=[]
            for line in filter(None,content):
                head,rawpath=line.split(b'\t',1);path=rawpath.decode()
                if gate.code_path(path):
                    mode,kind,blob,size=head.decode().split()
                    rows.append({'path':path,'blob':blob,'byteSize':int(size)})
            by_path={r['path']:r for r in rows}
            for path in ('apps/api/src/approvedDelivery.ts','db/migrations/054_unattended_agents_and_fact_decisions.sql',
                         'ops/database/provision-runtime-access.sql','package.json','engine/rockingest_engine/climb_assembly.py'):
                row=by_path[path]
                raw=gate.git(Path(repo),'cat-file','blob',row['blob'])
                self.assertEqual(len(raw),row['byteSize'])
            self.assertLess(len(gate.canonical(rows)),400*1024)
            self.assertFalse(any('qualification/gold/' in path or 'docs/evidence/' in path for path in by_path))

    def test_mixed_function_verifier_and_authority_untouchable(self):
        path='scripts/qualification/foreground_website_rows.py'
        before='def row_parent(a):\n    return a\n\ndef verifier(a):\n    return bool(a)\n'
        candidate=self.changed(path,before,before.replace('return a','return a + 1'))
        f=self.f
        result=gate.git_changes(f.repo/'.git',f.baseline,candidate,['website'])
        self.assertEqual(result['qualification'],gate.FULL_REPLAY)
        f.git('reset','--hard',f.baseline)
        target=f.repo/path
        for out,code in (
                (before.replace('return bool(a)','return True'),'protected_engineering_function_or_dependency_changed'),
                (before.replace('return a','return db.execute(a)'),'expanded_reader_authority_call'),
                ('import socket\n'+before,'protected_engineering_function_or_dependency_changed')):
            target.write_text(out);cand=f.commit()
            with self.subTest(code=code),self.assertRaises(gate.GateError) as blocked:
                gate.git_changes(f.repo/'.git',f.baseline,cand,['website'])
            self.assertEqual(blocked.exception.issue['code'],code)
            f.git('reset','--hard',f.baseline)

    def test_historical_source_number_helper_addition_preserves_delivery_verifier(self):
        f=self.f;path='engine/rockingest_engine/reader_delivery.py'
        before='def missing_line(a):\n    return a\n\ndef recheck(a):\n    return bool(a)\n'
        after='def unrelated_literal_helper(a):\n    return a\n\n'+before.replace('return a','return unrelated_literal_helper(a)',1)
        candidate=self.changed(path,before,after)
        diff=gate.git_changes(f.repo/'.git',f.baseline,candidate,['website'])
        self.assertEqual(diff['qualification'],gate.FULL_REPLAY)
        f.git('reset','--hard',f.baseline);(f.repo/path).write_text(after.replace('return bool(a)','return True'))
        with self.assertRaises(gate.GateError):
            gate.git_changes(f.repo/'.git',f.baseline,f.commit(),['website'])

    def test_file_addition_narrow_and_no_protected_new_file(self):
        f=self.f;path='scripts/qualification/reader_extension_fixture.py'
        candidate=self.changed(path,None,'def source_grade(value):\n    return value\n')
        diff=gate.git_changes(f.repo/'.git',f.baseline,candidate,['website'])
        self.assertTrue(diff['files'][0]['added'])
        self.assertEqual(diff['qualification'],gate.FULL_REPLAY)
        f.git('reset','--hard',f.baseline)
        p=f.repo/'scripts/qualification/verify_new_answers.py';p.write_text('pass\n')
        cand=f.commit()
        with self.assertRaises(gate.GateError):
            gate.git_changes(f.repo/'.git',f.baseline,cand,['website'])

    def test_multifile_reader_cannot_relabel_old_single_qualification(self):
        f=self.f
        # A second authorized original reader exists in the historical tree.
        f.git('reset','--hard',f.baseline)
        second=f.repo/'scripts/qualification/website_station_spans.py'
        second.write_text('threshold = 4\n');f.baseline=f.commit()
        f.reader.write_text('threshold = 6\n');second.write_text('threshold = 5\n')
        f.request.update(baseline=f.baseline,candidate=f.commit())
        f.stage()
        diff=gate.git_changes(f.repo/'.git',f.baseline,f.request['candidate'],['website'])
        self.assertEqual(diff['qualification'],gate.FULL_REPLAY)
        result=f.run_gate(2)
        self.assertEqual(result['missingEvidence'][0]['code'],'three_source_replay_profile_required')
        f.trust['qualificationProfile']=gate.FULL_REPLAY
        result=f.run_gate(2)
        self.assertEqual(result['missingEvidence'][0]['code'],'three_source_replay_original_roster_missing')

    def full_fixture(self):
        f=self.f
        f.request['candidate']=self.changed('scripts/qualification/reader_extension_fixture.py',None,
                                            'def source_grade(value):\n    return value\n')
        f.stage()
        template=deepcopy(f.scope);f.trust['sectors']=[]
        f.trust['qualificationProfile']=gate.FULL_REPLAY;f.trust['fullSourceRoster']=[]
        website_hash='9806b607ad8cdbed0b3dd92d3e47611dc828b70be01b0c1f01e908bec1a7852b'
        origins=[website_hash,*sorted(gate.FULL_ORIGINALS-{website_hash})]
        for index,original in enumerate(origins):
            ident='scope-a' if index==0 else f'scope-extra-{index}'
            scope=dict(id=ident,sourceId=f'source-{index}',editionId=f'edition-{index}',originalSha256=original,
                       section=template['section'],format='numbered_pdf' if original.startswith('e9d63ad3') else 'website')
            roster={k:scope[k] for k in ('sourceId','editionId','originalSha256','format')}
            f.trust['fullSourceRoster'].append({**roster,'scopes':[ident]})
            inv=json.loads((f.trusted/template['inventory']['path']).read_bytes())
            inv['bind'].update(scope=ident,editionId=scope['editionId'],originalSha256=original)
            scope['inventory']=f.artifact(f'{ident}-inventory.json',inv)
            source_bind={k:scope[k] for k in ('sourceId','editionId','originalSha256')}
            original_admission=f.artifact(f'{ident}-original-admission.json',{'contract':'rockingest.independent-original-intake-http.v1',
                'bind':source_bind,'method':'ordinary_upload','status':200,'bodySha256':'1'*64,'admittedState':'queued_before_reader'})
            zero={'sourceFacts':0,'sourceInventories':0,'ownerReceipts':0,'sourceOutbox':0}
            state={'producerStateSha256':'2'*64,'receiverStateSha256':'3'*64,'storageStateSha256':'4'*64}
            checkpoint=f.artifact(f'{ident}-checkpoint.json',{'contract':'rockingest.independent-pre-reader-admission.v1',**source_bind,
                'method':'ordinary_upload','intakeHttpSha256':original_admission['sha256'],'checkpointId':f'checkpoint-{ident}',
                **state,'derived':zero,'current':True})
            for side in ('baseline','candidate'):
                old_side=side if index==0 else 'baseline'
                old=template[old_side]
                source=lambda name:json.loads((f.trusted/old[name]['path']).read_bytes())
                ledger=source('ledger');ledger['versionId']=scope['editionId']
                owner=source('owner');owner['sourceId']=scope['sourceId']
                receipts=source('receipts')
                assets={k:f.artifact(f'{ident}-{side}-{k}.json',obj) for k,obj in (('ledger',ledger),('owner',owner),('receipts',receipts))}
                git_side={'commit':f.request[side],'tree':f.git('rev-parse',f.request[side]+'^{tree}')}
                common={'sourceId':scope['sourceId'],'editionId':scope['editionId'],'originalSha256':original,**git_side}
                run=f'run-{ident}-{side}'
                bind={'runId':run,**common}
                hashes={name+'Sha256':value['sha256'] for name,value in assets.items()}
                intake=f.artifact(f'{ident}-{side}-intake.json',{'contract':'rockingest.independent-intake-http.v1',
                    'bind':bind,'method':'ordinary_upload','status':200,'bodySha256':'b'*64,
                    'originalAdmissionHttpSha256':original_admission['sha256'],'originalAdmission':original_admission})
                fork=f.artifact(f'{ident}-{side}-fork.json',{'contract':'rockingest.independent-reader-fork.v1',**bind,
                    'admissionCheckpointSha256':checkpoint['sha256'],'processId':f'process-{run}','receiverId':f'receiver-{run}',
                    **state,'beforeReader':zero,'mode':'isolated_pre_reader_checkpoint','startedFromVerifiedCheckpoint':True})
                receiver=f.artifact(f'{ident}-{side}-receiver.json',{'contract':'rockingest.independent-owner-readback-http.v1',
                    'bind':bind,'status':200,'receiptCount':len(receipts),'entryCount':len(ledger['entries']),**hashes})
                replay={'contract':'rockingest.independent-ordinary-source-replay.v1','profile':gate.FULL_REPLAY,
                    **common,'checkerId':f.trust['checkerId'],'runnerId':f.trust['runnerId'],'referenceSha256':f.reference['sha256'],
                    'scopes':[ident],**hashes,'runId':run,'entryCount':len(ledger['entries']),'receiptCount':len(receipts),
                    'startedAt':'2026-12-01T00:00:00Z','finishedAt':'2026-12-01T00:05:00Z',
                    'intake':{'method':'ordinary_upload','receipt':intake,'sourceSha256':original},
                    'readback':{'method':'ordinary_authenticated_owner','receipt':receiver,'settled':True},
                    'admissionCheckpoint':checkpoint,'fork':fork}
                assets['replay']=f.artifact(f'{ident}-{side}-replay.json',replay)
                checks=source('checks')
                checks['bind'].update(scope=ident,section=scope['section'],**common,**hashes,replaySha256=assets['replay']['sha256'])
                assets['checks']=f.artifact(f'{ident}-{side}-checks.json',checks)
                scope[side]=assets
            f.trust['sectors'].append(scope)
        return f

    def test_full_corpus_exact_six_artifacts_and_tamper(self):
        f=self.full_fixture()
        result=f.run_gate(0)
        self.assertEqual(len(result['fullReplay']),6)
        self.assertEqual(len(result['comparison']),3)
        # No missing or relabelled execution can pass the same corpus branch.
        scope=f.trust['sectors'][2];saved=scope['candidate']['replay']
        del scope['candidate']['replay']
        result=f.run_gate(2)
        self.assertIn('ordinary_replay_execution_receipt_missing',{x['code'] for x in result['missingEvidence']})
        scope['candidate']['replay']=scope['baseline']['replay']
        result=f.run_gate(1)
        self.assertEqual(result['failures'][0]['code'],'ordinary_replay_execution_binding_differs')
        scope['candidate']['replay']=saved
        original=scope['originalSha256'];scope['originalSha256']='7'*64
        result=f.run_gate(2)
        self.assertEqual(result['missingEvidence'][0]['code'],'three_source_replay_original_roster_missing')
        scope['originalSha256']=original

    def test_21_section_edition_census_and_independent_roster_cannot_omit_siblings(self):
        f=self.full_fixture()
        source=f.trust['sectors'][0];roster=f.trust['fullSourceRoster'][0]
        for n in range(1,21):
            scope={**source,'id':f'cabo-scope-{n}','section':f'Publisher sector {n}'}
            f.trust['sectors'].append(scope);roster['scopes'].append(scope['id'])
        scopes={s['id']:s for s in f.trust['sectors']}
        self.assertEqual(len(gate.full_replay_roster(f.trust,scopes)[source['originalSha256']]['scopes']),21)
        ledger={'entries':[],'sections':[{'section':s['section'],'unresolved':[]} for s in scopes.values()
            if s['originalSha256']==source['originalSha256']]}
        check=gate.Comparison()
        sections,_=gate.source_accounting(ledger,source,f.trust,check,{'side':'baseline'})
        self.assertEqual(len(sections),21)
        self.assertFalse(check.missing)
        ledger['sections'].pop()
        gate.source_accounting(ledger,source,f.trust,check,{'side':'candidate'})
        self.assertTrue(any(m['code']=='edition_section_census_unbound' for m in check.missing))
        removed=roster['scopes'].pop()
        with self.assertRaises(gate.GateError):
            gate.full_replay_roster(f.trust,scopes)

    def test_read_catalog_excludes_reference_material_and_paths(self):
        for path in ('scripts/qualification/gold/answers.py','workers/guide_observer/tests/test_case.py',
                     'scripts/qualification/../engine.py','scripts/qualification/score_case.py','secrets/config.py'):
            self.assertFalse(gate.code_path(path))
        self.assertTrue(gate.code_path('engine/rockingest_engine/climb_assets.py'))

class ExpandedWorker(unittest.TestCase):
    def fixture(self):
        from test_engineering_consumer import ConsumerTests, worker, wire
        f=ConsumerTests('test_one_legacy_invalid_response_migration_and_immutable_lineage')
        f.setUp();self.addCleanup(f.doCleanups)
        repo=worker.CandidateRepo(f.bare,f.baseline,f.gate,f.root,access_profile=wire.EXTENDED_PROFILE)
        return f,repo,worker,wire

    def test_ordinary_worker_stages_added_reader_and_no_legacy_replay(self):
        from test_engineering_consumer import FakeBroker
        f,repo,worker,wire=self.fixture()
        f.observe([f.hold(1)])
        path='scripts/qualification/reader_extension_fixture.py'

        class AddModule(FakeBroker):
            def propose(self,request):
                reply=super().propose(request)
                self_case=next((reader for reader in request['readers'] if reader['path']==path),None)
                if self_case is not None:raise AssertionError('future new-file name disclosed')
                reply['output']['reads']=[]
                reply['output']['diagnosis']=wire.EMPTY_DIAGNOSIS
                reply['output']['edits']=[{'path':path,'baseSha256':wire.hexsum(b''),
                    'before':'','after':'def source_grade(value):\n    return value\n'}]
                return reply
        broker=AddModule()
        result=f.pump(broker,repo=repo)
        self.assertEqual(result['outcome'],'candidate')
        request=broker.requests[0]
        self.assertEqual(request['accessProfile'],wire.EXTENDED_PROFILE)
        self.assertEqual(request['responseContract'],wire.TRACE_RESPONSE_CONTRACT)
        self.assertTrue(request['sourceIndex'])
        self.assertFalse(any(r['path']=='reference.json' for r in request['sourceIndex']))
        candidate=result['changes']['candidate']
        diff=f.gate.git_changes(repo.path,repo.baseline,candidate,['website'])
        self.assertEqual(diff['qualification'],f.gate.FULL_REPLAY)
        self.assertTrue(diff['files'][0]['added'])
        self.assertIsNone(f.pump(broker,repo=repo,shift=1))
        self.assertEqual(len(broker.requests),1)

    def test_outside_scope_is_durable_external_proposal_not_branch(self):
        from test_engineering_consumer import FakeBroker
        f,repo,worker,wire=self.fixture()
        f.observe([f.hold(1)])
        from uuid import UUID
        class DiagnosedExternal(FakeBroker):
            def propose(self,request):
                reply=super().propose(request)
                path=request['readers'][0]['path']
                reply.update(provider={'attemptId':str(UUID(int=30)),
                    'canaryId':str(UUID(int=31)),'kind':'reader_engineering',
                    'nativeResponseSha256':'a'*64},output={'decision':'no_code','reason':'outside_reader_scope',
                    'targets':[],'edits':[],'reads':[],'diagnosis':{'cause':'outside_authorized_implementation',
                    'action':'external_engineering_review','explanation':'This requires separate authority review.',
                    'codeRefs':[{'path':path,'line':1}],'evidenceIds':[request['refs'][0]['evidenceId']]}})
                return reply
        external=DiagnosedExternal('outside_reader_scope')
        result=f.pump(external,repo=repo)
        self.assertEqual(result['outcome'],'no_code')
        event=f.db.execute("SELECT details FROM events WHERE kind='external_engineering_proposal'").fetchone()
        value=json.loads(event['details'])
        self.assertFalse(value['writeAuthorized'])
        self.assertEqual(value['baseline'],repo.baseline)
        self.assertTrue(value['sourceEvidence'])
        self.assertEqual(value['modelDiagnosis']['status'],'unreviewed')
        self.assertEqual(value['modelDiagnosis']['proposed']['cause'],'outside_authorized_implementation')
        native=json.loads(f.db.execute("SELECT details FROM events WHERE kind='native_no_code'").fetchone()['details'])
        self.assertEqual(native['modelDiagnosis'],value['modelDiagnosis'])
        self.assertIsNone(f.pump(external,repo=repo,shift=1))
        self.assertEqual(len(external.requests),1)

class RetainedActualSectionRoster(unittest.TestCase):
    import os
    @unittest.skipUnless(os.environ.get('ROCKINGEST_GATE_ACTUAL_SECTION_CENSUS'),'requires retained actual 21-section inventory head census')
    def test_exact_publisher_section_roster(self):
        import os
        from pathlib import Path
        raw=Path(os.environ['ROCKINGEST_GATE_ACTUAL_SECTION_CENSUS']).read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),'00cb3ebfd3b37b9b2ed9fb1e3c5dd631d9659e413269e4e2ee6f67d3f5f88ab0')
        observed=json.loads(raw)['sectionHeads']
        self.assertEqual(len(observed),21)
        # Only exact independently captured section labels are used here. The
        # retained cut did not enumerate all hold arrays, so this is a census
        # bounds/omission test, not verified row/owner comparison credit.
        source={'id':'first','sourceId':'actual-source','editionId':'actual-edition','section':observed[0]['section']}
        trust={'sectors':[dict(source,id=f'p{n}',section=row['section']) for n,row in enumerate(observed)]}
        source=trust['sectors'][0]
        ledger={'sections':[{'section':row['section'],'unresolved':[]} for row in observed],'entries':[]}
        check=gate.Comparison()
        self.assertEqual(len(gate.source_accounting(ledger,source,trust,check,{'side':'baseline'})[0]),21)
        self.assertFalse(check.missing)
        ledger['sections']=ledger['sections'][:-1]
        gate.source_accounting(ledger,source,trust,check,{'side':'candidate'})
        self.assertEqual(check.missing[-1]['missing'],[observed[-1]['section']])
