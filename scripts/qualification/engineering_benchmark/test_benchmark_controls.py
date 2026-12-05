"""Portable synthetic accounting safety controls; actual retained trial optional."""
import json
from pathlib import Path
import os
import tempfile
import unittest
from hashlib import sha256

import summarize_runs as scoreboard

class BenchmarkScoreControls(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.report={'requestKey':'a'*64,'baseline':'b'*40,'candidate':'c'*40}
    def tearDown(self):self.tmp.cleanup()
    def write(self,name,value):
        p=self.root/name;p.write_text(json.dumps(value,sort_keys=True)+'\n')
        return {'path':str(p),'sha256':scoreboard.sha(p)}
    def decision(self,entry):
        authority={'cases':{'source-number':entry}}
        return scoreboard.independent_verdict('source-number',self.root,self.report,entry,(authority,self.root,None))
    def test_bare_pass_flag_and_arbitrary_64_character_digest_cannot_score(self):
        forged={'case':'source-number',**self.report,'passed':True,'reviewedQualification':'independent_full_replay','reportSha256':'f'*64}
        self.assertFalse(scoreboard.independent_verdict('source-number',self.root,self.report,forged,None)['qualified'])
        self.assertFalse(self.decision(forged)['qualified'])
    def test_blessed_document_without_full_source_execution_refused(self):
        entry={**self.report,'kind':'full_replay','report':self.write('report.json',{'decision':'passed','failures':[],'missingEvidence':[]}),
               'declaration':{'path':str(self.root/'absent-declaration.json'),'sha256':'1'*64},
               'trust':{'path':str(self.root/'absent-source-manifest.json'),'sha256':'2'*64}}
        result=self.decision(entry)
        self.assertFalse(result['qualified']);self.assertEqual(result['independentStatus'],'independent_artifacts_refused')
    def test_generic_pass_is_not_case_semantics_and_bare_semantic_report_refused(self):
        module=Path(__file__).parent/'references/semantic_checks.py'
        request={'baseline':'b'*40,'candidate':'c'*40}
        result=scoreboard.semantic_verdict('source-number',request,{},self.root/'trust.json',{},self.root,None,{})
        self.assertEqual(result['independentStatus'],'independent_case_semantics_not_provided')
        self.assertFalse(result['qualified'])
        from types import SimpleNamespace
        # Real checker, trusted executable, incomplete required evidence:
        # matching an arbitrary alleged pass cannot score.
        gate=SimpleNamespace(digest=lambda x:'0'*64)
        report=self.write('semantic.json',{'decision':'passed','failures':[],'missingEvidence':[],
            'case':'source-number','baseline':'b'*40,'candidate':'c'*40})
        authority={'semanticChecker':{'path':str(module.absolute()),'sha256':scoreboard.sha(module)}}
        with self.assertRaisesRegex(ValueError,'independent_semantic_result_bytes_changed'):
            scoreboard.semantic_verdict('source-number',request,{},self.root/'trust.json',
                {'semantic':{'report':report}},self.root,gate,authority)
    def test_ordinary_regression_is_negative_never_full_qualification(self):
        entry={**self.report,'kind':'ordinary_regression','report':self.write('regression.json',{
            'contract':'rockingest.independent.native-historical-tests.v1','case':'source-number',
            'baseline':self.report['baseline'],'candidate':self.report['candidate'],'verdict':'regression','ownerWrites':0,
            'sides':{'baseline':{'exit':0,'failed':0,'total':114},'candidate':{'exit':1,'failed':1,'total':114}}})}
        result=self.decision(entry);self.assertEqual(result['independentStatus'],'ordinary_regression_rejected');self.assertFalse(result['qualified'])
        for changed in ({**entry,'report':{**entry['report'],'sha256':'0'*64}}, {**entry,'candidate':'0'*40}):
            self.assertFalse(self.decision(changed)['qualified'])
    def test_actual_parent_historical_regression_if_retained(self):
        raw=os.environ.get('ROCKINGEST_HISTORICAL_REGRESSION_REPORT')
        if raw is None:self.skipTest('actual frozen operator evidence not installed')
        p=Path(raw).absolute();self.assertEqual(scoreboard.sha(p),'aa88ac4a88b4c0418114606ec984e6850b8edd4515133694e63e059aed8e1815')
        self.report={'requestKey':'c430033e071aa61e41f6dc3ccae2ff4238ba31788ee4816d0d0b687e9392af20',
            'baseline':'37746db066184bab1af0235d0624d6775e97748a','candidate':'ff6c415d58164cde56fa15c384f87a195fe86f07'}
        entry={**self.report,'kind':'ordinary_regression','report':{'path':str(p),'sha256':scoreboard.sha(p)}}
        result=scoreboard.independent_verdict('source-number',self.root,self.report,entry,({'cases':{'source-number':entry}},p.parent,None))
        self.assertEqual(result['independentStatus'],'ordinary_regression_rejected');self.assertFalse(result['qualified'])

if __name__=='__main__':unittest.main()
