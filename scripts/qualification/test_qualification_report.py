import copy
import unittest
from qualification_report import compare


class QualificationReportTests(unittest.TestCase):
    def fixture(self):
        sources=[{'sourceId':str(i),'versionId':str(i),'source':'source'+str(i),'completeAt':'receipt',
            'pages':{'total':1},'perPage':{'inputTokens':10,'calls':2},'roots':{'firstPassRate':1},
            'totals':{'unknownUsageCalls':0},'reviewAndRepairShare':.4,'completion':{'complete':True,'receipt':'exact'},
            'logicalStages':{'interpretation':{'outstanding':0,'blocked':0}}} for i in range(3)]
        metrics={'sources':sources};baseline=copy.deepcopy(metrics)
        for source in baseline['sources']:source['perPage']['inputTokens']=40
        gold={'sources':{s['source']:{'classes':{'grade':{'reference':1,'found':1,'contradict':0}},
                                     'safety':{'reference':1,'found':1}} for s in sources}}
        manifest={'sourceIds':['0','1','2'],'heldOutSourceId':'2','imageId':'sha256:fixture','workers':2,
                  'sourceMounts':False,'goldAccepted':True,'interventions':[],'nativeCanary':{'passed':True}}
        return metrics,baseline,gold,copy.deepcopy(gold),manifest

    def test_complete_comparable_evidence_passes(self):
        self.assertEqual(compare(*self.fixture())['status'],'pass')

    def test_missing_baseline_gold_approval_or_canary_is_unproven(self):
        for missing in ('baseline','gold','canary','usage'):
            args=self.fixture()
            if missing=='baseline':args[1]['sources']=[]
            elif missing=='gold':args[4]['goldAccepted']=False
            elif missing=='usage':args[0]['sources'][0]['totals']['unknownUsageCalls']=1
            else:args[4]['nativeCanary']={}
            self.assertEqual(compare(*args)['status'],'unproven')

    def test_zero_queue_without_receipt_and_manual_intervention_fail(self):
        args=self.fixture();args[0]['sources'][0]['completion']['receipt']=None
        self.assertEqual(compare(*args)['status'],'fail')
        args=self.fixture();args[4]['interventions']=['manual retry']
        self.assertEqual(compare(*args)['status'],'fail')
