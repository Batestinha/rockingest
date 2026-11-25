"""A recovery that yielded to a busy root is tried again once the root is idle (ingestion quality, 2026-11-22: Dinossauros'
5 climbs waited on pending_work:location after their sector's PRESENT answer yielded on three busy roots)."""
import inspect
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from psycopg.types.json import Jsonb

from rockingest_engine import climb_work
from rockingest_engine import yielded_recovery as yielded


class WhichYieldsAreDue(unittest.TestCase):
    def test_only_an_idle_root_and_only_once_per_idle_state(self):
        items = [{'root': 'r1', 'key': 'k', 'requestId': 'u'}, {'root': 'r2', 'key': 'k', 'requestId': 'u'}]
        self.assertEqual([d['root'] for d in yielded.due(items, {'r1': 'last-1'}, {})], ['r1'], 'r2 is still busy')
        self.assertEqual(yielded.due(items, {'r1': 'last-1'}, {('r1', 'k'): {'last-1'}}), [], 'retried in this idle state')
        self.assertEqual([d['after'] for d in yielded.due(items, {'r1': 'last-2'}, {('r1', 'k'): {'last-1'}})], ['last-2'],
                         'a new idle state after more work is retried again')

    def test_a_busy_roots_re_arms_stop_after_a_few_idle_states(self):
        # Root 0c4bbaf1, 19e live 2026-11-22: the same 17 keys re-armed by every unit the busy root completed.
        items = [{'root': 'r1', 'key': 'k', 'requestId': 'u'}]
        three = {('r1', 'k'): {'a', 'b', 'c'}}
        self.assertEqual(yielded.due(items, {'r1': 'd'}, three), [], 'tried in MOST_RETRIES idle states')
        self.assertEqual(len(yielded.due(items, {'r1': 'c2'}, {('r1', 'k'): {'a', 'b'}})), 1)

    def test_the_audit_window_is_a_pkey_range_before_the_action(self):
        self.assertIn('WITH recent AS MATERIALIZED (SELECT id, action FROM audit WHERE id >', inspect.getsource(yielded.maintain))

    def test_the_pass_runs_in_climb_maintenance(self):
        self.assertIn("guarded(db, 'yielded_recovery', retry_yielded_recoveries)", inspect.getsource(climb_work.maintain))


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class AYieldedRecoveryWakesItsClimbsOnce(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE audit(id bigserial PRIMARY KEY,actor_id uuid,action text,resource_id uuid,details jsonb,
                created_at timestamptz DEFAULT now());
            CREATE TEMP TABLE units(id uuid PRIMARY KEY,input jsonb,receipt jsonb,completed_at timestamptz);
            CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,kind text,state text,work_ids uuid[],input jsonb);
            CREATE TEMP TABLE climb_dependencies(work_id uuid,requirement_id uuid,generation integer,blocking boolean);
            CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,generation integer,completed_generation integer,state text,updated_at timestamptz);''')
        self.root, self.assess, self.requirement = str(uuid4()), str(uuid4()), str(uuid4())
        self.waiting, self.done = str(uuid4()), str(uuid4())
        self.db.execute("INSERT INTO units VALUES(%s,%s,%s,now())", (str(uuid4()), Jsonb({'interpretationId': self.root}), Jsonb({})))
        self.db.execute("INSERT INTO climb_requirements VALUES(%s,'omission:location','pending',%s::uuid[])", (self.requirement, [self.assess]))
        for work, state in ((self.waiting, 'blocked'), (self.done, 'imported')):
            self.db.execute('INSERT INTO climb_work VALUES(%s,3,3,%s,now())', (work, state))
            self.db.execute('INSERT INTO climb_dependencies VALUES(%s,%s,3,true)', (work, self.requirement))
        self.db.execute("INSERT INTO audit(action,resource_id,details) VALUES(%s,%s,%s)", (yielded.YIELDED, self.root,
                        Jsonb({'code': yielded.BUSY, 'key': 'k1', 'requestId': self.assess})))
        yielded._checked[0] = float('-inf')

    def generation(self, work):
        return self.db.execute('SELECT generation FROM climb_work WHERE id=%s', (work,)).fetchone()['generation']

    def test_an_idle_root_wakes_the_waiting_climb_once(self):
        self.assertEqual(yielded.maintain(self.db, clock=lambda: 0), [self.waiting])
        self.assertEqual(self.generation(self.waiting), 4)
        self.assertEqual(self.generation(self.done), 3, 'an imported climb is not woken')
        self.assertEqual(yielded.maintain(self.db, clock=lambda: 10 ** 6), [], 'once per idle state')
        self.db.execute("INSERT INTO units VALUES(%s,%s,%s,now()+interval '1 minute')",
                        (str(uuid4()), Jsonb({'interpretationId': self.root}), Jsonb({})))
        self.assertEqual(yielded.maintain(self.db, clock=lambda: 2 * 10 ** 6), [], 'its climb now waits at generation 4')

    def test_shared_readings_wake_only_the_climb_and_element_that_yielded_on_the_page(self):
        from rockingest_engine import climb_recovery
        jobs = {}
        self.db.execute('DELETE FROM audit WHERE resource_id=%s', (self.root,))
        busy = str(uuid4())
        self.db.execute('INSERT INTO units VALUES(%s,%s,NULL,NULL)', (busy, Jsonb({'interpretationId': self.root})))
        for climb, kind in (('c34', 'line'), ('c35', 'line'), ('c38', 'line'), ('c34', 'photograph')):
            req, job = str(uuid4()), str(uuid4())
            jobs[climb, kind] = job
            self.db.execute("INSERT INTO climb_requirements VALUES(%s,%s,'pending',%s::uuid[],%s)",
                            (req, 'omission:' + kind, [self.assess], Jsonb({'climbId': climb})))
            self.db.execute("INSERT INTO climb_work VALUES(%s,3,3,'blocked',now())", (job,))
            self.db.execute('INSERT INTO climb_dependencies VALUES(%s,%s,3,true)', (job, req))
        reason = 'Found a line: [{"element":"line","pageIds":["shared-page"]}]'
        with patch('rockingest_engine.interpretation.request_claim_recheck', side_effect=ValueError(yielded.BUSY)):
            for climb in ('c34', 'c35', 'c34'):
                climb_recovery.recheck(self.db, self.root, ['feature:line'], reason, str(uuid4()),
                    shared_omission={'assessmentId': self.assess, 'climbId': climb, 'kinds': ['omission:line']})
        self.assertEqual(self.db.execute('SELECT count(*) n FROM audit WHERE action=%s',
                                         (yielded.YIELDED,)).fetchone()['n'], 2)
        self.assertEqual(yielded.maintain(self.db, clock=lambda: 0), [])
        self.db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (busy,))
        self.assertCountEqual(yielded.maintain(self.db, clock=lambda: 10 ** 6), [jobs['c34', 'line'], jobs['c35', 'line']])
        self.assertEqual(self.generation(jobs['c38', 'line']), 3)
        self.assertEqual(self.generation(jobs['c34', 'photograph']), 3)
        self.assertEqual(yielded.maintain(self.db, clock=lambda: 2 * 10 ** 6), [])

    def test_the_pass_wakes_a_key_in_at_most_three_idle_states(self):
        for n in range(5):
            # Each wake is judged: the climb completes its generation and its requirement is attached to it again.
            self.db.execute("UPDATE climb_work SET completed_generation=generation WHERE id=%s", (self.waiting,))
            self.db.execute("UPDATE climb_dependencies SET generation=(SELECT generation FROM climb_work WHERE id=%s) WHERE work_id=%s",
                            (self.waiting, self.waiting))
            yielded.maintain(self.db, clock=lambda n=n: n * 10 ** 6)
            self.db.execute("INSERT INTO units VALUES(%s,%s,%s,now()+make_interval(mins=>%s))",
                            (str(uuid4()), Jsonb({'interpretationId': self.root}), Jsonb({}), n + 1))
        self.assertEqual(self.generation(self.waiting), 3 + yielded.MOST_RETRIES)

    def test_a_climb_already_waiting_to_be_judged_is_not_bumped_again(self):
        self.db.execute('UPDATE climb_work SET generation=4 WHERE id=%s', (self.waiting,))
        self.db.execute('UPDATE climb_dependencies SET generation=4 WHERE work_id=%s', (self.waiting,))
        self.assertEqual(yielded.maintain(self.db, clock=lambda: 0), [])
        self.assertEqual(self.generation(self.waiting), 4)

    def test_the_wakes_are_counted_like_every_other_path(self):
        self.assertIn("count_wake(db, 'yielded_recovery', len(woken))", inspect.getsource(yielded.maintain))

    def test_a_root_still_busy_wakes_nothing(self):
        self.db.execute("INSERT INTO units VALUES(%s,%s,NULL,NULL)", (str(uuid4()), Jsonb({'interpretationId': self.root})))
        self.assertEqual(yielded.maintain(self.db, clock=lambda: 0), [])
        self.assertEqual(self.generation(self.waiting), 3)

    def test_an_idle_state_already_retried_leaves_the_batch_slot_for_the_next_root(self):
        earlier = '00000000-0000-4000-8000-000000000000'
        self.db.execute("INSERT INTO audit(action,resource_id,details) VALUES(%s,%s,%s),(%s,%s,%s)",
            (yielded.YIELDED, earlier, Jsonb({'code': yielded.BUSY, 'key': 'old', 'requestId': str(uuid4())}),
             yielded.RETRIED, earlier, Jsonb({'key': 'old', 'after': ''})))
        with patch.object(yielded, 'RETRY_BATCH', 1):
            self.assertEqual(yielded.maintain(self.db, clock=lambda: 0), [self.waiting])

    def test_a_request_that_is_not_a_unit_is_left_alone(self):
        self.db.execute("UPDATE audit SET details=details || '{\"requestId\": \"climb:abc\"}'::jsonb")
        self.assertEqual(yielded.maintain(self.db, clock=lambda: 0), [])



class TheBusyCaboRoot(unittest.TestCase):
    """The case the cap was made for (b9 and sidecar-e7, 19e live 2026-11-22): Cabo root 0c4bbaf1 completed a review between
    every pass (75764935 11:45, dd66f5bb 11:51, 244999cb 11:53, 64f9d152 12:15), so its newest completed unit, the dedupe's
    `after`, changed each time and the same 17 yielded keys were retried on every 10-minute pass to no effect."""
    ROOT = '0c4bbaf1-7678-5e8e-a59f-c41f69e57215'
    KEYS = ['08fe6e01', '0e57317d', '1885b9a7', '1b784dd3', '1d84f2da', '2a8b7083', '2fd81c07', '3dca462b', '5552670c',
            '5b6de1ee', '7d4963de', '8b4af25b', '8ed1ba40', '9f868599', 'a0b5b99d', 'bc82f900', 'd71ed3e7']

    def test_each_key_is_retried_in_three_idle_states_then_never_again(self):
        yields = [{'root': self.ROOT, 'key': k, 'requestId': k} for k in self.KEYS]
        retried, per_pass = {}, []
        for after in ('244999cb', '64f9d152', 'c3a1e7f0', 'd4b2f8a1', 'e5c3a9b2'):  # a new completed unit before each pass
            due = yielded.due(yields, {self.ROOT: after}, retried)
            per_pass.append(len(due))
            for item in due:
                retried.setdefault((item['root'], item['key']), set()).add(item['after'])
        self.assertEqual(per_pass, [17, 17, 17, 0, 0])
        self.assertTrue(all(len(states) == yielded.MOST_RETRIES for states in retried.values()))

    def test_the_same_idle_state_is_never_retried_twice(self):
        yields = [{'root': self.ROOT, 'key': self.KEYS[0], 'requestId': self.KEYS[0]}]
        retried = {(self.ROOT, self.KEYS[0]): {'244999cb'}}
        self.assertEqual(yielded.due(yields, {self.ROOT: '244999cb'}, retried), [])


if __name__ == '__main__':
    unittest.main()
