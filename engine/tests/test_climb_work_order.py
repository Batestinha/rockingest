"""Scheduling synthetic climb dependencies never creates source authority."""
import copy
import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rockingest_engine import climb_work_order as order, interpretation_schedule as scheduler


def work(id, climb, blockers=1, ordinal=1, **place):
    return {'id': id, 'version_id': 'source', 'kind': 'review_interpretation', 'ordinal': ordinal,
            'input': {'rootId': id, 'lane': 'recovery', 'targets': ['entity:rock']},
            'climb_work': {climb: {'climbId': climb, 'blockers': blockers, **place}}}


class ClimbWorkOrderTests(unittest.TestCase):
    def test_rejected_review_does_not_block_its_necessary_repair(self):
        repair = work('parent', 'ready', 1); repair['kind'] = 'repair_interpretation'
        other = work('other', 'different', 3)
        history = {('source', 'parent'): {'kind': 'review_interpretation', 'outcome': 'completed',
                                         'advanced': False, 'seconds': 28, 'started': 10}}
        self.assertIs(order.choose([repair, other], history), repair)

    def test_preprovider_technical_failure_does_not_blacklist_shared_parent(self):
        repair = work('parent', 'ready', 1); repair['kind'] = 'repair_interpretation'
        other = work('other', 'different', 3)
        history = {('source', 'parent'): {'kind': 'repair_interpretation', 'outcome': 'failed',
                                         'advanced': None, 'seconds': None, 'started': 10}}
        self.assertIs(order.choose([repair, other], history), repair,
                      'A database lock failure before any native call is not semantic non-progress')

    def test_unproductive_native_retry_yields_one_turn_not_forever(self):
        retry = work('retry', 'ready', 1); other = work('other', 'different', 3)
        history = {('source', 'retry'): {'kind': retry['kind'], 'outcome': 'completed',
                   'advanced': False, 'seconds': 1, 'started': 10},
                   ('source', 'other'): {'kind': other['kind'], 'outcome': 'completed',
                   'advanced': True, 'seconds': 30, 'started': 9}}
        self.assertIs(order.choose([retry, other], history), other)
        history['source', 'other']['started'] = 11
        self.assertIs(order.choose([retry, other], history), retry,
                      'A shared parent cannot stay excluded forever after yielding actual work')

    def test_established_context_finishes_before_apparently_cheap_undiscovered_dependencies(self):
        established = work('known-checks', 'ready', 11, 100)
        discovery = work('missing-rock', 'unknown', 3, 1, discoveryPending=True)
        discovery['climb_anchor'] = {'climbId': 'unknown'}
        self.assertIs(order.choose([discovery, established]), established,
                      'Missing rock and whereabouts hide work; three errors do not mean three finishing checks')
        self.assertIs(order.choose([discovery]), discovery,
                      'Discovery keeps moving whenever established contexts cannot use the slot')

    def test_shared_work_selects_a_known_climb_before_its_undiscovered_neighbour(self):
        shared = work('shared', 'unknown', 3, discoveryPending=True)
        shared['climb_work']['ready'] = {'climbId': 'ready', 'blockers': 11, 'requiredTargets': ['entity:rock']}
        shared['climb_anchor'] = {'climbId': 'unknown'}
        self.assertEqual(order.choose([shared])['climb_focus']['climbId'], 'ready')
        shared['input']['climbContext'] = {'climbId': 'unknown'}
        self.assertEqual(order.choose([shared])['climb_focus']['climbId'], 'unknown',
                         'An existing immutable context still owns its actual work')

    def test_one_finishing_review_cannot_be_overtaken_by_new_climb_hints(self):
        closing = work('closing', 'one', 4, 100)
        closing['review_after_correction'] = True
        shared = work('shared', 'many', 1, 1)
        shared['climb_work'] = {f'many-{i}': {'climbId': f'many-{i}', 'blockers': 1} for i in range(30)}
        self.assertIs(scheduler.choose([shared, closing], {}, finish_reviews=True), closing)
        self.assertIs(scheduler.choose([shared, closing], {}, finish_reviews=False), shared,
                      'An occupied finishing-review slot leaves the other slot available for efficient work')

    def test_finishing_review_without_fresh_assembly_hints_still_gets_its_allowance(self):
        closing = work('closing', 'one', 4, 100)
        closing.pop('climb_work')
        closing['review_after_correction'] = True
        other = work('other', 'two')
        self.assertIs(scheduler.choose([other, closing], {}, finish_reviews=True), closing)

    def test_unresolved_parent_branches_keep_their_needed_checks_in_the_climbs_work(self):
        from rockingest_engine.climb_readiness import pending_climb_work
        pending={'area-a':{'read-area':{'revisionId':'revision','targets':['entity:area']}},
                 'region':{'read-area':{'revisionId':'revision','targets':['entity:region']}}}
        parents={'sector':{'area-a','area-b'},'area-a':{'region'},'area-b':{'region'},'region':{'sector'}}
        before=copy.deepcopy(parents)
        actual=pending_climb_work(['sector'],pending,parents)
        self.assertEqual(actual,{'read-area':{'revisionId':'revision','targets':['entity:area','entity:region']}})
        self.assertEqual(parents,before,'A scheduling closure cannot resolve or rewrite source parents')

    def test_finish_a_runnable_climb_before_rotating_to_many_incomplete_pages(self):
        close = work('close', 'climb-a', 1, 20)
        far = work('far', 'climb-b', 5, 1)
        self.assertIs(scheduler.choose([far, close], {}), close)

    def test_a_waiting_climb_never_reserves_the_free_slot(self):
        available = work('ready', 'next', sectorId='near')
        available['climb_anchor'] = {'climbId': 'running-or-delayed', 'sectorId': 'near'}
        self.assertIs(order.choose([available]), available)
        self.assertIsNone(order.choose([]))

    def test_switching_prefers_same_rock_then_sector_then_area(self):
        anchor = {'climbId': 'done', 'rockId': 'rock', 'sectorId': 'sector', 'areaId': 'area'}
        same_rock = work('rock', 'z-rock', rockId='rock', sectorId='sector', areaId='area', ordinal=9)
        same_sector = work('sector', 'y-sector', rockId='other', sectorId='sector', areaId='area', ordinal=5)
        same_area = work('area', 'a-area', sectorId='other', areaId='area', ordinal=1)
        rows = [same_area, same_sector, same_rock]
        for row in rows:
            row['climb_anchor'] = anchor
        self.assertIs(order.choose(rows), same_rock)
        self.assertIs(order.choose(rows[:2]), same_sector)

    def test_available_source_positions_prefer_nearby_sectors_within_the_area(self):
        near = work('near', 'z', areaId='area', point=[-9.49, 38.79], ordinal=10)
        far = work('far', 'a', areaId='area', point=[-9.30, 38.79], ordinal=1)
        for row in (near, far):
            row['climb_anchor'] = {'climbId': 'done', 'areaId': 'area', 'point': [-9.50, 38.79]}
        self.assertIs(order.choose([far, near]), near)

    def test_shared_parent_or_topo_can_finish_several_climbs_at_the_same_cost(self):
        neighbour = work('neighbour', 'one', rockId='rock')
        neighbour['climb_anchor'] = {'climbId': 'done', 'rockId': 'rock'}
        shared = work('shared', 'many-0', 1, 20)
        shared['climb_work'] = {f'many-{i}': {'climbId': f'many-{i}', 'blockers': 1} for i in range(8)}
        self.assertIs(order.choose([neighbour, shared]), shared)

    def test_broad_unfinished_guidebook_cannot_continually_overtake_a_finishable_climb(self):
        close = work('close', 'one', 1, 100)
        broad = work('broad', 'many-0', 4, 1)
        broad['climb_work'] = {f'many-{i}': {'climbId': f'many-{i}', 'blockers': 4} for i in range(100)}
        for candidate in (close, broad):
            candidate['climb_anchor'] = {'climbId': 'many-0'}
        self.assertIs(order.choose([broad, close]), close,
                      'An endless supply of broad partial progress must not postpone the first completed climb')

    def test_many_shared_dependencies_have_bounded_ranking_cost(self):
        # A 256-job live window spent over 60 s repeatedly selecting the same
        # context inside each benefit calculation, holding the source lock.
        broad = [work('photo-'+str(i), 'shared', 3, i) for i in range(32)]
        for candidate in broad:
            candidate['climb_work'] = {str(n): {'climbId': str(n), 'blockers': 3} for n in range(256)}
        close = work('finish', 'ready', 1, 1000)
        original = copy.deepcopy([c['input'] for c in [*broad, close]])
        proximity = order.proximity; calls = 0
        def bounded(info, anchor):
            nonlocal calls
            calls += 1
            if calls > 20000:
                self.fail('Scheduling must not rescan every shared context for each dependent climb')
            return proximity(info, anchor)
        with patch.object(order, 'proximity', side_effect=bounded):
            self.assertIs(order.choose([*broad, close]), close)
        self.assertEqual([c['input'] for c in [*broad, close]], original)

    def test_single_climb_question_cannot_borrow_a_neighbours_completion_cost(self):
        question = work('question', 'actual-climb', 8)
        question['kind'] = 'climb_assess'
        question['input']['climb'] = {'id': 'actual-climb'}
        question['climb_work'].update({str(n): {'climbId': str(n), 'blockers': 1} for n in range(100)})
        close = work('photo', 'ready', 1, 1000)
        self.assertEqual(order.choose([question])['climb_focus']['climbId'], 'actual-climb')
        self.assertIs(order.choose([question, close]), close)
        question['climb_work']['actual-climb']['blockers'] = 1
        close['climb_anchor'] = {'climbId': 'ready'}
        self.assertIs(order.choose([question, close]), close,
                      'One climb-specific question must not claim 100 unrelated completions')

    def test_shared_sector_question_can_still_help_multiple_climbs(self):
        question = work('sector', 'one', 1, 1000)
        question['input']['climb'] = {'id': 'shared-sector', 'kind': 'SECTOR'}
        question['climb_work']['two'] = {'climbId': 'two', 'blockers': 1}
        self.assertIs(order.choose([work('single', 'neighbour'), question]), question)

    def test_photo_localization_siblings_count_before_shared_completion_benefit(self):
        review = work('review', 'ready', 1, 1000)
        region = work('region', 'many', 1, 1)
        region['climb_work'] = {str(n): {'climbId': str(n), 'blockers': 1} for n in range(15)}
        region['preparation_steps'] = 7
        self.assertIs(order.choose([region, review]), review,
                      'Seven pending native calls are not one finishing photo review')
        self.assertIs(order.choose([region]), region,
                      'An unfinished localization plan remains runnable')
        region['preparation_steps'] = 1
        self.assertIs(order.choose([region, review]), region,
                      'Shared completion benefit returns when its siblings have finished')

    def test_immutable_scope_cannot_claim_a_whole_shared_roots_completion_cost(self):
        close = work('close', 'neighbour', 1, 100)
        partial = work('partial', 'one', 1, 1)
        needed = ['entity:rock', 'entity:sector', 'feature:photo', 'coverage:image']
        partial['climb_work'] = {str(i): {'climbId': str(i), 'blockers': 1,
                                        'requiredTargets': needed} for i in range(20)}
        partial['input'].update(scope=['entity:rock'], climbContext={'climbId': '0'})
        self.assertIs(order.choose([partial, close]), close)

    def test_scoped_work_retains_its_actual_climb_when_another_neighbour_has_priority(self):
        scoped = work('scoped', 'one', 2)
        scoped['climb_work']['other'] = {'climbId': 'other', 'blockers': 1}
        scoped['input']['climbContext'] = {'climbId': 'one'}
        scoped['climb_anchor'] = {'climbId': 'other'}
        self.assertIs(order.choose([scoped]), scoped)
        self.assertEqual(scoped['climb_focus']['climbId'], 'one')

    def test_a_shorter_ready_job_may_take_precedence_using_actual_turn_duration(self):
        neighbour = work('slow', 'one', rockId='rock')
        neighbour['climb_anchor'] = {'climbId': 'done', 'rockId': 'rock'}
        faster = work('fast', 'two', 2, 20)
        history = {('source', 'slow'): {'seconds': 120}, ('source', 'fast'): {'seconds': 10}}
        self.assertIs(order.choose([neighbour, faster], history), faster)

    def test_unproductive_turn_loses_preference_without_losing_fair_fallback(self):
        stuck = work('stuck', 'one', 1)
        next_climb = work('next', 'two', 3)
        history = {('source', 'stuck'): {'advanced': False, 'seconds': 1}}
        self.assertIs(order.choose([stuck, next_climb], history), next_climb)
        self.assertIsNone(order.choose([stuck], history))
        self.assertIs(scheduler.choose([stuck], {}, history=history), stuck)

    def test_original_inputs_source_order_and_paid_replays_are_preserved(self):
        first = work('first', 'one', 4)
        later = work('later', 'two', 1)
        first['queue_position'], later['queue_position'] = (1,), (2,)
        before = [copy.deepcopy(c['input']) for c in (first, later)]
        self.assertIs(scheduler.choose([later, first], {}), first)
        later['retained_result_retry'] = True
        self.assertIs(scheduler.choose([first, later], {}), later)
        self.assertEqual([c['input'] for c in (first, later)], before)


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class ClimbWorkPersistenceTests(unittest.TestCase):
    def setUp(self):
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''
            CREATE TEMP TABLE climb_assemblies(id uuid,version_id uuid,climb_id text,state text,
                candidate jsonb,created_at timestamptz DEFAULT now());
            CREATE TEMP TABLE units(id uuid,version_id uuid,kind text,input_key text,ordinal bigint,attempt integer DEFAULT 0,
                input jsonb,receipt jsonb,workflow_id text,retry_at timestamptz);
            CREATE TEMP TABLE facts(id uuid,field text,subject_key text,ready boolean DEFAULT false,
                superseded boolean DEFAULT false,removed boolean DEFAULT false);
            CREATE TEMP TABLE interpretation_publications(interpretation_id uuid,fact_id uuid,target text);
            CREATE TEMP TABLE source_entity_bindings(entity_key text,source_subject_id uuid);
            CREATE TEMP TABLE interpretation_reconciliations(interpretation_id uuid,field text);
            CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,
                created_at timestamptz DEFAULT now());
            CREATE TEMP TABLE execution_spans(id uuid,unit_id uuid,version_id uuid,outcome text,
                started_at timestamptz,finished_at timestamptz,heartbeat_at timestamptz);
            CREATE TEMP TABLE agent_attempts(unit_id uuid,created_at timestamptz,finished_at timestamptz,reused_from_id uuid);
        ''')
        self.version, self.root, self.subject, self.revision = [str(uuid4()) for _ in range(4)]

    def assembly(self, climb='one', subject=None, blockers=1, **place):
        record = {'id': climb, 'fields': {'kind': 'PROBLEM', 'climb': place,
                                         'spatial': {'point': {'coordinates': [-9.5, 38.8]}}}}
        data = {'dependencies': [subject or self.subject], 'errors': [f'pending:{i}' for i in range(blockers)],
                'records': [record], 'requiredWork': {self.root: {
                    'revisionId': self.revision, 'targets': ['entity:rock']}}}
        self.db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,state,candidate) VALUES(%s,%s,%s,'pending',%s)",
                        (str(uuid4()), self.version, climb, Jsonb(data)))

    def publication(self, field='name', ready=False):
        fact = str(uuid4())
        self.db.execute('INSERT INTO source_entity_bindings VALUES(%s,%s)', (fact, self.subject))
        self.db.execute('INSERT INTO facts(id,field,subject_key,ready) VALUES(%s,%s,%s,%s)', (fact, field, fact, ready))
        self.db.execute("INSERT INTO interpretation_publications VALUES(%s,%s,'entity:rock')", (self.root, fact))
        return fact

    def candidate(self, **data):
        return {'id': str(uuid4()), 'version_id': self.version, 'kind': 'review_interpretation', 'ordinal': 1,
                'input': {'rootId': self.root, 'revisionId': self.revision, **data}}

    def test_only_current_required_dependencies_gain_priority_and_inputs_are_unchanged(self):
        self.assembly(rockId='rock', sectorId='sector')
        fact = self.publication()
        candidate = self.candidate(targets=['entity:rock'])
        before = copy.deepcopy(candidate['input'])
        order.annotate(self.db, [candidate])
        self.assertEqual(candidate['climb_work']['one']['rockId'], 'rock')
        self.assertEqual(candidate['input'], before)
        for change in ({'revisionId': str(uuid4())}, {'rootId': str(uuid4())}, {'targets': ['claim:grade']}):
            with self.subTest(change=change):
                fresh = self.candidate(**{'targets': ['entity:rock'], **change})
                order.annotate(self.db, [fresh])
                self.assertNotIn('climb_work', fresh)
        self.assertEqual(self.db.execute('SELECT count(*) n FROM facts').fetchone()['n'], 1)
        self.assertEqual(self.db.execute('SELECT count(*) n FROM audit').fetchone()['n'], 0)

    def test_unknown_physical_context_is_discovery_not_a_small_completed_inventory(self):
        self.assembly(); candidate = self.candidate(targets=['entity:rock'])
        for error in ('physical_rock_unresolved', 'climb_location_not_established'):
            self.db.execute("UPDATE climb_assemblies SET candidate=jsonb_set(candidate,'{errors}',%s)",
                            (Jsonb([error]),))
            order.annotate(self.db, [candidate])
            self.assertTrue(candidate['climb_work']['one'].get('discoveryPending'), error)
        self.db.execute("UPDATE climb_assemblies SET candidate=jsonb_set(candidate,'{errors}',%s)",
                        (Jsonb(['unfinished_subject:'+self.subject]),))
        order.annotate(self.db, [candidate])
        self.assertFalse(candidate['climb_work']['one']['discoveryPending'])

    def test_known_rock_parent_repair_can_finish_before_a_larger_established_branch(self):
        self.assembly(rockId='known-rock',sectorId='known-sector')
        for error in ('source_parent_unresolved','source_parent_conflict:sector'):
            with self.subTest(error=error):
                self.db.execute("UPDATE climb_assemblies SET candidate=jsonb_set(candidate,'{errors}',%s)",
                                (Jsonb([error]),))
                repair=self.candidate(targets=['entity:rock'])
                before=copy.deepcopy(repair['input'])
                order.annotate(self.db,[repair])
                larger=work('large-cliff','other',10)
                self.assertIs(order.choose([larger,repair]),repair,
                              'An explicit ancestry repair must compete by actual remaining work')
                self.assertEqual(repair['input'],before)
                self.assertEqual(self.db.execute('SELECT count(*) n FROM audit').fetchone()['n'],0)

    def test_selected_context_keeps_its_climb_across_correction_revisions(self):
        self.assembly(rockId='rock', sectorId='sector')
        candidate = self.candidate(revisionId=str(uuid4()), targets=['entity:rock'],
            climbContext={'policy': 'climb-context-work-v1', 'rootId': self.root,
                          'climbId': 'one', 'targets': ['entity:rock']})
        before = copy.deepcopy(candidate['input'])
        order.annotate(self.db, [candidate])
        self.assertIn('climb_work', candidate)
        self.assertEqual(candidate['climb_work']['one']['requiredRevisionId'], candidate['input']['revisionId'])
        self.assertEqual(candidate['climb_work']['one']['sectorId'], 'sector')
        self.assertEqual(candidate['input'], before)
        self.db.execute("UPDATE climb_assemblies SET state='ready'")
        candidate.pop('climb_work');candidate.pop('climb_anchor')
        order.annotate(self.db, [candidate])
        self.assertNotIn('climb_work', candidate)

    def test_scoped_repair_cannot_take_an_unrelated_dependencies_priority(self):
        self.assembly()
        candidate = self.candidate(scope=['entity:unrelated'])
        candidate['kind'] = 'repair_interpretation'
        order.annotate(self.db, [candidate])
        self.assertNotIn('climb_work', candidate)

    def test_unstarted_native_plan_can_checkpoint_for_a_required_climb_dependency(self):
        self.assembly()
        candidate=self.candidate(scope=['entity:unrelated'],repairPlan=[{
            'targets':['entity:later'],'evidence':['original'],'instructions':'Inspect the later original.'}])
        candidate['kind']='repair_interpretation'
        before=copy.deepcopy(candidate['input'])
        order.annotate(self.db,[candidate])
        self.assertIn('climb_work',candidate)
        self.assertTrue(candidate['climb_work']['one']['nativePlanCheckpoint'])
        self.assertEqual(order.choose([candidate])['climb_focus']['climbId'],'one')
        self.assertEqual(candidate['input'],before,'Queue hints cannot edit the saved native plan')

    def test_paid_plan_or_human_feedback_cannot_gain_checkpoint_priority(self):
        self.assembly()
        for held in ('paid','feedback','running','climb'):
            candidate=self.candidate(scope=['entity:unrelated'],repairPlan=[])
            candidate['kind']='repair_interpretation'
            if held=='paid':
                self.db.execute('INSERT INTO agent_attempts VALUES(%s,now(),now(),NULL)',(candidate['id'],))
            elif held=='feedback':candidate['input']['feedbackId']='human'
            elif held=='running':candidate['workflow_id']='reserved'
            else:candidate['input']['climbContext']={'policy':'climb-context-work-v1','climbId':'other',
                'rootId':self.root,'targets':['entity:unrelated']}
            order.annotate(self.db,[candidate])
            self.assertNotIn('climb_work',candidate,held)

    def test_verified_requirements_do_not_promote_an_optional_review(self):
        self.assembly(); self.publication(ready=True)
        candidate = self.candidate(targets=['claim:grade'])
        order.annotate(self.db, [candidate])
        self.assertNotIn('climb_work', candidate)
        candidate = self.candidate(targets=['entity:rock'])
        order.annotate(self.db, [candidate])
        self.assertIn('climb_work', candidate, 'An explicit current identity recheck still matters')
        self.db.execute("UPDATE climb_assemblies SET candidate=jsonb_set(candidate,'{requiredWork}','{}'::jsonb)")
        candidate = self.candidate(targets=['entity:rock'])
        order.annotate(self.db, [candidate])
        self.assertNotIn('climb_work', candidate, 'A context mention is absent from actual readiness obligations')

    def test_completed_latest_assembly_does_not_retain_older_pending_priority(self):
        self.assembly()
        row = self.db.execute('SELECT * FROM climb_assemblies').fetchone()
        self.db.execute("INSERT INTO climb_assemblies VALUES(%s,%s,%s,'ready',%s,now()+interval '1 second')",
                        (str(uuid4()), self.version, 'one', Jsonb(row['candidate'])))
        candidate = self.candidate(targets=['entity:rock'])
        order.annotate(self.db, [candidate])
        self.assertNotIn('climb_work', candidate)

    def test_admitted_neighbourhood_survives_reloading_without_accepting_anything(self):
        self.assembly(rockId='rock', sectorId='sector'); self.publication()
        first = self.candidate(targets=['entity:rock'])
        order.annotate(self.db, [first]); selected = order.choose([first])
        order.record_admission(self.db, selected)
        next_unit = self.candidate(targets=['entity:rock'])
        order.annotate(self.db, [next_unit])
        self.assertEqual(next_unit['climb_anchor']['climbId'], 'one')
        self.assertEqual(next_unit['climb_anchor']['sectorId'], 'sector')
        receipt = self.db.execute('SELECT details FROM audit').fetchone()['details']
        self.assertFalse(receipt['acceptedCoverage'])
        self.assertFalse(self.db.execute('SELECT ready FROM facts').fetchone()['ready'])

    def test_media_lane_uses_ready_dependencies_and_skips_running_or_delayed_neighbours(self):
        near_subject, other_subject = str(uuid4()), str(uuid4())
        self.assembly('near', near_subject, sectorId='sector')
        self.assembly('other', other_subject, sectorId='distant')
        ids = [str(uuid4()) for _ in range(2)]
        for index, subject in enumerate((other_subject, near_subject)):
            self.db.execute("INSERT INTO units(id,version_id,kind,ordinal,input) VALUES(%s,%s,'climb_topo_verify',%s,%s)",
                            (ids[index], self.version, index, Jsonb({'subjectIds': [subject], 'images': ['unchanged']})))
        self.db.execute('INSERT INTO audit(action,resource_id,details) VALUES(%s,%s,%s)',
                        (order.ACTION, self.version, Jsonb({'policy': order.POLICY, 'focus': {'climbId': 'done', 'sectorId': 'sector'}})))
        first = self.db.execute('SELECT * FROM units WHERE id=%s', (ids[0],)).fetchone()
        chosen = order.preparation(self.db, first, ['climb_topo_verify'])
        self.assertEqual(str(chosen['id']), ids[1])
        self.assertEqual(chosen['input']['images'], ['unchanged'])
        for condition in ("retry_at=now()+interval '1 hour'", "workflow_id='running'"):
            self.db.execute('UPDATE units SET retry_at=NULL,workflow_id=NULL')
            self.db.execute('UPDATE units SET '+condition+' WHERE id=%s', (ids[1],))
            self.assertEqual(str(order.preparation(self.db, first, ['climb_topo_verify'])['id']), ids[0])
        self.assertTrue(all(r['receipt'] is None for r in self.db.execute('SELECT receipt FROM units').fetchall()))

    def test_media_cost_counts_only_unfinished_members_of_the_exact_native_plan(self):
        broad, near = str(uuid4()), str(uuid4())
        self.assembly('many', broad)
        self.assembly('ready', near)
        plan, review, orphan, foreign = [str(uuid4()) for _ in range(4)]
        parts = [str(uuid4()) for _ in range(9)]
        region = {'subjectIds': [broad], 'images': ['immutable-original'],
                  'topoVerification': {'stage': 'ink_region', 'planId': plan}}
        for n, identifier in enumerate([*parts, orphan, foreign]):
            self.db.execute('''INSERT INTO units(id,version_id,kind,ordinal,input,receipt)
                VALUES(%s,%s,'climb_topo_verify',%s,%s,%s)''',
                (identifier, str(uuid4()) if identifier==foreign else self.version, n, Jsonb(region),
                 Jsonb({'native': 'finished'}) if n in (7,8) else None))
        self.db.execute('''INSERT INTO units(id,version_id,kind,ordinal,input,receipt)
            VALUES(%s,%s,'climb_topo_verify',-1,%s,%s)''',
            (plan,self.version,Jsonb({'topoVerification':{'stage':'ink_regions'}}),
             Jsonb({'parts':[*parts,foreign]})))
        self.db.execute('''INSERT INTO units(id,version_id,kind,ordinal,input)
            VALUES(%s,%s,'climb_topo_verify',100,%s)''',
            (review,self.version,Jsonb({'subjectIds':[near]})))
        first=self.db.execute('SELECT * FROM units WHERE id=%s',(parts[0],)).fetchone()
        self.assertEqual(str(order.preparation(self.db,first,['climb_topo_verify'])['id']),review)
        self.db.execute("UPDATE units SET retry_at=now()+interval '1 hour' WHERE id=%s",(review,))
        chosen=order.preparation(self.db,first,['climb_topo_verify'])
        self.assertEqual(chosen['preparation_steps'],7,
                         'Completed parts, other versions and unlisted jobs cannot inflate remaining work')
        self.assertEqual(chosen['input'],region,'Scheduling does not change a native request')
        order.record_admission(self.db,chosen)
        audit=self.db.execute('SELECT details FROM audit ORDER BY id DESC LIMIT 1').fetchone()['details']
        self.assertEqual(audit['preparationSteps'],7)
        self.assertFalse(audit['acceptedCoverage'])
        self.db.execute("UPDATE units SET receipt='{}' WHERE id=ANY(%s::uuid[])",(parts[1:7],))
        self.db.execute('UPDATE units SET retry_at=NULL WHERE id=%s',(review,))
        chosen=order.preparation(self.db,first,['climb_topo_verify'])
        self.assertEqual(str(chosen['id']),parts[0])
        self.assertEqual(chosen['preparation_steps'],1,'Each admission reads current native completions')

    def test_large_media_queue_still_prefers_finishing_a_climb(self):
        near, broad = str(uuid4()), str(uuid4())
        self.assembly('finishable', near, blockers=1)
        self.assembly('unfinished', broad, blockers=5)
        ids = [str(uuid4()) for _ in range(300)]
        with self.db.cursor() as cursor:
            cursor.executemany('''INSERT INTO units(id,version_id,kind,ordinal,input)
                VALUES(%s,%s,'climb_topo_verify',%s,%s)''',
                [(identifier, self.version, n, Jsonb({'subjectIds': [near if n == 200 else broad],
                    'images': ['immutable-original']})) for n, identifier in enumerate(ids)])
        first = self.db.execute('SELECT * FROM units WHERE id=%s', (ids[0],)).fetchone()
        chosen = order.preparation(self.db, first, ['climb_topo_verify'])
        self.assertEqual(str(chosen['id']), ids[200],
                         'A large queue cannot turn off completion preference inside its bounded window')
        self.assertEqual(chosen['input'], {'subjectIds': [near], 'images': ['immutable-original']})
        for condition in ("retry_at=now()+interval '1 hour'", "workflow_id='running'"):
            self.db.execute('UPDATE units SET retry_at=NULL,workflow_id=NULL WHERE id=%s', (ids[200],))
            self.db.execute('UPDATE units SET '+condition+' WHERE id=%s', (ids[200],))
            self.assertEqual(str(order.preparation(self.db, first, ['climb_topo_verify'])['id']), ids[0])

    def test_a_newer_kind_of_question_is_not_hidden_behind_a_full_photo_window(self):
        near, broad = str(uuid4()), str(uuid4())
        self.assembly('finishable', near, blockers=1)
        self.assembly('unfinished', broad, blockers=5)
        photos = [str(uuid4()) for _ in range(300)]
        with self.db.cursor() as cursor:
            cursor.executemany('''INSERT INTO units(id,version_id,kind,ordinal,input)
                VALUES(%s,%s,'climb_topo_verify',%s,%s)''',
                [(identifier, self.version, n, Jsonb({'subjectIds': [broad], 'images': ['immutable-original']}))
                 for n, identifier in enumerate(photos)])
        question = str(uuid4())
        self.db.execute('''INSERT INTO units(id,version_id,kind,ordinal,input) VALUES(%s,%s,'climb_assess',5000,%s)''',
                        (question, self.version, Jsonb({'subjectIds': [near], 'elements': ['name']})))
        first = self.db.execute('SELECT * FROM units WHERE id=%s', (photos[0],)).fetchone()
        chosen = order.preparation(self.db, first, ['climb_topo_verify', 'climb_assess'])
        self.assertEqual(str(chosen['id']), question,
                         'Kinds share the bounded window: 300 older photo parts cannot hide a finishing question')
        self.db.execute("UPDATE units SET workflow_id='running' WHERE id=%s", (question,))
        self.assertEqual(str(order.preparation(self.db, first, ['climb_topo_verify', 'climb_assess'])['id']), photos[0])

    def test_shared_and_finishing_checks_remain_visible_beyond_a_full_photo_window(self):
        root, asset, outline, inventory, ready_root, review = [str(uuid4()) for _ in range(6)]
        self.db.execute('''INSERT INTO units(id,version_id,kind,input_key,ordinal,input,receipt)
            VALUES(%s,%s,'climb_topo_cleanup','photo-root',1,%s,'{}')''',
            (root, self.version, Jsonb({'assetId': asset})))
        photos = [str(uuid4()) for _ in range(300)]
        with self.db.cursor() as cursor:
            cursor.executemany('''INSERT INTO units(id,version_id,kind,ordinal,input)
                VALUES(%s,%s,'climb_topo_verify',%s,%s)''',
                [(identifier, self.version, n + 1000, Jsonb({'assetId': asset,
                    'cleanupRootKey': 'photo-root', 'topoVerification': {'stage': 'ink_region'}}))
                 for n, identifier in enumerate(photos)])
        for identifier, kind, ordinal in ((inventory, 'climb_inventory_verify', 500),
                                           (outline, 'climb_outline_verify', 600)):
            self.db.execute('INSERT INTO units(id,version_id,kind,ordinal,input) VALUES(%s,%s,%s,%s,%s)',
                (identifier, self.version, kind, ordinal, Jsonb({'proposal': 'immutable synthetic proposal'})))
        self.db.execute('''INSERT INTO units(id,version_id,kind,input_key,ordinal,input,receipt)
            VALUES(%s,%s,'climb_topo_cleanup','ready-photo',700,%s,'{}')''',
            (ready_root, self.version, Jsonb({'assetId': asset})))
        self.db.execute('''INSERT INTO units(id,version_id,kind,ordinal,input)
            VALUES(%s,%s,'climb_topo_verify',2000,%s)''', (review, self.version, Jsonb({
                'assetId': asset, 'cleanupRootKey': 'ready-photo', 'topoVerification': {'stage': 'review'}})))
        first = self.db.execute('SELECT * FROM units WHERE id=%s', (photos[0],)).fetchone()
        kinds = ['climb_topo_verify', 'climb_outline_verify', 'climb_inventory_verify']

        def selected():
            before = self.db.execute('SELECT * FROM units ORDER BY ordinal').fetchall()
            chosen = order.preparation(self.db, first, kinds)
            self.assertEqual(self.db.execute('SELECT * FROM units ORDER BY ordinal').fetchall(), before,
                             'Admission changes no input, receipt, retry, workflow or attempt')
            self.assertIsNone(chosen['receipt'], 'Queue preference grants no acceptance')
            return str(chosen['id'])

        self.assertEqual(selected(), outline, 'The whole-source prerequisite retains first preference')
        for condition in ("retry_at=now()+interval '1 hour'", "workflow_id='running'", "receipt='{}'"):
            self.db.execute('UPDATE units SET retry_at=NULL,workflow_id=NULL,receipt=NULL WHERE id=%s', (outline,))
            self.db.execute('UPDATE units SET '+condition+' WHERE id=%s', (outline,))
            self.assertEqual(selected(), inventory, 'A required sector check cannot disappear behind 300 photo descendants')
            self.db.execute('UPDATE units SET '+condition+' WHERE id=%s', (inventory,))
            self.assertEqual(selected(), review, 'An independent whole-photo review must reach the finishing heuristic')
            self.db.execute('UPDATE units SET '+condition+' WHERE id=%s', (review,))
            self.assertEqual(selected(), photos[0], 'Ineligible prerequisites leave the photo queue moving')
            self.db.execute('UPDATE units SET retry_at=NULL,workflow_id=NULL,receipt=NULL WHERE id=ANY(%s::uuid[])',
                            ([inventory, review],))

    def test_topo_followups_keep_the_photo_position_in_a_large_queue(self):
        root, followup, asset = [str(uuid4()) for _ in range(3)]
        original = {'assetId': asset, 'images': ['immutable-original']}
        self.db.execute('''INSERT INTO units(id,version_id,kind,input_key,ordinal,input,receipt)
            VALUES(%s,%s,'climb_topo_cleanup','photo-root',1,%s,'{}')''',
            (root, self.version, Jsonb(original)))
        waiting = [str(uuid4()) for _ in range(300)]
        with self.db.cursor() as cursor:
            cursor.executemany('''INSERT INTO units(id,version_id,kind,ordinal,input)
                VALUES(%s,%s,'climb_topo_verify',%s,'{}')''',
                [(identifier, self.version, n + 10) for n, identifier in enumerate(waiting)])
        data = {**original, 'cleanupRootKey': 'photo-root', 'repairRound': 1,
                'topoVerification': {'stage': 'ink_region'}}
        self.db.execute('''INSERT INTO units(id,version_id,kind,ordinal,input)
            VALUES(%s,%s,'climb_topo_verify',1000,%s)''', (followup, self.version, Jsonb(data)))
        first = self.db.execute('SELECT * FROM units WHERE id=%s', (waiting[0],)).fetchone()
        chosen = order.preparation(self.db, first, ['climb_topo_verify'])
        self.assertEqual(str(chosen['id']), followup,
                         'A continuation must not fall beyond the bounded candidate window')
        self.assertEqual(chosen['input'], data)
        self.assertIsNone(chosen['receipt'])
        for condition in ("retry_at=now()+interval '1 hour'", "workflow_id='running'"):
            self.db.execute('UPDATE units SET retry_at=NULL,workflow_id=NULL WHERE id=%s', (followup,))
            self.db.execute('UPDATE units SET '+condition+' WHERE id=%s', (followup,))
            self.assertEqual(str(order.preparation(self.db, first, ['climb_topo_verify'])['id']), waiting[0])
        self.db.execute('UPDATE units SET retry_at=NULL,workflow_id=NULL WHERE id=%s', (followup,))
        for change in ({'assetId': str(uuid4())}, {'cleanupRootKey': 'another-photo'}):
            self.db.execute('UPDATE units SET input=%s WHERE id=%s', (Jsonb({**data, **change}), followup))
            self.assertEqual(str(order.preparation(self.db, first, ['climb_topo_verify'])['id']), waiting[0])
        self.db.execute('UPDATE units SET input=%s WHERE id=%s', (Jsonb(data), followup))
        for column, value in (('version_id', str(uuid4())), ('kind', 'climb_photo_check'), ('receipt', None)):
            with self.subTest(column=column):
                self.db.execute('SAVEPOINT wrong_root')
                self.db.execute('UPDATE units SET '+column+'=%s WHERE id=%s', (value, root))
                self.assertEqual(str(order.preparation(self.db, first, ['climb_topo_verify'])['id']), waiting[0])
                self.db.execute('ROLLBACK TO SAVEPOINT wrong_root')
        self.assertEqual(self.db.execute('SELECT input FROM units WHERE id=%s', (followup,)).fetchone()['input'], data)

    def test_oversized_hint_inventory_falls_back_without_dropping_or_editing_work(self):
        self.assembly(); self.publication()
        candidate = self.candidate(targets=['entity:rock'])
        before = copy.deepcopy(candidate)
        with patch.object(order, 'MAX_CLIMBS', 0):
            order.annotate(self.db, [candidate])
        self.assertEqual(candidate, before)

    def test_cost_estimate_uses_paid_native_time_not_the_short_commit_replay(self):
        candidate=self.candidate(targets=['entity:rock'])
        self.db.execute("INSERT INTO units(id,version_id,kind,ordinal,input,receipt) VALUES(%s,%s,'review_interpretation',1,%s,%s)",
                        (candidate['id'],self.version,Jsonb(candidate['input']),Jsonb({'progress':{'advanced':True}})))
        for start,end in ((23,1),(1,0)):
            self.db.execute("INSERT INTO execution_spans VALUES(%s,%s,%s,'completed',now()-%s*interval '1 second',now()-%s*interval '1 second',now())",
                            (str(uuid4()),candidate['id'],self.version,start,end))
        self.db.execute("INSERT INTO agent_attempts VALUES(%s,now()-interval '23 seconds',now()-interval '1 second',NULL)",(candidate['id'],))
        self.db.execute("INSERT INTO agent_attempts VALUES(%s,now()-interval '1 second',now(),%s)",(candidate['id'],str(uuid4())))
        actual=scheduler.served_history(self.db,[candidate])[(self.version,self.root)]
        self.assertEqual(actual['seconds'],22)
        self.assertTrue(actual['advanced'])


class SharedSectorQuestionsEnterTheWindow(unittest.TestCase):
    """Cabo, 2026-11-20: Adraga's approach question held all 7 of its climbs, blocked on nothing else, but waited behind
    ~5,000 older single-climb questions; the window took the lowest ordinals of each kind."""
    def test_a_question_listed_by_several_climbs_of_its_sector_ranks_beside_the_whole_photo_reviews(self):
        from rockingest_engine import climb_work_order as order
        seen = []

        class Db:
            def execute(self, sql, params=None):
                seen.append((sql, params))

                class R:
                    def fetchall(self):
                        return []
                return R()
        first = {'id': 'u', 'kind': 'climb_assess', 'version_id': 'v'}
        order._shared.clear()
        self.addCleanup(order._shared.clear)
        self.assertIsNone(order.preparation(Db(), first, ['climb_assess', 'climb_verify_absence']))
        # The shared set is its own read, cached per version (shared_questions, 16i); the window ranks with it.
        sql, params = seen[0]
        self.assertIn("cr.kind IN ('omission:approach','omission:location')", sql, 'sector-scoped elements only')
        self.assertIn('HAVING count(DISTINCT cw.id)>=2', sql, 'listed by several climbs: a shared question')
        self.assertEqual(params, ('v',))
        sql, params = seen[1]
        self.assertIn('WHEN s.id IS NOT NULL THEN 2', sql)
        self.assertIn('ORDER BY e.access DESC NULLS LAST,e.climbs DESC NULLS LAST', sql, 'access first, then the climbs it holds')
        self.assertNotIn("input->>'assessmentScope'", sql, 'never read from the 15-25 KB inputs')
        self.assertEqual(params['version'], 'v')
