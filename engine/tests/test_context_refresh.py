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

def record(id, **over):
    return {'id': id, 'revision': 3, 'fields': {'kind': 'BOULDER', 'name': 'Bloco ' + id}, 'assertedFields': ['name'],
            'publicationDate': '2020-01-01', 'aliases': ['climbing_ingest:s:' + id], 'evidenceIds': ['e-' + id], **over}


SENT = {'sourceDocumentId': 'v1', 'sourceSha256': 's1', 'approvals': [{'requestId': 'a1', 'kind': 'HUMAN'}],
        'records': [record('c'), record('area')]}
HEAD = {'climb_id': 'c', 'operation': 'UPSERT', 'revision': 7, 'revision_id': 'r7', 'context_ids': ['area']}
LAST = {'revision_id': 'r7', 'receipt': {'complete': True}, 'payload': SENT}
VERSION = {'id': 'v1', 'sha256': 's1'}
OWNER = {'records': [{'record': {'id': 'area'}, 'contributions': [{'key': 'held', 'revision': 2, 'withdrawn': False},
                                                                   {'key': 'withdrawn', 'revision': 1, 'withdrawn': True}]}]}


class TheOwnerHoldsItAlready(unittest.TestCase):
    """Owner spec (a2 via sidecar-e7, 2026-11-21): an envelope that only renumbers is never sent."""
    def holds(self, records=None, head=HEAD, last=LAST, release=(), retire=False, added=(), approvals=SENT['approvals'],
              version=VERSION, owner=OWNER):
        return assembly.owner_holds([record('c'), record('area')] if records is None else records, head, last, list(release),
                                    retire, list(added), owner=owner, version=version, approvals=approvals)

    def test_the_same_records_are_no_delivery_whatever_their_numbering(self):
        self.assertTrue(self.holds())
        # Serra da Freita 54775d44, 2026-11-21: rev 4 differed from rev 3 only in its assembly and revision numbering.
        self.assertTrue(self.holds([record('c', revision=9), record('area', revision=4, referenceRevision=4)]))
        self.assertTrue(self.holds([record('area'), record('c')]), 'record order is no change')

    def test_a_head_the_owner_holds_incomplete_is_not_sent_again_unchanged(self):
        # 22 of 107 deliveries on 2026-11-21 were accepted incomplete; the 2026-11-20 rule re-sent each on every re-judge.
        # The owner re-judges completeness itself from its graph on every read (a2, 2026-11-21): a re-send changes nothing.
        self.assertTrue(self.holds(last={**LAST, 'receipt': {'complete': False}}))

    def test_a_replaced_contribution_is_news_only_while_the_owner_still_holds_it(self):
        self.assertTrue(self.holds([record('c', replaces=[{'key': 'withdrawn', 'revision': 1}]), record('area')]), 'consumed')
        self.assertTrue(self.holds([record('c', replaces=[{'key': 'never-held', 'revision': 1}]), record('area')]))
        self.assertFalse(self.holds([record('c', replaces=[{'key': 'held', 'revision': 2}]), record('area')]))

    def test_anything_a_record_says_is_delivered(self):
        for change in ({'fields': {'kind': 'BOULDER', 'name': 'Renamed'}}, {'assertedFields': ['name', 'grade']},
                       {'publicationDate': '2021-01-01'}, {'aliases': []}, {'evidenceIds': ['e-c', 'e-new']},
                       {'unverified': ['grade']}):
            with self.subTest(change=sorted(change)):
                self.assertFalse(self.holds([record('c', **change), record('area')]))

    def test_a_different_record_set_is_delivered(self):
        self.assertFalse(self.holds(release=['rock']))
        self.assertFalse(self.holds(added=['parking']), 'a record a sibling delivered but this head does not list')
        self.assertFalse(self.holds([record('c')]), 'one record fewer than sent')
        self.assertFalse(self.holds(retire=True))
        self.assertFalse(self.holds([]))

    def test_another_source_document_or_a_new_human_approval_is_delivered(self):
        self.assertFalse(self.holds(version={'id': 'v2', 'sha256': 's1'}))
        self.assertFalse(self.holds(version={'id': 'v1', 'sha256': 's2'}))
        self.assertFalse(self.holds(approvals=[*SENT['approvals'], {'requestId': 'a2', 'kind': 'HUMAN'}]))
        self.assertTrue(self.holds(approvals=[*SENT['approvals'], {'requestId': 'a3', 'kind': 'SYSTEM'}]),
                        'provenance alone is no change to the owner')

    def test_only_over_this_sources_last_delivered_upsert_head(self):
        self.assertFalse(self.holds(head=None))
        self.assertFalse(self.holds(head={**HEAD, 'operation': 'WITHDRAW'}))
        self.assertFalse(self.holds(head={**HEAD, 'operation': 'PENDING_COMPLETION'}))
        self.assertFalse(self.holds(last=None))
        self.assertFalse(self.holds(last={**LAST, 'revision_id': 'r6'}), 'the head is not our last delivery')


