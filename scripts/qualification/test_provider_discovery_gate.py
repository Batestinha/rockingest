import unittest
from scenario_suite import run_cases, SCENARIOS
from test_scenario_suite import good_receipt

class DiscoveryIsolationGateTests(unittest.TestCase):
    def test_each_native_discovery_proof_is_required_for_live_qualification(self):
        for missing in ['native-provider-discovery-isolation','native-provider-discovery-recovery']:
            def execute(name):
                receipt=good_receipt(name)
                if name=='scheduler':
                    receipt['checks']=[row for row in receipt['checks'] if row['name']!=missing]
                return receipt
            result=run_cases(SCENARIOS,execute,lambda report:None)
            self.assertFalse(result['qualifiedForLiveVerification'],missing)
            scheduler=next(row for row in result['scenarios'] if row['name']=='scheduler')
            self.assertIn(missing,scheduler['missingChecks'])

