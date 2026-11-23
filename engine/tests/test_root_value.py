"""Interpretation work ranks on one scale: held climbs released per call still needed, plus age (2026-11-21).

On 2026-11-21 659 eligible recovery units had waited since as early as 11-03: the cascade served the oldest source
only, then one awaited reading, then a finishing review, then hinted repairs. A Penoita review whose root holds 153
climbs was never dispatched again after 11-19. With the switch on, every candidate competes on root_value.value."""
import contextlib
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from rockingest_engine import interpretation_schedule as schedule
from rockingest_engine import root_value

NOW = 1_800_000_000.0


def unit(identifier, kind='review_interpretation', version='v', lane='recovery', ordinal=1, waited=0.0, **extra):
    return {'id': identifier, 'version_id': version, 'kind': kind, 'ordinal': ordinal,
            'input': {'rootId': identifier, 'lane': lane},
            'eligible_at': datetime.fromtimestamp(NOW - waited * 86400, timezone.utc), **extra}


def held(**credits):
    return {(version, root): {'credit': credit, 'held_any': 1, 'held_only': 0}
            for (version, root), credit in ((tuple(key.split('_')), value) for key, value in credits.items())}


class OneScale(unittest.TestCase):
    def test_a_review_releasing_more_climbs_per_call_goes_first(self):
        # Live 13:45: Penoita 6aeaa45e credit 61.7 (a review), Cabo 7ae826d1 credit 45.7 (a repair, then its review).
        penoita = unit('6aeaa45e', version='penoita')
        cabo = unit('7ae826d1', kind='repair_interpretation', version='cabo')
        credits = held(penoita_6aeaa45e=61.7, cabo_7ae826d1=45.7)
        self.assertIs(root_value.best([cabo, penoita], credits, {}, NOW), penoita)
        self.assertAlmostEqual(root_value.value(cabo, credits, None, NOW), 45.7 / 2)

    def test_a_repair_counts_the_review_it_still_needs(self):
        credits = held(v_r=10.0, v_p=10.0)
        review, repair = unit('r'), unit('p', kind='repair_interpretation')
        self.assertEqual(root_value.value(review, credits, None, NOW), 10.0)
        self.assertEqual(root_value.value(repair, credits, None, NOW), 5.0)
        self.assertEqual(root_value.value(unit('d', kind='diagnose_interpretation'), held(v_d=9.0), None, NOW), 3.0)

    def test_waiting_lifts_a_unit_that_holds_nothing_past_shared_work_but_not_past_a_big_release(self):
        old = unit('old', waited=18)  # eligible since 11-03
        shared = unit('shared', kind='repair_interpretation')
        big = unit('big')
        credits = held(v_shared=6.0, v_big=20.0)
        self.assertAlmostEqual(root_value.value(old, credits, None, NOW), 9.0)
        self.assertIs(root_value.best([shared, old], credits, {}, NOW), old)
        self.assertIs(root_value.best([shared, old, big], credits, {}, NOW), big)

    def test_the_wait_counts_from_the_roots_last_run(self):
        old = unit('old', waited=18)
        self.assertAlmostEqual(root_value.value(old, {}, NOW - 86400, NOW), root_value.AGE_CREDIT_PER_DAY)

    def test_an_awaited_reading_counts_climbs_woken_per_unread_root(self):
        # Cinzentos (2026-11-20): 2 roots wake 7 climbs -> reading_rank 2/7 -> 3.5 climbs per call.
        reading = unit('topo', awaited_rank=(False, 2 / 7, 4))
        self.assertAlmostEqual(root_value.value(reading, {}, None, NOW), 3.5)
        self.assertEqual(root_value.awaited_credit((True, 0.0, 4)), 0.0, 'a document no held climb is near')
        self.assertIs(root_value.best([unit('x'), reading], held(v_x=3.0), {}, NOW), reading)

    def test_a_unit_just_back_from_an_account_wait_goes_after_the_rest_for_a_while(self):
        waited = unit('top', error_code='inference_account_wait', waited=5 / 86400)
        other = unit('other')
        credits = {('v', 'top'): {'credit': 50.0}, ('v', 'other'): {'credit': 1.0}}
        self.assertIs(root_value.best([waited, other], credits, {}, NOW), other)
        self.assertIs(root_value.best([waited], credits, {}, NOW), waited, 'alone it still goes')
        later = dict(waited, eligible_at=datetime.fromtimestamp(NOW - root_value.ACCOUNT_WAIT_BACKOFF_SECONDS - 1, timezone.utc))
        self.assertIs(root_value.best([later, other], credits, {}, NOW), later)

    def test_the_top_unit_keeps_its_place_across_three_account_waits(self):
        # Each wait returns it to the pool; past the short back-off it is chosen again, so it keeps its admission row
        # (and that row's requested_at) instead of the pick rotating to fresh rows that lose the seat (16i).
        credits = {('v', 'top'): {'credit': 50.0}, ('v', 'next'): {'credit': 10.0}}
        for wait in range(3):
            top = unit('top', error_code='inference_account_wait', attempt=wait + 1,
                       waited=(root_value.ACCOUNT_WAIT_BACKOFF_SECONDS + 5) / 86400)
            self.assertEqual(root_value.best([unit('next'), top], credits, {}, NOW, LIVE)['id'], 'top', wait)
        self.assertLessEqual(root_value.ACCOUNT_WAIT_BACKOFF_SECONDS, 60)

    def test_equal_values_go_in_source_order(self):
        first, second = unit('a', ordinal=3), unit('b', ordinal=7)
        self.assertIs(root_value.best([second, first], {}, {}, NOW), first)


