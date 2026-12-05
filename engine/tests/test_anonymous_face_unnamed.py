"""Source-only same-face and distinct-existing-parent boundaries."""
from copy import deepcopy
from hashlib import file_digest,sha256
from io import BytesIO
import json,os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID
from PIL import Image
from fastapi import HTTPException
from rockingest_engine import guide_anonymous_face as producer,guide_capture_coverage as capture
from rockingest_guide_observer import anonymous_face as face,proposal_protocol as protocol,website_assessment as website

def uid(n):return str(UUID(int=n))

class LiteralOmission(TestCase):
    def test_two_literal_publisher_rows_and_no_name_inference(self):
        publisher={'collection':'sample','sourceSectorId':'A','sourceRowId':'Untitled','datasetShas':['d'*64]}
        row={'name':None,'place':'Big rock','number':'6','sourceNameOmission':{'place':'Big rock','label':'6','sourceRowId':'Untitled','catalogueRoster':True,'pt':'a'*64,'en':'b'*64}}
        primary={'key':'1'*64,'kind':'tableRow','name':'?','place':'Big rock','number':'6','status':'captured','publisherRecord':publisher,'locator':{'sourceSha256':'a'*64,'language':'pt'},'cells':[{'label':'Route Name','text':'?','status':'captured'}]}
        peer={**deepcopy(primary),'key':'2'*64,'locator':{'sourceSha256':'b'*64,'language':'en'}}
        refs=[{'kind':'capture-block'}]
        self.assertEqual(producer.row_name_witness(row,primary,[(primary,refs),(peer,refs)]),[(peer,refs[0])])
        for mode in ('missing','duplicate','other_name','other_identity','wrong_number','wrong_source','missing_omission'):
            with self.subTest(mode=mode):
                r,p,s=deepcopy(row),deepcopy(primary),deepcopy(peer)
                pairs=[(p,refs),(s,refs)]
                if mode=='missing':pairs.pop()
                elif mode=='duplicate':pairs.append((s,refs))
                elif mode=='other_name':s['name']='Known';s['cells'][0]['text']='Known'
                elif mode=='other_identity':s['publisherRecord']['sourceRowId']='Wrong'
                elif mode=='wrong_number':s['number']='7'
                elif mode=='wrong_source':s['locator']['sourceSha256']='f'*64
                elif mode=='missing_omission':r.pop('sourceNameOmission')
                self.assertIsNone(producer.row_name_witness(r,p,pairs))

