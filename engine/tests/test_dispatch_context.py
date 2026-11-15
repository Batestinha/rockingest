"""Synthetic queue/input ownership fixtures; no production agent responses."""
import json
import unittest
from unittest.mock import patch

import test_engine as fixtures
import test_interpretation_v2 as interpretations
from rockingest_engine import blobs,interpretation as engine,interpretation_schedule as scheduler,workflows
from rockingest_engine.db import connect,uid


class DispatchContextTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.PersistenceTests.tearDownClass.__func__(cls))
    fixture=interpretations.InterpretationPersistenceTests.fixture

    def setUp(self):
        with connect() as db:
            db.execute('UPDATE sources SET retired_at=now()')
            db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE status IN ('ENQUEUED','PENDING')")
            db.execute("INSERT INTO settings(id,configuration,paused) VALUES(1,'{}',true) ON CONFLICT(id) DO UPDATE SET paused=true,interpretation_recipe=NULL")

    def pending(self):
        identifier,work,packet,graph=self.fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
        return identifier,row,packet,graph

    def test_only_selected_inputs_are_refreshed_once_before_dispatch(self):
        cases=[self.pending() for _ in range(3)];calls=[]
        def refreshed(db,row,packet,identity_scope=None,evidence_scope=None):
            calls.append(str(row['id']))
            return {**packet,'dispatchFixtureGeneration':'new source context'}
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            with patch.object(engine,'handoff_context',side_effect=refreshed),patch.object(scheduler,'admission_reason',return_value=None):
                scheduler.schedule(db)
            self.assertEqual(len(calls),2);self.assertEqual(len(set(calls)),2)
            for identifier,original,packet,graph in cases:
                old=db.execute('SELECT * FROM units WHERE id=%s',(original['id'],)).fetchone()
                self.assertEqual(old['input'],original['input'])
                if identifier in calls:
                    self.assertFalse(old['receipt']['acceptedCoverage'])
                    new=db.execute('SELECT * FROM units WHERE id=%s',(old['receipt']['replacedByIdentityHandoff'],)).fetchone()
                    self.assertIsNotNone(new['workflow_id'])
                    self.assertEqual(json.loads(blobs.read(new['input']['evidenceBlob']))['dispatchFixtureGeneration'],'new source context')
                    self.assertNotIn('_prepared_handoff',new['input'])
                    self.assertIsNone(db.execute('SELECT revision_id FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['revision_id'])
                else:
                    self.assertEqual(old,original)
            self.assertEqual(db.execute('''SELECT count(*) n FROM agent_attempts a JOIN units u ON u.id=a.unit_id
                WHERE u.version_id=ANY(%s::uuid[])''',([case[1]['version_id'] for case in cases],)).fetchone()['n'],0)

    def test_locked_source_yields_to_other_sources_without_refreshing_its_input(self):
        cases=[self.pending() for _ in range(3)];blocked=cases[0]
        with connect() as held:
            held.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE',(blocked[1]['version_id'],))
            with connect() as db:
                db.execute('UPDATE settings SET paused=false WHERE id=1')
                with patch.object(engine,'handoff_context',side_effect=lambda db,row,packet,identity_scope=None,evidence_scope=None:packet) as refresh,patch.object(scheduler,'admission_reason',return_value=None):
                    scheduler.schedule(db)
                self.assertEqual(refresh.call_count,2)
                self.assertNotIn(blocked[0],[str(c.args[1]['id']) for c in refresh.call_args_list])
                self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(blocked[1]['id'],)).fetchone(),blocked[1])
                for identifier,original,packet,graph in cases[1:]:
                    self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(original['id'],)).fetchone()['workflow_id'])

    def test_inference_completion_leaves_source_preparation_to_durable_control(self):
        identifier,unit,packet,graph=self.pending()
        with patch('rockingest_engine.provider.invoke',return_value={'output':graph,'provider':{'attemptId':uid()}}):
            result=engine.perform(unit,{'configuration':{}})
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(unit['version_id'],)).fetchone()
            source=db.execute('SELECT * FROM sources WHERE id=%s',(version['source_id'],)).fetchone()
            with patch.object(engine,'admit_fresh',side_effect=AssertionError('Inference completion must release its slot')),patch.object(scheduler,'schedule',side_effect=AssertionError('Dispatch belongs to source control')):
                workflows.commit_result(db,unit,source,version,result)
            saved=db.execute('SELECT * FROM units WHERE id=%s',(unit['id'],)).fetchone()
            self.assertIsNotNone(saved['receipt']);self.assertIsNotNone(saved['completed_at'])
            advance=db.execute('SELECT status,queue_name FROM dbos.workflow_status WHERE workflow_uuid=%s',
                               ('advance:'+str(unit['id'])+':'+str(unit['attempt']),)).fetchone()
            self.assertEqual(advance['status'],'ENQUEUED');self.assertEqual(advance['queue_name'],'control')
