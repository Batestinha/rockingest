import copy,json,unittest
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
from psycopg.types.json import Jsonb

from rockingest_engine import inference_admission as admission,identity_checks,knowledge as k,interpretation as engine,throughput,workflows
from rockingest_engine.db import connect,uid,canonical,add_unit,digest
from rockingest_engine import interpretation_schedule as scheduler,blobs
import test_interpretation_v2 as fixtures
import test_engine as database_fixtures

class AdmissionTests(unittest.TestCase):
    def summary(self):return {'schemaVersion':'topomare.workload-summary.v1','observedAt':datetime.now(timezone.utc).isoformat(),'state':'waiting_for_capacity',
        'resources':{'cpuPercent':40,'ioPressure':{'fullAvg10':15},'memory':{'totalMiB':7220,'usedMiB':3500},'storage':[{'status':'warning'}]}}
    def test_ordinary_heavy_io_wait_does_not_block_network_inference(self):
        self.assertIsNone(admission.decision(self.summary()))
    def test_emergency_memory_and_maintenance_still_stop_new_calls(self):
        summary=self.summary();summary['resources']['memory']['usedMiB']=6500
        self.assertEqual(admission.decision(summary),'inference_memory_capacity')
        summary=self.summary();summary['state']='paused';self.assertEqual(admission.decision(summary),'host_maintenance')
        summary=self.summary();summary['resources']['ioPressure']['fullAvg10']=70
        self.assertEqual(admission.decision(summary),'host_io_emergency')
    def test_stale_or_missing_host_state_fails_closed(self):
        summary=self.summary();summary['observedAt']=(datetime.now(timezone.utc)-timedelta(seconds=121)).isoformat()
        self.assertEqual(admission.decision(summary),'host_state_stale')
        self.assertEqual(admission.decision({}),'host_state_unavailable')

class IdentityDependencyTests(unittest.TestCase):
    def test_unrelated_identities_preserve_checks_and_matching_identity_rechecks_scope(self):
        packet,graph=fixtures.sample();packet.update(identityContextPolicy=identity_checks.POLICY,identityContextSha256='old')
        before=k.dependencies(graph,packet)
        irrelevant={'key':'unrelated','kind':'boulder','name':'Boulder Z','label':'Z','parent_key':None,'citation':{'pageId':'other','anchorId':'z'}}
        packet['identities']=[irrelevant];packet['identityContextSha256']='changed'
        self.assertEqual(before,k.dependencies(graph,packet))
        packet['identities'].append({**irrelevant,'key':'matching','name':'Boulder C','label':'C'})
        after=k.dependencies(graph,packet)
        self.assertNotEqual(before['entity:c'],after['entity:c'])
        self.assertNotEqual(before['coverage:t1'],after['coverage:t1'])
        self.assertEqual(before['claim:grade3'],after['claim:grade3'])

class PersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):database_fixtures.PersistenceTests.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls):database_fixtures.PersistenceTests.tearDownClass.__func__(cls)
    fixture=fixtures.InterpretationPersistenceTests.fixture
    execute=fixtures.InterpretationPersistenceTests.execute
    next_work=fixtures.InterpretationPersistenceTests.next_work
    accepted=fixtures.InterpretationPersistenceTests.accepted
    setUp=fixtures.InterpretationPersistenceTests.setUp
    tearDown=fixtures.InterpretationPersistenceTests.tearDown

    def test_scheduler_fills_two_slots_with_distinct_roots_and_sources(self):
        first,w1,_,_=self.fixture();second,w2,_,_=self.fixture()
        with connect() as db:
            versions=[db.execute('SELECT version_id FROM units WHERE id=%s',(w,)).fetchone()['version_id'] for w in (w1,w2)]
            # Only this disposable transaction's sources participate in arbitration.
            db.execute('UPDATE versions SET current=false WHERE NOT(id=ANY(%s::uuid[]))',(versions,))
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            scheduler.schedule(db);scheduler.schedule(db)
            queued=db.execute("SELECT u.* FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id WHERE w.queue_name='inference' AND u.version_id=ANY(%s::uuid[]) AND w.status='ENQUEUED'",(versions,)).fetchall()
            self.assertEqual(len(queued),2)
            self.assertEqual({row['input']['rootId'] for row in queued},{first,second})
            extra=add_unit(db,versions[0],'review_interpretation',uid(),{**queued[0]['input'],'rootId':first})
            scheduler.schedule(db)
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(extra,)).fetchone()['workflow_id'])
            db.rollback()

    def test_native_commit_queues_successor_without_source_wide_reconciliation(self):
        identifier,work,packet,graph=self.fixture()
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(unit['version_id'],)).fetchone()
            source=db.execute('SELECT * FROM sources WHERE id=%s',(version['source_id'],)).fetchone()
        with patch('rockingest_engine.provider.invoke',return_value={'output':graph,'provider':{'attemptId':uid()}}):result=engine.perform(unit,{'configuration':{}})
        with patch.object(workflows,'schedule_next',side_effect=AssertionError('Source-wide work must be deferred')):
            with connect() as db:
                workflows.commit_result(db,unit,source,version,result)
                self.assertIsNotNone(db.execute('SELECT receipt FROM units WHERE id=%s',(work,)).fetchone()['receipt'])
                self.assertIsNotNone(db.execute("SELECT 1 FROM dbos.workflow_status WHERE name='advance_source' AND workflow_uuid=%s",('advance:'+str(work)+':0',)).fetchone())
        self.assertEqual(self.next_work(identifier)['kind'],'review_interpretation')

    def test_page_rates_count_actual_transitions_not_migration_baselines(self):
        identifier,work,_,graph=self.fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            throughput.record_pages(db,row['version_id'],row['page_ids'])
            self.assertEqual(throughput.metrics(db,row['version_id'])['windows'][0]['verification']['net'],0)
        self.execute(work,graph);review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            throughput.record_pages(db,row['version_id'],row['page_ids'])
            current=throughput.metrics(db,row['version_id'])['windows'][0]
            self.assertEqual(current['verification']['completed'],1)
            db.execute("UPDATE interpretation_units SET state='repairing' WHERE id=%s",(identifier,))
            throughput.record_pages(db,row['version_id'],row['page_ids'])
            current=throughput.metrics(db,row['version_id'])['windows'][0]
            self.assertEqual((current['verification']['net'],current['verification']['reopened']),(0,1))

    def test_idle_page_reconciliation_does_not_churn_progress_rows_or_events(self):
        identifier,_,_,_=self.fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            throughput.record_pages(db,row['version_id'])
            db.execute("UPDATE review_page_progress SET updated_at='2000-01-01' WHERE version_id=%s",(row['version_id'],))
            count=db.execute('SELECT count(*) n FROM review_page_events WHERE version_id=%s',(row['version_id'],)).fetchone()['n']
            throughput.record_pages(db,row['version_id'])
            self.assertEqual(db.execute('SELECT extract(year FROM updated_at) y FROM review_page_progress WHERE version_id=%s',(row['version_id'],)).fetchone()['y'],2000)
            self.assertEqual(db.execute('SELECT count(*) n FROM review_page_events WHERE version_id=%s',(row['version_id'],)).fetchone()['n'],count)

    def test_source_preparation_records_reopenings_outside_the_committed_root(self):
        identifier,work,_,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            throughput.record_pages(db,row['version_id'])
            def prepare(db,version_id):
                if version_id==row['version_id']:db.execute("UPDATE interpretation_units SET state='repairing' WHERE id=%s",(identifier,))
            with patch.object(workflows,'schedule_next',side_effect=prepare):workflows.maintain_interpretations(db)
            current=throughput.metrics(db,row['version_id'])['windows'][0]['verification']
            self.assertEqual((current['net'],current['reopened']),(-1,1))

    def test_old_broader_native_checks_reuse_into_scoped_policy(self):
        with patch.object(engine,'IDENTITY_HANDOFF_POLICY','current-source-identities-v1'):
            identifier,work,_,graph=self.fixture();self.execute(work,graph)
            review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            before=json.loads(blobs.read(row['evidence_blob']));after={**before,'identityContextPolicy':identity_checks.POLICY,'identityContextSha256':'new'}
            graph=engine.graph_for(db,row);old_deps,old_status=engine.check_status(db,row,graph,before)
            identity_checks.adopt(db,row,graph,before,after)
            deps,status=engine.check_status(db,row,graph,after)
            self.assertEqual(status,old_status)
            self.assertNotEqual(old_deps['entity:c'],deps['entity:c'])
