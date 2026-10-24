from unittest import TestCase
import test_interpretation_v2 as fixtures
from rockingest_engine.db import connect,uid
from rockingest_engine.processing_activity import snapshot
from rockingest_engine.provider_admission import lock_key


class ProcessingActivityTests(TestCase):
    setUpClass=classmethod(lambda cls: fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls: fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.InterpretationPersistenceTests.setUp
    tearDown=fixtures.InterpretationPersistenceTests.tearDown
    fixture=fixtures.InterpretationPersistenceTests.fixture

    def attempt(self,work):
        identifier,account=uid(),uid()
        with connect() as db:
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state) VALUES(%s,%s,0,'topo_extraction',%s,
                'openai','fixture-model',1,'{}',%s,'running')''',(identifier,work,account,'a'*64))
            db.execute('''INSERT INTO provider_admissions(work_id,attempt,task,needs_vision,quality_first,
                route_offset,state,connection_id) VALUES(%s,0,'topo_extraction',true,true,0,'running',%s)''',(work,account))
        return identifier

    def test_only_live_native_leases_appear_and_source_filter_does_not_expose_accounts(self):
        _,work,_,_=self.fixture();_,other,_,_=self.fixture()
        one,two=self.attempt(work),self.attempt(other)
        with connect() as lease:
            lease.execute('SELECT pg_advisory_lock(hashtextextended(%s,0))',(lock_key(work),));lease.commit()
            with connect() as db:
                db.execute('SET TRANSACTION READ ONLY');result=snapshot(db)
                self.assertEqual([r['id'] for r in result['calls']],[one])
                source=result['calls'][0]['sourceId']
                self.assertEqual(snapshot(db,uid())['calls'],[])
                self.assertEqual(snapshot(db,source)['calls'],result['calls'])
                self.assertEqual(set(result['calls'][0]),{'id','provider','model','task','workKind','sourceId','sourceName','startedAt','elapsedSeconds'})
                self.assertTrue(result['paused']) # A drain can still have a live call.
            lease.execute('SELECT pg_advisory_lock(hashtextextended(%s,0))',(lock_key(other),));lease.commit()
            with connect() as db:self.assertEqual({r['id'] for r in snapshot(db)['calls']},{one,two})
            lease.execute('SELECT pg_advisory_unlock_all()');lease.commit()
        with connect() as db:self.assertEqual(snapshot(db)['calls'],[])

    def test_finished_attempt_is_hidden_even_before_admission_releases_its_lease(self):
        _,work,_,_=self.fixture();attempt=self.attempt(work)
        with connect() as lease:
            lease.execute('SELECT pg_advisory_lock(hashtextextended(%s,0))',(lock_key(work),));lease.commit()
            with connect() as db:
                db.execute("UPDATE agent_attempts SET state='succeeded',finished_at=now() WHERE id=%s",(attempt,))
                self.assertEqual(snapshot(db)['calls'],[])
            lease.execute('SELECT pg_advisory_unlock_all()');lease.commit()
