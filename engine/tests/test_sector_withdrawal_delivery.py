"""The whole-guide access statements a sector reading withdraws are delivered with its own facts (Cabo, 2026-11-20)."""
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import access_reading, sector_access as access


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class WithdrawnWholeGuideAccessIsDelivered(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE facts(id uuid PRIMARY KEY,version_id uuid,recipe text,ready boolean,superseded boolean,
            removed boolean,verification_note text,delivery_revision_id uuid,fact_sha256 text);
            CREATE TEMP TABLE decisions(fact_id uuid,fact_sha256 text);''')
        self.version = str(uuid4())

    def fact(self, recipe, *, removed=False, note=None, decided=False):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO facts VALUES(%s,%s,%s,true,false,%s,%s,%s,%s)',
                        (identifier, self.version, recipe, removed, note, str(uuid4()), 'sha-' + identifier))
        if decided:
            self.db.execute('INSERT INTO decisions VALUES(%s,%s)', (identifier, 'sha-' + identifier))
        return identifier

    def test_its_own_facts_and_the_whole_guide_statements_it_withdrew(self):
        own = self.fact(access.RECIPE)
        withdrawn = self.fact(access_reading.RECIPE, removed=True, note=access.GONE)
        self.fact(access_reading.RECIPE, removed=True, note=access_reading.GONE)  # the guide reading's own: its own delivery
        self.fact(access_reading.RECIPE)  # a live whole-guide statement: never delivered by the sector reading
        self.fact(access_reading.RECIPE, removed=True, note=access.GONE, decided=True)  # already decided
        found = {str(r['id']) for r in access.delivery_pending(self.db, {'id': self.version})}
        self.assertEqual(found, {own, withdrawn})


if __name__ == '__main__':
    unittest.main()


class MisfiledWithdrawalsAreFiledAgainUnderTheirOwnSubject(unittest.TestCase):
    """Cabo da Roca, 2026-11-20: every withdrawal a sector reading made of the adopted readings' v1 facts was filed under
    the sector's subject, so the readings' subject-scoped rows kept the approved upsert and the retired access."""
    def test_each_is_materialized_again_under_its_own_subject_and_audited(self):
        from unittest.mock import patch
        seen = []

        class Rows(list):
            def fetchall(self):
                return list(self)

        class Db:
            def execute(self, sql, params=None):
                seen.append((sql, params))
                return Rows([{'id': 'f1', 'subject_key': 'reading-key', 'observation_id': 'o1', 'removed': True,
                              'verification_note': access.GONE}])
        made = []
        with patch('rockingest_engine.place_positions._subject', return_value={'source_subject_id': 'reading-subject'}), \
                patch('rockingest_engine.fact_revisions.materialize', side_effect=lambda db, fact, **k: made.append(k)), \
                patch('rockingest_engine.db.audit') as audit:
            self.assertEqual(access.repair_withdrawals(Db(), {'id': 'v'}), ['f1'])
        self.assertEqual(made[0]['subject_id'], 'reading-subject')
        self.assertTrue(made[0]['successor'])
        self.assertEqual(made[0]['reason'], access.GONE)
        sql, params = seen[0]
        self.assertIn("r.payload->>'sourceSubjectId'<>b.source_subject_id::text", sql, 'only withdrawals filed elsewhere')
        self.assertIn("r.payload->>'operation'='retract'", sql)
        self.assertEqual(params[1], [access_reading.RECIPE, access.RECIPE])
        audit.assert_called_once()

    def test_the_withdrawal_itself_now_uses_the_fact_s_own_subject(self):
        import inspect
        self.assertIn("own = _subject(db, fact['subject_key']) or subject", inspect.getsource(access.apply))


class AWithdrawalWakesTheClimbsStillCitingIt(unittest.TestCase):
    """Cabo, 2026-11-20: 86 climbs reached the withdrawn readings only through the outline's evidence and were never
    woken, so 34 stayed delivered with the retired access."""
    def test_climbs_whose_latest_assembly_cites_an_earlier_revision_are_requested_again(self):
        from unittest.mock import patch
        seen = []

        class Rows(list):
            def fetchall(self):
                return list(self)

        class Db:
            def execute(self, sql, params=None):
                seen.append((sql, params))
                if 'source_fact_revisions' in sql:
                    return Rows([{'id': 'rev-1'}, {'id': 'rev-2'}])
                return Rows([{'climb_id': 'climb-a'}, {'climb_id': 'climb-b'}])
        requested = []
        with patch('rockingest_engine.climb_assembly.request', side_effect=lambda db, version, climb_id=None: requested.append(climb_id)), \
                patch('rockingest_engine.db.audit') as audit:
            woke = access.wake_withdrawn(Db(), {'id': 'v'}, [{'id': 'f1', 'removed': True}])
        self.assertEqual((woke, requested), (['climb-a', 'climb-b'], ['climb-a', 'climb-b']))
        self.assertIn('r.id<>f.delivery_revision_id', seen[0][0], 'only revisions before the withdrawal')
        self.assertIn("cited ?| %s::text[]", seen[1][0])
        self.assertEqual(seen[1][1], ('v', ['rev-1', 'rev-2']))
        audit.assert_called_once()

    def test_nothing_withdrawn_reads_nothing(self):
        class Db:
            def execute(self, sql, params=None):
                raise AssertionError('no read when nothing was withdrawn')
        self.assertEqual(access.wake_withdrawn(Db(), {'id': 'v'}, []), [])


class TheSectorsNewestReadingIsTheOneApplied(unittest.TestCase):
    """Boulder do Abano, 2026-11-20: two open readings, one planned under train 8's context; the one completing last won."""
    class Db:
        def __init__(self, answers):
            self.answers, self.seen = list(answers), []

        def execute(self, sql, params=None):
            self.seen.append((sql, params))
            answer = self.answers.pop(0) if self.answers else None

            class R:
                def fetchone(self):
                    return answer

                def fetchall(self):
                    return answer or []
            return R()

    def test_while_the_newest_planned_reading_is_open_nothing_is_settled(self):
        db = self.Db([{'id': 'new', 'input_key': 'k2', 'input': {}, 'receipt': None}])
        self.assertIsNone(access.settled_reading(db, {'id': 'v'}, 'abano'))
        sql = db.seen[0][0]
        self.assertIn('ORDER BY ordinal DESC', sql, 'the newest planned, not the latest completed')
        self.assertIn("NOT coalesce((receipt->>'superseded')::boolean,false)", sql)

    def test_the_newest_planned_reading_once_done_is_applied(self):
        db = self.Db([{'id': 'new', 'input_key': 'k2', 'input': {}, 'receipt': {'verification': 'not_needed'}}])
        read, confirmed = access.settled_reading(db, {'id': 'v'}, 'abano')
        self.assertEqual((read['id'], confirmed), ('new', set()))

    def test_planning_a_reading_supersedes_the_sector_s_older_undispatched_ones(self):
        db = self.Db([None])
        access.supersede_open(db, {'id': 'v'}, 'abano', 'k2')
        sql, params = db.seen[0]
        self.assertIn('receipt IS NULL AND workflow_id IS NULL', sql, 'never a running one')
        self.assertIn('input_key<>%s', sql)
        self.assertEqual(params[0].obj['superseded'], True)
        self.assertEqual(params[-1], 'k2')

    def test_a_superseded_reading_comes_back_when_its_evidence_does(self):
        from unittest.mock import patch
        context = {'sector': {'key': 'abano', 'subject': 's', 'name': 'Abano'}, 'said': [{'field': 'access', 'subject': 's', 'text': 'x'}],
                   'parkings': {}, 'trails': [], 'drawn': [], '_blocked': 0}
        db = self.Db([{'id': 'old', 'receipt': {'superseded': True}}])
        with patch.object(access, 'enabled', return_value=True), \
                patch('rockingest_engine.map_access.outline_places',
                      return_value=({'abano': {'kind': 'SECTOR', 'subject': 's', 'name': 'Abano'}}, {'nodes': {}})), \
                patch.object(access, 'sector_context', side_effect=lambda *a: dict(context)):
            self.assertEqual(access.due(db, {'id': 'v'}), [], 'reopened, not planned again')
        self.assertTrue(any('SET receipt=NULL' in sql for sql, _ in db.seen))
