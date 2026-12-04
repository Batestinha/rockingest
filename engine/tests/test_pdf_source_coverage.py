from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from rockingest_engine import climb_assembly, climb_pdf_resume, pdf_source_coverage as coverage, source_imports
from rockingest_engine.fact_revisions import wire_digest


VERSION={'source_id':'source','id':'edition','sha256':'a'*64}
CLIMB='climb'
HEAD={'climb_id':CLIMB,'revision':'1','revision_id':'head','operation':'UPSERT',
      'context_ids':['rock','sector','area','region']}


def delivery():
    payload={'idempotencyKey':'delivery','climbId':CLIMB,'operation':'UPSERT','revision':1,'revisionId':'head',
             'sourceId':'source','sourceDocumentId':'edition','sourceSha256':'a'*64,
             'sources':[{'sourceDocumentId':'edition','sha256':'a'*64}],'assembly':{}}
    sha=wire_digest(payload)
    receipt={k:payload[k] for k in ('idempotencyKey','climbId','operation','revision','revisionId')}
    return {'id':'delivery','climb_id':CLIMB,'revision':1,'assembly_state':'ready','payload':payload,
            'payload_sha256':sha,'receipt':{**receipt,'id':'receipt','contract':'rocksuite.climb-receipt.v1',
                                           'schemaVersion':1,'complete':False,'payloadSha256':sha}}


