"""A delivered climb's shared context the owner holds an older reading of is re-delivered once, paced, and only when the
owner would receive something (Cabo da Roca, 2026-11-20: 34 delivered climbs behind on region, areas and rocks)."""
import inspect
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import climb_assembly as assembly, climb_work, context_refresh as refresh

PRIOR = {'content_sha256': 'h1', 'revision': 3, 'accepted_revision': 3}
HEAD = {'climb_id': 'c', 'operation': 'UPSERT', 'revision': 7, 'revision_id': 'r7', 'context_ids': ['area', 'rock']}
LAST = {'revision_id': 'r7', 'receipt': {'complete': True}}


class TheOwnerHoldsItAlready(unittest.TestCase):
    def holds(self, checked=None, head=HEAD, last=LAST, release=(), retire=False, added=()):
        return assembly.owner_holds([(PRIOR, 3, 'h1', False)] if checked is None else checked, head, last, list(release), retire,
                                    list(added))

    def test_same_content_at_the_accepted_revision_is_no_delivery(self):
        self.assertTrue(self.holds())
        self.assertTrue(self.holds([(PRIOR, 3, 'h1', False), ({**PRIOR, 'content_sha256': 'h2'}, 3, 'h2', False)]))

    def test_a_removed_or_changed_value_is_delivered(self):
        self.assertFalse(self.holds([(PRIOR, 4, 'h-without-the-value', False)]), 'content changed: a new revision goes out')

    def test_a_record_no_longer_sent_is_released_by_the_ordinary_rules(self):
        self.assertFalse(self.holds(release=['rock']))
        self.assertFalse(self.holds(retire=True))

    def test_a_record_a_sibling_delivered_but_this_climbs_head_does_not_list_is_delivered(self):
        # The owner holds the parking at this revision from the sibling's delivery; this climb does not reference it yet.
        self.assertFalse(self.holds(added=['parking']))

    def test_a_new_record_an_unaccepted_revision_or_a_reference_is_delivered(self):
        self.assertFalse(self.holds([(None, 1, 'h1', False)]), 'never sent')
        self.assertFalse(self.holds([({**PRIOR, 'accepted_revision': 2}, 3, 'h1', False)]), 'sent, not accepted')
        self.assertFalse(self.holds([({**PRIOR, 'accepted_revision': None}, 3, 'h1', False)]))
        self.assertFalse(self.holds([(None, 2, None, True)]), 'a reference to another source is never judged here')
        self.assertFalse(self.holds([]))

    def test_only_over_this_sources_latest_complete_upsert(self):
        self.assertFalse(self.holds(head=None))
        self.assertFalse(self.holds(head={**HEAD, 'operation': 'WITHDRAW'}))
        self.assertFalse(self.holds(last=None))
        self.assertFalse(self.holds(last={'revision_id': 'r7', 'receipt': {'complete': False}}), 'incomplete at the owner')
        self.assertFalse(self.holds(last={'revision_id': 'r6', 'receipt': {'complete': True}}), 'the head is not our last delivery')