class TheNoOpIsRecordedAndTheClimbStaysImported(unittest.TestCase):
    def test_judged_before_any_record_revision_or_envelope_and_returns_before_queueing(self):
        source = inspect.getsource(assembly.persist_candidate)
        noop = source.index("if owner_holds(candidate['records'], head, last, release, candidate['retireLegacyContext'], added,")
        self.assertLess(noop, source.index('climb_record_revisions'), 'an envelope not sent numbers nothing')
        self.assertLess(noop, source.index("revision = int(head['revision']) + 1 if head else 1"))
        self.assertLess(noop, source.index('queue(db, version, payload, owner)'))
        self.assertIn("- set(head['context_ids'] if head else []) - {candidate['id']})", source[:noop])
        self.assertIn('receipt,payload FROM climb_outbox', source[:noop])
        block = source[noop:source.index('climb_record_revisions')]
        self.assertIn('audit(db, None, UNCHANGED, identifier', block)
        self.assertIn("'complete': owner_complete(owner, candidate['id'], (last.get('receipt') or {}).get('complete'))", block,
                      'the owner recomputes completeness on every read; a receipt flag is fixed at accept time')
        self.assertIn('return', block)
        self.assertNotIn('INSERT INTO climb_outbox', block)

    def test_completion_reads_it_as_imported_or_pending_as_the_owner_holds_the_head(self):
        source = inspect.getsource(climb_work._complete)
        self.assertIn("unchanged_state(candidate['deliveryUnchanged']) if candidate.get('deliveryUnchanged') else 'ready'", source)
        self.assertEqual(climb_work.unchanged_state({'complete': True}), 'imported')
        self.assertEqual(climb_work.unchanged_state({'complete': False}), 'pending')
        self.assertEqual(climb_work.unchanged_state({}), 'imported', 'recorded before the flag: only over complete heads')

    def test_a_delivered_envelope_reads_completeness_as_the_owner_computes_it(self):
        source = inspect.getsource(climb_work._complete)
        self.assertIn("assembly.owner_complete(owner, candidate['id'], (outbox.get('receipt') or {}).get('complete'))", source)
        self.assertIn('reconcile_completed(db, version, owner)', inspect.getsource(assembly.reconcile_inventory))