class CoverageTests(unittest.TestCase):
    def test_exact_owner_head_and_immutable_receipt_are_both_required(self):
        self.assertTrue(coverage.current_delivery(delivery(),VERSION,HEAD))
        for owner in ({**HEAD,'revision_id':'later'},{**HEAD,'operation':'WITHDRAW'},{**HEAD,'revision':'2'},None):
            self.assertFalse(coverage.current_delivery(delivery(),VERSION,owner))
        for changed in ('sourceDocumentId','idempotencyKey','sourceSha256','revision','revisionId'):
            with self.subTest(field=changed):
                row=delivery()
                row['payload'][changed]='foreign'
                self.assertFalse(coverage.current_delivery(row,VERSION,HEAD))
                row=delivery()
                row['receipt'][changed]='foreign'
                if changed in ('idempotencyKey','revisionId','revision'):
                    self.assertFalse(coverage.current_delivery(row,VERSION,HEAD))
        row=delivery()
        row['receipt']=None
        self.assertFalse(coverage.current_delivery(row,VERSION,HEAD))

    def test_positive_media_stays_on_existing_publication_path(self):
        def result(value):
            return SimpleNamespace(fetchone=lambda:value)
        db=SimpleNamespace(execute=lambda *a:next(results))
        for media in ('positive','classic'):
            with self.subTest(media=media):
                entry={'source':{'table':{'header':'table'}} if media=='positive' else {},
                       'appearances':[{'trace':'verified'}] if media=='positive' else []}
                results=iter([result(VERSION),result({'operation_mode':'automatic'}),
                              result({'input':{'entries':[entry]}})])
                job={'version_id':'edition','input':{'sha256':'a'*64,'step':'pdf_publication'}}
                self.assertIsNone(coverage.inventory(db,job))
                with (patch.object(coverage,'publication',return_value=None),
                      patch('rockingest_engine.source_readers.run',
                            return_value=('waiting',{'reason':'receiver_publication_pending'})) as ordinary):
                    self.assertEqual(source_imports.run(job)[0],'waiting')
                    ordinary.assert_called_once_with(job)

    def test_current_inventory_requires_every_expected_receipt_and_source_obligation(self):
        class NoDatabase:
            def execute(self,*_):raise AssertionError('invalid inventories must stop before proof reads')
        expected=[CLIMB]
        inventory={'stage':3,'basis':coverage.digest([VERSION['sha256'],'reader']),'unresolved':[],
                   'entries':[{'subjectId':'subject','climbId':CLIMB,'rock':{'recordId':'rock'}}]}
        snapshot={'sourceId':VERSION['source_id'],'imports':[{'id':CLIMB,'complete':False}]}
        for changed in ('unresolved','entries','expected','source','owner'):
            with self.subTest(changed=changed):
                data=deepcopy(inventory)
                watched=expected.copy()
                owner=deepcopy(snapshot)
                if changed=='unresolved':
                    data['unresolved'].append({'code':'original_has_access_clue'})
                elif changed=='entries':
                    data['entries'][0]['missing']=['line']
                elif changed=='expected':
                    watched.append('missing-climb')
                elif changed=='owner':
                    owner['imports']=[]
                else:
                    owner['sourceId']='foreign'
                _,hold=coverage.verify(NoDatabase(),VERSION,data,owner,watched,'reader')
                self.assertIsNotNone(hold)

    def test_assessment_and_live_requirement_must_hold_even_when_the_claim_is_unchanged(self):
        verifier=coverage.Proof.__new__(coverage.Proof)
        verifier.version=VERSION
        verifier.slices=[([{'id':'page'}],[])]
        verifier.manifest=[{'id':'page'}]
        verifier.evidence={}
        elicited=[{'element':'photograph','status':'ABSENT','reason':'No photograph appears','pageIds':['page']}]
        verifier.assess=lambda unit,proof,sha:{'assessments':elicited,'method':unit['kind']}
        inputs={'dependencySha256':'dep','climb':{'id':CLIMB},'elements':['photograph'],
                'evidence':verifier.slices[0][0],'images':[],'scopeManifest':verifier.manifest}
        key=coverage.stable_id(coverage.climb_omission_evidence.POLICY,VERSION['id'],CLIMB,'photograph','dep',0)
        receipt_basis={'assessments':elicited,'evidenceSha256':wire_digest(inputs['evidence']),'dependencySha256':'dep'}
        first={'id':'first','kind':'climb_assess','input':inputs,
               'receipt':{**receipt_basis,'absenceVerified':False,'method':'climb_assess'}}
        second={'id':'second','kind':'climb_verify_absence','input':{**inputs,'proposal':elicited},
                'receipt':{**receipt_basis,'absenceVerified':True,'method':'climb_verify_absence'}}
        verifier.verified={'second':second}
        verifier.units=coverage.by_key([{**first,'input_key':key},{**second,'input_key':key}],'input_key')
        requirement_input={'question':{'policy':coverage.climb_omission_evidence.POLICY,'element':'photograph',
                                        'dependencySha256':'dep'},'slice':receipt_basis['evidenceSha256']}
        requirement_id,_=coverage.climb_requirements.identity(VERSION['id'],CLIMB,'omission:photograph',requirement_input)
        requirement={'state':'absent','receipt':{'verificationId':'second',
                      'evidenceSha256':receipt_basis['evidenceSha256'],'assessment':elicited[0]},'work_ids':['first','second']}
        verifier.requirements={requirement_id:requirement}
        claim={'sourceDocumentId':VERSION['id'],'sourceSha256':VERSION['sha256'],'assessmentId':'second',
               'evidenceSha256':wire_digest([second['receipt']]),'reason':elicited[0]['reason']}
        self.assertTrue(verifier.absence(CLIMB,'photograph',claim))
        requirement['state']='blocked'
        self.assertFalse(verifier.absence(CLIMB,'photograph',claim))
        requirement['state']='absent'
        verifier.units[key].pop(0)
        self.assertFalse(verifier.absence(CLIMB,'photograph',claim))

    def test_reader_update_can_reuse_only_identical_whole_source_evidence(self):
        bundle=climb_pdf_resume.TextOnlyReaderBasis('new','old','whole')
        candidate={'evidenceRevisionIds':['fact'],'mediaSha256':'media','_letteredTextOnly':{'sha256':'whole'}}
        current,previous=climb_pdf_resume.evidence_bases(bundle,candidate)
        self.assertEqual(previous,climb_pdf_resume.evidence_bases('old',candidate)[0])
        self.assertEqual(current,climb_pdf_resume.evidence_bases('new',candidate)[0])
        self.assertIsNone(climb_pdf_resume.evidence_bases(bundle,{**candidate,'_letteredTextOnly':{'sha256':'foreign'}})[1])

    def test_archived_original_must_have_a_matching_edition_and_receipt_checksum(self):
        body={'sourceDocumentId':VERSION['id'],'sha256':VERSION['sha256'],'sizeBytes':2500,
              'objectKey':'source-copies/objects/'+VERSION['sha256']}
        receipt={**body,'receiptSha256':coverage.digest(body)}
        db=SimpleNamespace(execute=lambda *args:SimpleNamespace(fetchone=lambda:{'receipt':receipt}))
        self.assertTrue(coverage.archived_original(db,VERSION))
        receipt['sourceDocumentId']='old-edition'
        self.assertFalse(coverage.archived_original(db,VERSION))
        receipt['sourceDocumentId']=VERSION['id']
        receipt['sizeBytes']=2501
        self.assertFalse(coverage.archived_original(db,VERSION))

    @unittest.skipUnless(climb_assembly.BUNDLE.with_name('pdf-grade-projection.mjs').is_file(),
                         'build the PDF grade projection helper to exercise the pinned owner function')
    def test_grade_projection_uses_pinned_owner_code(self):
        source=[{'system':'UNSPECIFIED','value':v} for v in ('V1','V3','V4','6A+')]
        public=coverage.projected_grades(source)
        self.assertEqual(public,[{'system':'Font','value':v} for v in ('5','6A','6B','6A+')])
        self.assertNotEqual(public,[*public[:-1],{'system':'Font','value':'8B'}])


if __name__=='__main__':
    unittest.main()