class RetainedMoedinhas(TestCase):
    def test_actual_source_pair_and_negative_singletons(self):
        path=os.getenv('ROCKINGEST_MOEDINHAS_FACE_SOURCE_REPLAY')
        ledger=os.getenv('ROCKINGEST_MOEDINHAS_FACE_LEDGER')
        if not path or not ledger:self.skipTest('optional exact member replay from retained source')
        raw=Path(ledger).read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),'168ce57361cf8f42da728254a6f366367c3d6c13b66a5096c5f05c01d114e80d')
        rows=json.loads(raw)['ledger']['entries']; self.assertEqual(len(rows),102)
        source=Path(path)
        with source.open('rb') as f:checksum=file_digest(f,'sha256').hexdigest()
        # The deliberately small local replay is not the complete current W archive.
        self.assertNotEqual(checksum,'9806b607ad8cdbed0b3dd92d3e47611dc828b70be01b0c1f01e908bec1a7852b')
        edition={'id':uid(8),'source_id':uid(9),'sha256':checksum,'original_blob':checksum,'media_type':'application/zip'}
        section='https://www.cabodaroca.pt/sectores/espinhaco'
        found=capture.website_capture(edition['id'],section,str(source),0,checksum,(),False)
        four={r['number']:r for r in rows if r['place']=='Moedinhas' and r['number'] in ('10','11','12','13')}
        plans={n:producer.packets(edition,uid(7),section,found,rows,r['subjectId']) for n,r in four.items()}
        self.assertEqual({n:len(v) for n,v in plans.items()},{'10':0,'11':0,'12':1,'13':1})
        for n in ('10','11'):
            self.assertEqual(producer.unavailable_reason(rows,four[n]['subjectId']),'anonymous_face_single_number_existing_identity_unresolved')
        for n in ('12','13'):
            item,selectors,manifest=plans[n][0];proof=manifest['sourceProof']
            self.assertEqual([p['slot'] for p in proof['photos']],[14,9,15])
            self.assertEqual({r['number'] for r in proof['rows']},{'12','13'})
            omitted=next(r for r in proof['rows'] if r['number']=='13')
            self.assertIsNone(omitted['name']);self.assertEqual(omitted['printedName'],'?')
            self.assertEqual(len(omitted['omissionWitnesses']),1)
            self.assertEqual([(p['slot'],p['selected']) for p in proof['comparisonRoster']],[(9,True),(10,False),(11,False),(15,True)])
            case={**{k:item[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field','name','number','place')},
                  'kind':'held','sourceLocation':{'captureItemKey':item['key'],'accountingKey':item['scopeSha256']}}
            reads=[]
            with patch('rockingest_engine.blobs.path',return_value=source):
                for spec in selectors:
                    selected={**spec,'id':protocol.digest([item['key'],spec])}
                    raw,mime,source_digest=producer.read(edition,uid(7),section,item['key'],selected,rows,found,item['scopeSha256'])
                    self.assertEqual(source_digest,spec['sha256'])
                    record={'evidenceId':selected['id'],'itemKey':item['key'],'representation':spec['kind'],
                            'sourceSha256':source_digest,'websiteRole':spec['role'],'websitePage':None,
                            'kind':'image' if mime=='image/jpeg' else 'websiteData'}
                    if mime=='image/jpeg':
                        with Image.open(BytesIO(raw)) as image:record['readFrame']={'width':image.width,'height':image.height}
                        record['attachment']=1+sum(r['kind']=='image' for r in reads)
                    else:record['websiteData']=json.loads(raw)
                    reads.append(record)
                stale=deepcopy(rows);next(r for r in stale if r['subjectId']==four['13']['subjectId'])['name']='different route'
                with self.assertRaises(HTTPException):
                    producer.read(edition,uid(7),section,item['key'],selected,stale,found,item['scopeSha256'])
            self.assertEqual(website.binding(case,reads),manifest)
            self.assertIn('comparisonContext',website.context(case,manifest,reads))
            self.assertEqual(face.audit(case,{'decision':'abstain','views':[]},manifest)[1]['independentExistingRockComparison'],'not_verified')
            wrong=deepcopy(reads);r=next(r for r in wrong if r['websiteRole']==face.OMISSION_ROW);r['websiteData']['name']='Known'
            self.assertIsNone(website.binding(case,wrong))
            wrong=deepcopy(rows);next(r for r in wrong if r['subjectId']==four['13']['subjectId'])['sourceNameOmission']['sourceRowId']='Wrong'
            self.assertEqual(producer.packets(edition,uid(7),section,found,wrong,four[n]['subjectId']),[])
            # A plausible two-number positive on a comparison image is not
            # a source-bound occurrence and cannot become a second view.
            photo=next(s for s in manifest['originals'] if s['role']==face.PRIMARY)
            alternative=next(s for s in manifest['originals'] if s['role']==face.CONTEXT)
            testview={'evidenceId':photo['id'],'region':[40,40,620,810],'members':[
              {'number':'12','numeralBox':[100,200,140,260],'stroke':[[120,270],[140,400]]},
              {'number':'13','numeralBox':[300,200,340,260],'stroke':[[320,270],[340,400]]}]}
            candidate=face.audit(case,{'decision':'propose','views':[testview]},manifest)[1]
            self.assertEqual(candidate['ownerDisposition'],'refused');self.assertTrue(candidate['physicalParentPending'])
            testpeer={**deepcopy(testview),'evidenceId':alternative['id']}
            self.assertIsNone(face.audit(case,{'decision':'propose','views':[testview,testpeer]},manifest)[0])
