"""A retired reviewer's approvals are history; the source's automatic review decides again. Isolated PostgreSQL only."""
import unittest

from psycopg.types.json import Jsonb

from rockingest_engine import auto_publish, climb_assembly as assembly, retired_reviewers
from rockingest_engine.climb_readiness import settled_subjects
from rockingest_engine.db import connect, uid
from rockingest_engine.place_positions import deliver
import test_climb_delivery as delivery_tests
from test_reviewed_delivery import ACTOR


class RetiredReviewerTests(delivery_tests.ClimbDeliveryTests):
    def test_a_retired_reviewers_approvals_are_replaced_by_the_sources_own_review(self):
        f = self.fixture()
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone()
            db.execute('UPDATE sources SET auto_publish=true WHERE id=%s', (f['source'],))
            before = assembly.approved_rows(db, f['version'], [f['subject']])
            self.assertTrue(before)
            self.assertTrue(all(not r['automatic'] for r in before), 'the fixture is reviewed by a person')
            self.assertIn(f['subject'], settled_subjects(db, f['version'], [f['subject']]))
            # A rejection by the same reviewer keeps its effect.
            rejected = self.add_fact(f, 'description', 'A reading the reviewer rejected')
            decision = db.execute('SELECT * FROM decisions WHERE fact_id=%s', (rejected['id'],)).fetchone()
            db.execute("UPDATE decisions SET decision='rejected' WHERE id=%s", (decision['id'],))
            plan = retired_reviewers.change(db, [ACTOR], 'Synthetic retired machine cohort', {'run': 'synthetic'}, 'synthetic-retire')
            self.assertFalse(plan['applied'])
            self.assertFalse(db.execute('SELECT 1 FROM retired_reviewers WHERE user_id=%s', (ACTOR,)).fetchone(), 'read-only by default')
            retired_reviewers.change(db, [ACTOR], 'Synthetic retired machine cohort', {'run': 'synthetic'}, 'synthetic-retire', apply=True)
            self.assertEqual(assembly.approved_rows(db, f['version'], [f['subject']]), [], 'no longer current approvals')
            self.assertNotIn(f['subject'], settled_subjects(db, f['version'], [f['subject']]))
            clean = auto_publish.clean_facts(db, f['version'], subjects=[f['subject']])
            ids = {str(x['id']) for x in clean}
            self.assertTrue(ids, 'the source review may decide again')
            self.assertNotIn(str(rejected['id']), ids)
            request = deliver(db, version, clean, auto_publish.REASON)
            after = assembly.approved_rows(db, f['version'], [f['subject']])
            self.assertTrue(after)
            self.assertTrue(all(r['automatic'] and str(r['request_id']) == request for r in after))
            # The human decisions are retained unchanged and no human approval was created.
            self.assertTrue(db.execute("SELECT 1 FROM decisions WHERE actor_id=%s AND decision='approved'", (ACTOR,)).fetchone())
            self.assertEqual(db.execute("SELECT input->>'system' s FROM decision_requests WHERE id=%s", (request,)).fetchone()['s'],
                             auto_publish.REASON)
            db.rollback()


def load_tests(loader, tests, pattern):
    """Only this module's own test; the inherited delivery suite runs in its module."""
    suite = unittest.TestSuite()
    suite.addTest(RetiredReviewerTests('test_a_retired_reviewers_approvals_are_replaced_by_the_sources_own_review'))
    return suite
