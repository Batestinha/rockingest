from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from os import environ
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
import unittest
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image

from rockingest_engine.db import digest
from rockingest_engine.web_inventory import inventory
from website_related_surfaces import (cached_observations, decode, linked_placements, observations, related_placements,
                                      register_surface, route_region, texture, trace_geometry)


def page(language, *, other_link=False, wrong_caption=False):
    base='https://example.org'
    prefix='/en' if language=='en' else ''
    url=base+prefix+'/overview'
    target=base+prefix+'/sector/real'
    items=[{'type':'image','src':'wix:image://v1/photo.jpg/picture','slug':'photo.jpg',
            'title':'Back face','description':'wrong' if wrong_caption else 'Climber on the side'}]
    data={'appsWarmupData':{'dataBinding':{'dataStore':{'recordsByCollectionId':{'g':{'one':{'photos':items}}}}}}}
    raw=('<html><head><script type="application/json" id="wix-warmup-data">'+json.dumps(data)+'</script></head>'
         '<body><main><section><h2>Local group</h2><a href="'+(base+'/wrong' if other_link else target)+'">Explore</a>'
         '<div class="pro-gallery" id="pro-gallery-container-1"><div data-hook="item-container" data-idx="0">'
         '<img data-hook="gallery-item-image-img" src="https://static.wixstatic.com/media/photo.jpg/v1/fit/photo.jpg"></div>'
         '</div></section></main></body></html>').encode()
    doc=inventory(raw,url,original_sha=sha256(raw).hexdigest()); doc['language']=language;doc['originalSha256']=sha256(raw).hexdigest()
    return raw,doc,target


def carrier(objects):
    out=BytesIO()
    with ZipFile(out,'w') as z:
        for b in objects:
            z.writestr('sha256/'+sha256(b).hexdigest(),b)
    return ZipFile(out)


def image_bytes():
    out=BytesIO(); Image.new('RGB',(20,20),(92,112,142)).save(out,'JPEG')
    return out.getvalue()


