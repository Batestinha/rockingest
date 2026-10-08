import json
import unittest
from soak_metrics import SoakMetrics,apply_observation


class MetricsTests(unittest.TestCase):
    def test_monitor_observations_replay_without_double_counting(self):
        sample={'schemaVersion':'rockingest.soak-observation.v1','observedAt':300,
            'sources':[{'sourceId':'pdf','generation':'first','acceptedAt':100,
                'extractedPages':3,'readyPages':3,'readyFacts':12,'remainingWork':{'humanReview':12}}],
            'interruptions':[{'id':'stop-1','at':150,'kind':'quantum','classification':'working_properly','recoveredAt':200}],
            'executions':[{'id':'job-1','start':100,'end':120,'stage':'preparation','memoryPeakBytes':1000}]}
        metrics=SoakMetrics();apply_observation(metrics,sample)
        metrics=SoakMetrics(json.loads(json.dumps(metrics.state)))
        report=apply_observation(metrics,{**sample,'observedAt':600})
        self.assertEqual(report['sources'][0]['realSeconds'],200)
        self.assertEqual(report['workerSeconds'],20)
        self.assertEqual(report['interruptions']['working_properly'],1)

    def test_overlapping_downtime_and_repeated_events_are_not_double_counted(self):
        m=SoakMetrics()
        m.source('cabo','first',0,extracted_pages=27,ready_pages=0,ready_facts=0,
                 remaining_work={'extraction':94,'humanReview':1},observed_at=100)
        m.downtime('deploy',100,200,'deployment')
        m.downtime('pause',150,250,'operator_pause')
        m.interruption('job-a',at=80,kind='pressure_guard',classification='working_properly')
        m=SoakMetrics(json.loads(json.dumps(m.state)))
        m.interruption('job-a',at=80,kind='pressure_guard',classification='working_properly',recovered_at=250)
        row=m.report(300)
        self.assertEqual(row['sources'][0]['realSeconds'],300)
        self.assertEqual(row['sources'][0]['activeSeconds'],150)
        self.assertIsNone(row['sources'][0]['completedAt'])
        self.assertEqual(row['interruptions']['total'],1)

    def test_only_human_review_can_remain_at_completion_and_finished_time_stays_fixed(self):
        m=SoakMetrics()
        args=dict(extracted_pages=20,ready_pages=20,ready_facts=80)
        m.source('baia','first',100,**args,remaining_work={'highlightRepair':1,'humanReview':80},observed_at=200)
        self.assertIsNone(m.report(201)['sources'][0]['completedAt'])
        m.source('baia','first',100,**args,remaining_work={'humanReview':80},observed_at=300)
        m.source('baia','first',100,**args,remaining_work={'humanReview':80},observed_at=500)
        self.assertEqual(m.report(900)['sources'][0]['realSeconds'],200)
        self.assertEqual(m.report(900)['sources'][0]['readyPagesPerActiveHour'],360)

    def test_retries_are_not_worker_time_or_new_interruptions(self):
        m=SoakMetrics()
        for _ in range(3):
            m.execution('request-a',100,120,'web-extraction',100000)
            m.interruption('stall-a',at=120,kind='source_stalled',classification='defective')
        self.assertEqual(m.report(1000)['workerSeconds'],20)
        self.assertEqual(m.report(1000)['interruptions']['defective'],1)


if __name__=='__main__':unittest.main()
