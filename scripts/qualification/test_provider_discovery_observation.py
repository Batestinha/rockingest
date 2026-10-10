import unittest
from scenario_policy import admission

class ProviderObservationTests(unittest.TestCase):
    def observation(self,availability='partial',age=0,app='climbing-ingest'):
        return {'observedAt':1791648000,'schedulerAdmission':{
            'observedAt':'2026-10-10T16:00:00Z','availability':availability,
            'running':[{'applicationKey':app,'activityKey':'guide-processing'}],
            'queue':[],'stateReasons':[{'code':'provider_discovery_incomplete'}]}}
    def test_known_running_rockingest_remains_eligible_when_other_app_is_partial(self):
        self.assertEqual(admission(self.observation()),('eligible',set()))
    def test_partial_idle_never_receives_capacity_credit(self):
        value=self.observation();value['schedulerAdmission']['running']=[]
        self.assertEqual(admission(value),('unknown',set()))
        value['schedulerAdmission']['queue']=[{'applicationKey':'climbing-ingest','activityKey':'guide-processing','waitReasons':[{'code':'provider_discovery_incomplete'},{'code':'memory_capacity'}]}]
        self.assertEqual(admission(value),('unknown',set()))
    def test_partial_snapshot_preserves_explicit_target_capacity_decisions(self):
        value=self.observation();value['schedulerAdmission']['running']=[]
        value['schedulerAdmission']['queue']=[{'applicationKey':'climbing-ingest','activityKey':'guide-processing','waitReasons':[{'code':'memory_capacity'}]},
            {'applicationKey':'rockdev','activityKey':'discovery-work','waitReasons':[{'code':'provider_discovery_incomplete'}]}]
        self.assertEqual(admission(value),('capacity',{'memory_capacity'}))
        value['schedulerAdmission']['queue'][0]['waitReasons']=[{'code':'lane_busy'}]
        self.assertEqual(admission(value),('eligible',{'lane_busy'}))
    def test_partial_snapshot_with_any_unobserved_target_stays_unknown(self):
        value=self.observation();value['schedulerAdmission']['running']=[]
        value['schedulerAdmission']['queue']=[{'applicationKey':'climbing-ingest','activityKey':'guide-processing','waitReasons':[{'code':'memory_capacity'}]},
            {'applicationKey':'climbing-ingest','activityKey':'content-review','waitReasons':[]}]
        self.assertEqual(admission(value),('unknown',set()))
    def test_other_application_does_not_prove_rockingest_eligibility(self):
        self.assertEqual(admission(self.observation(app='rockdev')),('unknown',set()))
    def test_other_rockingest_activity_does_not_prove_target_stage_eligibility(self):
        self.assertEqual(admission(self.observation(),{'content-review'}),('unknown',set()))
    def test_stale_or_unavailable_active_snapshot_remains_unknown(self):
        for availability in ['partial','current','unavailable']:
            value=self.observation(availability);value['observedAt']+=121
            self.assertEqual(admission(value),('unknown',set()))
        self.assertEqual(admission(self.observation('unavailable')),('unknown',set()))
    def test_known_current_running_work_remains_eligible(self):
        self.assertEqual(admission(self.observation('current')),('eligible',set()))

if __name__=='__main__':unittest.main(verbosity=2)

