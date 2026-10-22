import unittest
from progress_watchdog import ProgressWatchdog


class ProgressWatchdogTests(unittest.TestCase):
    def test_retries_and_other_stage_progress_do_not_hide_extraction_stall(self):
        watcher = ProgressWatchdog()
        for now in range(1000, 5000, 30):
            extraction = watcher.observe('cabo', 'extraction', completed=27, required=121, now=now)
            watcher.observe('cabo', 'review', completed=now // 30, required=1000, now=now)
        self.assertEqual(extraction['classification'], 'defective')
        self.assertGreater(extraction['secondsWithoutProgress'], 3600)

    def test_restart_preserves_stall_and_durable_progress_clears_it(self):
        watcher = ProgressWatchdog()
        watcher.observe('baia', 'extraction', completed=0, required=20, now=1000)
        resumed = ProgressWatchdog(stages=watcher.stages)
        self.assertEqual(resumed.observe('baia', 'extraction', completed=0, required=20, now=2000)['classification'], 'defective')
        self.assertEqual(resumed.observe('baia', 'extraction', completed=1, required=20, now=2001)['classification'], 'processing')

    def test_only_explicit_external_blockers_or_pause_explain_waiting(self):
        watcher = ProgressWatchdog(threshold_seconds=1)
        args = dict(completed=0, required=1, accepted_at='1970-01-01T00:01:00Z', now=100)
        self.assertEqual(watcher.observe('s', 'review', **args, external_blocker='agent_auth_unavailable')['classification'], 'external')
        self.assertEqual(watcher.observe('s', 'review', **args)['classification'], 'defective')
        self.assertEqual(watcher.observe('s', 'review', **args, paused=True)['classification'], 'paused')

    def test_operator_pause_is_excluded_across_restart(self):
        watcher=ProgressWatchdog(threshold_seconds=900)
        args=dict(completed=0,required=1)
        watcher.observe('s','extraction',**args,now=100)
        watcher.observe('s','extraction',**args,now=200,paused=True)
        watcher=ProgressWatchdog(stages=watcher.stages)
        resumed=watcher.observe('s','extraction',**args,now=10000)
        self.assertEqual(resumed['classification'],'processing')
        self.assertEqual(resumed['secondsWithoutProgress'],100)
        self.assertEqual(watcher.observe('s','extraction',**args,now=10800)['classification'],'defective')

    def test_provider_success_does_not_hide_stall_and_empty_queue_cannot_complete(self):
        watcher=ProgressWatchdog(threshold_seconds=5)
        stage={'verified':0,'required':1,'blocked':0,'startedAt':None,'lastProgressAt':None}
        value={'stages':{'interpretation':stage,'reconciliation':{**stage,'required':0}},
               'completion':{'complete':False,'receipt':None},'providerProgress':{'lastSuccessAt':'1970-01-01T00:00:09Z'}}
        watcher.observe_snapshot('s',value,now=1)
        result=watcher.observe_snapshot('s',value,now=10)
        self.assertFalse(result['complete']);self.assertEqual(result['stages'][0]['classification'],'defective')
        self.assertEqual(result['stages'][1]['classification'],'pending')
        stage['lastProgressAt']='1970-01-01T00:00:09Z'
        self.assertEqual(watcher.observe_snapshot('s',value,now=10)['stages'][0]['classification'],'processing')
        stage.update(verified=1,blocked=1)
        self.assertEqual(watcher.observe_snapshot('s',value,now=10)['stages'][0]['classification'],'defective')


if __name__ == '__main__':
    unittest.main()