class ChooseWithRanking(unittest.TestCase):
    def test_the_best_value_wins_across_sources_where_the_cascade_served_the_oldest_source_only(self):
        cabo = unit('cabo-root', version='cabo', queue_position=(1.0, 1.0, 'cabo'))
        penoita = unit('pen-root', version='penoita', queue_position=(5.0, 5.0, 'penoita'))
        ranked = {'held': {('penoita', 'pen-root'): {'credit': 61.7}, ('cabo', 'cabo-root'): {'credit': 1.0}}, 'now': NOW}
        with patch('rockingest_engine.climb_work_order.choose', return_value=None):
            self.assertIs(schedule.choose([cabo, penoita], {}, ranked=ranked), penoita)
            self.assertIs(schedule.choose([cabo, penoita], {}), cabo, 'switch off: the oldest source only, as before')

    def test_a_retained_paid_result_still_replays_first(self):
        replay = unit('replay', ordinal=9, retained_result_retry=True)
        ranked = {'held': {('v', 'big'): {'credit': 99.0}}, 'now': NOW}
        self.assertIs(schedule.choose([unit('big'), replay], {}, ranked=ranked), replay)

    def test_a_starved_lane_keeps_its_floor_turn(self):
        read = unit('read', kind='understand', lane='advance', ordinal=4)
        ranked = {'held': {('v', 'big'): {'credit': 99.0}}, 'now': NOW}
        self.assertIs(schedule.choose([unit('big'), read], {}, starved={'advance'}, ranked=ranked), read)
        self.assertEqual(schedule.choose([unit('big'), read], {}, ranked=ranked)['id'], 'big')


LIVE = {'kind': {'review_interpretation': 37.0, 'repair_interpretation': 34.0, 'diagnose_interpretation': 64.0,
                 'understand': 727.0}, 'version': {}}  # 7-day medians on live, 2026-11-21 15:00


