"""Parser candidates retain evidence; only independently checked misses teach."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb
from climbing_ingest_worker import parser_patch_contract as contract
from rockingest_engine import blobs, parser_candidates as parser, parser_feedback as feedback
from rockingest_engine import parser_controller as controller, parser_repair as repair, parser_progress
from rockingest_engine.db import canonical,connect,digest,uid
from test_interpretation_v2 import InterpretationPersistenceTests as Fixtures


def input_value(text='1. Midnight Arete 6b+ 25m 10 bolts'):
    return {'schemaVersion':'engine-parser-input.v1','anchorId':'t1','sourceDocumentId':uid(),
            'ingestionRunId':uid(),'mediaType':'application/pdf','sourceSha256':'a'*64,
            'page':{'pageNumber':1,'sourcePageId':uid(),'text':text,'artifact':{}}}


def patch_request():
    source={contract.IMPLEMENTATION:'def extract_candidates(job, page):\n    return []\n',
            contract.VERSION:'DETERMINISTIC_PARSER_VERSION = "worker-heuristic-v28"\n'}
    request={'baseCommit':'a'*40,'sourceFiles':source}
    payload={'baseCommit':request['baseCommit'],'files':[{'path':path,
        'beforeSha256':hashlib.sha256(value.encode()).hexdigest(),'replacements':[{'before':value,
        'after':value.replace('return []','return list()') if path==contract.IMPLEMENTATION else value.replace('v28','v29')}]}
        for path,value in source.items()]}
    return request,payload


class ParserEvidenceTests(unittest.TestCase):
    def test_existing_candidate_is_reused_with_exact_source_page_and_bounded_hint(self):
        value=input_value();snapshot=parser.extract_snapshot([value]);candidate=snapshot['records'][0]['candidate']
        self.assertEqual(candidate['display_name'],'Midnight Arete')
        self.assertEqual(candidate['source_citations'][0]['sourcePageId'],value['page']['sourcePageId'])
        self.assertEqual(parser.hints(snapshot,maximum_bytes=1)['includedCount'],0)
        self.assertEqual(parser.hints(snapshot,maximum_bytes=1)['retainedCount'],1)
        self.assertEqual(parser.extract_snapshot([value]),snapshot)

    def test_parser_exception_remains_visible_without_stopping_source_interpretation(self):
        value=input_value()
        with patch.object(parser,'extract_input',side_effect=ValueError('private source detail')):
            snapshot=parser.extract_snapshot([value])
        self.assertEqual(snapshot['records'],[]);self.assertEqual(parser.hints(snapshot)['failedInputs'],1)
        self.assertNotIn('private source detail',json.dumps(snapshot))
        fixture=parser.fixture(value,{'mustInclude':[{'entityType':'sport_route','displayName':'Midnight Arete'}]},identifier=uid())
        with tempfile.TemporaryDirectory() as temp,patch.dict('os.environ',{'ENGINE_EVIDENCE_DIR':temp}):
            result=controller.judge({'fixtures':[fixture],'outputs':[{'parserError':'ValueError'}]})
        self.assertFalse(result['ok']);self.assertEqual(result['cases'][0]['parserError'],'ValueError')

    def test_pdf_uses_whole_captured_page_once_web_retains_actual_table_cells(self):
        value=input_value();page={**value['page'],'id':value['page']['sourcePageId'],'number':1,'sha256':'a'*64}
        anchors=[{'id':'t1','kind':'text','pageId':page['id'],'text':'cropped','sourceSha256':'a'*64},
                 {'id':'t2','kind':'image','pageId':page['id'],'text':''}]
        values=parser.inputs({'targets':['t1','t2'],'anchors':anchors,'sourceKey':'pdf:1'}, {page['id']:page},uid(),uid())
        self.assertEqual(len(values),1);self.assertEqual(values[0]['page']['text'],page['text'])
        header={'rowHtml':'<tr><th>Name</th><th>Grade</th></tr>','sourceBlock':'table'}
        row={'rowHtml':'<tr><td>Midnight Arete</td><td>6b+</td></tr>','sourceBlock':'table','text':page['text']}
        actual=parser.table_artifact(row,[header,row])['tables'][0]
        self.assertEqual(actual['headers'],['Name','Grade'])
        self.assertEqual([c['text'] for c in actual['rows'][0]['cells']],['Midnight Arete','6b+'])

    def test_attribution_distinguishes_retention_correction_miss_and_unreviewed_absence(self):
        value=input_value();snapshot=parser.extract_snapshot([value])
        expected={'inputSha256':digest(value),'entityType':'sport_route','displayName':'Midnight Arete',
                  'grade':'6b+','sourceTextContains':'Midnight Arete'}
        exact=feedback.compare(snapshot,[value],[expected])
        self.assertEqual(exact['counts']['unchanged'],1);self.assertEqual(len(exact['regressions']),1)
        corrected=feedback.compare(snapshot,[value],[{**expected,'grade':'6c'}])
        self.assertEqual(corrected['counts']['corrected'],1);self.assertEqual(corrected['counts']['missed'],0)
        missing=feedback.compare({**snapshot,'records':[]},[value],[expected])
        self.assertEqual(missing['counts']['missed'],1)
        unknown=feedback.compare(snapshot,[value],[])
        self.assertEqual(unknown['counts']['unresolved'],1);self.assertFalse(unknown['fixtures'])
        rejected=feedback.compare(snapshot,[value],[],['t1'])
        self.assertEqual(rejected['counts']['rejected'],1)
        self.assertTrue(rejected['fixtures'][0]['expected']['mustNotInclude'])

    def test_ambiguous_or_unverified_values_never_enter_training_fixtures(self):
        value=input_value();packet={'anchors':[{'id':'t1','pageId':value['page']['sourcePageId']}]}
        graph={'entities':[{'id':'r','kind':'route','name':'Midnight Arete'}],
               'claims':[{'id':'g','subjectId':'r','field':'grade','value':'6b+','evidence':['t1'],'alternatives':[]}]}
        verified={'entity:r','claim:g'}
        self.assertEqual(len(feedback.verified_expectations(graph,packet,[value],verified)),1)
        self.assertFalse(feedback.verified_expectations(graph,packet,[value],{'entity:r'}))
        graph['claims'][0]['uncertain']=True
        self.assertFalse(feedback.verified_expectations(graph,packet,[value],verified))

    def test_protected_oracle_rejects_correct_values_with_wrong_provenance(self):
        value=input_value();fixture=parser.fixture(value,{'mustInclude':[{'entityType':'sport_route','displayName':'Midnight Arete','grade':'6b+'}]},identifier=uid())
        candidates=parser.extract_input(value)
        with tempfile.TemporaryDirectory() as temp,patch.dict('os.environ',{'ENGINE_EVIDENCE_DIR':temp}):
            self.assertTrue(controller.judge({'fixtures':[fixture],'outputs':[candidates]})['ok'])
            candidates[0]['source_citations'][0]['sourceDocumentId']=uid()
            self.assertFalse(controller.judge({'fixtures':[fixture],'outputs':[candidates]})['ok'])

    def test_matching_values_with_incomplete_citation_are_repair_work_not_a_passed_regression(self):
        value=input_value();snapshot=parser.extract_snapshot([value])
        expected={'inputSha256':digest(value),'entityType':'sport_route','displayName':'Midnight Arete',
                  'grade':'6b+','sourceTextContains':'Midnight Arete'}
        candidate=snapshot['records'][0]['candidate']
        candidate['source_citations'][0]['sourceText']='6b+ 25m 10 bolts'
        result=feedback.compare(snapshot,[value],[expected])
        self.assertEqual(result['regressions'],[])
        self.assertEqual(len(result['fixtures']),1)
        self.assertEqual(result['counts']['corrected'],1)
        fixture=result['fixtures'][0]
        self.assertEqual(fixture['expected']['mustNotInclude'],[],'A bad citation does not forbid the correct grade')
        with tempfile.TemporaryDirectory() as temp,patch.dict('os.environ',{'ENGINE_EVIDENCE_DIR':temp}):
            failed=controller.judge({'fixtures':[fixture],'outputs':[[candidate]]})
            self.assertFalse(failed['ok'])
            self.assertEqual(failed['cases'][0]['citationTextMisses'],1)
            candidate['source_citations'][0]['sourceText']=value['page']['text']
            self.assertTrue(controller.judge({'fixtures':[fixture],'outputs':[[candidate]]})['ok'])

    def test_wrong_page_cannot_enter_the_passed_regression_corpus(self):
        value=input_value();snapshot=parser.extract_snapshot([value])
        expected={'inputSha256':digest(value),'entityType':'sport_route','displayName':'Midnight Arete',
                  'grade':'6b+','sourceTextContains':'Midnight Arete'}
        snapshot['records'][0]['candidate']['source_citations'][0]['pageNumber']=99
        result=feedback.compare(snapshot,[value],[expected])
        self.assertEqual(result['regressions'],[])
        self.assertEqual(len(result['fixtures']),1)
        self.assertEqual(result['fixtures'][0]['expected']['mustNotInclude'],[])

    def test_duplicate_candidates_cannot_enter_the_passed_regression_corpus(self):
        value=input_value();snapshot=parser.extract_snapshot([value])
        expected={'inputSha256':digest(value),'entityType':'sport_route','displayName':'Midnight Arete',
                  'grade':'6b+','sourceTextContains':'Midnight Arete'}
        snapshot['records'].append({**copy.deepcopy(snapshot['records'][0]),'id':'second'})
        result=feedback.compare(snapshot,[value],[expected])
        self.assertEqual(result['regressions'],[])
        self.assertEqual(len(result['fixtures']),1)

    def test_protected_failure_categories_reveal_no_source_values_or_case_identifiers(self):
        from rockingest_engine.parser_evaluation import protected_failure_kinds
        self.assertEqual(protected_failure_kinds([
            {'ok':False,'missed':1,'citationTextMisses':1,'id':'hidden-original','expected':'hidden-name'},
            {'ok':False,'citationFailure':True}, {'ok':False,'missed':2}, {'ok':True},
            {'ok':False,'duplicates':1,'unexpected':1}]),
            {'citation_text':1,'source_binding':1,'missing_record':1,'duplicate_record':1,'unexpected_record':1})

    def test_patch_rejects_stale_noop_test_edits_and_version_downgrades(self):
        request,payload=patch_request()
        self.assertEqual(contract.validate(payload,request),'worker-heuristic-v29')
        stale=copy.deepcopy(payload);stale['baseCommit']='b'*40
        with self.assertRaisesRegex(ValueError,'stale_base'):contract.validate(stale,request)
        test=copy.deepcopy(payload);test['files'][0]['path']='engine/tests/test_parser_improvement.py'
        with self.assertRaisesRegex(ValueError,'paths_invalid'):contract.validate(test,request)
        downgrade=copy.deepcopy(payload);downgrade['files'][1]['replacements'][0]['after']=request['sourceFiles'][contract.VERSION].replace('v28','v27')
        with self.assertRaisesRegex(ValueError,'not_advanced'):contract.validate(downgrade,request)
        with tempfile.TemporaryDirectory() as temp:
            for path,text in request['sourceFiles'].items():
                p=Path(temp)/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text)
            (Path(temp)/contract.IMPLEMENTATION).write_text('# changed\n')
            with self.assertRaisesRegex(ValueError,'worktree_changed'):contract.apply(payload,request,temp)


class ParserPersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls: Fixtures.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls: Fixtures.tearDownClass.__func__(cls))
    fixture=Fixtures.fixture
    execute=Fixtures.execute
    next_work=Fixtures.next_work
    accepted=Fixtures.accepted

    def setUp(self):
        Fixtures.setUp(self)
        # Earlier suites leave never-executed DBOS rows ENQUEUED; slot sharing
        # itself is tested in test_throughput.
        lanes=patch('rockingest_engine.inference_lanes.parser_may_start',return_value=True)
        lanes.start();self.addCleanup(lanes.stop)
        with connect() as db:
            db.execute('UPDATE parser_releases SET retired_at=now() WHERE retired_at IS NULL')
            controller.commission(db,{'commit':hashlib.sha1(uid().encode()).hexdigest(),'image':'sha256:'+'b'*64})

    def tearDown(self):
        with connect() as db:
            db.execute('UPDATE settings SET parser_improvement_enabled=false,paused=true WHERE id=1')
            db.execute("UPDATE parser_improvement_jobs SET state='superseded',lease_until=NULL,lease_owner=NULL WHERE state<>'promoted'")

    def setup_job(self):
        root,work,packet,graph=self.fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            first=feedback.prepare(db,row,packet)
            self.assertEqual(first,feedback.prepare(db,row,packet))
            revision=uid()
            db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,%s,'{}')''',(revision,root,work,blobs.put(canonical(graph))))
            extraction=db.execute('SELECT * FROM parser_extractions WHERE interpretation_id=%s',(root,)).fetchone()
            value=json.loads(blobs.read(extraction['input_blob']))[0]
            fixture=parser.fixture(value,{'mustInclude':[{'entityType':'boulder_problem','displayName':'Synthetic Missing','grade':'7A'}]},identifier=uid())
            job=uid()
            db.execute('''INSERT INTO parser_improvement_jobs(id,extraction_id,revision_id,fixture_blob,parser_version_before,parser_code_before)
                VALUES(%s,%s,%s,%s,%s,%s)''',(job,extraction['id'],revision,blobs.put(canonical(fixture)),extraction['parser_version'],extraction['parser_code_sha256']))
        return job,root,work,packet,graph

    def test_uncommissioned_or_old_parser_cannot_silently_extract(self):
        root,_,packet,_=self.fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            db.execute("UPDATE parser_releases SET code_sha256=%s WHERE retired_at IS NULL",('d'*64,))
            with self.assertRaisesRegex(ValueError,'not_commissioned'):feedback.prepare(db,row,packet)

    def test_ordinary_native_review_publication_creates_feedback_without_a_later_refresh(self):
        root,work,packet,graph=self.fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            feedback.prepare(db,row,packet)
        self.execute(work,graph)
        review=self.next_work(root)
        self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(root,)).fetchone()['state'],'complete')
            count=db.execute('''SELECT count(*) n FROM parser_assessments a JOIN parser_extractions e ON e.id=a.extraction_id
                WHERE e.interpretation_id=%s''',(root,)).fetchone()['n']
            self.assertEqual(count,1)

    def test_claim_restart_fences_stale_controller_and_freezes_protected_expectations(self):
        job,_,_,_,_=self.setup_job()
        with connect() as db:
            first=controller.claim(db,{'owner':'first','whilePaused':True})
            self.assertEqual(first['jobId'],job)
            self.assertIsNone(controller.claim(db,{'owner':'second','whilePaused':True}))
            db.execute("UPDATE parser_improvement_jobs SET lease_until=now()-interval '1 second' WHERE id=%s",(job,))
            second=controller.claim(db,{'owner':'second','whilePaused':True})
            with self.assertRaisesRegex(ValueError,'stale_lease'):controller.fenced(db,first,('preparing',))
            fixtures=first['fixtures']
            from rockingest_engine.parser_sandbox import extract
            result=controller.judge({'fixtures':fixtures,'outputs':[extract(f) for f in fixtures]})
            request,_=patch_request()
            self.assertEqual(controller.prepare(db,{**second,'evaluation':result,'sourceFiles':request['sourceFiles']})['state'],'ready_for_repair')
            saved=db.execute('SELECT * FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()
            native=json.loads(blobs.read(saved['request_blob']))
            self.assertNotIn('protectedBlobs',native);self.assertNotIn('fixtures',native)
            self.assertNotIn('synthetic-positive-sport',json.dumps(native))
            self.assertEqual(saved['protected_fixtures'],result['fixtureBlobs'][1:])
            self.assertEqual(parser_progress.snapshot(db)['jobs']['ready_for_repair'],1)

    def test_provider_waits_do_not_spend_parser_attempt_budget(self):
        for code in ('provider_rate_limited','subscription_rate_limited','agent_auth_revoked','agent_connection_disabled','host_pressure'):
            self.assertFalse(repair.failed(None,{},code))

    def test_failed_protected_baseline_does_not_block_a_patch_without_new_failures(self):
        job,_,_,_,_=self.setup_job()
        request,payload=patch_request()
        from rockingest_engine.parser_sandbox import extract
        with connect() as db:
            claimed=controller.claim(db,{'owner':'baseline-recovery','whilePaused':True})
            fixtures=claimed['fixtures'];outputs=[extract(f) for f in fixtures]
            protected=next(i for i,f in enumerate(fixtures[1:],1) if f['expected'].get('mustInclude'))
            outputs[protected]=[]  # Reproduce an installed parser missing a protected positive case.
            baseline=controller.judge({'fixtures':fixtures,'outputs':outputs})
            self.assertFalse(baseline['cases'][0]['ok'])
            self.assertFalse(baseline['cases'][protected]['ok'])
            db.execute('UPDATE parser_improvement_jobs SET attempts=1 WHERE id=%s',(job,))
            result=controller.prepare(db,{**claimed,'evaluation':baseline,'sourceFiles':request['sourceFiles']})
            self.assertEqual(result['state'],'ready_for_repair')
            saved=db.execute('SELECT * FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()
            native=json.loads(blobs.read(saved['request_blob']))
            self.assertEqual(native['baselineProtectedFailures'],1)
            self.assertEqual(native['baselineProtectedFailureKinds'],{'missing_record':1})
            self.assertEqual(native['attemptsUsed'],1)
            self.assertEqual(json.loads(blobs.read(saved['baseline_blob'])),baseline)
            self.assertEqual(saved['protected_fixtures'],baseline['fixtureBlobs'][1:])
            for fixture in fixtures[1:]:
                self.assertNotIn(fixture['id'],json.dumps(native))
            request['baseCommit']=payload['baseCommit']=claimed['baseCommit']
            db.execute("UPDATE parser_improvement_jobs SET state='needs_verification',patch_blob=%s WHERE id=%s",
                       (blobs.put(canonical(payload)),job))
            verify=controller.claim(db,{'owner':'independent-verifier','whilePaused':True})
            other=next(i for i,case in enumerate(baseline['cases'][1:],1) if case['ok'])
            broken=copy.deepcopy(baseline)
            broken['cases'][0]={'ok':True};broken['cases'][other]={'ok':False};broken['ok']=False
            result=controller.verified(db,{**verify,'evaluation':broken,'testsPassed':True})
            # A case that passed before must still pass.
            self.assertFalse(result.get('verified',False));self.assertEqual(result['state'],'ready_for_repair')
            saved=db.execute('SELECT attempts,request_blob,verification_blob FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()
            self.assertEqual(saved['attempts'],1)
            feedback_request=json.loads(blobs.read(saved['request_blob']))['previousFailure']
            self.assertEqual((feedback_request['newProtectedFailures'],feedback_request['protectedFailures']),(1,2))
            self.assertFalse(json.loads(blobs.read(saved['verification_blob']))['accepted'])
            db.execute("UPDATE parser_improvement_jobs SET state='needs_verification' WHERE id=%s",(job,))
            verify=controller.claim(db,{'owner':'independent-verifier-2','whilePaused':True})
            candidate=copy.deepcopy(baseline)
            candidate['cases'][0]={'ok':True}
            # Production 2026-10-24: one hidden case the installed parser already
            # failed rejected every trigger fix for hours.
            result=controller.verified(db,{**verify,'evaluation':candidate,'testsPassed':True})
            self.assertTrue(result.get('verified'))
            receipt=json.loads(blobs.read(db.execute('SELECT verification_blob FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()['verification_blob']))
            self.assertEqual((receipt['accepted'],receipt['newProtectedFailures'],receipt['preexistingProtectedFailures']),(True,0,1))
            self.assertTrue(controller.accepted(receipt))
            self.assertFalse(controller.accepted({'evaluation':{'ok':False},'testsPassed':True}),'Old receipts keep their rule')
            # The original paid-attempt limit still applies to this recovery.
            db.execute("UPDATE parser_improvement_jobs SET state='needs_baseline',attempts=%s,lease_owner=NULL,lease_until=NULL WHERE id=%s",
                       (repair.MAX_ATTEMPTS,job))
            retry=controller.claim(db,{'owner':'exhausted-recovery','whilePaused':True})
            result=controller.prepare(db,{**retry,'evaluation':baseline,'sourceFiles':request['sourceFiles']})
            self.assertEqual(result['state'],'failed')
            saved=db.execute('SELECT attempts,error_code FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()
            self.assertEqual(saved,{'attempts':repair.MAX_ATTEMPTS,'error_code':'parser_attempt_budget_exhausted'})

    def test_citation_failure_feedback_is_aggregate_and_retry_keeps_protected_assertions(self):
        job,_,_,_,_=self.setup_job();request,payload=patch_request()
        from rockingest_engine.parser_sandbox import extract
        with connect() as db:
            claimed=controller.claim(db,{'owner':'citation-baseline','whilePaused':True})
            fixtures=copy.deepcopy(claimed['fixtures']);outputs=[extract(f) for f in fixtures]
            index=next(i for i,f in enumerate(fixtures[1:],1) if f['expected'].get('mustInclude'))
            expected=fixtures[index]['expected']['mustInclude'][0]
            expected['sourceTextContains']=expected['displayName']
            for candidate in outputs[index]:
                for citation in candidate['source_citations']:citation['sourceText']='Incomplete quotation'
            baseline=controller.judge({'fixtures':fixtures,'outputs':outputs})
            db.execute('UPDATE parser_improvement_jobs SET attempts=1 WHERE id=%s',(job,))
            controller.prepare(db,{**claimed,'evaluation':baseline,'sourceFiles':request['sourceFiles']})
            saved=db.execute('SELECT * FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()
            native=json.loads(blobs.read(saved['request_blob']))
            self.assertEqual(native['baselineProtectedFailureKinds'],{'citation_text':1})
            for secret in (fixtures[index]['id'],expected['displayName']):self.assertNotIn(secret,json.dumps(native))
            self.assertEqual(saved['protected_fixtures'],baseline['fixtureBlobs'][1:])
            payload['baseCommit']=claimed['baseCommit']
            db.execute("UPDATE parser_improvement_jobs SET state='needs_verification',patch_blob=%s WHERE id=%s",
                       (blobs.put(canonical(payload)),job))
            verify=controller.claim(db,{'owner':'citation-verifier','whilePaused':True})
            result=controller.verified(db,{**verify,'evaluation':baseline,'testsPassed':True})
            self.assertEqual(result['state'],'ready_for_repair')
            saved=db.execute('SELECT * FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()
            native=json.loads(blobs.read(saved['request_blob']))
            self.assertEqual(native['previousFailure']['protectedFailureKinds'],{'citation_text':1})
            self.assertEqual(saved['attempts'],1)
            self.assertEqual(saved['protected_fixtures'],baseline['fixtureBlobs'][1:])

    def test_independent_coverage_is_required_before_recording_parser_feedback(self):
        _,root,work,packet,graph=self.setup_job()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            row['revision_id']=db.execute('SELECT id FROM interpretation_revisions WHERE interpretation_id=%s',(root,)).fetchone()['id']
            checks={'entity:c':'accepted','entity:3':'accepted','claim:grade3':'accepted','coverage:t1':'accepted'}
            feedback.observe(db,{**row,'settled_revision_id':row['revision_id']},graph,packet,checks,set())
            feedback.observe(db,row,graph,packet,checks,{'coverage:t1'})
            self.assertEqual(db.execute('SELECT count(*) n FROM parser_assessments WHERE revision_id=%s',(row['revision_id'],)).fetchone()['n'],0)
            feedback.observe(db,row,graph,packet,checks,set())
            feedback.observe(db,row,graph,packet,checks,set())
            self.assertEqual(db.execute('SELECT count(*) n FROM parser_assessments WHERE revision_id=%s',(row['revision_id'],)).fetchone()['n'],1)
            # Parser feedback records no decision of its own (scoped to this reading: the module shares one database).
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s',
                                        (row['version_id'],)).fetchone()['n'],0)

    def test_native_job_shares_queue_keeps_hold_and_retries_three_paid_failures(self):
        job,_,_,_,_=self.setup_job();request,payload=patch_request()
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute("UPDATE parser_improvement_jobs SET state='ready_for_repair',request_blob=%s WHERE id=%s",
                       (blobs.put(canonical(request)),job))
            for attempt in range(3):
                with patch.object(repair,'enqueue') as queued:
                    repair.maintain(db)
                self.assertEqual(queued.call_args.kwargs['queue'],'inference')
                saved=db.execute('SELECT * FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()
                unit=db.execute('SELECT * FROM units WHERE id=%s',(saved['work_id'],)).fetchone()
                self.assertTrue(repair.failed(db,unit,'parser_patch_no_change'))
                saved=db.execute('SELECT * FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()
                self.assertEqual(saved['attempts'],attempt+1)
                self.assertEqual(saved['state'],'failed' if attempt==2 else 'ready_for_repair')
                db.execute('UPDATE parser_improvement_jobs SET retry_at=NULL WHERE id=%s',(job,))
            with patch.object(repair,'enqueue') as queued:
                repair.maintain(db)
            queued.assert_not_called()

    def test_delayed_account_retry_resumes_same_parser_unit_after_pause(self):
        job,_,_,_,_=self.setup_job();request,_=patch_request()
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute("UPDATE parser_improvement_jobs SET state='ready_for_repair',request_blob=%s WHERE id=%s",
                       (blobs.put(canonical(request)),job))
            with patch.object(repair,'enqueue'):repair.maintain(db)
            first=db.execute('SELECT work_id FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()['work_id']
            db.execute('UPDATE units SET attempt=1,workflow_id=NULL,retry_at=NULL WHERE id=%s',(first,))
            db.execute('UPDATE settings SET paused=true WHERE id=1')
            with patch.object(repair,'enqueue') as queued:repair.maintain(db)
            queued.assert_not_called()
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            with patch.object(repair,'enqueue') as queued:repair.maintain(db)
            self.assertEqual(queued.call_args.args[3],[str(first),1])
            self.assertEqual(queued.call_args.kwargs['queue'],'inference')
            saved=db.execute('SELECT work_id,attempts FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()
            self.assertEqual(saved['work_id'],first);self.assertEqual(saved['attempts'],0)

    def test_wrong_fixture_or_image_cannot_promote_and_failed_verification_preserves_budget(self):
        job,_,_,_,_=self.setup_job();request,payload=patch_request()
        with connect() as db:
            release=controller.active(db);request['baseCommit']=payload['baseCommit']=release['commit_sha']
            db.execute("""UPDATE parser_improvement_jobs SET state='needs_verification',base_commit=%s,
                request_blob=%s,patch_blob=%s,attempts=1 WHERE id=%s""",
                (release['commit_sha'],blobs.put(canonical(request)),blobs.put(canonical(payload)),job))
            claimed=controller.claim(db,{'owner':'verify','whilePaused':True})
            report={'fixtureBlobs':['wrong'],'ok':True,'cases':[{'ok':True}]}
            with self.assertRaisesRegex(ValueError,'verification_binding'):
                controller.verified(db,{**claimed,'evaluation':report,'testsPassed':True})
            report={'fixtureBlobs':[claimed['fixtureBlob']],'ok':False,'cases':[{'ok':False}]}
            result=controller.verified(db,{**claimed,'evaluation':report,'testsPassed':True})
            self.assertEqual(result['state'],'ready_for_repair')
            self.assertEqual(db.execute('SELECT attempts FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()['attempts'],1)
            self.assertEqual(controller.active(db)['id'],release['id'])

    def test_held_out_source_is_measured_without_training_the_parser(self):
        root,work,packet,graph=self.fixture()
        with connect() as db:
            source=str(db.execute('SELECT v.source_id FROM versions v JOIN interpretation_units i ON i.version_id=v.id WHERE i.id=%s',(root,)).fetchone()['source_id'])
        self.assertTrue(controller.dispatch({'operation':'exclude_source','sourceId':source})['trainingExcluded'])
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            feedback.prepare(db,row,packet)
            revision=uid();row['revision_id']=revision
            db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,%s,'{}')''',(revision,root,work,blobs.put(canonical(graph))))
            checks={t:'accepted' for t in ('entity:c','entity:3','claim:grade3','coverage:t1')}
            feedback.observe(db,row,graph,packet,checks,set())
            assessment=db.execute('SELECT assessment_blob FROM parser_assessments WHERE revision_id=%s',(revision,)).fetchone()
            value=json.loads(blobs.read(assessment['assessment_blob']))
            self.assertTrue(value['trainingExcluded']);self.assertFalse(value['fixtures']);self.assertFalse(value['regressions'])
        with self.assertRaisesRegex(ValueError,'must_precede_extraction'):
            controller.dispatch({'operation':'exclude_source','sourceId':source})

    def test_release_activation_requires_the_verified_code_and_fences_old_workers(self):
        job,root,_,packet,_=self.setup_job();request,payload=patch_request()
        with connect() as db:
            release=controller.active(db);request['baseCommit']=payload['baseCommit']=release['commit_sha']
            db.execute("""UPDATE parser_improvement_jobs SET state='needs_verification',base_commit=%s,
                request_blob=%s,patch_blob=%s,attempts=1 WHERE id=%s""",
                (release['commit_sha'],blobs.put(canonical(request)),blobs.put(canonical(payload)),job))
            claimed=controller.claim(db,{'owner':'verify','whilePaused':True})
            report={'fixtureBlobs':[claimed['fixtureBlob']],'ok':True,'cases':[{'ok':True}]}
            self.assertTrue(controller.verified(db,{**claimed,'evaluation':report,'testsPassed':True})['verified'])
            manifest={'schemaVersion':'rockingest.parser-promotion.v1','runId':job,'baseCommit':release['commit_sha'],
                      'candidateCommit':'d'*40,'fixtures':[{'sha256':claimed['fixtureBlob']}]}
            self.assertEqual(controller.exported(db,{**claimed,'promotion':manifest})['state'],'promotion_queued')
            claimed=controller.claim(db,{'owner':'activate','whilePaused':True})
            receipt=db.execute('SELECT verification_blob FROM parser_improvement_jobs WHERE id=%s',(job,)).fetchone()
            expected=json.loads(blobs.read(receipt['verification_blob']))['parserCodeSha256']
            args={**claimed,'commit':'d'*40,'image':'sha256:'+'e'*64}
            with patch.object(controller,'parser_identity',return_value={'version':'worker-heuristic-v29','codeSha256':'wrong'}):
                with self.assertRaisesRegex(ValueError,'release_binding'):controller.activate(db,args)
            with patch.object(controller,'parser_identity',return_value={'version':'worker-heuristic-v29','codeSha256':expected}):
                self.assertEqual(controller.activate(db,args)['state'],'promoted')
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            with self.assertRaisesRegex(ValueError,'not_commissioned'):feedback.prepare(db,row,packet)


if __name__=='__main__':unittest.main()
