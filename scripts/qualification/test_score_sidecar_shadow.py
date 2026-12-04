"""Checker regressions for coincidental values, unsupported assertions and unattempted holds."""
import copy
from hashlib import sha256
import unittest

from score_sidecar_shadow import documentary_identity, receipt_digest, request_key, same_value, source_matches, score

class IndependentScore(unittest.TestCase):
    def setUp(self):
        domain='Ravina';edition='e'*64;source='s'*64;eid='b'*64;key='c'*64;read='a'*64
        self.case={'id':'independent case','source':domain,'cohort':'parked_source_field','kind':'printed_grade',
            'subject':{'place':'Ravina','number':'2'},'expected':'6c+','comparison':'literal',
            'witnesses':[{'original':source,'column':'Grade','rowNumber':'2','subsector':'Ravina'}]}
        case={'field':'grade','place':'Ravina','number':'2','editionSha256':edition}
        provider={'provider':'openai','model':'commissioned-model','route':'pinned','attemptId':'attempt','canaryId':'canary'}
        proposal=request_key(case,[(key,eid)])
        self.receipt={'key':proposal,'case':case,'provider':provider,'checks':{'status':'literal_supported'},
            'status':'literal_supported','inputSha256':'committed input','output':{'decision':'propose','value':'6c+','citations':[{'evidenceId':eid,'quote':'6c+','box':None}]},
            'evidence':[{'evidenceId':eid,'itemKey':key,'readSha256':read,'sourceSha256':source}]}
        self.witness={'source':domain,'editionSha256':edition,'reads':[{'evidence':eid,'key':key,'sha256':read,'source':source,
            'body':{'kind':'tableRow','number':'2','place':'Ravina','cells':[{'label':'Grade','text':'6c+','status':'captured'}]}}]}
        self.ledger={'canaries':{'canary':{**provider,'visionAndStructured':True}},'attempts':{'attempt':{**provider,
            'job':proposal,'kind':'proposal','outcome':'completed'}},'nativeJobs':{}}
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

    def test_receipt_requires_the_original_native_question(self):
        self.receipt['case']['number']='12'
        self.case['subject']['number']='12'
        self.witness['reads'][0]['body']['number']='12'
        self.assertEqual(self.assessment()['cases'][0]['result'],'no_confirmed_native_result')

    def test_native_malformed_attempt_and_bound_retry_are_both_counted(self):
        broken=copy.deepcopy(self.receipt)
        broken['provider']['attemptId']='previous'
        broken.update(output=None,status='provider_structured_output_invalid',checks={'status':'provider_structured_output_invalid'})
        self.ledger['attempts']['previous']={**self.ledger['attempts']['attempt'],'outcome':broken['status']}
        self.ledger['nativeJobHistory']={broken['key']:{receipt_digest(broken):{
            'receiptSha256':receipt_digest(broken),'inputSha256':broken['inputSha256']}}}
        report=score({'cases':[self.case]},[broken,self.receipt],[self.witness],self.ledger)
        self.assertEqual(report['overall']['confirmedNativeAttempts'],2)
        self.assertEqual(report['overall']['productChecked'],1)
        self.assertEqual(report['cases'][0]['additionalInvalidAttempts'],1)
        broken['output']={'decision':'propose','value':'unwitnessed','citations':[]}
        report=score({'cases':[self.case]},[broken,self.receipt],[self.witness],self.ledger)
        self.assertEqual(report['overall']['confirmedNativeAttempts'],1)

    def test_pdf_read_is_bound_to_document_page_subject_and_entire_source_quote(self):
        text='Boulder E’\r\n1. A - IV **\r\nLONG left description\r\nBoulder G\r\n1. B - IV **'
        page_hash=sha256(text.encode()).hexdigest()
        original='f'*64
        evidence={'source':page_hash,'sha256':page_hash,'editionOriginal':original,'body':{'kind':'pdfText','page':4,'text':text}}
        ref={'page':4,'original':original,'sourceQuote':'1. A - IV **'}
        case={'subject':{'place':"E'",'number':'1','page':4},'kind':'printed_grade'}
        hashes={(original,4):page_hash}
        def accepted():
            return source_matches(case,ref,evidence,loc,hashes)
        loc={'quote':'1. A - IV **'}
        self.assertTrue(accepted())
        loc={'quote':'IV'}
        self.assertFalse(accepted())
        loc={'quote':'1. A - IV **'}
        case['subject']['place']='G'
        self.assertFalse(accepted())
        case['subject']['place']="E'"
        evidence['body']['page']=5
        self.assertFalse(accepted())
        evidence['body']['page']=4
        evidence['body']['text']=text+' '
        self.assertFalse(accepted())
        evidence['body']['text']=text
        self.assertFalse(source_matches(case,ref,evidence,loc,{}))
        case['kind']='printed_description'
        ref['sourceQuote']='LONG left description'
        loc['quote']='left description'
        self.assertFalse(accepted())
        loc['quote']='LONG left description'
        self.assertTrue(accepted())

    def test_explicit_name_omission_is_distinct_from_abstention_or_missing_description(self):
        case={'kind':'printed_name','expected':None,'comparison':'source_omission'}
        self.assertTrue(same_value(case,{'decision':'propose','value':'name_not_stated_in_entry'}))
        self.assertFalse(same_value(case,{'decision':'abstain','value':None}))
        self.assertFalse(same_value(case,{'decision':'propose','value':'description_not_stated_in_entry'}))

    def test_documentary_attribution_needs_a_unique_bound_named_row(self):
        ref={'original':'publisher'}
        case={'witnesses':[ref],'expected':['Cliff','12']}
        witness={'source':'publisher','body':{'kind':'tableRow','place':'Cliff','number':'12',
            'cells':[{'label':'Route Name','text':'Breeze','status':'captured'}]}}
        quote={'quote':'Breeze'}
        proposal={'value':'Breeze'}
        self.assertEqual(documentary_identity(case,proposal,[(witness,quote)]),['Cliff','12'])
        self.assertIsNone(documentary_identity(case,proposal,[]))
        wrong=copy.deepcopy(witness);wrong['body']['number']='13'
        self.assertIsNone(documentary_identity(case,proposal,[(witness,quote),(wrong,quote)]))
        self.assertIsNone(documentary_identity(case,proposal,[(dict(witness,source='alien'),quote)]))

    def test_unadmitted_provider_or_wrong_edition_cannot_score(self):
        self.ledger['canaries']['canary']['visionAndStructured']=False
        self.assertEqual(self.assessment()['cases'][0]['result'],'no_confirmed_native_result')
        self.receipt['case']['editionSha256']='another edition'
        self.assertEqual(self.assessment()['cases'][0]['result'],'unattempted')

if __name__=='__main__':
    unittest.main()