class SeatSeconds(unittest.TestCase):
    """One Grok seat (exclusive subscription): a choice spends seat time, not a call (16i)."""

    def test_a_long_read_costs_its_seat_time_where_per_call_it_looked_cheap(self):
        read = unit('read', kind='understand')
        review = unit('review')
        credits = {('v', 'read'): {'credit': 20.0}, ('v', 'review'): {'credit': 3.0}}
        self.assertIs(root_value.best([read, review], credits, {}, NOW), read, '16h per call: 20/2 beats 3/1')
        self.assertIs(root_value.best([read, review], credits, {}, NOW, LIVE), review, 'per seat-minute: 3/0.62 beats 20/12.7')
        self.assertAlmostEqual(root_value.expected_seconds(read, LIVE), 727 + 37)
        self.assertAlmostEqual(root_value.expected_seconds(unit('d', kind='diagnose_interpretation'), LIVE), 64 + 34 + 37)

    def test_a_27_day_review_keeps_its_place_against_fresh_reviews_in_either_unit(self):
        # 16h's approved balance (sidecar-e7): Cabo's 27-day reviews holding ~2 climbs ranked ~#10, ahead of fresh reviews
        # holding up to ~15. Per seat-minute (16i) the break-even must stay there, between 13 and 17 climbs.
        old = unit('old', waited=27)
        for known in (None, LIVE):
            for fresh_credit, winner in ((13.0, 'old'), (17.0, 'fresh')):
                credits = {('v', 'old'): {'credit': 2.0}, ('v', 'fresh'): {'credit': fresh_credit}}
                chosen = root_value.best([old, unit('fresh')], credits, {}, NOW, known)
                self.assertEqual(chosen['id'], winner, (known is not None, fresh_credit))

    def test_a_versions_own_median_counts_and_unseen_kinds_cost_the_default(self):
        known = {'kind': dict(LIVE['kind']), 'version': {('fast', 'understand'): 300.0}}
        self.assertEqual(root_value.call_seconds('understand', 'fast', known), 300.0)
        self.assertEqual(root_value.call_seconds('understand', 'other', known), 727.0)
        self.assertEqual(root_value.call_seconds('review_interpretation', 'v', {}), root_value.DEFAULT_CALL_SECONDS)
        self.assertFalse(root_value.long_call(unit('r', kind='understand', version='fast'), {'kind': {}, 'version': {('fast', 'understand'): 200.0}}))
        self.assertTrue(root_value.long_call(unit('r', kind='understand'), LIVE))

    def test_while_the_guard_holds_a_long_call_waits_and_the_rest_are_ranked(self):
        read = unit('read', kind='understand')
        review = unit('review')
        ranked = {'held': {('v', 'read'): {'credit': 500.0}, ('v', 'review'): {'credit': 1.0}}, 'now': NOW, 'durations': LIVE}
        self.assertIs(schedule.choose([read, review], {}, ranked=ranked), read, 'not held: the big read goes')
        held = dict(ranked, hold_long=True, long_running=True)
        self.assertIs(schedule.choose([read, review], {}, ranked=held), review, 'a long call already runs: the next long one waits')
        self.assertIsNone(schedule.choose([read], {}, ranked=held), 'only long work: the seat goes to the climb lane')
        # 17b: with the guard on but no long call running, one long call may run (Cabo's source readings, 363 climbs).
        self.assertIs(schedule.choose([read, review], {}, ranked=dict(ranked, hold_long=True, long_running=False)), read)
        self.assertIs(schedule.choose([read, review], {}, ranked=dict(ranked, hold_long=True)), read, 'none known running: none held')

    def test_the_floor_chooses_among_what_the_guard_leaves(self):
        read = unit('read', kind='understand', lane='advance')
        review = unit('review')
        ranked = {'held': {}, 'now': NOW, 'durations': LIVE}
        self.assertIs(schedule.choose([read, review], {}, starved={'advance'}, ranked=ranked), read)
        self.assertIs(schedule.choose([read, review], {}, starved={'advance'}, ranked=dict(ranked, hold_long=True, long_running=True)), review)
        self.assertIs(schedule.choose([read, review], {}, starved={'advance'}, ranked=dict(ranked, hold_long=True, long_running=False)), read)


class GuardDb:
    def __init__(self, waiting=True, long_seconds=0.0, rows=None, fail=False):
        self.waiting, self.long_seconds, self.rows, self.fail, self.reads, self.params = waiting, long_seconds, rows, fail, 0, None

    def transaction(self):
        return contextlib.nullcontext()

    def execute(self, sql, params=None):
        self.reads += 1
        if self.fail:
            raise RuntimeError('canceling statement due to statement timeout')
        if sql is root_value.GUARD_SQL:
            self.params = params
            rows = [{'waiting': self.waiting, 'long_seconds': self.long_seconds}]
        elif sql is root_value.DURATIONS_SQL:
            rows = self.rows or []
        else:
            raise AssertionError('unexpected query: ' + sql[:60])
        return type('Result', (), {'fetchone': lambda _s: rows[0] if rows else None, 'fetchall': lambda _s: rows})()