class RelatedGalleryTests(unittest.TestCase):
    def test_current_and_legacy_exact_placement_and_scope_negatives(self):
        raw,doc,sector=page('en')
        found=linked_placements(raw,doc,sector)
        self.assertEqual(len(found),1); self.assertEqual(found[0]['caption'],'Climber on the side')
        legacy=deepcopy(doc)
        for b in legacy['blocks']:
            b.pop('galleryItem',None)
        self.assertEqual(linked_placements(raw,legacy,sector),found)
        # A near-identical asset in another region is not the same native citation.
        image=next(b for b in legacy['blocks'] if b.get('assets'))
        image['domPath']+=' > a'
        self.assertEqual(linked_placements(raw,legacy,sector),[])
        self.assertEqual(linked_placements(raw,doc,sector+'-other'),[])
        self.assertEqual(linked_placements(raw+b' ',doc,sector),[])
        raw,doc,sector=page('en',other_link=True)
        self.assertEqual(linked_placements(raw,doc,sector),[])

    def test_bilingual_source_asset_conflict_missing_and_repeated_object(self):
        en,ed,eu=page('en');pt,pd,pu=page('pt')
        data=image_bytes(); sha=sha256(data).hexdigest()
        source=[{'url':eu,'language':'en','blocks':[]},{'url':pu,'language':'pt','blocks':[]}]
        originals=[{'url':'https://static.wixstatic.com/media/photo.jpg/v1/fit/photo.jpg','original':sha}]
        with carrier([en,pt,data]) as z:
            found=related_placements(z,[ed,pd],source,originals)
            self.assertEqual(len(found),1)
            self.assertEqual(found[0]['originalSha256'],sha)
            self.assertEqual(related_placements(z,[ed,pd],source,originals,('photo.jpg',)),[])
            self.assertEqual(related_placements(z,[ed,pd],source,[]),[])
            conflicting=[*originals,{'url':'https://static.wixstatic.com/media/photo.jpg','original':'a'*64}]
            self.assertEqual(related_placements(z,[ed,pd],source,conflicting),[])
        with carrier([en,pt]) as z:
            self.assertEqual(related_placements(z,[ed,pd],source,originals),[])
        changed,other,_=page('pt',wrong_caption=True)
        with carrier([en,changed,data]) as z:
            self.assertEqual(related_placements(z,[ed,other],source,originals),[])

    def test_true_independent_texture_and_other_surface(self):
        cv2.setNumThreads(1)
        rng=np.random.default_rng(18461)
        gray=cv2.GaussianBlur(rng.integers(0,255,(650,650),dtype=np.uint8),(5,5),.72)
        source=cv2.cvtColor(gray,cv2.COLOR_GRAY2RGB)
        path=np.float32([[300,60],[310,200],[300,340],[320,490],[320,610]])
        reading={'pixels':[650,650],'lines':[{'label':'1','points':(path/[650,650]).tolist()}],'marks':[]}
        path,mask=route_region(source,reading,'1')
        first=[texture(source,s,mask) for s in (512,768)]
        same=source.copy()
        # The top and foot of the photographed route are outside the independent crop.
        same[:120]=0; same[550:]=0
        proof=register_surface(source,same,path,first,[texture(same,650)])
        self.assertIsNotNone(proof);self.assertTrue(all(v<0 for v in proof['endpointDistancesToSourceHullPixels']))
        other=cv2.cvtColor(cv2.GaussianBlur(rng.integers(0,255,(650,650),dtype=np.uint8),(5,5),.72),cv2.COLOR_GRAY2RGB)
        self.assertIsNone(register_surface(source,other,path,first,[texture(other,650)]))
        # One-sided features on a neighbouring surface never establish the climbed corridor.
        other[:,0:250]=source[:,0:250]
        self.assertIsNone(register_surface(source,other,path,first,[texture(other,650)]))

    def test_current_trace_geometry_must_be_exact_and_scope_bound(self):
        row={'subjectId':'current','number':'1'}
        view={'traceRequirementId':'proof','number':'1','slot':3,'source':{'sourceUrl':'https://example.org'},
              'originalSha256':'a'*64}
        reading={'lines':[{'label':'1','points':[[.1,.2],[.2,.3],[.3,.4],[.4,.5]]}]}
        value=digest({'type':'polyline','points':[{'x':x,'y':y} for x,y in reading['lines'][0]['points']]})
        proof={'id':'proof','state':'verified','input':{**view,'subjectId':'current','geometrySha256':value},
               'receipt':{'geometrySha256':value,'originalSha256':view['originalSha256']}}
        self.assertEqual(trace_geometry(row,view,reading,proof),value)
        for bad in ({**row,'subjectId':'other'},{**row,'number':'2'}):
            self.assertIsNone(trace_geometry(bad,view,reading,proof))
        self.assertIsNone(trace_geometry(row,{**view,'source':{}},reading,proof))
        self.assertIsNone(trace_geometry(row,view,reading,{**proof,'state':'blocked'}))
        reading['lines'][0]['points'][0]=[.8,.7]
        self.assertIsNone(trace_geometry(row,view,reading,proof))


    def test_complete_nonmatch_cache_reopens_bytes_without_repeating_reader_or_write(self):
        row={'subjectId':'subj','number':'1','name':None,'assemblyErrors':['physical_rock_unresolved']}
        view={'traceRequirementId':'proof','number':'1','slot':3,'quote':'1 ? ?','visibility':'visible','trace':'verified',
              'source':{'sourceUrl':'https://example.org'},'originalSha256':'a'*64}
        row['appearances']=[view]
        reading={'lines':[{'label':'1','points':[[.1,.2],[.2,.3],[.3,.4],[.4,.5]]}]}
        value=digest({'type':'polyline','points':[{'x':x,'y':y} for x,y in reading['lines'][0]['points']]})
        proof={'id':'proof','state':'verified','input':{**view,'subjectId':'subj','geometrySha256':value},
               'receipt':{'geometrySha256':value,'originalSha256':view['originalSha256']}}
        class DB:
            receipt=None
            writes=0
            def execute(self,sql,params):
                if 'FROM climb_requirements' in sql:
                    return SimpleNamespace(fetchall=lambda:[proof])
                if sql.startswith('SELECT receipt'):
                    return SimpleNamespace(fetchone=lambda: {'receipt':self.receipt} if self.receipt else None)
                if sql.startswith('UPDATE units'):
                    self.receipt=params[0].obj;self.writes+=1
                    return SimpleNamespace(rowcount=1)
                raise AssertionError(sql)
        db=DB()
        version={'id':'version','sha256':'b'*64}
        docs=[{'url':'https://example.org','originalSha256':'c'*64,'blocks':[]}]
        args=(version,'sector','d'*64,None,[row],{3:{'reading':reading}},docs,docs,[],object(),lambda slot:object())
        with patch('rockingest_engine.db.connect',return_value=nullcontext(db)), \
             patch('rockingest_engine.db.foreground_unit',return_value='generated'), \
             patch('website_related_surfaces.observations',return_value={'complete':True,'peerSha256':['e'*64]}) as scan, \
             patch('website_related_surfaces.retained_member',return_value=b'reopened') as reopen, \
             patch('website_related_surfaces.target_scope',return_value=[{'citation':view['source']}]):
            cached_observations(*args,reader='reader')
            cached_observations(*args,reader='reader')
            self.assertEqual(db.writes,1);scan.assert_called_once();reopen.assert_called_once()
            self.assertNotIn('relatedPhotographicSurfaceEvidence',view)
            proof['state']='blocked'
            cached_observations(*args,reader='reader')
            self.assertEqual(db.writes,1);scan.assert_called_once();reopen.assert_called_once()