class TheNoOpIsRecordedAndTheClimbStaysImported(unittest.TestCase):
    def test_checked_before_any_revision_or_envelope_and_returns_before_queueing(self):
        source = inspect.getsource(assembly.persist_candidate)
        noop = source.index("if owner_holds(checked, head, last, release, candidate['retireLegacyContext'], added)")
        self.assertLess(noop, source.index("revision = int(head['revision']) + 1 if head else 1"))
        self.assertLess(noop, source.index('queue(db, version, payload, owner)'))
        self.assertIn("- set(head['context_ids'] if head else []) - {candidate['id']})", source[:noop])
        block = source[noop:source.index("revision = int(head['revision']) + 1 if head else 1")]
        self.assertIn('audit(db, None, UNCHANGED, identifier', block)
        self.assertIn('return', block)
        self.assertNotIn('INSERT INTO climb_outbox', block)
        self.assertNotIn('climb_record_revisions', block)

    def test_a_skip_decided_from_a_shared_snapshot_is_checked_against_a_fresh_one(self):
        # 2026-11-20: the completion's snapshot is shared for SNAPSHOT_TTL_SECONDS (600 s); a skip must not rest on it.
        source = inspect.getsource(assembly.persist_candidate)
        noop = source.index("if owner_holds(checked, head, last, release, candidate['retireLegacyContext'], added)")
        block = source[noop:source.index("revision = int(head['revision']) + 1 if head else 1")]
        self.assertLess(block.index('snapshot(str(version'), block.index('audit(db, None, UNCHANGED'))
        self.assertIn('owner_view(fresh, candidate) != owner_view(owner, candidate)', block)
        self.assertIn('owner_fresh=True', block)
        self.assertIn('owner_fresh=False', inspect.getsource(climb_work._complete), 'a completion says its snapshot is shared')
        owner = {'heads': [HEAD], 'records': [{'record': {'id': 'area'}, 'revision': 3}]}
        candidate = {'id': 'c', 'records': [{'id': 'area'}]}
        self.assertEqual(assembly.owner_view(owner, candidate), (HEAD, [{'record': {'id': 'area'}, 'revision': 3}], []))
        moved = {'heads': [{**HEAD, 'revision': 8}], 'records': owner['records']}
        self.assertNotEqual(assembly.owner_view(moved, candidate), assembly.owner_view(owner, candidate))
        # A merge at the owner re-points one of our record ids (or the climb): the view changes; unrelated aliases do not.
        aliased = {**owner, 'aliases': [['area', 'canonical-1'], ['src:other', 'x']]}
        merged = {**owner, 'aliases': [['area', 'canonical-2'], ['src:other', 'x']]}
        self.assertNotEqual(assembly.owner_view(merged, candidate), assembly.owner_view(aliased, candidate))
        self.assertEqual(assembly.owner_view({**aliased, 'aliases': [['area', 'canonical-1'], ['src:other', 'y']]}, candidate),
                         assembly.owner_view(aliased, candidate))

    def test_slow_completions_log_their_phases_where_the_engine_writes_info(self):
        self.assertIn("logging.getLogger('dbos.rockingest.complete')", inspect.getsource(climb_work.complete))

    def test_completion_reads_it_as_imported(self):
        source = inspect.getsource(climb_work._complete)
        self.assertIn("'imported' if candidate.get('deliveryUnchanged') else 'ready'", source)