class LongCallGuard(unittest.TestCase):
    def setUp(self):
        root_value._guard.update(at=None, value=False)
        root_value._durations.update(at=None, value=None)

    def held(self, db, clock=lambda: 0.0):
        root_value._guard.update(at=None, value=False)
        return root_value.hold_long(db, LIVE, clock=clock)

    def test_long_calls_are_held_only_while_work_waits_and_they_already_took_their_share(self):
        share = root_value.LONG_SHARE * 3600
        self.assertTrue(self.held(GuardDb(waiting=True, long_seconds=share + 1)))
        self.assertFalse(self.held(GuardDb(waiting=True, long_seconds=share - 1)), 'under its share a long read still runs')
        self.assertFalse(self.held(GuardDb(waiting=False, long_seconds=3600)), 'nothing waiting: nothing held')
        db = GuardDb(waiting=True, long_seconds=share + 1)
        self.held(db)
        self.assertEqual(db.params, {'wait': root_value.SHORT_WAIT_SECONDS, 'long': ['understand']})

    def test_no_long_kind_reads_nothing_and_a_failed_read_holds_nothing(self):
        db = GuardDb()
        root_value._guard.update(at=None, value=False)
        self.assertFalse(root_value.hold_long(db, {'kind': {'review_interpretation': 37.0}}, clock=lambda: 0.0))
        self.assertEqual(db.reads, 0)
        self.assertFalse(self.held(GuardDb(fail=True)))

    def test_the_guard_is_reread_at_most_every_guard_seconds(self):
        db = GuardDb(waiting=True, long_seconds=3600)
        clock = iter([0.0, 10.0, root_value.GUARD_SECONDS + 1]).__next__
        root_value._guard.update(at=None, value=False)
        for _ in range(3):
            root_value.hold_long(db, LIVE, clock=clock)
        self.assertEqual(db.reads, 2)

    def test_durations_keep_kind_medians_and_a_versions_own_only_with_enough_calls(self):
        rows = [{'kind': 'understand', 'version_id': None, 'n': 31, 'p50': 727.0},
                {'kind': 'understand', 'version_id': 'cabo', 'n': 9, 'p50': 760.0},
                {'kind': 'understand', 'version_id': 'tiny', 'n': 2, 'p50': 90.0}]
        known = root_value.durations(GuardDb(rows=rows), clock=lambda: 0.0)
        self.assertEqual({k: known[k] for k in ('kind', 'version')},
                         {'kind': {'understand': 727.0}, 'version': {('cabo', 'understand'): 760.0}})
        self.assertEqual((known['provider'], known['primary'], known['primary_any']), ({}, {}, None),
                         'no provider rows: nothing keyed by provider (test_provider_durations)')
        root_value._durations.update(at=None, value=None)
        self.assertEqual(root_value.durations(GuardDb(fail=True), clock=lambda: 0.0), {}, 'a failed first read: defaults')


class SeatCapacity(unittest.TestCase):
    """Interpretation counts the seats it can actually get (16i): one while an exclusive call holds the only sign-in."""

    def capacity(self, row=None, fail=False):
        from rockingest_engine import inference_lanes

        class Db:
            def transaction(self):
                return contextlib.nullcontext()

            def execute(self, sql, params=None):
                if fail:
                    raise RuntimeError('boom')
                assert sql is inference_lanes.SEAT_SQL
                return type('Result', (), {'fetchone': lambda _s: row})()
        return inference_lanes.seat_capacity(Db(), 2)

    def test_slots_follow_exclusive_accounts(self):
        self.assertEqual(self.capacity({'exclusive': 0, 'other_accounts': 0}), (2, False))
        self.assertEqual(self.capacity({'exclusive': 1, 'other_accounts': 0}), (1, True), 'Grok renewing, alone')
        self.assertEqual(self.capacity({'exclusive': 1, 'other_accounts': 1}), (2, False), 'another account still runs')
        self.assertEqual(self.capacity(None), (2, False))
        self.assertEqual(self.capacity(fail=True), (2, False), 'a failed read counts every slot')

    def test_nothing_is_dispatched_into_a_held_seat(self):
        from rockingest_engine import inference_lanes
        with patch.object(inference_lanes, 'occupancy', return_value=(0, 1)), \
                patch.object(inference_lanes, 'queued_ahead', return_value=False), \
                patch.object(inference_lanes, 'parser_due', return_value=False), \
                patch.object(inference_lanes, 'direct_waiting', return_value=False):
            self.assertEqual(inference_lanes.interpretation_slots(object(), 0, 1, held=True), 0)
            self.assertEqual(inference_lanes.interpretation_slots(object(), 0, 1), 1, 'not held: one is queued as before')
            self.assertEqual(inference_lanes.interpretation_slots(object(), 0, 2, held=False), 1)


