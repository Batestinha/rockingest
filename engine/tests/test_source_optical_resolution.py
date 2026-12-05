from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID
import json,os
from rockingest_engine import source_optical_resolution as optical,guide_observer
from rockingest_engine.db import digest
from rockingest_engine.fact_revisions import wire_digest


def uid(n):return str(UUID(int=n))

def fixture():
    original='a'*64;subject=uid(1);edition=uid(2);source={'sourceUrl':'https://source.test/sector','sourceSha256':'b'*64,'block':'7','domPath':'img:nth-of-type(7)'}
    marks=[{'label':'8','colour':'green','x':.5,'y':v,'radiusPixels':15,'ocr':'8','glyph':'8','ocrConfidence':95,'glyphScore':.84} for v in (.2,.5,.8)]
    issues=[{'code':optical.CODE,'label':'8','colour':'green','originalSha256':original,'point':[m['x'],m['y']],
             'crop':{'sha256':str(i)*64,'sourceOriginalSha256':original,'sourcePixelBox':[480,int(m['y']*1000)-20,520,int(m['y']*1000)+20],'pixels':[40,40]}}
            for i,m in enumerate(marks,3)]
    geometry={'type':'polyline','points':[{'x':.506,'y':.1},{'x':.506,'y':.9}]}
    view={'trace':'verified','visibility':'visible','traceRequirementId':uid(3),'slot':7,'number':'8','originalSha256':original,'source':source,'issues':issues}
    row={'subjectId':subject,'place':'Face','number':'8','name':'Unknown','appearances':[view],'source':source}
    req={'id':view['traceRequirementId'],'state':'verified','resource_key':digest([(row['place'],row['number'],row['name']),7,'8']),
         'input':{'originalSha256':original,'source':source,'slot':7,'subjectId':subject,'number':'8','issues':issues,'geometrySha256':digest(geometry)},
         'receipt':{'originalSha256':original,'geometrySha256':digest(geometry)}}
    payload={'sourceSubjectId':subject,'sourceVersionId':edition,'field':'topo_line','operation':'upsert','uncertain':False,
             'revisionId':uid(4),'derivation':{'origin':'SOURCE'},'value':{'label':'8','imageSha256':'c'*64,'geometry':geometry},
             'citation':{'sourceDocumentId':edition,'pageId':uid(5),'locator':{'gallerySlot':7,'sourceOriginalSha256':original,'printedLabel':'8','sourceBlock':source,'numeralEvidence':marks}}}
    revision={'revision_id':uid(4),'revision_sha256':wire_digest(payload),'payload':payload,'page_id':uid(5),'page_version':edition,
              'original_sha256':original,'blob':original,'image_blob':'c'*64,'url':'https://source.test/whole.jpg','registered':True,'error_code':None,
              'registration_input':{'url':'https://source.test/whole.jpg'},'registration':{'originalSha256':original,'imageSha256':'c'*64,'sourceUrl':'https://source.test/whole.jpg'}}
    return row,view,req,revision,(1000,1000),edition

