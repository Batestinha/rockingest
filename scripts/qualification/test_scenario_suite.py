from copy import deepcopy
import unittest

from scenario_suite import REQUIRED, SCENARIOS, run_cases


def good_receipt(name):
    return {'passed':True,'finished':True,'sourceSha256':'source-v1','imageIds':{'worker':'sha256:one'},
        'sourceUnchanged':True,'resources':[{'removed':True}], 'scenario':name,
        'fixtureScale':'soak' if name=='scheduler' else 'smoke', 'hostPolicyOverride':None,
        'legacyController':False, 'checks':[{'name':check,'status':'passed'} for check in REQUIRED[name]]}


class ScenarioSuiteTests(unittest.TestCase):
    def test_complete_same_revision_suite_qualifies_only_after_last_case(self):
        records=[]
        report=run_cases(SCENARIOS,good_receipt,lambda r:records.append(deepcopy(r)))
        self.assertTrue(report['qualifiedForSoak'])
        self.assertTrue(all(not r['qualifiedForSoak'] for r in records[:-1]))

    def test_failed_scheduler_does_not_skip_retained_pdf_or_other_cases(self):
        visited=[]
        def execute(name):
            visited.append(name)
            if name=='scheduler':raise RuntimeError('deadline')
            return good_receipt(name)
        report=run_cases(SCENARIOS,execute,lambda r:None)
        self.assertEqual(visited,list(SCENARIOS))
        self.assertEqual(report['scenarios'][-1]['status'],'passed')
        self.assertFalse(report['passed']);self.assertFalse(report['qualifiedForSoak'])

    def test_constructor_failure_still_runs_siblings(self):
        visited=[]
        def execute(name):
            visited.append(name)
            if name=='journey':raise OSError('Docker image unavailable')
            return good_receipt(name)
        run_cases(SCENARIOS,execute,lambda r:None)
        self.assertEqual(visited,list(SCENARIOS))

    def test_successful_exit_with_missing_evidence_is_failure(self):
        def execute(name):
            row=good_receipt(name)
            if name=='providers':row['checks']=[c for c in row['checks'] if c['name']!='provider-recovery']
            return row
        report=run_cases(SCENARIOS,execute,lambda r:None)
        row=next(r for r in report['scenarios'] if r['name']=='providers')
        self.assertEqual(row['missingChecks'],['provider-recovery'])
        self.assertFalse(report['passed'])

    def test_partial_mixed_revision_override_diagnostics_and_leaks_never_qualify(self):
        self.assertFalse(run_cases(['journey'],good_receipt,lambda r:None)['qualifiedForSoak'])
        for field,value in [('sourceSha256','other'),('imageIds',{'worker':'sha256:other'}),
                            ('hostPolicyOverride',1024),('sourceUnchanged',False),('legacyController',True),
                            ('fixtureScale','soak'),('resources',[{'removed':False}])]:
            def execute(name):
                row=good_receipt(name)
                if name=='journey':row[field]=value
                return row
            self.assertFalse(run_cases(SCENARIOS,execute,lambda r:None)['qualifiedForSoak'],field)

    def test_duplicate_cases_rejected(self):
        with self.assertRaises(ValueError):run_cases(['journey','journey'],good_receipt,lambda r:None)

    def test_interruption_is_retained_without_starting_more_cases(self):
        visited=[];records=[]
        def execute(name):
            visited.append(name)
            if name=='database':raise KeyboardInterrupt()
            return good_receipt(name)
        with self.assertRaises(KeyboardInterrupt):
            run_cases(SCENARIOS,execute,lambda r:records.append(deepcopy(r)))
        self.assertEqual(visited,['contracts','database'])
        self.assertEqual(records[-1]['scenarios'][-1]['status'],'interrupted')
        self.assertTrue(records[-1]['interrupted'])
        self.assertFalse(records[-1]['finished'])
        self.assertFalse(records[-1]['qualifiedForSoak'])

    def test_claimed_success_cannot_hide_failed_check_or_wrong_case(self):
        for defect in ['failed_check','unfinished','wrong_case']:
            def execute(name):
                row=good_receipt(name)
                if name=='journey':
                    if defect=='failed_check':row['checks'].append({'name':'extra','status':'failed'})
                    elif defect=='unfinished':row['finished']=False
                    else:row['scenario']='providers'
                return row
            self.assertFalse(run_cases(SCENARIOS,execute,lambda r:None)['passed'],defect)


if __name__ == '__main__':unittest.main()