class CreditsDb:
    def __init__(self, rows=(), fail=False):
        self.rows, self.fail, self.reads, self.settings = list(rows), fail, 0, []

    def transaction(self):
        return contextlib.nullcontext()

    def execute(self, sql, params=None):
        rows = []
        if 'current_setting' in sql:
            rows = [{'t': '120s'}]
        elif 'set_config' in sql:
            self.settings.append(params[0])
        elif sql is root_value.CREDITS_SQL:
            self.reads += 1
            if self.fail:
                raise RuntimeError('canceling statement due to statement timeout')
            rows = self.rows
        else:
            raise AssertionError('unexpected query: ' + sql[:60])
        return type('Result', (), {'fetchone': lambda _s: rows[0] if rows else None, 'fetchall': lambda _s: rows})()


class Credits(unittest.TestCase):
    def setUp(self):
        root_value._credits.update(at=None, value=None)
        root_value._switch.update(at=None, value=False)

    def test_credits_are_read_once_per_window_under_their_own_timeout_and_the_old_one_comes_back(self):
        db = CreditsDb([{'version_id': 'v', 'root': 'r', 'credit': 2.5, 'held_any': 5, 'held_only': 1}])
        clock = iter([0.0, 10.0, root_value.ROOT_VALUE_SECONDS + 1]).__next__
        self.assertEqual(root_value.credits(db, clock=clock), {('v', 'r'): {'credit': 2.5, 'held_any': 5, 'held_only': 1}})
        root_value.credits(db, clock=clock)
        self.assertEqual(db.reads, 1)
        self.assertEqual(db.settings, [root_value.CREDIT_TIMEOUT, '120s'])
        root_value.credits(db, clock=clock)
        self.assertEqual(db.reads, 2)

    def test_a_failed_read_keeps_the_last_value_and_never_raises(self):
        self.assertIsNone(root_value.credits(CreditsDb(fail=True), clock=lambda: 0.0))
        root_value._credits.update(at=None, value={('v', 'r'): {'credit': 1.0}})
        self.assertEqual(root_value.credits(CreditsDb(fail=True), clock=lambda: 0.0), {('v', 'r'): {'credit': 1.0}})

    def test_the_switch_needs_who_and_why_and_is_read_from_its_latest_audit(self):
        with self.assertRaises(ValueError):
            root_value.switch(object(), True, '', 'req')

        class Db:
            reads = 0

            def execute(self, sql, params=None):
                Db.reads += 1
                return type('Result', (), {'fetchone': lambda _s: {'details': {'enabled': True}}})()
        clock = iter([0.0, 5.0, root_value.SWITCH_SECONDS + 1]).__next__
        self.assertTrue(root_value.enabled(Db(), clock=clock))
        self.assertTrue(root_value.enabled(Db(), clock=clock))
        self.assertEqual(Db.reads, 1)
        root_value.enabled(Db(), clock=clock)
        self.assertEqual(Db.reads, 2)


if __name__ == '__main__':
    unittest.main()


