"""One interpretation entity read as two source subjects holds its climbs; a finished handoff never does."""
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import source_identity as identity

OLD, NEW, OTHER = 'f6c6f691-bcee-5201-b433-facc3773e41e', '7f2939e6-b6b5-513a-86f4-5c053f58b8e3', 'a0000000-0000-5000-a000-000000000001'


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class Fake:
    """Answers PAIRS_SQL with ``pairs`` and LIVE_SQL with ``live[subject]``."""
    def __init__(self, pairs, live):
        self.pairs, self.live, self.asked = pairs, live, []

    def execute(self, sql, params=None):
        if 'WITH mine AS' in sql:
            return Rows(self.pairs)
        self.asked.append(params[1])
        return Rows([{'live': self.live.get(params[1], False)}])


class WhichSideIsOld(unittest.TestCase):
    def test_the_side_whose_relation_is_no_longer_current_is_old(self):
        self.assertEqual(identity.pair(OLD, NEW, False, True, False), (OLD, NEW))
        self.assertEqual(identity.pair(NEW, OLD, True, False, True), (OLD, NEW))

    def test_with_both_current_the_newer_relation_is_new(self):
        self.assertEqual(identity.pair(NEW, OLD, True, True, True), (OLD, NEW))
        self.assertEqual(identity.pair(OLD, NEW, True, True, False), (OLD, NEW))

    def test_neither_current_is_no_pair(self):
        self.assertIsNone(identity.pair(OLD, NEW, False, False, True))

    def test_the_hold_names_both_subjects(self):
        self.assertEqual(identity.code((OLD, NEW)), f'source_identity_split:{OLD}→{NEW}')


