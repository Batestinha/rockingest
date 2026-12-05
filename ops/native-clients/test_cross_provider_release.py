"""Release acceptance only with exact independently scoped route/task order."""
import copy,time,unittest
import native_comparison as c
from test_native_comparison import cross_authority,S,T
from test_release import m

class CrossRelease(unittest.TestCase):
    def fixture(self):
        routes,selected,commission,config=cross_authority(int(time.time()))
        checks=[]
        for case in sorted(m.BENCHMARK_CASES):
            def arm(replay,passed,held):
                return {'contract':'rockingest.native-client-independent-case-check.v1','case':case,'caseSha256':S,
                    'complete':True,'checkPassed':True,'independent':True,'newFailures':0,'replaySha256':replay,'checkerSha256':S,
                    'inputSha256':S,'scopeSha256':T,'score':len(passed),'maximum':2,'passedChecks':passed,'failedChecks':[],'heldChecks':held}
            checks.append({'case':case,'caseSha256':S,'old':arm(S,['a'],['b']),'new':arm(T,['a','b'],[]),'notRegressed':True})
        b={'contract':'rockingest.native-client-benchmark-qualification.v1','planSha256':'p','qualificationSha256':'q','routeEvidenceSha256':'r',
           'passed':True,'assignmentDecision':'candidate_eligible','assignmentSha256':routes['assignmentSha256'],'assignedRoutes':routes['assignedRoutes'],
           'benchmarkStatus':'qualified','independentChecksPassed':True,'independentChecks':checks,
           'candidateAssignment':selected,'candidateCommissioning':commission,'candidateCommissioningSha256':S,
           'crossProviderSelection':selected,'crossProviderComparisonEligible':True}
        b['pairedCases']=[{'caseId':r['case'],'passed':True,'receiptSha256':c.digest(r)} for r in checks]
        return b,routes,config
    def test_accepts_exact_cross_improvement_only(self):
        b,r,cfg=self.fixture()
        m.validate_benchmark_evidence(b,'r','p','q',r)
        # Actual owner stock CAS assembles the same scoped ordering from its
        # normal settings; this local fixture performs no database write.
        from rockingest_engine import native_client_assignment as owner
        config=copy.deepcopy(cfg)
        changed=owner.build_change(config,r,b)
        self.assertEqual(changed,['parser_repair'])
        self.assertEqual(config['routing']['tasks']['parser_repair']['primary']['provider'],'anthropic')
        self.assertEqual(config['routing']['tasks']['parser_repair']['fallbacks'][0]['provider'],'openai')
    def test_rejects_equal_regressed_crossed_or_unscoped_candidate(self):
        for mode in ('equal','lost','changed-order','wrong-target','old-scope','account','commission','reused','quota','no-kind'):
            b,r,cfg=self.fixture()
            if mode=='equal':
                for x in b['independentChecks']:
                    old=x['old'];x['new']={**old,'replaySha256':T}
                b['pairedCases']=[{'caseId':x['case'],'passed':True,'receiptSha256':c.digest(x)} for x in b['independentChecks']]
            if mode=='lost':b['independentChecks'].pop()
            if mode=='changed-order':r['taskOrder']['parser_repair']['choices'].reverse()
            if mode=='wrong-target':b['candidateAssignment']['targetOrder'][0]['after'].reverse()
            if mode=='old-scope':b['candidateAssignment']['tasks']=['other']
            if mode=='account':b['candidateAssignment']['new']['accountRef']='unknown'
            if mode=='commission':b['candidateCommissioning']['newRoute']['model']='wrong'
            if mode=='reused':b['candidateCommissioning']['roles']['engine']['routes'][0]['attemptId']='engine-openai'
            if mode=='quota':b['candidateCommissioning']['roles']['automation']['routes'][0]['quotaBefore']['windows'][0]['usedPercent']=99
            if mode=='no-kind':b['candidateAssignment'].pop('comparisonKind')
            with self.subTest(mode=mode),self.assertRaises(ValueError):m.validate_benchmark_evidence(b,'r','p','q',r)
    def test_current_owner_order_drift_refused(self):
        b,r,cfg=self.fixture()
        from rockingest_engine import native_client_assignment as owner
        cfg['routing']['tasks']['parser_repair']['adaptive']={'enabled':False}
        with self.assertRaises(ValueError):owner.build_change(cfg,r,b)

if __name__=='__main__':unittest.main()