class CurrentOmissionCredit(unittest.TestCase):
    def test_direct_unanswered_location_reviews_gain_shared_credit_and_an_aged_turn(self):
        import os

        from psycopg.types.json import Jsonb
        from rockingest_engine import climb_requirements, climb_work
        from rockingest_engine.db import add_unit, connect, uid

        if os.environ.get('ENGINE_DATABASE_URL') != 'postgres://postgres@127.0.0.1/rockingest_test':
            self.skipTest('isolated PostgreSQL required')
        source, version = uid(), uid()
        root4, root6, stale = uid(), uid(), uid()
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name,climb_workflow) VALUES(%s,%s,'file','Fixture',%s)",
                       (source,source,climb_work.POLICY))
            db.execute("INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)",(version,source))
            db.execute("INSERT INTO interpretation_runs(version_id,recipe) VALUES(%s,'fixture')",(version,))

            def review(root, label, outdated=False):
                revision = uid()
                db.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state,revision_id)
                    VALUES(%s,%s,%s,'fixture','[]',1,'verifying',%s)""",(root,version,label,revision))
                return add_unit(db,version,'review_interpretation',label,
                                {'rootId':root,'revisionId':uid() if outdated else revision,'lane':'recovery'})

            p4, p6 = review(root4,'pdf:4'), review(root6,'pdf:6')
            stale_review = review(stale,'pdf:7',outdated=True)
            work_ids = []
            for n in range(8):
                work, subject = uid(), uid()
                work_ids.append(work)
                db.execute("""INSERT INTO climb_work(id,source_id,version_id,subject_id,state,generation,queued_generation,
                    completed_generation,blocker) VALUES(%s,%s,%s,%s,'blocked',7,7,7,%s)""",
                    (work,source,version,subject,Jsonb(['recovery_stalled:location'])))
                req = climb_requirements.require(db,version,f'fixture:{n}','omission:location',{},work_ids=[p4,p6,stale_review])
                db.execute("UPDATE climb_requirements SET reason='recovery_stalled:undispatched' WHERE id=%s",(req['id'],))
                climb_requirements.attach(db,work,7,[req])

            def live():
                return {(str(r['version_id']),str(r['root'])):{key:r[key] for key in ('credit','held_any','held_only')}
                        for r in db.execute(root_value.CREDITS_SQL).fetchall() if str(r['version_id'])==version}

            expected={'credit':4.,'held_any':8,'held_only':0}
            values=live()
            self.assertEqual(values,{(version,root4):expected,(version,root6):expected})
            reviews=[unit(root4,version=version,waited=.51),unit(root6,version=version,waited=.86)]
            ranked={'now':NOW,'held':values,'durations':None,'floor_room':0,'aged_floor_room':1}
            self.assertEqual(schedule.choose(reviews,{},ranked=ranked)['id'],root6)
            self.assertTrue(reviews[1]['aged_unit_floor'])

            db.execute("UPDATE units SET error_code='operator_held:fixture' WHERE id=%s",(p6,))
            db.execute("""UPDATE climb_work SET completed_generation=8 WHERE id=%s""",(work_ids[0],))
            self.assertEqual(live(),{(version,root4):{'credit':7.,'held_any':7,'held_only':7}})
            db.execute("""INSERT INTO climb_source_rebuilds(id,source_id,actor_id,reason)
                VALUES(%s,%s,%s,'fixture')""",(uid(),source,uid()))
            self.assertEqual(live(),{})
            db.rollback()

    def test_open_identity_finding_alone_credits_its_held_root(self):
        import os

        from psycopg.types.json import Jsonb
        from rockingest_engine.db import add_unit, connect, uid

        if os.environ.get('ENGINE_DATABASE_URL') != 'postgres://postgres@127.0.0.1/rockingest_test':
            self.skipTest('isolated PostgreSQL required')
        source, version, root, revision, finding, key, subject = (uid() for _ in range(7))
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','Fixture')",(source,source))
            db.execute("INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)",(version,source))
            db.execute("INSERT INTO interpretation_runs(version_id,recipe) VALUES(%s,'fixture')",(version,))
            db.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state)
                VALUES(%s,%s,'pdf:1','fixture','[]',1,'verifying')""",(root,version))
            native = add_unit(db,version,'understand','fixture',{'rootId':root})
            db.execute("""INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,'fixture','{}')""",(revision,root,native))
            db.execute("""INSERT INTO interpretation_findings(id,interpretation_id,target,property,code,details,state,
                first_revision_id,last_revision_id) VALUES(%s,%s,'target','identity','identity',%s,'open',%s,%s)""",
                (finding,root,Jsonb({'subjectKey':key}),revision,revision))
            db.execute("INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)",(subject,source))
            db.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation)
                VALUES(%s,%s,'problem','Fixture','','[]','{}')""",(key,version))
            db.execute("INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)",(key,subject))
            db.execute("INSERT INTO climb_work(id,source_id,version_id,subject_id,state,blocker) VALUES(%s,%s,%s,%s,'blocked',%s)",
                       (uid(),source,version,subject,Jsonb([f'unfinished_subject:{key}'])))

            def credits():
                return [{k: row[k] for k in ('credit','held_any','held_only')}
                        for row in db.execute(root_value.CREDITS_SQL).fetchall() if str(row['root'])==root]

            self.assertEqual(credits(),[{'credit':1.,'held_any':1,'held_only':1}])
            db.execute("UPDATE interpretation_findings SET state='resolved' WHERE id=%s",(finding,))
            self.assertEqual(credits(),[])
            db.rollback()


class FirstDefinitionCredit(unittest.TestCase):
    def test_current_first_definition_reviews_gain_credit_without_bypassing_existing_work(self):
        import os

        from psycopg.types.json import Jsonb
        from rockingest_engine import climb_requirements, climb_work
        from rockingest_engine.db import add_unit, connect, uid

        if os.environ.get('ENGINE_DATABASE_URL') != 'postgres://postgres@127.0.0.1/rockingest_test':
            self.skipTest('isolated PostgreSQL required')
        source, version, page_root, competing_root, revision, other_revision = (uid() for _ in range(6))
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name,climb_workflow) VALUES(%s,%s,'file','Fixture',%s)",
                       (source,source,climb_work.POLICY))
            db.execute("INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)",(version,source))
            db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'fixture','active')",(version,))
            for n, (root, rev) in enumerate(((page_root, revision), (competing_root, other_revision)), 1):
                db.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state,revision_id)
                    VALUES(%s,%s,%s,'fixture','[]',%s,'verifying',%s)""",(root,version,f'pdf:{n}',n,rev))
            target = 'entity:observed'
            review = add_unit(db,version,'review_interpretation','due',{'rootId':page_root,'interpretationId':page_root,
                              'revisionId':revision,'lane':'advance','targets':[target,'coverage:observed']})
            add_unit(db,version,'review_interpretation','stale',{'rootId':competing_root,'interpretationId':competing_root,
                     'revisionId':revision,'lane':'advance','targets':[target]})

            def work(label, own_climb=None, blocker=('source_definition_pending',), edge=3, edge_target=target):
                work_id, subject = uid(), uid()
                db.execute("""INSERT INTO climb_work(id,source_id,version_id,subject_id,climb_id,state,generation,
                    queued_generation,completed_generation,blocker) VALUES(%s,%s,%s,%s,%s,'waiting',3,3,3,%s)""",
                    (work_id,source,version,subject,own_climb,Jsonb(list(blocker))))
                db.execute("INSERT INTO climb_work_origins(root_id,local_id,work_id,input_sha256) VALUES(%s,%s,%s,%s)",
                           (page_root,label,work_id,'a'*64))
                req = climb_requirements.require(db,version,'native:'+label,'native',
                                                  {'rootId':page_root,'target':edge_target,'dependencySha256':'b'*64})
                climb_requirements.attach(db,work_id,edge,[req])
                return work_id, subject

            current, subject = work('current')
            extra = climb_requirements.require(db,version,'native:extra','native',
                                                {'rootId':page_root,'target':'coverage:observed','dependencySha256':'f'*64})
            climb_requirements.attach(db,current,3,[extra])
            work('missing-target', edge_target='entity:unasked')
            work('obsolete-edge', edge=2)
            work('known-owner', own_climb=uid())
            work('operator-hold', blocker=('source_definition_pending','operator_held:fixture'))

            def credits():
                return {(str(row['version_id']),str(row['root'])):{k:row[k] for k in ('credit','held_any','held_only')}
                        for row in db.execute(root_value.CREDITS_SQL).fetchall() if str(row['version_id'])==version}

            self.assertEqual(credits(),{(version,page_root):{'credit':1.,'held_any':1,'held_only':1}})
            this = unit(page_root,version=version,ordinal=2)
            competitor = unit(competing_root,version=version,ordinal=1)
            ranked = {'now':NOW,'held':{},'durations':None,'floor_room':0}
            self.assertIs(schedule.choose([competitor,this],{},ranked=ranked),competitor)
            self.assertIs(schedule.choose([competitor,this],{},ranked={**ranked,'held':credits()}),this)

            db.execute("UPDATE units SET eligible_at=now()+interval '1 minute' WHERE id=%s",(review,))
            self.assertEqual(credits(),{})
            db.execute("UPDATE units SET eligible_at=now() WHERE id=%s",(review,))
            db.execute("UPDATE sources SET climb_rollout_subjects=ARRAY[]::uuid[] WHERE id=%s",(source,))
            self.assertEqual(credits(),{})
            db.execute("UPDATE sources SET climb_rollout_subjects=ARRAY[%s]::uuid[] WHERE id=%s",(subject,source))
            self.assertEqual(len(credits()),1)
            db.execute("""INSERT INTO climb_source_rebuilds(id,source_id,actor_id,reason)
                VALUES(%s,%s,%s,'fixture')""",(uid(),source,uid()))
            self.assertEqual(credits(),{})
            db.rollback()
