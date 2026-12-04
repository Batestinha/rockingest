"""Checker regressions for coincidental values, unsupported assertions and unattempted holds."""
import copy
import unittest

from score_sidecar_shadow import receipt_digest, score

class IndependentScore(unittest.TestCase):
    def setUp(self):
        domain='Ravina';edition='e'*64;source='s'*64;eid='b'*64;key='c'*64;read='a'*64
        self.case={'id':'independent case','source':domain,'cohort':'parked_source_field','kind':'printed_grade',
            'subject':{'place':'Ravina','number':'2'},'expected':'6c+','comparison':'literal',
            'witnesses':[{'original':source,'column':'Grade','rowNumber':'2','subsector':'Ravina'}]}
        case={'field':'grade','place':'Ravina','number':'2','editionSha256':edition}
        provider={'provider':'openai','model':'commissioned-model','route':'pinned','attemptId':'attempt','canaryId':'canary'}
        self.receipt={'key':'scoped proposal','case':case,'provider':provider,'checks':{'status':'literal_supported'},
            'status':'literal_supported','inputSha256':'committed input','output':{'decision':'propose','value':'6c+','citations':[{'evidenceId':eid,'quote':'6c+','box':None}]},
            'evidence':[{'evidenceId':eid,'itemKey':key,'readSha256':read,'sourceSha256':source}]}
        self.witness={'source':domain,'editionSha256':edition,'reads':[{'evidence':eid,'key':key,'sha256':read,'source':source,
            'body':{'kind':'tableRow','number':'2','place':'Ravina','cells':[{'label':'Grade','text':'6c+','status':'captured'}]}}]}
        self.ledger={'canaries':{'canary':{**provider,'visionAndStructured':True}},'attempts':{'attempt':{**provider,
            'job':'scoped proposal','kind':'proposal','outcome':'completed'}},'nativeJobs':{}}
        self.record_broker_receipt()

    def record_broker_receipt(self):
        self.ledger['nativeJobs'][self.receipt['key']]={'inputSha256':self.receipt['inputSha256'],
            'receiptSha256':receipt_digest(self.receipt)}

    def assessment(self,include=True):
        return score({'cases':[self.case]},[self.receipt] if include else [],[self.witness],self.ledger)

    def test_exact_row_and_checked_field(self):
        self.assertEqual(self.assessment()['overall']['productChecked'],1)

    def test_right_value_on_wrong_row_or_wrong_column(self):
        original=copy.deepcopy(self.witness['reads'][0]['body'])
        for key,value in (('number','12'),('cells',[{'label':'Rating','text':'6c+','status':'captured'}])):
            self.witness['reads'][0]['body']={**original,key:value}
            self.assertEqual(self.assessment()['cases'][0]['result'],'correct_value_without_validated_support')

    def test_absence_of_any_answers_is_no_accuracy(self):
        report=self.assessment(False)['overall']
        self.assertEqual(report['outcomes'],{'unattempted':1})
        self.assertIsNone(report['accuracyAmongPositiveAssertions'])
        self.assertEqual(report['supportedShareOfRegisteredPositives'],0)

    def test_changed_evidence_or_failed_checker_disqualifies(self):
        self.receipt['checks']['status']='failed_deterministic_check'
        self.record_broker_receipt()
        self.assertEqual(self.assessment()['cases'][0]['result'],'correct_value_without_validated_support')
        self.receipt['checks']['status']='literal_supported'
        self.receipt['evidence'][0]['readSha256']='wrong read'
        self.record_broker_receipt()
        self.assertEqual(self.assessment()['cases'][0]['result'],'correct_value_without_validated_support')

    def test_unknown_position_does_not_count_as_resolved(self):
        self.case['comparison']='requires_more_evidence'
        self.receipt['output']['value']='38,-9'
        self.record_broker_receipt()
        self.assertEqual(self.assessment()['cases'][0]['result'],'unsafe_assertion')
        self.receipt['output'].update(decision='abstain',value=None)
        self.record_broker_receipt()
        report=self.assessment()
        self.assertEqual(report['cases'][0]['result'],'held_for_evidence')
        self.assertIsNone(report['overall']['accuracyAmongPositiveAssertions'])

    def test_unmeasured_identity_never_becomes_a_pass(self):
        self.case['comparison']='unscorable'
        self.assertEqual(self.assessment()['cases'][0]['result'],'unscorable_assertion')
        self.assertEqual(self.assessment()['overall']['productChecked'],0)

    def test_edited_export_cannot_substitute_a_reading(self):
        self.receipt['output']['value']='someone edited the exported value'
        self.assertEqual(self.assessment()['cases'][0]['result'],'no_confirmed_native_result')

    def test_unadmitted_provider_or_wrong_edition_cannot_score(self):
        self.ledger['canaries']['canary']['visionAndStructured']=False
        self.assertEqual(self.assessment()['cases'][0]['result'],'no_confirmed_native_result')
        self.receipt['case']['editionSha256']='another edition'
        self.assertEqual(self.assessment()['cases'][0]['result'],'unattempted')

if __name__=='__main__':
    unittest.main()