class TheOwnersCompletenessNow(unittest.TestCase):
    OWNER = {'imports': [{'id': 'done', 'complete': True}, {'id': 'open', 'complete': False}, {'id': 'bare'}]}

    def test_the_snapshot_decides_and_the_receipt_only_when_it_does_not_list_the_climb(self):
        self.assertTrue(assembly.owner_complete(self.OWNER, 'done', fallback=False), 'completed by another climb\'s topo')
        self.assertFalse(assembly.owner_complete(self.OWNER, 'open', fallback=True), 'an old complete receipt is stale')
        self.assertTrue(assembly.owner_complete(self.OWNER, 'bare', fallback=True), 'listed without the flag: the receipt')
        self.assertFalse(assembly.owner_complete(self.OWNER, 'absent'))
        self.assertTrue(assembly.owner_complete({}, 'absent', fallback=True))
        self.assertTrue(assembly.owner_complete(None, 'absent', fallback=True))


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class PendingClimbsTheOwnerHoldsComplete(unittest.TestCase):
    """Serra da Freita, 2026-11-21: four climbs accepted complete=false, listed complete by the owner, counted pending."""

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
          CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,source_id uuid,climb_id uuid,state text,generation integer,
            completed_generation integer,updated_at timestamptz);
          CREATE TEMP TABLE climb_outbox(id uuid PRIMARY KEY,source_id uuid,climb_id text,state text,revision integer,payload jsonb);
          CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,created_at timestamptz DEFAULT now());
        ''')
        self.source = str(uuid4())
        self.version = {'id': str(uuid4()), 'source_id': self.source}

    def climb(self, state='pending', generation=5, completed=5, envelopes=(('delivered', 'UPSERT'),)):
        from psycopg.types.json import Jsonb
        work, climb = str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s,%s,%s,%s,now())', (work, self.source, climb, state, generation, completed))
        for revision, (outbox_state, operation) in enumerate(envelopes, 1):
            self.db.execute('INSERT INTO climb_outbox VALUES(%s,%s,%s,%s,%s,%s)',
                            (str(uuid4()), self.source, climb, outbox_state, revision, Jsonb({'operation': operation})))
        return work, climb

    def state(self, work):
        return self.db.execute('SELECT state FROM climb_work WHERE id=%s', (work,)).fetchone()['state']

    def test_only_settled_delivered_climbs_the_owner_holds_complete_are_imported_and_audited(self):
        done = self.climb()
        woken = self.climb(generation=6)
        in_flight = self.climb(envelopes=(('delivered', 'UPSERT'), ('waiting', 'UPSERT')))
        withdrawn = self.climb(envelopes=(('delivered', 'UPSERT'), ('delivered', 'WITHDRAW')))
        queued = self.climb(state='queued')
        open_ = self.climb()
        owner = {'imports': [{'id': c, 'complete': True} for _w, c in (done, woken, in_flight, withdrawn, queued)]
                 + [{'id': open_[1], 'complete': False}]}
        rows = assembly.reconcile_completed(self.db, self.version, owner)
        self.assertEqual([str(r['id']) for r in rows], [done[0]])
        self.assertEqual(self.state(done[0]), 'imported')
        for work, why in ((woken, 'woken: its own completion judges it'), (in_flight, 'an envelope in flight'),
                          (withdrawn, 'last delivered a withdrawal'), (queued, 'not pending'), (open_, 'owner: incomplete')):
            with self.subTest(why=why):
                self.assertEqual(self.state(work[0]), 'queued' if work is queued else 'pending')
        (audited,) = self.db.execute('SELECT details FROM audit WHERE action=%s', (assembly.OWNER_COMPLETED,)).fetchall()
        self.assertEqual(audited['details']['climbWorkIds'], [done[0]])
        self.assertEqual(assembly.reconcile_completed(self.db, self.version, owner), [], 'once')

    def test_a_bounded_batch_per_pass(self):
        climbs = [self.climb() for _ in range(3)]
        owner = {'imports': [{'id': c, 'complete': True} for _w, c in climbs]}
        with patch.object(assembly, 'OWNER_COMPLETED_PER_PASS', 2):
            self.assertEqual(len(assembly.reconcile_completed(self.db, self.version, owner)), 2)
            self.assertEqual(len(assembly.reconcile_completed(self.db, self.version, owner)), 1)
        self.assertEqual(assembly.reconcile_completed(self.db, self.version, {'imports': []}), [])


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
