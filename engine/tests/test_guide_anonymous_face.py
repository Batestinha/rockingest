"""Read-only anonymous face proposal. Real retained originals are optional."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from PIL import Image
from fastapi import HTTPException
from rockingest_engine import guide_anonymous_face as producer,guide_capture_coverage as capture
from rockingest_engine import guide_proposal_broker as broker
from rockingest_guide_observer import anonymous_face as face,proposal_protocol as protocol,website_assessment as website


def uid(n):
    return str(UUID(int=n))


class FaceContract(TestCase):
    def setUp(self):
        self.target='4'
        self.manifest={'scopeSha256':'c'*64,'sourceProof':{'rows':[
            {'number':n,'subjectId':uid(int(n))} for n in ('4','5','6')]},
            'originals':[{'id':'a'*64,'role':face.PRIMARY},{'id':'b'*64,'role':face.CONTEXT}]}
        self.good={'decision':'propose','views':[{'evidenceId':'a'*64,'region':[40,40,620,810],'members':[
            {'number':'4','numeralBox':[100,200,140,260],'stroke':[[120,270],[140,400]]},
            {'number':'5','numeralBox':[300,200,340,260],'stroke':[[320,270],[340,400]]}]}]}

    def run_audit(self,value):
        return face.audit({'number':self.target},value,self.manifest)

    def test_proposal_is_review_only_and_reorder_stable(self):
        result,checks=self.run_audit(self.good)
        self.assertEqual(checks['candidateMembers'],[uid(4),uid(5)])
        self.assertEqual(checks['ownerDisposition'],'refused')
        self.assertTrue(checks['physicalParentPending'])
        self.assertIsNone(checks['sourceName'])
        reversed_answer=deepcopy(self.good)
        reversed_answer['views'][0]['members'].reverse()
        self.assertEqual(self.run_audit(reversed_answer),(result,checks))
        view=deepcopy(self.good['views'][0]); view['evidenceId']='b'*64
        self.good['views'].append(view)
        self.assertEqual(self.run_audit(self.good)[1]['ownerRefusal'],face.REASON)
        self.good['views'].reverse()
        self.assertEqual(self.run_audit(self.good)[0]['views'][0]['evidenceId'],'a'*64)

    def test_wrong_member_crossing_whole_sector_and_missing_target(self):
        def reject(update):
            invalid=deepcopy(self.good); update(invalid['views'][0])
            self.assertIsNone(self.run_audit(invalid)[0])
        reject(lambda v:v.update(region=[0,0,1000,1000]))
        reject(lambda v:v['members'][0].update(number='7'))
        reject(lambda v:v['members'][0].update(number='6'))
        reject(lambda v:v['members'][1].update(numeralBox=v['members'][0]['numeralBox']))
        reject(lambda v:v['members'][1].update(stroke=[[320,270],[900,400]]))
        reject(lambda v:v.update(evidenceId='d'*64))
        reject(lambda v:v.update(evidenceId='b'*64))
        self.assertEqual(self.run_audit({'decision':'abstain','views':[]})[1]['ownerRefusal'],'anonymous_face_unresolved')

    def test_canary_with_separate_negative_face(self):
        nonce='123456'
        answer={'decision':'propose','views':[{'evidenceId':'a'*64,'region':[50,65,665,930],'members':[
            {'number':nonce,'numeralBox':[85,125,215,180],'stroke':[[150,250],[150,800]]},
            {'number':'2','numeralBox':[365,125,415,180],'stroke':[[425,250],[425,800]]}]}]}
        self.assertTrue(broker.anonymous_face_canary_matches(answer,nonce))
        answer['views'][0]['members'][1]['number']='3'
        self.assertFalse(broker.anonymous_face_canary_matches(answer,nonce))
        self.assertGreater(len(broker.anonymous_face_canary_fixture(nonce)),500)


class RetainedSource(TestCase):
    def test_original_archive_and_held_rows(self):
        original=os.environ.get('ROCKINGEST_ANONYMOUS_FACE_ARCHIVE')
        source=os.environ.get('ROCKINGEST_ANONYMOUS_FACE_HOLDS')
        if not original or not source:
            self.skipTest('optional read-only retained source packet')
        original=Path(original); current=json.loads(Path(source).read_bytes())
        original_sha=sha256(original.read_bytes()).hexdigest()
        self.assertEqual(original_sha,'8a5c6413f746854923b38e0b9b876032680c7711c1fda2729f2a692a3abc81ca')
        section='https://www.cabodaroca.pt/sectores/ravina-do-abrigo'
        edition={'id':current['editionId'],'source_id':current['sourceId'],'sha256':original_sha,
                 'original_blob':original_sha,'media_type':'application/zip'}
        found=capture.website_capture(edition['id'],section,str(original),0,original_sha,(),False)
        inventory=current['inventoryId']
        by_number={r['number']:r for r in current['entries']}
        plans={n:producer.packets(edition,inventory,section,found,current['entries'],r['subjectId']) for n,r in by_number.items()}
        self.assertEqual({n for n,p in plans.items() if len(p)==1},set(map(str,range(3,11))))
        with patch.dict(os.environ,{producer.GLOBAL_ENV:'disabled'}):
            self.assertEqual(producer.ordinary_packets(edition,inventory,section,found,current['entries']),[])
        with patch.dict(os.environ,{producer.GLOBAL_ENV:'enabled'}):
            automatic=producer.ordinary_packets(edition,inventory,section,found,current['entries'])
            self.assertEqual(automatic,producer.ordinary_packets(edition,inventory,section,list(reversed(found)),list(reversed(current['entries']))))
            self.assertEqual(len(automatic),len({i['sharedReviewScope']['key'] for i,_,_ in automatic}))
            self.assertLess(len(automatic),8)
            for selected,specs,manifest in automatic:
                manual,=plans[selected['number']]
                self.assertEqual(({k:v for k,v in selected.items() if k!='sharedReviewScope'},specs,manifest),manual)
                self.assertIn(selected['sourceSubjectId'],selected['sharedReviewScope']['subjectIds'])
                aliases=producer.ordinary_equivalents(edition,inventory,section,found,current['entries'],selected['key'])
                self.assertEqual(aliases['groupKey'],selected['sharedReviewScope']['key'])
                self.assertIn(producer.packet_job_key({k:v for k,v in selected.items() if k!='sharedReviewScope'},specs),
                              [a['jobKey'] for a in aliases['aliases']])
            if prior:=os.environ.get('ROCKINGEST_ANONYMOUS_FACE_PRIOR_PLAN'):
                previous=json.loads(Path(prior).read_bytes())
                group=producer.ordinary_equivalents(edition,inventory,section,found,current['entries'],previous['case']['targetKey'])
                self.assertIn(previous['key'],[a['jobKey'] for a in group['aliases']])
                self.assertEqual(group['groupKey'],protocol.digest(['anonymous-face-scope-roster-v1',
                    {k:v for k,v in previous['sourceProof'].items() if k!='targetSubjectId'}]))
        item,selectors,manifest=plans['4'][0]
        self.assertEqual([p['slot'] for p in manifest['sourceProof']['photos']],[1,2,3])
        self.assertEqual({p['role'] for p in manifest['sourceProof']['photos']},{face.PRIMARY,face.CONTEXT})
        self.assertEqual(producer.packets(edition,inventory,section,list(reversed(found)),list(reversed(current['entries'])),
                                          by_number['4']['subjectId']),plans['4'])
        current_records=[]
        with patch('rockingest_engine.blobs.path',return_value=original):
            for spec in selectors:
                selected={**spec,'id':protocol.digest([item['key'],spec])}
                raw,mime,source_digest=producer.read(edition,inventory,section,item['key'],selected,
                                                      current['entries'],found,item['scopeSha256'])
                self.assertEqual(source_digest,spec['sha256'])
                record={'evidenceId':selected['id'],'itemKey':item['key'],'representation':spec['kind'],
                        'sourceSha256':source_digest,'websiteRole':spec['role'],'websitePage':None,
                        'kind':'image' if mime=='image/jpeg' else 'websiteData'}
                if mime=='image/jpeg':
                    with Image.open(BytesIO(raw)) as photo:
                        record['readFrame']={'width':photo.width,'height':photo.height}
                else:
                    record['websiteData']=json.loads(raw)
                current_records.append(record)
            stale=deepcopy(current['entries'])
            for row in stale:
                if row['subjectId']==by_number['4']['subjectId']:
                    row['assemblyErrors']=[]
            with self.assertRaises(HTTPException):
                producer.read(edition,inventory,section,item['key'],selected,stale,found,item['scopeSha256'])
        case={**{k:item[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field','name','number','place')},
              'kind':'held','sourceLocation':{'captureItemKey':item['key'],'accountingKey':item['scopeSha256']}}
        self.assertEqual(website.binding(case,current_records),manifest)
        wrong=deepcopy(current_records); wrong[0]['websiteData']['name']='another route'
        self.assertIsNone(website.binding(case,wrong))
