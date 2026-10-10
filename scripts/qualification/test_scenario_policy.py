import copy
from datetime import datetime, timezone
import unittest

from scenario_policy import ProgressOracle, ScenarioFailure, WaitBudget, admission, zero_automated_work


def observation(now=1000, *, extracted=27, verified=0, capacity=None):
    empty = {'queued': 0, 'active': 0, 'blocked': 0}
    return {'observedAt': now, 'sources': [{'sourceId': 'cabo', 'sourceKind': 'web', 'displayName': 'Cabo',
        'progress': {'capture': {'state': 'complete', 'pages': 121},
            'extraction': {'completed': extracted, 'total': 121},
            'verification': {'completed': verified, 'total': 121},
            'presentation': {'completed': verified, 'total': 121},
            'facts': {'ready': 0, 'awaitingVerification': 0},
            'automatedComplete': False, 'issues': [], 'remaining': [{'stage': 'Extraction', 'count': 121-extracted}]}}],
        'jobs': {'rockingest-web-extraction': {'foreground': dict(empty, queued=1), 'background': dict(empty)}},
        'schedulerAdmission': {'availability': 'current',
            'observedAt': datetime.fromtimestamp(now, timezone.utc).isoformat(), 'running': [], 'stateReasons': [],
            'queue': [{'applicationKey': 'climbing-ingest', 'activityKey': 'guide-processing',
                       'waitReasons': [{'code': capacity or 'lane_busy'}]}]}}


class BudgetTests(unittest.TestCase):
    def test_capacity_has_separate_bounded_allowance(self):
        budget = WaitBudget(120, 900)
        budget.tick(110, 'eligible')
        budget.tick(800, 'capacity', {'memory_capacity'})
        self.assertIsNone(budget.failure())
        self.assertEqual(budget.report()['wallSeconds'], 910)
        budget.tick(101, 'capacity', {'memory_capacity'})
        self.assertEqual(budget.failure(), 'environment_capacity_timeout')

    def test_lane_busy_and_provider_waits_cannot_hide_starvation(self):
        for code in ['lane_busy', 'agent_assignment_unavailable', 'retry_backoff']:
            o = observation(capacity=code)
            state, reasons = admission(o, {'guide-processing'})
            self.assertEqual(state, 'eligible')
            budget = WaitBudget(120)
            budget.tick(120, state, reasons)
            self.assertEqual(budget.failure(), 'progress_deadline')

    def test_stale_or_missing_admission_does_not_excuse_wait(self):
        o = observation(capacity='cpu_capacity')
        o['observedAt'] += 121
        self.assertEqual(admission(o, {'guide-processing'})[0], 'unknown')
        budget = WaitBudget(120)
        budget.tick(61, 'unknown')
        self.assertEqual(budget.failure(), 'observation_unavailable')

    def test_native_minute_cadence_does_not_create_false_observation_outages(self):
        o = observation(capacity='cpu_capacity')
        for age in [0, 30, 61, 120]:
            o['observedAt'] = 1000 + age
            self.assertEqual(admission(o, {'guide-processing'})[0], 'capacity')
        o['observedAt'] = 1120.001
        self.assertEqual(admission(o, {'guide-processing'})[0], 'unknown')

    def test_mixed_reasons_active_workers_and_other_apps_are_not_capacity_proof(self):
        for change in ['mixed', 'running', 'other_app', 'empty_reasons']:
            o = observation(capacity='cpu_capacity')
            row = o['schedulerAdmission']['queue'][0]
            if change == 'mixed':
                row['waitReasons'].append({'code': 'lane_busy'})
            elif change == 'running':
                o['schedulerAdmission']['running'].append(row)
            elif change == 'other_app':
                row['applicationKey'] = 'rockdev'
            else:
                row['waitReasons'] = []
            self.assertEqual(admission(o, {'guide-processing'})[0], 'eligible', change)

    def test_only_target_activity_capacity_is_excluded(self):
        o = observation(capacity='memory_capacity')
        self.assertEqual(admission(o, {'guide-processing'})[0], 'capacity')
        self.assertEqual(admission(o, {'content-review'})[0], 'eligible')

    def test_all_work_includes_canaries_capture_and_automation(self):
        for activity in ['connection-check','web-captures','automation']:
            o=observation(capacity='memory_capacity')
            row={'applicationKey':'climbing-ingest','activityKey':activity,'waitReasons':[{'code':'cpu_capacity'}]}
            o['schedulerAdmission']['queue'].append(row)
            self.assertEqual(admission(o)[0],'capacity')
            o['schedulerAdmission']['running'].append(row)
            self.assertEqual(admission(o)[0],'eligible')
            self.assertEqual(admission(o,{'guide-processing'})[0],'capacity')

    def test_canary_wait_uses_its_own_queue(self):
        o=observation()
        o['schedulerAdmission']['queue'].append({'applicationKey':'climbing-ingest',
            'activityKey':'connection-check','waitReasons':[{'code':'cpu_capacity'}]})
        self.assertEqual(admission(o)[0],'eligible')
        self.assertEqual(admission(o,{'connection-check'})[0],'capacity')


