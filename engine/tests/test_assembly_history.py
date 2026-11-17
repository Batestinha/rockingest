"""Long synthetic review histories in the isolated producer database."""
import unittest

from rockingest_engine import climb_assembly as assembly
from rockingest_engine.db import connect
import test_climb_delivery as delivery_tests


class AssemblyHistoryTests(unittest.TestCase):
    fixture = delivery_tests.ClimbDeliveryTests.fixture
    add_fact = delivery_tests.ClimbDeliveryTests.add_fact

    @classmethod
    def setUpClass(cls): delivery_tests.ClimbDeliveryTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls): delivery_tests.ClimbDeliveryTests.tearDownClass.__func__(cls)

    def test_subject_scope_does_not_decode_unrelated_source_history(self):
        f = self.fixture(); other = self.fixture()
        with connect() as db:
            before = assembly.approved_rows(db, f['version'], [f['subject']])
            # A retained document has large quoted evidence. The output strips
            # quotations, but an unscoped JSON predicate still detoasts them.
            # The counter below detects unrelated reads without depending on
            # a slow host or writing large evidence into the test database.
            db.execute('''INSERT INTO source_fact_revisions
                (id,fact_id,observation_id,revision,previous_revision_id,payload,sha256)
                SELECT md5('unrelated'||r.id::text||n)::uuid,r.fact_id,r.observation_id,n+1,r.id,
                  jsonb_set(r.payload,'{citation,sourceText}',to_jsonb(repeat('synthetic evidence ',4000))),
                  repeat(md5('unrelated'||r.id::text||n),2)
                FROM source_fact_revisions r CROSS JOIN generate_series(1,1000) n WHERE r.id=%s''',
                (other['fact']['delivery_revision_id'],))
            db.execute('ANALYZE source_fact_revisions')
            db.execute('ANALYZE facts')
            # Prefer the hash plan that production chose, without needing its
            # entire database. Scope must still bound physical revision reads.
            db.execute('SET LOCAL enable_nestloop=off')
            db.execute('SET LOCAL jit=off')
            reads = lambda: db.execute("""SELECT seq_tup_read+idx_tup_fetch n
                FROM pg_stat_xact_user_tables WHERE relname='source_fact_revisions'""").fetchone()['n']
            start = reads()
            db.execute("SET LOCAL statement_timeout='2s'")
            self.assertEqual(assembly.approved_rows(db, f['version'], [f['subject']]), before)
            self.assertLessEqual(reads()-start, len(before)*4,
                                 'A scoped climb must not scan unrelated revision history')
            db.rollback()

    def test_long_history_still_selects_current_approval_within_the_query_budget(self):
        f = self.fixture()
        with connect() as db:
            row = next(r for r in assembly.approved_rows(db, f['version'])
                       if r['payload']['sourceSubjectId'] == f['subject'] and r['payload']['field'] == 'name')
            # Ten thousand revisions and approvals for one fact reproduce the
            # production planner's 100 million candidate-pair cross product.
            # All data and identities below are isolated synthetic fixtures.
            db.execute('''INSERT INTO source_fact_revisions
                (id,fact_id,observation_id,revision,previous_revision_id,payload,sha256)
                SELECT md5(r.id::text||n)::uuid,r.fact_id,r.observation_id,n+1,
                  CASE WHEN n=1 THEN r.id ELSE md5(r.id::text||(n-1))::uuid END,
                  r.payload,repeat(md5(r.id::text||n),2)
                FROM source_fact_revisions r CROSS JOIN generate_series(1,10000) n WHERE r.id=%s''',
                (row['revision_id'],))
            db.execute('''INSERT INTO decision_requests
                (id,source_id,actor_id,input_sha256,input,payload_sha256,authorization_id,state)
                SELECT md5(q.id::text||n)::uuid,q.source_id,q.actor_id,q.input_sha256,
                  q.input,q.payload_sha256,q.authorization_id,'committed'
                FROM decision_requests q CROSS JOIN generate_series(1,10000) n WHERE q.id=%s''',
                (row['request_id'],))
            db.execute('''INSERT INTO decisions
                (id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                SELECT md5(d.id::text||n)::uuid,md5(d.request_id::text||n)::uuid,d.fact_id,d.actor_id,
                  'approved',repeat(md5(%s::text||n),2),d.evidence_sha256,d.value
                FROM decisions d CROSS JOIN generate_series(1,10000) n WHERE d.id=%s''',
                (row['revision_id'], row['decision_id']))
            # Most facts have a short history. This skew is what makes the
            # live planner choose a tiny nested loop for the long-history fact.
            db.execute('''INSERT INTO facts
                (id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
                 field,value,citation,fact_sha256,evidence_sha256,ready)
                SELECT md5('short'||f.id::text||n)::uuid,f.version_id,f.page_id,f.unit_id,
                  f.subject_key,f.subject_kind,f.subject_name,'short-history-'||n,
                  f.value,f.citation,repeat(md5('short'||f.id::text||n),2),f.evidence_sha256,true
                FROM facts f CROSS JOIN generate_series(1,5000) n WHERE f.id=%s''',
                (f['fact']['id'],))
            db.execute('''INSERT INTO source_fact_revisions
                (id,fact_id,observation_id,revision,previous_revision_id,payload,sha256)
                SELECT md5('short'||r.id::text||n)::uuid,md5('short'||r.fact_id::text||n)::uuid,
                  r.observation_id,1,NULL,r.payload,r.sha256
                FROM source_fact_revisions r CROSS JOIN generate_series(1,5000) n WHERE r.id=%s''',
                (row['revision_id'],))
            db.execute('''INSERT INTO decisions
                (id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                SELECT md5('short'||d.id::text||n)::uuid,d.request_id,md5('short'||d.fact_id::text||n)::uuid,
                  d.actor_id,d.decision,d.fact_sha256,d.evidence_sha256,d.value
                FROM decisions d CROSS JOIN generate_series(1,5000) n WHERE d.id=%s''',
                (row['decision_id'],))
            for table in ('source_fact_revisions', 'decisions', 'decision_requests', 'facts'):
                db.execute('ANALYZE '+table)
            db.execute("SET LOCAL statement_timeout='4s'")
            current = assembly.approved_rows(db, f['version'])
            winner = next(r for r in current if r['payload']['sourceSubjectId'] == f['subject']
                          and r['payload']['field'] == 'name')
            expected = db.execute('SELECT md5(%s::text||10000)::uuid revision_id,md5(%s::text||10000)::uuid request_id',
                                  (row['revision_id'], row['request_id'])).fetchone()
            self.assertEqual(winner['revision_id'], expected['revision_id'])
            self.assertEqual(winner['request_id'], expected['request_id'])
            self.assertEqual(winner['authorization_id'], row['authorization_id'])
            self.assertEqual(len(current), len({r['payload']['observationId'] for r in current}))
            db.rollback()


if __name__ == '__main__': unittest.main()