class Resolution(TestCase):
    def test_exact_current_line_and_all_marks(self):
        row,view,req,revision,pixels,edition=fixture();proof=optical.resolve(row,view,req,revision,pixels,edition)
        self.assertEqual(len(proof),3);self.assertEqual({p['geometrySha256'] for p in proof},{req['input']['geometrySha256']});self.assertEqual({p['distanceNativePixels'] for p in proof},{6.0})
        before,specs=guide_observer.entry_item(row,[edition,'sector']);view['resolvedIssueProofs']=proof
        after,after_specs=guide_observer.entry_item(row,[edition,'sector'])
        self.assertEqual(specs,after_specs);self.assertEqual(before['key'],after['key']);self.assertEqual([h['key'] for h in before['appearances'][0]['holds']],[h['key'] for h in after['appearances'][0]['holds']])
        self.assertEqual(len(after['appearances'][0]['holds']),3);self.assertTrue(all('resolvedBy' in h for h in after['appearances'][0]['holds']))
    def test_provenance_geometry_and_ambiguity_controls(self):
        # Re-sign an altered revision as if it were a distinct approved source
        # observation; exact trace receipt and occurrence still must refuse.
        for change in ('far','wrongLabel','missingGlyph','wrongSource','wrongSlot','otherColour','differentOriginal','partial','pending','mixed','failedRegistration','wrongRevisionDigest','wrongRequirement','variant'):
            row,view,req,revision,pixels,edition=fixture();p=revision['payload'];marks=p['citation']['locator']['numeralEvidence']
            if change=='far':
                p['value']['geometry']['points'][1]['x']=.9;req['input']['geometrySha256']=digest(p['value']['geometry']);req['receipt']['geometrySha256']=req['input']['geometrySha256']
            elif change=='wrongLabel':marks[-1]['label']='9'
            elif change=='missingGlyph':marks[-1]['ocr']=None
            elif change=='wrongSource':p['citation']['locator']['sourceBlock']={'sourceUrl':'https://other.test'}
            elif change=='wrongSlot':p['citation']['locator']['gallerySlot']=6
            elif change=='otherColour':marks[-1]['colour']='red'
            elif change=='differentOriginal':p['citation']['locator']['sourceOriginalSha256']='f'*64
            elif change=='partial':view['extent']='partial'
            elif change=='pending':req['state']='blocked'
            elif change=='mixed':view['issues'].append({'code':'unverified_number'})
            elif change=='failedRegistration':revision['registered']=False
            elif change=='wrongRevisionDigest':pass
            elif change=='wrongRequirement':req['input']['subjectId']=uid(60)
            elif change=='variant':row['namedVariant']=True
            revision['revision_sha256']='0'*64 if change=='wrongRevisionDigest' else wire_digest(p)
            with self.subTest(change=change):self.assertEqual(optical.resolve(row,view,req,revision,pixels,edition),[])
    def test_legacy_missing_proof_and_current_candidate_scope(self):
        row,view,req,revision,pixels,edition=fixture();self.assertEqual(optical.resolve(row,view,None,revision,pixels,edition),[])
        self.assertEqual(optical.resolve(row,view,req,None,pixels,edition),[])
        self.assertEqual(optical.resolve(row,view,req,revision,None,edition),[])
        self.assertFalse(optical.eligible(row,{**view,'trace':'blocked'}))
    def test_actual_W_stage1_candidate_census(self):
        path=os.getenv('WEBSITE_OPTICAL_ACTUAL_W')
        if not path:self.skipTest('actual W immutable inventory not configured')
        raw=Path(path).read_bytes();self.assertEqual(sha256(raw).hexdigest(),'2954487702e49db88e3acaae0003387971ea2e2aaef4722ea1ad31eaa9cb9e95')
        rows=json.loads(raw)['currentInput']['entries'];views=[(r,v) for r in rows for v in r['appearances']]
        self.assertEqual(len(rows),102);self.assertEqual(len(views),210)
        candidates=[(r['name'],v['slot'],len(v['issues'])) for r,v in views if optical.eligible(r,v)]
        self.assertEqual(candidates,[('Mancha branca',6,4),('Mancha branca',7,3)])
        self.assertTrue(any(v.get('slot')==42 and v.get('trace')=='blocked' and not optical.eligible(r,v) for r,v in views if r['name']=='Mancha branca'))

    def test_actual_W_approved_proofs_unchanged_views(self):
        from zipfile import ZipFile
        from io import BytesIO
        from PIL import Image
        from rockingest_guide_observer.__main__ import resolve_view_holds
        paths=[os.getenv(k) for k in ('WEBSITE_OPTICAL_ACTUAL_W','WEBSITE_OPTICAL_APPROVED_W','WEBSITE_OPTICAL_W_ORIGINALS')]
        if not all(paths):self.skipTest('actual approved immutable W inputs not configured')
        raw=Path(paths[0]).read_bytes();a=Path(paths[1]).read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),'2954487702e49db88e3acaae0003387971ea2e2aaef4722ea1ad31eaa9cb9e95')
        self.assertEqual(sha256(a).hexdigest(),'ba3f6c074a5a11bbcbe6ad36ee9a337a2618b48941d2dcd1da0a155665ce020c')
        x=json.loads(raw);approved=json.loads(a);rows=x['currentInput']['entries'];scope=[x['editionId'],'source']
        before=[guide_observer.entry_item(r,scope) for r in rows]
        out=[]
        with ZipFile(paths[2]) as z:
            for r in rows:
                for v in r['appearances']:
                    if not optical.eligible(r,v):continue
                    req=next(q for q in approved['traceRequirements'] if q['id']==v['traceRequirementId'])
                    rev=next(q for q in approved['approvedTopoLineFacts'] if q['payload']['citation']['locator']['gallerySlot']==v['slot'] and q['payload']['sourceSubjectId']==r['subjectId'])
                    original=z.read('sha256/'+v['originalSha256'])
                    self.assertEqual(sha256(original).hexdigest(),v['originalSha256'])
                    with Image.open(BytesIO(original)) as im:pixels=im.size
                    proof=optical.resolve(r,v,req,rev,pixels,x['editionId'])
                    out.append((r['name'],v['slot'],len(proof)))
                    if proof:v['resolvedIssueProofs']=proof
        self.assertEqual(out,[('Mancha branca',6,0),('Mancha branca',7,3)])
        after=[guide_observer.entry_item(r,scope) for r in rows]
        changed=[];resolved=[]
        for (old,specs),(new,newspecs) in zip(before,after):
            self.assertEqual(specs,newspecs)
            for o,n in zip(old['appearances'],new['appearances']):
                resolved.extend((new['name'],n['slot'],k) for k in resolve_view_holds(n,new))
                if o!=n:
                    changed.append((new['name'],n['slot']))
                    for h in n['holds']:h.pop('resolvedBy',None)
            self.assertEqual(old,new)
        self.assertEqual(changed,[('Mancha branca',7)])
        self.assertEqual([(n,s) for n,s,_ in resolved],[('Mancha branca',7)]*3)