class LargoSuperiorIsHeldOnBothSides(unittest.TestCase):
    """Cabo da Roca, root 98f02c7d entity:largo-superior (2026-11-20), as the live rows read."""
    def test_the_old_pitch_with_its_grade_and_no_parent_is_held(self):
        db = Fake([{'other': NEW, 'mine_active': False, 'other_active': True, 'mine_newer': False,
                    'target': 'entity:largo-superior'}], {OLD: True})
        self.assertEqual(identity.split_of(db, 'v', OLD), (OLD, NEW))

    def test_the_new_pitch_with_only_its_parent_is_held(self):
        db = Fake([{'other': OLD, 'mine_active': True, 'other_active': False, 'mine_newer': True,
                    'target': 'entity:largo-superior'}], {OLD: True})
        self.assertEqual(identity.split_of(db, 'v', NEW), (OLD, NEW))
        self.assertEqual(db.asked, [OLD], 'whether the OLD side is still read decides')

    def test_a_finished_handoff_is_never_held(self):
        db = Fake([{'other': OLD, 'mine_active': True, 'other_active': False, 'mine_newer': True,
                    'target': 'entity:largo-superior'}], {OLD: False})
        self.assertIsNone(identity.split_of(db, 'v', NEW))

    def test_a_subject_alone_on_its_entity_is_never_held(self):
        self.assertIsNone(identity.split_of(Fake([], {}), 'v', OTHER))


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class SplitsAreFoundInTheProjection(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''
          CREATE TEMP TABLE facts(id uuid PRIMARY KEY,version_id uuid,subject_key text,field text,
            superseded boolean DEFAULT false,removed boolean DEFAULT false,created_at timestamptz);
          CREATE TEMP TABLE source_entity_bindings(entity_key text,source_subject_id uuid);
          CREATE TEMP TABLE interpretation_publications(interpretation_id uuid,target text,fact_id uuid);
          CREATE TEMP TABLE interpretation_projection_heads(interpretation_id uuid PRIMARY KEY,
            revision_id uuid,evidence_blob text,policy text,active_fact_ids jsonb,pending_fact_ids jsonb,
            required_targets jsonb,updated_at timestamptz DEFAULT now());
          CREATE TEMP TABLE versions(id uuid PRIMARY KEY,current boolean);
          CREATE TEMP TABLE climb_work_events(version_id uuid,event_key text,PRIMARY KEY(version_id,event_key));
          CREATE TEMP TABLE interpretation_units(id uuid PRIMARY KEY,version_id uuid,state text,revision_id uuid);
          CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,
            created_at timestamptz DEFAULT now());
        ''')
        self.version, self.root = str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO versions VALUES(%s,true)', (self.version,))
        self.db.execute("INSERT INTO interpretation_units VALUES(%s,%s,'verifying',%s)", (self.root, self.version, str(uuid4())))
        self.active = []
        for subject in (OLD, NEW, OTHER):
            self.db.execute('INSERT INTO source_entity_bindings VALUES(%s,%s)', ('key-' + subject, subject))

    def fact(self, subject, field, target, *, active, at, published=True, root=None):
        identifier = str(uuid4())
        self.db.execute("INSERT INTO facts(id,version_id,subject_key,field,created_at) VALUES(%s,%s,%s,%s,%s::timestamptz)",
                        (identifier, self.version, 'key-' + subject, field, at))
        if published:
            self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s,%s)', (root or self.root, target, identifier))
        if active:
            self.active.append(identifier)
        return identifier

    def head(self):
        from psycopg.types.json import Jsonb
        self.db.execute("INSERT INTO interpretation_projection_heads VALUES(%s,%s,'fixture','fixture',%s,'[]','[]')",
                        (self.root, str(uuid4()), Jsonb(self.active)))

    def largo_superior(self, old_attributes_active=True):
        for field, claim in (('description', 'claim:terreno'), ('grade', 'claim:grau'), ('height', 'claim:comprimento')):
            self.fact(OLD, field, claim, active=old_attributes_active, at='2026-11-13T04:51Z')
        self.fact(OLD, 'subject_relation', 'entity:largo-superior', active=False, at='2026-11-13T04:51Z')
        self.fact(NEW, 'subject_relation', 'entity:largo-superior', active=True, at='2026-11-17T11:52Z')
        self.fact(OTHER, 'subject_relation', 'entity:largo-inferior', active=True, at='2026-11-17T11:52Z')
        self.head()

    def test_both_sides_of_largo_superior_are_held_and_its_neighbour_is_not(self):
        self.largo_superior()
        self.assertEqual(identity.split_of(self.db, self.version, OLD), (OLD, NEW))
        self.assertEqual(identity.split_of(self.db, self.version, NEW), (OLD, NEW))
        self.assertIsNone(identity.split_of(self.db, self.version, OTHER))

    def test_once_the_old_subject_has_nothing_current_the_new_one_assembles(self):
        self.largo_superior(old_attributes_active=False)
        self.assertIsNone(identity.split_of(self.db, self.version, NEW))

    def test_a_derivation_left_on_the_old_subject_holds_only_the_old_one(self):
        # Re-keyed, the old pitch keeps only grade_system, which no reading published: it is the duplicate, still held;
        # the new pitch has every reading's attributes and assembles.
        self.fact(OLD, 'grade_system', None, active=False, at='2026-11-13T14:47Z', published=False)
        self.largo_superior(old_attributes_active=False)
        self.assertEqual(identity.split_of(self.db, self.version, OLD), (OLD, NEW))
        self.assertIsNone(identity.split_of(self.db, self.version, NEW))

    def test_each_split_root_is_projected_again_once_then_the_version_is_done(self):
        from unittest.mock import patch
        self.largo_superior()
        clock = iter([0, 30, 61, 122])
        with patch('rockingest_engine.interpretation_publish.reconcile') as reconcile:
            identity._last['at'] = None
            self.assertEqual(identity.maintain(self.db, clock=lambda: next(clock)), 1)
            self.assertEqual(str(reconcile.call_args.args[1]['id']), self.root)
            self.assertEqual(identity.maintain(self.db, clock=lambda: next(clock)), 0, 'One pass a minute')
            self.assertEqual(identity.maintain(self.db, clock=lambda: next(clock)), 0, 'Once per revision')
            self.assertTrue(self.db.execute("SELECT 1 FROM climb_work_events WHERE version_id=%s AND event_key=%s",
                                            (self.version, identity.DONE)).fetchone())
            self.assertEqual(identity.maintain(self.db, clock=lambda: next(clock)), 0)
        self.assertEqual(reconcile.call_count, 1)

    def test_a_root_that_cannot_be_projected_is_recorded_once_and_the_pass_moves_on(self):
        from unittest.mock import patch
        from psycopg.types.json import Jsonb
        self.largo_superior()
        other = str(uuid4())
        self.db.execute("INSERT INTO interpretation_units VALUES(%s,%s,'verifying',%s)", (other, self.version, str(uuid4())))
        stale = self.fact(OLD, 'grade', 'claim:grau', active=True, at='2026-11-13T04:51Z', root=other)
        self.fact(OLD, 'subject_relation', 'entity:largo', active=False, at='2026-11-13T04:51Z', root=other)
        moved = self.fact(NEW, 'subject_relation', 'entity:largo', active=True, at='2026-11-17T11:52Z', root=other)
        self.db.execute("INSERT INTO interpretation_projection_heads VALUES(%s,%s,'fixture','fixture',%s,'[]','[]')",
                        (other, str(uuid4()), Jsonb([stale, moved])))

        def reconcile(db, row, force):
            if str(row['id']) == self.root:
                db.execute('SELECT 1/0')  # fails inside its savepoint, as a broken projection would
        clock = iter([0, 61, 122])
        identity._last['at'] = None
        with patch('rockingest_engine.interpretation_publish.reconcile', side_effect=reconcile) as called:
            self.assertEqual(identity.maintain(self.db, clock=lambda: next(clock)), 1, 'The other root is re-keyed')
            audits = {str(r['resource_id']): r for r in self.db.execute('SELECT resource_id,action,details FROM audit').fetchall()}
            self.assertEqual(audits[other]['action'], identity.REKEYED)
            self.assertEqual(audits[self.root]['action'], identity.FAILED)
            self.assertTrue(audits[self.root]['details']['error'].startswith('DivisionByZero'))
            self.assertEqual(identity.maintain(self.db, clock=lambda: next(clock)), 0, 'Neither is tried again')
            self.assertTrue(self.db.execute("SELECT 1 FROM climb_work_events WHERE version_id=%s AND event_key=%s",
                                            (self.version, identity.DONE)).fetchone(), 'and the version is done')
        self.assertEqual(called.call_count, 2)


class ARetiredReadingDefinesNoClimb(SplitsAreFoundInTheProjection):
    """Cabo da Roca pitch 27718fd4, root 694212c4 (2026-11-20): every fact it published is inactive; grade_system is left."""
    def recipe(self, fact, recipe):
        self.db.execute('UPDATE facts SET recipe=%s WHERE id=%s', (recipe, fact))

    def setUp(self):
        super().setUp()
        self.db.execute("ALTER TABLE facts ADD COLUMN recipe text DEFAULT 'source-understanding-v3'")

    def test_only_a_derivation_of_a_retired_reading_left_is_no_definition(self):
        self.fact(OLD, 'grade', 'claim:grau', active=False, at='2026-11-13T00:50Z')
        self.fact(OLD, 'subject_relation', 'entity:l1', active=False, at='2026-11-13T00:50Z')
        self.fact(OLD, 'grade_system', None, active=False, at='2026-11-13T14:47Z', published=False)
        self.head()
        self.assertTrue(identity.retired_reading(self.db, self.version, OLD))

    def test_a_current_reading_or_another_recipe_s_statement_still_defines_it(self):
        self.fact(OLD, 'grade', 'claim:grau', active=True, at='2026-11-13T00:50Z')
        self.fact(OLD, 'grade_system', None, active=False, at='2026-11-13T14:47Z', published=False)
        self.head()
        self.assertFalse(identity.retired_reading(self.db, self.version, OLD), 'Its reading is current')
        self.fact(NEW, 'grade', 'claim:grau-novo', active=False, at='2026-11-13T00:50Z')
        inventory = self.fact(NEW, 'name', None, active=False, at='2026-11-18T10:00Z', published=False)
        self.recipe(inventory, 'climb-inventory-v1')
        self.assertFalse(identity.retired_reading(self.db, self.version, NEW), 'A sector inventory still reads it')

    def test_a_subject_no_interpretation_ever_published_is_not_retired(self):
        self.fact(OTHER, 'grade_system', None, active=False, at='2026-11-13T14:47Z', published=False)
        self.head()
        self.assertFalse(identity.retired_reading(self.db, self.version, OTHER))

    # The inherited split tests run once, in their own class.
    test_both_sides_of_largo_superior_are_held_and_its_neighbour_is_not = None
    test_once_the_old_subject_has_nothing_current_the_new_one_assembles = None
    test_a_derivation_left_on_the_old_subject_holds_only_the_old_one = None
    test_each_split_root_is_projected_again_once_then_the_version_is_done = None
    test_a_root_that_cannot_be_projected_is_recorded_once_and_the_pass_moves_on = None


class AFailingMaintenanceStepNeverTakesAdmission(unittest.TestCase):
    def test_climbs_are_still_admitted_when_refresh_and_re_key_fail(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from rockingest_engine import climb_work

        class Db:
            def __init__(self):
                self.rolled_back = 0

            @contextmanager
            def transaction(self):
                try:
                    yield
                except Exception:
                    self.rolled_back += 1
                    raise

            def execute(self, sql, params=None):
                if sql == 'SELECT pg_try_advisory_xact_lock(hashtext(%s)) ok':
                    return Rows([{'ok': False}])
                rows = [{'paused': False}] if 'FROM settings' in sql else \
                    [{'id': 'work-1', 'generation': 3}] if 'complete_climb' in sql and 'LIMIT' in sql else []
                return Rows(rows)
        db = Db()
        with patch('rockingest_engine.climb_discovery.maintain'), patch.object(climb_work, 'resume_details'), \
                patch('rockingest_engine.climb_proposals.expire_prepared'), patch.object(climb_work, 'prioritize_pending'), \
                patch('rockingest_engine.climb_refresh.maintain', side_effect=RuntimeError('refresh')), \
                patch('rockingest_engine.source_identity.maintain', side_effect=ValueError('detector')), \
                patch('rockingest_engine.deploy_rejudge.maintain'), patch('rockingest_engine.topo_unanswered.maintain'), \
                patch('rockingest_engine.recovery_stalls.maintain'), \
                patch.object(climb_work, 'enqueue') as enqueue, self.assertLogs('rockingest_engine.climb_work', 'WARNING'):
            # Steps added since (train 18) read rows this fake does not answer: only the two failures under test fail.
            climb_work.maintain(db)
        self.assertEqual(db.rolled_back, 2, 'Each failure rolled back only its own savepoint')
        self.assertTrue(any(call.args[1] == 'complete_climb' for call in enqueue.call_args_list), 'Admission still ran')


if __name__ == '__main__':
    unittest.main()
