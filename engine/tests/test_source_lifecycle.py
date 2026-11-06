"""Review milestones must survive delivery failures and scoped refinements."""
import unittest

from rockingest_engine import views
from rockingest_engine.db import connect, uid, add_unit
from test_engine import ACTOR
import test_engine as fixtures
import test_reviewed_delivery as reviewed


class SourceLifecycleTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    fixture = reviewed.RevisionTests.fixture

    def test_finished_source_stays_reviewable_during_delivery_and_scoped_recheck(self):
        fixture = self.fixture()
        with connect() as db:
            db.execute('UPDATE versions SET complete_at=now() WHERE id=%s', (fixture['version'],))
            original = db.execute('SELECT review_ready_at FROM versions WHERE id=%s', (fixture['version'],)).fetchone()['review_ready_at']
            self.assertIsNotNone(original)
            # Existing recheck schedulers clear complete_at; even an attempted
            # readiness clear cannot undo the retained initial milestone.
            db.execute('UPDATE versions SET complete_at=NULL,review_ready_at=NULL WHERE id=%s', (fixture['version'],))
            for kind, stage in [('map_calibration','access_reading'),('map_calibration','reread'),('topo_repair',''),('verify','')]:
                add_unit(db, fixture['version'], kind, uid(), {'stage':stage,'pageId':fixture['page']})
            request = uid()
            db.execute("""INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input,state)
                VALUES(%s,%s,%s,%s,'{}','committed')""", (request,fixture['source'],ACTOR,'a'*64))
            db.execute("""INSERT INTO deliveries(id,version_id,payload,payload_sha256,authorization_id,state,error_code)
                VALUES(%s,%s,'{}',%s,%s,'pending','delivery_service_unavailable')""",
                (request,fixture['version'],'a'*64,uid()))
            source = db.execute('SELECT * FROM sources WHERE id=%s',(fixture['source'],)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s',(fixture['version'],)).fetchone()
            row = views.source_row(db,source,version,lifecycle=True)
            self.assertFalse(row['processing'])
            self.assertTrue(row['progress']['automatedComplete'])
            self.assertEqual(row['progress']['reviewReadyAt'],original.isoformat())
            follow = row['progress']['followUp']
            self.assertEqual(follow['delivery'],{'pending':1,'failed':1,'errors':[{'code':'delivery_service_unavailable','count':1}]})
            self.assertEqual({r['kind'] for r in follow['work']},{'map','access','topo','recheck'})
            self.assertTrue(all(r['pages']==1 for r in follow['work']))
            # Already-loaded strict clients did not opt into new fields.
            legacy = views.source_row(db,source,version)
            self.assertNotIn('followUp',legacy['progress'])
            # A genuinely new source/version does not inherit readiness.
            next_version = uid()
            db.execute('INSERT INTO versions(id,source_id,number,current) VALUES(%s,%s,2,false)',(next_version,fixture['source']))
            new = db.execute('SELECT * FROM versions WHERE id=%s',(next_version,)).fetchone()
            self.assertIsNone(new['review_ready_at'])
            self.assertTrue(views.source_row(db,source,new,lifecycle=True)['processing'])