@unittest.skipUnless(environ.get('ROCKINGEST_RELATED_GALLERY_SOURCE_EVIDENCE'),'exact retained source corpus required')
class ActualSourceGalleryTests(unittest.TestCase):
    def test_four_current_held_rows_frozen_images_and_verified_geometry(self):
        cv2.setNumThreads(1)
        acquisition=Path(environ['ROCKINGEST_RELATED_GALLERY_SOURCE_EVIDENCE'])
        root=acquisition.parent; original=acquisition/'parent-9806-boulder-pages'
        source_manifest=(root/'reference-census/cabo-manifest.json').read_bytes()
        self.assertEqual(sha256(source_manifest).hexdigest(),'6b2d2b66f38af233ea399c284f144b4fed851c2aaa26bf94e93492301d0e3247')
        manifest=json.loads(source_manifest)
        overviews=[]; raw=[]
        for lang in ('en','pt'):
            b=(original/(lang+'-source.html')).read_bytes()
            d=json.loads((original/(lang+'-inventory.json')).read_text())
            raw.append(b); overviews.append(d)
            self.assertEqual(len(linked_placements(b,d,'https://www.cabodaroca.pt/'+('en/' if lang=='en' else '')+'sectores/espinhaco')),21)
        docs=[]
        with ZipFile(root/'parent-modern-route.orttf_7z/modern-panoramas.zip') as z:
            for record in json.loads(z.read('manifest.json'))['documents']:
                prior=json.loads(z.read('sha256/'+record['inventory']))
                b=z.read('sha256/'+prior['originalSha256'])
                self.assertEqual(sha256(b).hexdigest(),prior['originalSha256'])
                docs.append(inventory(b,record['url'],original_sha=prior['originalSha256']))
        for file in sorted((original/'originals').glob('*.bin')):
            body=file.read_bytes()
            self.assertEqual(sha256(body).hexdigest(),file.stem.split('-',1)[1]);raw.append(body)
        current_bytes=(root/'reader-first-2.15.1-W-location-evidence-retry-v1/W39-current-post-v1-core.json').read_bytes()
        current=json.loads(current_bytes)
        rows=[r for r in current['inventory']['entries'] if r['place']=='Moedinhas' and r['number'] in ('10','11','12','13')]
        self.assertEqual(len(rows),4)
        self.assertTrue(all(r['assemblyErrors']==['physical_rock_unresolved'] for r in rows))
        requirements={p['id']:p for p in current['traceBindings']['requirements']}
        readings=json.loads((root/'rock-audit/base-readings.json').read_bytes())
        plates={}; trace_proofs={}; frames={}
        for row in rows:
            [view]=row['appearances'];slot=view['slot'];reading=readings[str(slot)]
            body=(root/'rock-audit'/f'{slot}.jpg').read_bytes()
            self.assertEqual(sha256(body).hexdigest(),view['originalSha256'])
            frames[slot]=decode(body)
            gallery=next(b['galleryItem'] for b in docs[0]['blocks'] if b.get('galleryItem',{}).get('index')==slot-1)
            plates[slot]={'gallery':gallery,'reading':reading,'original':{'original':view['originalSha256']}}
            trace=requirements[view['traceRequirementId']]
            # The preserved independently exported current requirement has the
            # exact subject/number/original/current verified receipt and geometry.
            # Its detailed DB input citation is not in the bounded export; use
            # the separately preserved exact inventory citation in this fixture.
            self.assertEqual(trace['subjectId'],row['subjectId'])
            self.assertEqual(trace['number'],row['number'])
            self.assertEqual(trace['originalSha256'],view['originalSha256'])
            trace_proofs[trace['id']]={**trace,'input':{**trace,'source':view['source'],'slot':view['slot']}}
            self.assertEqual(trace_geometry(row,view,reading,trace_proofs[trace['id']]),trace['geometrySha256'])
        before=deepcopy(rows)
        with carrier(raw) as archive:
            peers=related_placements(archive,overviews,docs,manifest['originals'])
            self.assertEqual(len(peers),14)
            scan=observations(archive,rows,plates,overviews,docs,manifest['originals'],frames.__getitem__,
                              trace_proofs=trace_proofs)
            self.assertTrue(scan['complete'])
            self.assertEqual(len(scan['peerSha256']),14)
        actual={row['number']:row['appearances'][0].get('relatedPhotographicSurfaceEvidence') for row in rows}
        positive=actual['11']
        self.assertIsNotNone(positive)
        self.assertIn('e5475023fc2f19047d29640a81436c3d087ff8e8024b4e064e565bee518aec25',
                      {m['peer']['originalSha256'] for m in positive['matches']})
        self.assertTrue(positive['parentUnresolved'])
        self.assertTrue(positive['locationUnresolved'])
        self.assertTrue(positive['independentRouteGeometryUnchanged'])
        for n in ('10','12','13'):
            self.assertIsNone(actual[n])
        # The observation is deliberately the ONLY inventory change.
        for row in rows:
            for view in row['appearances']:
                view.pop('relatedPhotographicSurfaceEvidence',None)
        self.assertEqual(rows,before)
        if output:=environ.get('ROCKINGEST_RELATED_GALLERY_TEST_OUTPUT'):
            Path(output).write_text(json.dumps({'sourceId':current['sourceId'],'editionId':current['editionId'],
                'sourceSha256':current['originalSha256'],'currentInputSha256':sha256(current_bytes).hexdigest(),
                'scan':scan,'observations':actual},ensure_ascii=False,indent=2))
