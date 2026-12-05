"""Independent negative-only review: no whole-corpus claim or native dispatch."""
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import engineering_targeted_review as negative
import engineering_publish as publisher
gate=negative.gate


class ActualRecheck(TestCase):
    @skipUnless(os.getenv('ROCKINGEST_REAL_TARGETED_NEGATIVE_KIT'),'requires independently retained native R3 evidence')
    def test_actual_recheck_negative_immutable_and_never_publishable(self):
        kit=Path(os.environ['ROCKINGEST_REAL_TARGETED_NEGATIVE_KIT'])
        repo=Path(os.environ['ROCKINGEST_REAL_TARGETED_NEGATIVE_GIT'])
        with TemporaryDirectory() as td:
            out=Path(td)
            trust=kit/'inputs/trust.json';pin=sha256(trust.read_bytes()).hexdigest()
            base='b681aebb7383a27f1ce606baa35af690e77d948a'
            dry=negative.evaluate(repo,trust,pin,base,out,persist=False)
            self.assertEqual(dry['decision'],'rejected');self.assertEqual(list(out.iterdir()),[])
            self.assertEqual(dry['qualification']['wholeCorpus'],'not_run')
            saved=negative.evaluate(repo,trust,pin,base,out)
            self.assertEqual(saved['reviewId'],dry['reviewId'])
            report=out/(saved['reviewId']+'.json');old=report.read_bytes()
            negative.evaluate(repo,trust,pin,base,out)
            self.assertEqual(old,report.read_bytes())
            body=gate.json_bytes(old);observed=body['gateResult']['failures'][0]['observation']
            self.assertEqual(observed['beforeIssueCount'],3);self.assertEqual(observed['afterIssueCount'],3)
            self.assertEqual(observed['currentTrace'],'verified')
            self.assertEqual(body['gateResult']['coverage']['ownerReceipts'],'not_requalified')
            with self.assertRaisesRegex(publisher.PublishError,'independent_reader_review_did_not_pass'):
                publisher.verify_review(repo,out,saved['reviewId'],saved['checkerId'],os.geteuid(),base)
            with self.assertRaisesRegex(negative.review.ReviewError,'manifest_digest_changed'):
                negative.evaluate(repo,trust,'0'*64,base,out)
            with self.assertRaisesRegex(negative.review.ReviewError,'baseline_changed'):
                negative.evaluate(repo,trust,pin,'1'*40,out)


class NegativeChecks(TestCase):
    def fixture(self):
        d='d'*64; work='a'*64
        primary={'sourceId':'source','editionId':'edition','workId':work,'inventoryId':'inventory',
                 'row':['Wall','2','Named'],'view':[7,None,None],'section':'publisher-sector','code':'disconnected_numbered_markers'}
        req={'baseline':'1'*40,'candidate':'2'*40,'formats':['website']}
        target={'scope':'scope','row':['Wall','2',None],'view':primary['view'],'code':primary['code']}
        points=[.2,.4]; crop='e'*64
        view={'slot':7,'trace':'verified','number':'2','originalSha256':d,'traceRequirementId':'requirement',
              'issues':[{'code':primary['code'],'label':'2','originalSha256':d,
                         'crop':{'sourceOriginalSha256':d,'sha256':crop},'point':points}]}
        row={'place':'Wall','number':'2','name':'Named','subjectId':'subject','appearances':[view]}
        input={'section':primary['section'],'stage':1,'basis':'basis','entries':[row]}
        current={'sourceId':'source','editionId':'edition','currentInput':input,
                 'heads':[{'section':input['section'],'id':'inventory','key':gate.digest(input),'basis':'basis','entries':1,'stage':'1'}]}
        plan={'refs':[{'mime':'image/jpeg','sourceSha256':d,'bytesSha256':'c'*64,'workId':work}]}
        audit={'sourceId':'source','editionId':'edition','workId':work,'inventoryId':'inventory',
               'baseline':req['baseline'],'candidate':req['candidate'],'printedNumber':'2','name':'Named','gallerySlot':7,
               'sourceSubjectId':'subject','finalTraceRequirementId':'requirement','photoSha256':d,'earlyIssue':primary['code'],
               'earlyIssuesBefore':1,'earlyIssuesAfter':1,'exactDetectorOutputSha256':'f'*64,
               'targetCorrectedByCandidate':False,'promotionEligible':False,'newModelCalls':0,'ownerPosts':0,
               'matchedNumerals':[{'point':points,'photographCropSha256':crop}],
               'changedReaderFiles':['scripts/qualification/website_printed_grades.py'],
               'unchangedEarlyDetectorPaths':['scripts/qualification/numbered_web_photo.py']}
        return req,target,primary,plan,current,audit

    def test_negative_controls_require_current_same_original_and_same_issue(self):
        def reject(change,reason):
            values=self.fixture();req,target,primary,plan,current,audit=values
            change(values)
            with self.assertRaisesRegex(negative.review.ReviewError,reason):
                negative.measurement(None,*values)
        for key,value in (('earlyIssuesBefore',0),('earlyIssuesAfter',0),('targetCorrectedByCandidate',True),
                          ('gallerySlot',8),('exactDetectorOutputSha256',''),('newModelCalls',1)):
            reject(lambda a:a[-1].update({key:value}),'negative_measurement_inconsistent')
        reject(lambda a:a[3]['refs'][0].update(workId='another'),'original_photo_not_in_native_plan')
        reject(lambda a:a[4]['heads'][0].update(id='new-inventory'),'current_inventory_changed')
        reject(lambda a:a[5].update(sourceSubjectId='other'),'current_row_identity_changed')
        reject(lambda a:a[5].update(finalTraceRequirementId='other'),'current_original_or_requirement_changed')
        reject(lambda a:a[5]['matchedNumerals'][0].update(photographCropSha256='other'),'marker_witness_changed')
        def no_issue(a):
            a[4]['currentInput']['entries'][0]['appearances'][0]['issues']=[]
            a[4]['heads'][0]['key']=gate.digest(a[4]['currentInput'])
        reject(no_issue,'current_target_no_longer_present')