class ProgressOracleTests(unittest.TestCase):
    def test_waiting_finalizers_do_not_stall_while_upstream_work_advances(self):
        oracle=ProgressOracle(stall_seconds=30)
        def sample(now,passes):
            value=observation(now,extracted=121,verified=121)
            value['sources'][0]['progress'].update(
                remaining=[{'stage':'Source verification','count':1},{'stage':'Completion','count':1}],
                issues=[{'stage':'Completion','kind':'wait','code':'prerequisites_pending','count':1}],
                stageProgress=[{'stage':'Source verification passes','completedUnits':passes}])
            return value
        for now,passes in [(1000,0),(1020,1),(1040,2),(1060,3)]:
            oracle.observe(sample(now,passes))
        self.assertFalse(zero_automated_work(sample(1060,3)))
        with self.assertRaises(ScenarioFailure) as failure:
            oracle.observe(sample(1090,3))
        self.assertEqual(failure.exception.evidence['stage'],'Source verification')

    def test_one_waiting_task_cannot_excuse_another_runnable_task_in_the_same_stage(self):
        oracle=ProgressOracle(stall_seconds=30)
        def sample(now):
            value=observation(now,extracted=121,verified=121)
            value['sources'][0]['progress'].update(
                remaining=[{'stage':'Source verification','count':2}],
                issues=[{'stage':'Source verification','kind':'wait','code':'prerequisites_pending','count':1}])
            return value
        oracle.observe(sample(1000))
        with self.assertRaises(ScenarioFailure) as failure:oracle.observe(sample(1030))
        self.assertEqual(failure.exception.evidence['stage'],'Source verification')

    def test_shared_extraction_receipts_advance_progress_without_completed_pages(self):
        oracle=ProgressOracle(stall_seconds=30,scope={'Extraction'})
        def sample(now,receipt):
            value=observation(now)
            value['sources'][0]['progress']['stageProgress']=[{'stage':'Extraction checkpoints',
                'completedUnits':receipt,'updatedAt':f'2026-10-10T10:00:{receipt:02d}Z'}]
            value['sources'][0]['progress']['lastProgressAt']=str(now)
            return value
        for now,receipt in [(1000,1),(1020,2),(1040,3)]:oracle.observe(sample(now,receipt))
        with self.assertRaises(ScenarioFailure):oracle.observe(sample(1070,3))

    def test_source_verification_counts_saved_passes_before_the_job_finishes(self):
        oracle=ProgressOracle(stall_seconds=30)
        def checking(now,passes,at):
            sample=observation(now,extracted=121,verified=121)
            sample['sources'][0]['progress'].update(
                remaining=[{'stage':'Source verification','count':1}],
                stageProgress=[{'stage':'Source verification passes','completedUnits':passes,
                    'totalUnits':242,'updatedAt':at}],lastProgressAt=str(now))
            return sample
        oracle.observe(checking(1000,0,None))
        oracle.observe(checking(1025,1,'2026-10-09T10:00:00Z'))
        oracle.observe(checking(1050,2,'2026-10-09T10:01:00Z'))
        self.assertFalse(zero_automated_work(checking(1050,2,'2026-10-09T10:01:00Z')))
        # Repeated receipts or newer heartbeat timestamps cannot extend the
        # deadline without another saved pass on this exact source.
        oracle.observe(checking(1079,2,'2026-10-09T10:02:00Z'))
        with self.assertRaises(ScenarioFailure) as failure:
            oracle.observe(checking(1080,2,'2026-10-09T10:03:00Z'))
        self.assertEqual(failure.exception.evidence['stage'],'Source verification')

    def test_another_sources_model_pass_cannot_hide_a_verification_stall(self):
        oracle=ProgressOracle(stall_seconds=30)
        for now in [1000,1029,1030]:
            sample=observation(now,extracted=121,verified=121)
            first=sample['sources'][0]
            first['progress']['remaining']=[{'stage':'Source verification','count':1}]
            second=copy.deepcopy(first);second['sourceId']='baia'
            second['progress']['stageProgress']=[{'stage':'Source verification passes',
                'completedUnits':now-1000,'updatedAt':str(now)}]
            sample['sources'].append(second)
            if now<1030:oracle.observe(sample)
            else:
                with self.assertRaises(ScenarioFailure) as failure:oracle.observe(sample)
                self.assertEqual(failure.exception.evidence['source'],'Cabo')

    def test_saved_phases_and_assets_advance_only_their_own_durable_stage(self):
        oracle=ProgressOracle(stall_seconds=30,scope={'Extraction'})
        def checkpoint(now,at,saved=0):
            sample=observation(now)
            sample['sources'][0]['progress'].update(stageProgress=[{'stage':'PDF processing stages',
                'updatedAt':at}],sourceImages={'saved':saved},lastProgressAt=str(now))
            return sample
        oracle.observe(checkpoint(1000,'2026-10-09T10:00:00Z'))
        oracle.observe(checkpoint(1025,'2026-10-09T10:01:00Z'))
        oracle.observe(checkpoint(1050,'2026-10-09T10:00:00Z',1))
        oracle.observe(checkpoint(1075,'2026-10-09T10:01:00Z',1))
        with self.assertRaises(ScenarioFailure) as failure:
            oracle.observe(checkpoint(1080,'2026-10-09T10:01:00Z',1))
        self.assertEqual(failure.exception.classification,'durable_progress_stalled')

    def test_missing_provider_does_not_hide_eligible_evidence_presentation(self):
        oracle=ProgressOracle(stall_seconds=30,scope={'Evidence presentation'})
        oracle.observe(observation(1000,extracted=1,verified=0))
        with self.assertRaises(ScenarioFailure) as failure:
            oracle.observe(observation(1030,extracted=1,verified=0))
        self.assertEqual(failure.exception.evidence['stage'],'Evidence presentation')

    def test_recorded_27_shape_cannot_be_hidden_by_review_progress(self):
        oracle = ProgressOracle(stall_seconds=30)
        oracle.observe(observation(1000))
        oracle.observe(observation(1015, verified=1))
        with self.assertRaises(ScenarioFailure) as failure:
            oracle.observe(observation(1030, verified=2))
        self.assertEqual(failure.exception.classification, 'durable_progress_stalled')
        self.assertEqual(failure.exception.evidence['stage'], 'Extraction')

    def test_one_source_cannot_hide_another(self):
        oracle = ProgressOracle(stall_seconds=30)
        for now in [1000, 1015]:
            o = observation(now)
            second = copy.deepcopy(o['sources'][0]);second['sourceId']='baia'
            second['progress']['extraction']['completed'] = now-1000
            o['sources'].append(second)
            oracle.observe(o)
        with self.assertRaises(ScenarioFailure):
            oracle.observe(observation(1030))

    def test_capacity_wait_not_counted_but_continuation_required(self):
        oracle = ProgressOracle(stall_seconds=30)
        oracle.observe(observation(1000, verified=27, capacity='memory_capacity'))
        oracle.observe(observation(1500, verified=27, capacity='memory_capacity'))
        oracle.observe(observation(1501, verified=27))
        with self.assertRaises(ScenarioFailure):
            oracle.observe(observation(1531, verified=27))

    def test_external_review_blocker_does_not_hide_extraction_stall(self):
        oracle = ProgressOracle(stall_seconds=30)
        def blocked(now):
            o = observation(now)
            o['sources'][0]['progress']['issues']=[{'kind':'external','stage':'Fact checks','code':'agent_assignment_unavailable'}]
            return o
        oracle.observe(blocked(1000))
        with self.assertRaises(ScenarioFailure) as failure:
            oracle.observe(blocked(1030))
        self.assertEqual(failure.exception.evidence['stage'], 'Extraction')

    def test_product_defect_cannot_be_erased_by_completed_flag(self):
        o = observation()
        o['sources'][0]['progress'].update(automatedComplete=True, issues=[
            {'kind':'defect','stage':'Evidence presentation','code':'durable_progress_stalled'}])
        with self.assertRaises(ScenarioFailure) as failure:
            ProgressOracle().observe(o)
        self.assertEqual(failure.exception.classification, 'product_defect')

    def test_injected_failure_expectation_is_exact_and_expires(self):
        oracle = ProgressOracle()
        oracle.expect('cabo','Fact checks','agent_invalid_response',1100)
        o = observation()
        o['sources'][0]['progress']['issues']=[{'kind':'defect','stage':'Fact checks','code':'agent_invalid_response'}]
        oracle.observe(o)
        # A duplicate display name must not exempt a different source.
        o['sources'][0]['sourceId']='other-cabo'
        with self.assertRaises(ScenarioFailure):oracle.observe(o)
        o['sources'][0]['sourceId']='cabo';o['observedAt']=1100
        with self.assertRaises(ScenarioFailure):oracle.observe(o)
        with self.assertRaises(ValueError):oracle.expect('cabo','Extraction','durable_progress_stalled',9999)

    def test_expected_errors_require_identity_and_finite_expiry(self):
        for identity, expiry in [('',1100),('cabo',float('inf')),('cabo',float('nan'))]:
            with self.assertRaises(ValueError):
                ProgressOracle().expect(identity,'Fact checks','agent_invalid_response',expiry)

    def test_preparation_heartbeats_do_not_count_as_durable_progress(self):
        oracle = ProgressOracle(stall_seconds=30)
        def preparing(now, completed=2):
            o = observation(now, extracted=0)
            s=o['sources'][0];s['sourceKind']='file';s['progress']['capture']['state']='preparing'
            s['progress']['lastProgressAt']=now
            o['preparationProgress']=[{'resource_id':'cabo','phase':'ocr','completed_pages':completed}]
            return o
        oracle.observe(preparing(1000))
        oracle.observe(preparing(1029, 3))
        oracle.observe(preparing(1058, 3))
        with self.assertRaises(ScenarioFailure):oracle.observe(preparing(1059, 3))

    def test_decreased_page_count_is_lost_progress_not_a_fresh_deadline(self):
        oracle=ProgressOracle()
        oracle.observe(observation(1000,extracted=27))
        with self.assertRaises(ScenarioFailure) as failed:
            oracle.observe(observation(1001,extracted=26))
        self.assertEqual(failed.exception.classification,'durable_progress_regressed')

    def test_completed_page_checks_transition_to_pending_fact_jobs_without_lost_progress(self):
        # The native provider replay reached 1/2, then 2/2 verified pages with
        # two fact-review jobs still pending. Those are different counters,
        # even though both have the source-progress stage label "Fact checks".
        oracle=ProgressOracle(stall_seconds=30)
        def checking(now, verified):
            o=observation(now,extracted=121,verified=verified)
            o['sources'][0]['progress'].update(
                presentation={'completed':121,'total':121},
                remaining=[{'stage':'Fact checks','count':2}])
            return o
        oracle.observe(checking(1000,120))
        oracle.observe(checking(1001,121))
        # Pending jobs retain their own deadline after page checks finish.
        with self.assertRaises(ScenarioFailure) as failed:
            oracle.observe(checking(1031,121))
        self.assertEqual(failed.exception.classification,'durable_progress_stalled')
        self.assertEqual(failed.exception.evidence['stage'],'Fact checks')

    def test_decreased_verified_pages_still_fail(self):
        oracle=ProgressOracle()
        oracle.observe(observation(1000,extracted=121,verified=120))
        with self.assertRaises(ScenarioFailure) as failed:
            oracle.observe(observation(1001,extracted=121,verified=119))
        self.assertEqual(failed.exception.classification,'durable_progress_regressed')
        self.assertEqual(failed.exception.evidence['stage'],'Fact checks')

    def test_preparation_only_case_does_not_claim_to_qualify_disabled_extraction(self):
        oracle=ProgressOracle(scope={'Preparation'})
        o=observation()
        o['sources'][0]['progress']['issues']=[{'kind':'defect','stage':'Extraction','code':'durable_progress_stalled'}]
        oracle.observe(o)
        o['sources'][0]['progress']['issues'][0]['stage']='Preparation'
        with self.assertRaises(ScenarioFailure):oracle.observe(o)

    def test_capture_and_presentation_use_the_native_activity_keys(self):
        for stage,activity in [('Capture','web-captures'),('Evidence presentation','guide-processing')]:
            oracle=ProgressOracle(stall_seconds=30,scope={stage})
            for now in [1000,1100]:
                o=observation(now,verified=27,capacity='memory_capacity')
                o['schedulerAdmission']['queue'][0]['activityKey']=activity
                if stage=='Capture':o['sources'][0]['progress']['capture']['state']='capturing'
                else:o['sources'][0]['progress']['presentation']['completed']=0
                oracle.observe(o)
            o['schedulerAdmission']['queue'][0]['activityKey']='unrelated-activity'
            oracle.observe(o)
            o['observedAt']+=30
            with self.assertRaises(ScenarioFailure) as failed:oracle.observe(o)
            self.assertEqual(failed.exception.evidence['stage'],stage)

    def test_linked_parent_waits_for_observed_children_but_child_stalls_fail(self):
        oracle=ProgressOracle(stall_seconds=30)
        def linked(now,completed):
            o=observation(now,extracted=121,verified=121)
            parent=o['sources'][0]
            parent['progress'].update(remaining=[{'stage':'Linked files','count':1}],
                                      linkedSources={'total':1,'complete':0})
            child=observation(now,extracted=completed,verified=completed)['sources'][0]
            child.update(sourceId='child',displayName='Linked guide',parentSourceId='cabo')
            o['sources'].append(child)
            return o
        for now in [1000,1020,1040,1060]:oracle.observe(linked(now,now-1000))
        self.assertFalse(zero_automated_work(linked(1060,60)))
        with self.assertRaises(ScenarioFailure) as failed:oracle.observe(linked(1090,60))
        self.assertEqual(failed.exception.evidence['source'],'Linked guide')
        self.assertEqual(failed.exception.evidence['stage'],'Extraction')

    def test_unobserved_linked_files_cannot_be_excused(self):
        oracle=ProgressOracle(stall_seconds=30)
        for now in [1000,1030]:
            o=observation(now,extracted=121,verified=121)
            o['sources'][0]['progress'].update(remaining=[{'stage':'Linked files','count':1}],
                                              linkedSources={'total':1,'complete':0})
            if now==1000:oracle.observe(o)
            else:
                with self.assertRaises(ScenarioFailure) as failed:oracle.observe(o)
                self.assertEqual(failed.exception.evidence['stage'],'Linked files')


class CompletionTests(unittest.TestCase):
    def complete(self):
        o=observation(extracted=121,verified=121)
        o['sources'][0]['progress'].update(automatedComplete=True,remaining=[])
        o['sources'][0]['progress']['facts']['ready']=242
        o['jobs']['rockingest-web-extraction']['foreground']['queued']=0
        return o

    def test_only_human_review_may_remain(self):
        self.assertTrue(zero_automated_work(self.complete()))
        for state in ['queued','active','blocked']:
            o=self.complete();o['jobs']['rockingest-web-extraction']['background'][state]=1
            self.assertFalse(zero_automated_work(o))

    def test_complete_projection_cannot_hide_missing_pages_or_verification(self):
        for stage in ['extraction','verification','presentation']:
            o=self.complete();o['sources'][0]['progress'][stage]['completed']=120
            self.assertFalse(zero_automated_work(o))
            o=self.complete();o['sources'][0]['progress'][stage]['total']=None
            self.assertFalse(zero_automated_work(o))
        o=self.complete();o['jobs']={}
        self.assertFalse(zero_automated_work(o))


if __name__ == '__main__':unittest.main()
