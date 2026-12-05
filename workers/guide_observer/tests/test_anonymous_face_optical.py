"""Exact whole-frame coordinate, source paint, and read-only comparison controls."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image,ImageDraw
from rockingest_guide_observer import anonymous_face_optical as optical, anonymous_face as face
from rockingest_guide_observer import website_assessment as web

def mark(n,x,y,r=8):
    return {'label':n,'colour':'blue','x':x,'y':y,'radiusPixels':r,'ocr':n,'glyph':n,
            'ocrConfidence':96,'glyphScore':.9}

class Optical(TestCase):
    def source(self):
        import numpy as np
        image=Image.new('RGB',(400,300),'#adaa9c');d=ImageDraw.Draw(image)
        for x in (100,300):
            d.ellipse((x-8,100-8,x+8,100+8),fill='#0000ff')
            d.line((x,100,x,230),fill='#0000ff',width=7)
        points=[mark('12',.25,1/3),mark('13',.75,1/3)]
        reading={'lines':[{'label':'12','colour':'blue','points':[[.25,.3333],[.25,.7667]]},
                          {'label':'13','colour':'blue','points':[[.75,.3333],[.75,.7667]]}],'held':[]}
        member={'number':'12','numeralBox':[230,310,270,360],'stroke':[[250,400],[250,500],[250,650]]}
        return image,points,reading,member,np
    def run_member(self,image,marks,read,member,np):
        return optical.check_member(np.asarray(image),member,marks,read,{})
    def test_exact_number_and_connected_ink(self):
        image,points,r,m,np=self.source()
        result=self.run_member(image,points,r,m,np)
        self.assertEqual(result['numeralStatus'],'verified_centre_in_box')
        self.assertEqual(result['strokeStatus'],'verified_partial_fragment_on_numbered_ink')
        self.assertEqual(result['samplesOnSameNumberedPaint'],result['fragmentSamples'])
        wrong={**m,'number':'13'}
        self.assertEqual(self.run_member(image,points,r,wrong,np)['numeralStatus'],'different_printed_number')
        wrong={**m,'numeralBox':[300,400,350,450]}
        self.assertEqual(self.run_member(image,points,r,wrong,np)['numeralStatus'],'no_readable_marker_in_box')
        wrong=[*points,mark('12',.251,.334)]
        self.assertEqual(self.run_member(image,wrong,r,m,np)['numeralStatus'],'ambiguous_markers_in_box')
    def test_fragments_on_other_number_gap_and_shared_ink_do_not_pass(self):
        image,points,r,m,np=self.source()
        off={**m,'stroke':[[750,400],[750,500],[750,650]]}
        self.assertEqual(self.run_member(image,points,r,off,np)['strokeStatus'],'fragment_leaves_numbered_paint')
        g=image.copy();ImageDraw.Draw(g).rectangle((94,151,106,156),fill='grey')
        self.assertEqual(self.run_member(g,points,r,m,np)['strokeStatus'],'fragment_leaves_numbered_paint')
        joined=image.copy();ImageDraw.Draw(joined).line((100,200,300,200),fill='#0000ff',width=7)
        self.assertEqual(self.run_member(joined,points,r,m,np)['strokeStatus'],'shared_numbered_paint_component_unresolved')
        held={**r,'held':[{'label':'12','code':'ambiguous_branch'}]}
        self.assertEqual(self.run_member(image,points,held,m,np)['strokeStatus'],'independent_preview_route_unresolved')
        # A genuine painted spur sharing the same numbered component,
        # but separated from the independently traced route by bare rock.
        fork=image.copy();d=ImageDraw.Draw(fork)
        d.line([(100,140),(145,170),(145,220)],fill='#0000ff',width=7)
        spur={**m,'stroke':[[362,580],[362,680],[362,720]]}
        self.assertEqual(self.run_member(fork,points,r,spur,np)['strokeStatus'],'fragment_independent_route_corridor_unverified')
    def test_frame_hash_role_crop_dimensions_and_attachment_boundary(self):
        im,*_=self.source();stream=BytesIO();im.save(stream,format='JPEG')
        body=stream.getvalue();key='1'*64;source='2'*64
        manifest={'originals':[{'id':key,'kind':web.IMAGE,'sha256':source,'role':face.PRIMARY}]}
        record={'evidenceId':key,'kind':'image','representation':web.IMAGE,'sourceSha256':source,
                'websiteRole':face.PRIMARY,'attachment':1,'readSha256':sha256(body).hexdigest(),
                'readFrame':{'width':400,'height':300}}
        self.assertEqual(optical.frame_records(manifest,[record],[('image/jpeg',body)])[key][2],body)
        for change in ({'readSha256':'a'*64},{'readFrame':{'width':1280,'height':959}},
                       {'sourceSha256':'a'*64},{'websiteRole':face.CONTEXT},{'attachment':2}):
            with self.assertRaises(ValueError):optical.frame_records(manifest,[{**record,**change}],[('image/jpeg',body)])
        with self.assertRaises(ValueError):optical.frame_records(manifest,[record],[('image/jpeg',body+b' ')])
    def test_real_bounded_child_reports_absent_ink_and_timeout(self):
        # No printed glyph invokes the runtime font library, so this also
        # exercises the actual stock local child entry point without a font
        # fixture or a provider.
        image=Image.new('RGB',(400,300),'tan');buf=BytesIO();image.save(buf,format='JPEG')
        body=buf.getvalue();identifier='1'*64;source='2'*64;scope='3'*64
        manifest={'scopeSha256':scope,'sourceProof':{'rows':[{'number':'12'},{'number':'13'}],
                  'photos':[]},'originals':[{'id':identifier,'kind':web.IMAGE,'sha256':source,
                                             'role':face.PRIMARY,'archiveItemKey':'4'*64}]}
        record={'evidenceId':identifier,'kind':'image','representation':web.IMAGE,'sourceSha256':source,
                'websiteRole':face.PRIMARY,'attachment':1,'readSha256':sha256(body).hexdigest(),
                'readFrame':{'width':400,'height':300}}
        answer={'decision':'propose','views':[{'evidenceId':identifier,'region':[1,1,999,999],
                 'members':[{'number':'12','numeralBox':[230,310,270,360],'stroke':[[250,400],[250,500]]},
                            {'number':'13','numeralBox':[730,310,770,360],'stroke':[[750,400],[750,500]]}]}]}
        result=optical.review(answer,manifest,[record],[('image/jpeg',body)])
        self.assertEqual(result['status'],'one_or_more_optical_claims_unverified')
        self.assertEqual([m['numeralStatus'] for m in result['views'][0]['members']],['no_readable_marker_in_box']*2)
        self.assertTrue(result['physicalParentPending'])
        with patch.object(optical,'SECONDS',0.001):
            self.assertEqual(optical.review(answer,manifest,[record],[('image/jpeg',body)])['reason'],'optical_time_bound')

    def test_actual_signed_moedinhas_renditions(self):
        root=os.getenv('ROCKINGEST_ANONYMOUS_FACE_REAL_CAPTURE')
        font_dir=os.getenv('ROCKINGEST_ANONYMOUS_FACE_FONTS')
        archive=os.getenv('ROCKINGEST_ANONYMOUS_FACE_ORIGINALS')
        if not all((root,font_dir,archive)):self.skipTest('requires retained source and exact signed native result')
        # The test rehydrates actual independently reopened originals and
        # signed read digests. It makes no new provider call or owner receipt.
        import numbered_photo_lines as font_reader
        from rockingest_engine.guide_observer_evidence import preview
        path=Path(root);plan=json.loads((path/'plan.json').read_bytes())
        outcome=(path/'native-outcome.json').read_bytes()
        self.assertEqual(sha256(outcome).hexdigest(),'0f3aecacec0a6df84bdaf66fdb4558983826bf0ccdb974695e6148827010c661')
        receipt=json.loads(outcome)['receipt'];records=[];images=[];specs=[]
        proof=plan['sourceProof']
        with ZipFile(archive) as z:
            for evidence in receipt['evidence']:
                if evidence.get('websiteRole') not in (face.PRIMARY,face.CONTEXT):continue
                original=evidence['sourceSha256'];raw=z.read('sha256/'+original)
                self.assertEqual(sha256(raw).hexdigest(),original)
                rendered=preview(raw,original,retained_gallery=True)
                self.assertEqual(sha256(rendered).hexdigest(),evidence['readSha256'])
                images.append(('image/jpeg',rendered));records.append({**evidence,'kind':'image','attachment':len(images)})
                photo=next(p for p in proof['photos'] if p['originalSha256']==original)
                specs.append({'id':evidence['evidenceId'],'kind':web.IMAGE,'sha256':original,'role':photo['role'],'archiveItemKey':photo['itemKey']})
        manifest={'originals':specs,'sourceProof':proof,'scopeSha256':plan['scopeSha256']}
        with patch.object(font_reader,'Path',side_effect=lambda p:Path(font_dir) if p=='/usr/share/fonts/truetype/dejavu' else Path(p)):
            result=optical.measure(receipt['output'],manifest,records,images)
            self.assertEqual(result['status'],'partial_fragments_supported')
            view,=result['views'];self.assertTrue(view['allNumeralsMatched']);self.assertTrue(view['allPartialFragmentsMatched'])
            self.assertEqual([(m['number'],m['samplesOnSameNumberedPaint'],m['fragmentSamples']) for m in view['members']],
                             [('12',41,41),('13',42,42)])
            self.assertEqual(view['samePhotographedSurface'],'supported_on_rendition')
            self.assertEqual(len(view['comparisonObservations']),4)
            self.assertTrue(result['physicalParentPending']);self.assertTrue(result['linePending'])
            self.assertEqual(result['existingRockIdentity'],'unverified')
            # Wrong-frame transform: raw signed rendition pixel coordinates
            # masquerading as normalized values must not get optical credit.
            wrong=deepcopy(receipt['output'])
            m=wrong['views'][0]['members'][0]
            m['numeralBox']=[round(v*1000/1280) for v in m['numeralBox']]
            altered=optical.measure(wrong,manifest,records,images)
            self.assertEqual(altered['status'],'one_or_more_optical_claims_unverified')
