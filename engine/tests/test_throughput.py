import copy,json,unittest
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
from psycopg.types.json import Jsonb

from rockingest_engine import inference_admission as admission,identity_checks,knowledge as k,interpretation as engine,throughput,workflows
from rockingest_engine.db import connect,uid,canonical,add_unit,digest
from rockingest_engine import interpretation_schedule as scheduler,blobs,inference_lanes as lanes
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
        summary=self.summary();summary['state']='paused';self.assertEqual(admission.decision(summary),'host_capacity_paused')
        summary=self.summary();summary['resources']['ioPressure']['fullAvg10']=70
        self.assertEqual(admission.decision(summary),'host_io_emergency')
    def test_busy_host_admits_when_the_engines_own_tasks_get_cpu(self):
        summary=self.summary();summary['resources']['cpuPercent']=99
        self.assertIsNone(admission.decision(summary,own_pressure=4.0),'low-priority batch work does not stall ingestion')
        self.assertEqual(admission.decision(summary,own_pressure=55.0),'inference_cpu_capacity')
        self.assertEqual(admission.decision(summary,own_pressure=None),'inference_cpu_capacity','host CPU is the fallback')
        summary['resources']['cpuPercent']=60
        self.assertIsNone(admission.decision(summary,own_pressure=None))
    def test_own_cpu_pressure_reads_the_cgroup_some_average(self):
        import tempfile,pathlib
        with tempfile.TemporaryDirectory() as d:
            f=pathlib.Path(d)/'cpu.pressure';f.write_text('some avg10=12.50 avg60=3.00 avg300=1.00 total=9\nfull avg10=1.00 avg60=0.00 avg300=0.00 total=1\n')
            with patch.object(admission,'OWN_CPU_PRESSURE',f):self.assertEqual(admission.own_cpu_pressure(),12.5)
            with patch.object(admission,'OWN_CPU_PRESSURE',pathlib.Path(d)/'missing'):self.assertIsNone(admission.own_cpu_pressure())
    def test_stale_or_missing_host_state_fails_closed(self):
        summary=self.summary();summary['observedAt']=(datetime.now(timezone.utc)-timedelta(seconds=121)).isoformat()
        self.assertEqual(admission.decision(summary),'host_state_stale')
        self.assertEqual(admission.decision({}),'host_state_unavailable')

