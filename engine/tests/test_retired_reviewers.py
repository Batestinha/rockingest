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


class SettledReadingReviewTests(delivery_tests.ClimbDeliveryTests):
    def unreviewed(self, db, f, field, value, *, ready=True, uncertain=False):
        from rockingest_engine import fact_revisions
        from rockingest_engine.db import digest
        citation = {'sourceDocumentId': f['version'], 'pageId': f['page'], 'pageNumber': 1, 'sourceText': 'Synthetic named climb',
                    'imageUrl': None, 'locator': {}, 'evidenceSha256': f['sha']}
        fact_id = uid()
        db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
            fact_sha256,evidence_sha256,ready,uncertain,recipe) VALUES(%s,%s,%s,%s,%s,'problem','Synthetic climb',%s,%s,%s,%s,%s,%s,%s,'synthetic')""",
            (fact_id, f['version'], f['page'], f['unit'], f['subject'], field, Jsonb(value), Jsonb(citation), digest(fact_id), f['sha'], ready, uncertain))
        observation = fact_revisions.observation_id(db, f['source'], f['subject'], field + ':' + fact_id)
        fact_revisions.materialize(db, db.execute('SELECT * FROM facts WHERE id=%s', (fact_id,)).fetchone(),
                                   subject_id=f['subject'], observation=observation)
        return fact_id

    def test_a_verified_inventory_match_is_not_held_by_pending_native_review(self):
        from rockingest_engine.db import add_unit
        f = self.fixture()
        with connect() as db:
            # A climb field: other flagged details of a subject stay in review by the existing rule.
            clear = self.unreviewed(db, f, 'topo_feature', {'kind': 'route_line', 'label': '1'})
            doubtful = self.unreviewed(db, f, 'history', 'A doubtful reading', uncertain=True)
            self.unreviewed(db, f, 'source_name', 'Still being read', ready=False)  # holds the subject
            ids = lambda: {str(x['id']) for x in auto_publish.clean_facts(db, f['version'], subjects=[f['subject']])}
            self.assertNotIn(clear, ids(), 'pending native work holds the subject')
            read = add_unit(db, f['version'], 'climb_inventory_read', 'synthetic-read', {'sectorSubjectId': uid()})
            check = add_unit(db, f['version'], 'climb_inventory_verify', 'synthetic-check', {'sectorSubjectId': uid()})
            structure = {'verificationId': str(check), 'readings': {f['subject']: {'disposition': 'SAME_CLIMB', 'climbId': 'c1', 'facts': 'MATCH'}}}
            db.execute("""INSERT INTO climb_inventories(version_id,sector_subject_id,policy,input_sha256,read_unit_id,verify_unit_id,
                inventory,inventory_sha256,structure) VALUES(%s,%s,'climb-inventory-v1','x',%s,%s,'{}','x',%s)""",
                (f['version'], uid(), read, check, Jsonb(structure)))
            settled = ids()
            self.assertIn(clear, settled, 'the verified inventory answered its identity question')
            self.assertNotIn(doubtful, settled, 'a doubtful reading still needs review')
            db.rollback()


def load_tests(loader, tests, pattern):
    """Only this module's own test; the inherited delivery suite runs in its module."""
    suite = unittest.TestSuite()
    suite.addTest(RetiredReviewerTests('test_a_retired_reviewers_approvals_are_replaced_by_the_sources_own_review'))
    suite.addTest(SettledReadingReviewTests('test_a_verified_inventory_match_is_not_held_by_pending_native_review'))
    return suite