class OnePerContextPaced(unittest.TestCase):
    def setUp(self):
        refresh._checked['at'] = None

    def test_each_climb_once_at_most_the_limit_oldest_decision_first(self):
        at = datetime(2026, 11, 20, tzinfo=timezone.utc)
        rows = [{'subject': 'region', 'decided': at + timedelta(minutes=3), 'work': 'a'},
                {'subject': 'area', 'decided': at + timedelta(minutes=1), 'work': 'a'},
                {'subject': 'rock', 'decided': at + timedelta(minutes=2), 'work': 'b'},
                {'subject': 'other', 'decided': at + timedelta(minutes=4), 'work': 'c'}]
        chosen, subjects = refresh.choose(rows, limit=2)
        self.assertEqual(chosen, ['a', 'b'])
        self.assertEqual(sorted(subjects['a']), ['area', 'region'])
        self.assertNotIn('c', subjects)

    def test_a_pass_within_its_interval_reads_nothing(self):
        with patch.object(refresh, 'stale', return_value=[]) as stale:
            refresh.maintain(object(), clock=lambda: 0)
            refresh.maintain(object(), clock=lambda: refresh.EVERY_SECONDS - 1)
        self.assertEqual(stale.call_count, 1)

    def test_it_runs_from_the_climb_maintenance_pass(self):
        self.assertIn("guarded(db, 'context_refresh', refresh_contexts)", inspect.getsource(climb_work.maintain))


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class TwoClimbsOneArea(unittest.TestCase):
    """e7's fixture: two delivered climbs share an area; a decision on the area wakes exactly one, once."""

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
          CREATE TEMP TABLE versions(id uuid PRIMARY KEY,current boolean,source_id uuid);
          CREATE TEMP TABLE sources(id uuid PRIMARY KEY,retired_at timestamptz);
          CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,version_id uuid,source_id uuid,subject_id uuid,assembly_id uuid,
            state text,generation integer,queued_generation integer,updated_at timestamptz);
          CREATE TEMP TABLE climb_assemblies(id uuid PRIMARY KEY,created_at timestamptz,candidate jsonb);
          CREATE TEMP TABLE source_entity_bindings(entity_key text,source_subject_id uuid);
          CREATE TEMP TABLE facts(id uuid PRIMARY KEY,version_id uuid,subject_key text,superseded boolean DEFAULT false);
          CREATE TEMP TABLE decisions(id uuid PRIMARY KEY,fact_id uuid,request_id uuid,decision text,created_at timestamptz);
          CREATE TEMP TABLE decision_requests(id uuid PRIMARY KEY,state text);
          CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,created_at timestamptz DEFAULT now());
        ''')
        self.source, self.version, self.area = str(uuid4()), str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO sources VALUES(%s,NULL)', (self.source,))
        self.db.execute('INSERT INTO versions VALUES(%s,true,%s)', (self.version, self.source))
        self.db.execute('INSERT INTO source_entity_bindings VALUES(%s,%s)', ('area-key', self.area))
        self.t0 = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
        self.climbs = [self.climb(self.t0 + timedelta(minutes=m)) for m in (0, 5)]
        refresh._checked['at'] = None

    def climb(self, assembled):
        from psycopg.types.json import Jsonb
        work, subject, identifier = str(uuid4()), str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO climb_assemblies VALUES(%s,%s,%s)', (identifier, assembled, Jsonb({'dependencies': [subject, self.area]})))
        self.db.execute('''INSERT INTO climb_work VALUES(%s,%s,%s,%s,%s,'imported',4,4,%s)''',
                        (work, self.version, self.source, subject, identifier, assembled))
        return work

    def decide(self, at, decision='approved', state='committed'):
        fact, request = str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO facts(id,version_id,subject_key) VALUES(%s,%s,%s)', (fact, self.version, 'area-key'))
        self.db.execute('INSERT INTO decision_requests VALUES(%s,%s)', (request, state))
        self.db.execute('INSERT INTO decisions VALUES(%s,%s,%s,%s,%s)', (str(uuid4()), fact, request, decision, at))

    def woken(self):
        return [r['id'] for r in self.db.execute('SELECT id::text id FROM climb_work WHERE generation>queued_generation').fetchall()]

    def test_a_decision_on_the_area_wakes_exactly_the_oldest_once(self):
        self.decide(self.t0 + timedelta(minutes=10))
        self.assertEqual(refresh.maintain(self.db, clock=lambda: 0), [self.climbs[0]])
        self.assertEqual(self.woken(), [self.climbs[0]])
        audit = self.db.execute('SELECT action,details FROM audit').fetchone()
        self.assertEqual((audit['action'], audit['details']['subjects']), (refresh.WOKEN, {self.climbs[0]: [self.area]}))
        # Woken (and so touched), it is not woken again, nor is its sibling: the owner gets the area once.
        self.db.execute('UPDATE climb_work SET queued_generation=generation')
        self.assertEqual(refresh.maintain(self.db, clock=lambda: refresh.EVERY_SECONDS), [])

    def test_a_decision_older_than_the_newest_assembly_wakes_none(self):
        self.decide(self.t0 + timedelta(minutes=3))
        self.assertEqual(refresh.maintain(self.db, clock=lambda: 0), [])

    def test_a_removal_or_rejection_is_a_decision_too_and_only_committed_ones_count(self):
        self.decide(self.t0 + timedelta(minutes=10), decision='rejected', state='prepared')
        self.assertEqual(refresh.maintain(self.db, clock=lambda: 0), [], 'not committed: nothing to carry')
        self.decide(self.t0 + timedelta(minutes=11), decision='rejected')
        self.assertEqual(refresh.maintain(self.db, clock=lambda: refresh.EVERY_SECONDS), [self.climbs[0]])

    def test_an_undelivered_or_already_woken_climb_is_never_chosen(self):
        self.db.execute("UPDATE climb_work SET state='blocked' WHERE id=%s", (self.climbs[0],))
        self.db.execute('UPDATE climb_work SET generation=5 WHERE id=%s', (self.climbs[1],))
        self.decide(self.t0 + timedelta(minutes=10))
        self.assertEqual(refresh.maintain(self.db, clock=lambda: 0), [])


if __name__ == '__main__':
    unittest.main()