class IdentityDependencyTests(unittest.TestCase):
    def test_fresh_work_does_not_starve_the_same_sources_recovery_lane(self):
        waiting={'version_id':'mixed','kind':'repair_interpretation','ordinal':1,
            'input':{'rootId':'old-failure','lane':'recovery'}}
        other={'version_id':'repair-only','kind':'repair_interpretation','ordinal':2,
            'input':{'rootId':'another-repair','lane':'recovery'}}
        costs={('mixed','fresh','advance'):1000,('repair-only','another-repair','recovery'):100}
        self.assertEqual(scheduler.choose([waiting,other],costs),waiting)

    def test_unrelated_identities_preserve_checks_and_matching_identity_rechecks_scope(self):
        packet,graph=fixtures.sample();packet.update(identityContextPolicy=identity_checks.POLICY,identityContextSha256='old')
        before=k.dependencies(graph,packet)
        irrelevant={'key':'unrelated','kind':'boulder','name':'Boulder Z','label':'Z','parent_key':None,'citation':{'pageId':'other','anchorId':'z'}}
        packet['identities']=[irrelevant];packet['identityContextSha256']='changed'
        self.assertEqual(before,k.dependencies(graph,packet))
        packet['identities'].append({**irrelevant,'key':'matching','name':'Boulder C','label':'C'})
        after=k.dependencies(graph,packet)
        self.assertNotEqual(before['entity:c'],after['entity:c'])
        self.assertEqual(before['coverage:t1'],after['coverage:t1'])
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

    def test_recovery_turn_survives_the_cost_window_and_controller_restart(self):
        first,w1,_,_=self.fixture();second,w2,_,_=self.fixture()
        with connect() as db:
            candidates=db.execute('SELECT * FROM units WHERE id=ANY(%s::uuid[])',(list((w1,w2)),)).fetchall()
            by_id={str(c['id']):c for c in candidates};old=by_id[w1];waiting=by_id[w2]
            now=datetime.now(timezone.utc)
            old['root_activated_seconds']=(now-timedelta(hours=8)).timestamp()
            waiting['root_activated_seconds']=(now-timedelta(hours=2)).timestamp()
            # Both turns are outside the cost window. The oldest root has
            # already had a more recent turn than the genuinely waiting one.
            for work,minutes in ((w1,90),(w1,30),(w2,60)):
                unit=by_id[work];start=now-timedelta(minutes=minutes)
                db.execute('''INSERT INTO execution_spans(id,unit_id,version_id,attempt,stage,
                    started_at,heartbeat_at,finished_at,outcome) VALUES(%s,%s,%s,0,'extraction',%s,%s,%s,'completed')''',
                    (uid(),work,unit['version_id'],start,start+timedelta(seconds=5),start+timedelta(seconds=5)))
            self.assertEqual(scheduler.choose(candidates,{},{}),old,'Reproduce activation-time fallback starvation')
            turns=scheduler.served_turns(db,candidates)
            self.assertEqual(turns[(str(old['version_id']),first)],(now-timedelta(minutes=30)).timestamp())
            self.assertEqual(scheduler.choose(candidates,{},turns),waiting)
            waiting['ordinal']=10000  # A newer immutable handoff is the same turn.
            self.assertEqual(scheduler.choose(candidates,{},scheduler.served_turns(db,candidates)),waiting)
            self.assertEqual(scheduler.served_turns(db,[old]),{(str(old['version_id']),first):turns[(str(old['version_id']),first)]})
            self.assertEqual(scheduler.served_turns(db,[]),{})
            db.rollback()

    def test_scheduler_fills_two_slots_with_distinct_roots_and_sources(self):
        first,w1,_,_=self.fixture();second,w2,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(w1,w2))
            scheduler.schedule(db);scheduler.schedule(db)
            queued=db.execute("SELECT u.* FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id WHERE w.queue_name='inference' AND u.version_id=ANY(%s::uuid[]) AND w.status='ENQUEUED'",(versions,)).fetchall()
            self.assertEqual(len(queued),2)
            self.assertEqual({row['input']['rootId'] for row in queued},{first,second})
            extra=add_unit(db,versions[0],'review_interpretation',uid(),{**queued[0]['input'],'rootId':first})
            scheduler.schedule(db)
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(extra,)).fetchone()['workflow_id'])
            db.rollback()

    def queue_ages(self,db,versions,hours):
        # The newest upload must not jump ahead of the oldest.
        for version,age in zip(versions,hours):
            db.execute("UPDATE sources SET created_at=now()-%s*interval '1 hour' WHERE id=(SELECT source_id FROM versions WHERE id=%s)",(age,version))

    def test_first_source_takes_both_slots_while_it_can_use_them(self):
        first,w1,_,_=self.fixture();second,w2,_,_=self.fixture();third,w3,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(w1,w2,w3))
            self.queue_ages(db,versions,(3,2,1))
            # Give the first source a second page that can run; the others wait.
            db.execute("UPDATE interpretation_units SET version_id=%s,source_key='second' WHERE id=%s",(versions[0],second))
            db.execute('UPDATE units SET version_id=%s WHERE id=%s',(versions[0],w2))
            scheduler.schedule(db)
            admitted=db.execute('SELECT id FROM units WHERE id=ANY(%s::uuid[]) AND workflow_id IS NOT NULL',([w1,w2,w3],)).fetchall()
            self.assertEqual({str(r['id']) for r in admitted},{w1,w2})
            db.rollback()

    def test_a_slot_the_first_source_cannot_use_goes_to_the_next_source(self):
        first,w1,_,_=self.fixture();second,w2,_,_=self.fixture();third,w3,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(w1,w2,w3))
            self.queue_ages(db,versions,(3,2,1))
            # One page cannot fill two slots: the second goes to the next in line, not the last.
            scheduler.schedule(db)
            admitted=db.execute('SELECT id FROM units WHERE id=ANY(%s::uuid[]) AND workflow_id IS NOT NULL',([w1,w2,w3],)).fetchall()
            self.assertEqual({str(r['id']) for r in admitted},{w1,w2})
            db.rollback()

    def test_work_waiting_on_a_retry_does_not_hold_a_slot_empty(self):
        first,w1,_,_=self.fixture();second,w2,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(w1,w2))
            self.queue_ages(db,versions,(3,2))
            db.execute("UPDATE units SET retry_at=now()+interval '1 hour' WHERE id=%s",(w1,))
            scheduler.schedule(db)
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(w1,)).fetchone()['workflow_id'])
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(w2,)).fetchone()['workflow_id'])
            db.rollback()

    def test_earliest_source_with_waiting_pages_is_admitted_when_a_slot_is_free(self):
        first,w1,_,_=self.fixture();second,w2,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(w1,w2))
            self.queue_ages(db,versions,(3,2))
            db.execute("UPDATE interpretation_units SET state='pending' WHERE id=ANY(%s::uuid[])",([first,second],))
            db.execute("INSERT INTO interpretation_runs(version_id,recipe,state,inventory_sha256) SELECT id,'r','active','x' FROM versions WHERE id=ANY(%s::uuid[]) ON CONFLICT(version_id) DO UPDATE SET state='active'",(versions,))
            with patch.object(scheduler,'admit_fresh') as admit:
                scheduler.admit_first_in_queue(db)
            self.assertEqual([str(c.args[1]) for c in admit.call_args_list],[str(versions[0])])
            db.rollback()

    def test_a_failed_admission_does_not_stop_scheduling(self):
        first,w1,_,_=self.fixture();second,w2,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(w1,w2))
            self.queue_ages(db,versions,(3,2))
            db.execute("UPDATE interpretation_units SET state='pending' WHERE id=%s",(first,))
            db.execute("INSERT INTO interpretation_runs(version_id,recipe,state,inventory_sha256) SELECT id,'r','active','x' FROM versions WHERE id=ANY(%s::uuid[]) ON CONFLICT(version_id) DO UPDATE SET state='active'",(versions,))
            with patch.object(scheduler,'admit_fresh',side_effect=RuntimeError('boom')):
                scheduler.schedule(db)
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(w2,)).fetchone()['workflow_id'])
            db.rollback()

    def test_only_a_poster_behind_its_crops_is_left_out_of_the_page_count(self):
        from rockingest_engine.interpretation_views import page_status
        first,w1,_,_=self.fixture()
        text='Sub Sector Vivac 1. Bruce Lee, V8. '*10
        crop=[{'start':i,'end':i+1,'box':{'x':.1,'y':.1,'width':.1,'height':.1}} for i in range(4)]
        poster=[{'start':i,'end':i+1,'box':{'x':.1,'y':.1,'width':.1,'height':.1}} for i in range(40)]
        with connect() as db:
            version=db.execute('SELECT version_id FROM units WHERE id=%s',(w1,)).fetchone()['version_id']
            db.execute('UPDATE pages SET text=%s,geometry=%s WHERE version_id=%s',
                       (text,Jsonb({'layers':[{'text':text,'spans':crop}]}),version))
            ids={}
            for number,name,spans in ((2,'crop',crop),(3,'crop2',crop),(4,'poster',poster)):
                unit=add_unit(db,version,'page',name,{});sha=blobs.put(name.encode());ids[name]=uid()
                db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,geometry)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",(ids[name],version,unit,number,name,text,sha,sha,
                    Jsonb({'layers':[{'text':text,'spans':spans}]})))
            counted={str(row['id']) for row in page_status(db,version)}
            self.assertEqual(len(counted),3)
            self.assertNotIn(ids['poster'],counted)
            # Crops without a unit are unfinished work, not skipped pages.
            self.assertIn(ids['crop'],counted)
            db.rollback()

    def isolated_roots(self,db,works):
        versions=[db.execute('SELECT version_id FROM units WHERE id=%s',(w,)).fetchone()['version_id'] for w in works]
        db.execute('UPDATE versions SET current=false WHERE NOT(id=ANY(%s::uuid[]))',(versions,))
        db.execute('UPDATE settings SET paused=false WHERE id=1')
        # Other suites call attempt_unit directly and leave DBOS rows ENQUEUED.
        db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE status IN ('ENQUEUED','PENDING')")
        return versions

    def learning_unit(self,db,version,root):
        unit=add_unit(db,version,'parser_observe',uid(),{'observationId':uid(),'rootId':root,'lane':'parser_improvement'})
        key='parser-observation:'+str(unit)
        db.execute('UPDATE units SET workflow_id=%s WHERE id=%s',(key,unit))
        workflows.enqueue(db,'unit',key,[str(unit),0],queue='inference')
        return unit

    def test_parser_learning_cannot_pre_queue_past_waiting_interpretation(self):
        first,w1,_,_=self.fixture();second,w2,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(w1,w2))
            self.learning_unit(db,versions[0],first)
            # Production 2026-10-24: a second learning unit queued behind the
            # first took each freed slot; Baia's reviews waited behind it.
            self.assertFalse(lanes.parser_may_start(db))
            scheduler.schedule(db)
            queued={str(r['id']) for r in db.execute('SELECT id FROM units WHERE id=ANY(%s::uuid[]) AND workflow_id IS NOT NULL',
                                                     ([w1,w2],)).fetchall()}
            self.assertEqual(queued,{w2},'The free slot goes to interpretation of a root not in flight')
            self.assertFalse(lanes.parser_may_start(db))
            db.rollback()

    def test_waiting_parser_learning_keeps_one_slot_from_interpretation(self):
        first,w1,_,_=self.fixture();second,w2,_,_=self.fixture()
        with connect() as db:
            self.isolated_roots(db,(w1,w2))
            with patch.object(lanes,'parser_due',return_value=True):
                scheduler.schedule(db);scheduler.schedule(db)
            queued=db.execute('SELECT count(*) n FROM units WHERE id=ANY(%s::uuid[]) AND workflow_id IS NOT NULL',([w1,w2],)).fetchone()['n']
            self.assertEqual(queued,1)
            self.assertTrue(lanes.parser_may_start(db),'The kept slot is usable by the learning lane')
            db.rollback()

    def test_parser_learning_uses_both_slots_when_interpretation_is_idle(self):
        first,w1,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(w1,))
            self.assertFalse(lanes.parser_due(db))
            db.execute('UPDATE settings SET parser_improvement_enabled=true,parser_visual_enabled=true WHERE id=1')
            self.assertIsInstance(lanes.parser_due(db),bool)
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(w1,))
            self.learning_unit(db,versions[0],first)
            self.assertFalse(lanes.interpretation_waiting(db))
            self.assertTrue(lanes.parser_may_start(db))
            self.learning_unit(db,versions[0],first)
            self.assertFalse(lanes.parser_may_start(db))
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

    def test_unchanged_active_source_is_prepared_again_only_on_change_or_when_due(self):
        identifier,work,_,_=self.fixture()
        with connect() as db:
            version=db.execute('SELECT version_id FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['version_id']
            prepared=[]
            def prepare(db,version_id):
                if version_id==version:prepared.append(version_id)
            workflows._active_checked.pop(version,None)
            with patch.object(workflows,'schedule_next',side_effect=prepare):
                workflows.maintain_interpretations(db)
                workflows.maintain_interpretations(db)
                self.assertEqual(len(prepared),1,'an unchanged active source waits for its next due check')
                db.execute("UPDATE units SET last_execution_error='processing_error' WHERE id=%s",(work,));db.commit()
                workflows.maintain_interpretations(db)
                self.assertEqual(len(prepared),2,'a failed unit prepares its source on the next pass')
                due=workflows.time.monotonic()+workflows.ACTIVE_RECHECK_SECONDS+1
                with patch.object(workflows.time,'monotonic',return_value=due):
                    workflows.maintain_interpretations(db)
                self.assertEqual(len(prepared),3,'the safety-net check still runs once due')

    def test_capacity_wait_retry_does_not_prepare_an_unchanged_source_again(self):
        from rockingest_engine import db as engine_db
        identifier,work,_,_=self.fixture()
        with connect() as db:
            version=db.execute('SELECT version_id FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['version_id']
            engine_db._prepared.pop(str(version),None)
            # completion() runs on every full preparation (prepare() only once the document is complete).
            with patch.object(engine,'enabled',return_value=True),patch.object(engine,'completion',return_value=False) as prepare:
                engine_db.schedule_next(db,version);db.commit()
                self.assertEqual(prepare.call_count,1)
                # What a provider-capacity wait writes: retry bookkeeping only.
                db.execute("""UPDATE units SET attempt=attempt+1,workflow_id='retry:test',error_code='inference_account_wait',
                    retry_at=now()+interval '30 seconds' WHERE id=%s""",(work,));db.commit()
                engine_db.schedule_next(db,version);db.commit()
                self.assertEqual(prepare.call_count,1,'waiting for a provider changes no work')
                db.execute("UPDATE units SET last_execution_error='processing_error' WHERE id=%s",(work,));db.commit()
                engine_db.schedule_next(db,version);db.commit()
                self.assertEqual(prepare.call_count,2,'a real failure is prepared for at once')
                due=engine_db.time.monotonic()+engine_db.PREPARE_RECHECK_SECONDS+1
                with patch.object(engine_db.time,'monotonic',return_value=due):
                    engine_db.schedule_next(db,version);db.commit()
                self.assertEqual(prepare.call_count,3,'the safety-net preparation still runs once due')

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

    def publish_identity_variant(self,identifier,packet,graph,local_definition):
        with connect() as db:
            original=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            key=db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND subject_kind='boulder' AND field='name' AND NOT superseded LIMIT 1",(original['version_id'],)).fetchone()['subject_key']
            candidate=copy.deepcopy(graph);candidate['entities'][0].update(name='Boulder C — another source spelling',existingKey=key)
            other=copy.deepcopy(packet);other['definitionPolicy']=k.DEFINITION_POLICY
            other['anchors'].append({**other['anchors'][0],'id':'t2','text':'Boulder C — another source spelling\n3. Alicate de Crimpar — 6c+'})
            other['targets']=['t2'];other['sourceKey']='other-source-reading'
            ref='t2' if local_definition else 't1'
            for item in candidate['entities']:item.update(evidence=[ref],definitionEvidence=[ref])
            for item in candidate['claims']:item['evidence']=[ref]
            candidate['coverage']=[{'anchorId':'t2','classification':'represented' if local_definition else 'non_factual',
                'claimIds':['grade3'] if local_definition else [],'featureIds':[],
                'reason':'This source reading is independent of the other page.'}]
            other_id=uid()
            db.execute("INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal) VALUES(%s,%s,%s,%s,%s,2)",
                (other_id,original['version_id'],other['sourceKey'],blobs.put(canonical(other)),Jsonb(original['page_ids'])))
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(other_id,)).fetchone()
            work=engine.work(db,row,'understand',other)
        self.execute(work,candidate);review=self.next_work(other_id);self.execute(str(review['id']),self.accepted(review))
        return key,other_id

    def test_context_reference_does_not_overwrite_the_defining_identity(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        key,other=self.publish_identity_variant(identifier,packet,graph,False)
        with connect() as db:
            self.assertEqual(db.execute('SELECT name FROM entities WHERE key=%s',(key,)).fetchone()['name'],'Boulder C')
            self.assertFalse(db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='interpretation.identity_corrected'",(other,)).fetchone())

    def test_later_local_alias_preserves_its_fact_without_flipping_the_shared_index(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        key,other=self.publish_identity_variant(identifier,packet,graph,True)
        with connect() as db:
            self.assertEqual(db.execute('SELECT name FROM entities WHERE key=%s',(key,)).fetchone()['name'],'Boulder C')
            self.assertTrue(db.execute("SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND f.field='name' AND f.value=%s",(other,Jsonb('Boulder C — another source spelling'))).fetchone())
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            correction=engine.work(db,row,'understand',packet,cycle='owner-correction')
        corrected=copy.deepcopy(graph);corrected['entities'][0]['name']='BOULDER C'
        self.execute(correction,corrected);review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            self.assertEqual(db.execute('SELECT name FROM entities WHERE key=%s',(key,)).fetchone()['name'],'BOULDER C')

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


class CatalogueUpkeepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):database_fixtures.PersistenceTests.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls):database_fixtures.PersistenceTests.tearDownClass.__func__(cls)
    fixture=fixtures.InterpretationPersistenceTests.fixture
    setUp=fixtures.InterpretationPersistenceTests.setUp
    tearDown=fixtures.InterpretationPersistenceTests.tearDown

    def flushed(self,db):
        # Write counters reach pg_stat_user_tables when a session goes idle; force it for the test.
        db.commit();db.execute('SELECT pg_stat_force_next_flush()');db.commit()

    def test_catalogue_upkeep_runs_again_only_on_change_or_when_due(self):
        identifier,work,_,_=self.fixture()
        ran=[];clock=[1000.0]
        def step(db):ran.append(1)
        def later(seconds):clock[0]+=seconds
        with patch('rockingest_engine.place_positions.schedule',side_effect=step),\
                patch('rockingest_engine.auto_publish.maintain'),patch('rockingest_engine.source_guides.maintain'),\
                patch('rockingest_engine.book_reading.maintain'),\
                patch.object(workflows.time,'monotonic',side_effect=lambda:clock[0]):
            with connect() as db:
                workflows._catalogue_checked=None
                self.assertTrue(workflows.catalogue_upkeep(db))
                self.flushed(db);later(61)
                workflows.catalogue_upkeep(db)
                self.flushed(db);later(61)
                runs=len(ran)
                self.assertFalse(workflows.catalogue_upkeep(db),'nothing changed: upkeep rests')
                # Retry bookkeeping is not a change upkeep reads.
                db.execute("""UPDATE units SET attempt=attempt+1,workflow_id='retry:test',error_code='inference_account_wait',
                    retry_at=now()+interval '30 seconds' WHERE id=%s""",(work,))
                self.flushed(db);later(61)
                self.assertFalse(workflows.catalogue_upkeep(db),'a provider wait does not wake upkeep')
                # The token change log (migration_069) mirrors that write, and its prune deletes rows: neither is a change
                # upkeep reads (version_token_changes is churn).
                self.assertIn('version_token_changes',workflows.CATALOGUE_CHURN_TABLES)
                if db.execute("SELECT to_regclass('version_token_changes') AS t").fetchone()['t']:
                    db.execute("UPDATE version_token_changes SET logged_at=now()-interval '3 hours'")
                    from rockingest_engine import token_changes
                    token_changes._pruned['at']=None
                    token_changes.prune(db)
                    self.flushed(db);later(61)
                    self.assertFalse(workflows.catalogue_upkeep(db),'pruning the change log does not wake upkeep')
                # A write to a table upkeep reads does, though not twice within the minimum interval.
                db.execute("UPDATE interpretation_units SET state=state WHERE id=%s",(identifier,))
                self.flushed(db);later(61)
                self.assertTrue(workflows.catalogue_upkeep(db),'a change wakes upkeep')
                db.execute("UPDATE interpretation_units SET state=state WHERE id=%s",(identifier,))
                self.flushed(db);later(10)
                self.assertFalse(workflows.catalogue_upkeep(db),'at most once per minimum interval')
                later(workflows.CATALOGUE_MIN_INTERVAL_SECONDS)
                self.assertTrue(workflows.catalogue_upkeep(db),'and then it follows the change')
                self.flushed(db);later(61)
                self.assertFalse(workflows.catalogue_upkeep(db))
                later(workflows.CATALOGUE_RECHECK_SECONDS+1)
                self.assertTrue(workflows.catalogue_upkeep(db),'the safety-net pass still runs once due')
                self.assertEqual(len(ran),runs+3)

    def test_a_finished_source_is_positioned_again_only_on_its_own_change_or_when_due(self):
        from rockingest_engine import place_positions as positions
        identifier,work,_,_=self.fixture()
        with connect() as db:
            version=db.execute('SELECT version_id FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['version_id']
            db.execute("UPDATE interpretation_runs SET state='complete' WHERE version_id=%s",(version,));db.commit()
            ran=[]
            def one(db,row,paused):
                if row['id']==version:ran.append(paused)
            positions._positions_checked.pop(str(version),None)
            with patch.object(positions,'_schedule_version',side_effect=one):
                positions.schedule(db);positions.schedule(db)
                self.assertEqual(len(ran),1,'an unchanged finished source rests')
                # Retry bookkeeping on its units is not a change, but a ready calibration retry is still sent.
                db.execute("UPDATE units SET attempt=attempt+1,error_code='inference_account_wait' WHERE id=%s",(work,))
                with patch.object(positions,'dispatch_ready_calibrations') as dispatch:
                    positions.schedule(db)
                self.assertEqual(len(ran),1)
                self.assertIn(version,[call.args[1] for call in dispatch.call_args_list])
                # Something of its own changing is.
                db.rollback();before=positions._token_writes(db)
                db.execute("INSERT INTO source_subject_identities(id,source_id) SELECT %s,source_id FROM versions WHERE id=%s",(uid(),version))
                db.commit()
                # The token is read again once Postgres has published the write (within a second or so of the commit).
                for _ in range(80):
                    db.rollback()  # Statistics are a snapshot per transaction: each look starts a fresh one.
                    if positions._token_writes(db)!=before:
                        break
                    positions.time.sleep(.25)
                db.rollback()
                positions.schedule(db)
                self.assertEqual(len(ran),2,'its own change wakes it')
                db.execute("UPDATE settings SET paused=true WHERE id=1")
                positions.schedule(db)
                self.assertEqual(ran[-1],True,'a pause is a change')
                db.execute("UPDATE settings SET paused=false WHERE id=1")
                positions.schedule(db);count=len(ran)
                # 19f: each version's safety net falls due at POSITIONS_RECHECK_SECONDS plus its own offset (< RECHECK_SPREAD_SECONDS),
                # at most RECHECKS_PER_PASS of them per pass: a source is positioned again at the latest ~45 min after its last pass.
                due=positions.time.monotonic()+positions.POSITIONS_RECHECK_SECONDS+positions.RECHECK_SPREAD_SECONDS+1
                with patch.object(positions.time,'monotonic',return_value=due):
                    positions.schedule(db)
                self.assertEqual(len(ran),count+1,'the safety-net pass still runs once due')
                self.assertLessEqual(len(ran)-count,positions.RECHECKS_PER_PASS,'within the per-pass cap')
                # A person's corrected point in the owner is outside the token: it is read again within
                # HUMAN_RECHECK_SECONDS and a change derives the source long before the safety net.
                from rockingest_engine import human_positions
                soon=due+positions.HUMAN_RECHECK_SECONDS+1
                with patch.object(positions.time,'monotonic',return_value=soon),\
                        patch.object(human_positions,'corrected',return_value={'subject':{'point':(-9.4,38.8)}}):
                    positions.schedule(db)
                self.assertEqual(len(ran),count+2,'a person moving a boulder wakes it')
                with patch.object(positions.time,'monotonic',return_value=soon+1),\
                        patch.object(human_positions,'corrected',return_value={'subject':{'point':(-9.4,38.8)}}):
                    positions.schedule(db)
                self.assertEqual(len(ran),count+2,'and an unchanged correction does not')
            def fail(db,row,paused):
                if row['id']==version:raise RuntimeError('this source only')
            positions._positions_checked.pop(str(version),None)
            with patch.object(positions,'_schedule_version',side_effect=fail):
                positions.schedule(db)
            self.assertNotIn(str(version),positions._positions_checked,'a failed source is tried on the next pass')
            db.rollback()

    def test_a_failed_upkeep_step_is_tried_on_the_next_pass(self):
        with connect() as db:
            workflows._catalogue_checked=None
            clock=[1000.0]
            with patch('rockingest_engine.place_positions.schedule',side_effect=RuntimeError('statement timeout')),\
                    patch('rockingest_engine.auto_publish.maintain'),patch('rockingest_engine.source_guides.maintain'),\
                    patch('rockingest_engine.book_reading.maintain'),\
                    patch.object(workflows.time,'monotonic',side_effect=lambda:clock[0]):
                self.assertTrue(workflows.catalogue_upkeep(db))
                clock[0]+=workflows.CATALOGUE_MIN_INTERVAL_SECONDS
                self.assertTrue(workflows.catalogue_upkeep(db),'a failed pass runs again once the interval passed')


class SessionPoolTests(unittest.TestCase):
    def test_a_returned_session_is_reset_before_reuse(self):
        from rockingest_engine import db as engine_db
        with connect() as first:
            first.autocommit=True
            pid=first.execute('SELECT pg_backend_pid() AS pid').fetchone()['pid']
            first.execute("SELECT pg_advisory_lock(hashtextextended('pool-reset-test',0))")
        with connect() as second:
            self.assertEqual(second.execute('SELECT pg_backend_pid() AS pid').fetchone()['pid'],pid,'the session is reused')
            self.assertFalse(second.autocommit,'autocommit is restored')
            self.assertFalse(second.execute("""SELECT count(*)>0 AS held FROM pg_locks
                WHERE locktype='advisory' AND pid=pg_backend_pid()""").fetchone()['held'],'session locks are released')
        with self.assertRaises(RuntimeError):
            with connect() as failing:
                failing.execute("UPDATE settings SET paused=paused WHERE id=1")
                raise RuntimeError('rolled back')
        with connect() as third:
            self.assertEqual(third.info.transaction_status,engine_db.psycopg.pq.TransactionStatus.IDLE)

    def test_direct_use_is_an_ordinary_session(self):
        db=connect()
        db.execute("SELECT set_config('application_name','direct-use',false)")
        with db as entered:
            self.assertEqual(entered.execute('SHOW application_name').fetchone()['application_name'],'direct-use')
        self.assertTrue(entered.closed,'a directly used session is closed, never pooled')


class WaitCadenceTests(unittest.TestCase):
    def test_host_capacity_waits_are_not_polled_every_few_seconds(self):
        self.assertEqual(admission.Deferred('inference_cpu_capacity').retry_after,admission.HOST_CAPACITY_RETRY_SECONDS)
        self.assertEqual(admission.Deferred('host_io_emergency').retry_after,admission.HOST_CAPACITY_RETRY_SECONDS)
        self.assertEqual(admission.Deferred('host_maintenance').retry_after,5,'other deferrals stay short')
