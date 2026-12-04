"""Read the independent sealed capture for tables and historical galleries."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from PIL import Image

from rockingest_engine import blobs, guide_capture_companions as companions, guide_capture_coverage as coverage
from rockingest_engine.db import canonical

SECTOR = 'https://guide.test/sector/a'
TRANSLATION = 'https://guide.test/fr/secteur/a'
SIBLING = 'https://guide.test/sector/b'
PHOTO = 'https://static.wixstatic.com/media/original.png'
FROZEN = 'https://static.wixstatic.com/media/frozen.png'


def image(color,fmt='PNG'):
    with BytesIO() as data:
        Image.new('RGB',(16,12),color).save(data,fmt)
        return data.getvalue()


def archive(manifest,members):
    with BytesIO() as data:
        with ZipFile(data,'w') as bundle:
            bundle.writestr('manifest.json',canonical(manifest))
            for ref,body in members.items():
                bundle.writestr('sha256/'+ref,body)
        return blobs.put(data.getvalue())


def gallery(index,image_url,title,caption):
    return {'key':f'block-{index}','kind':'image','galleryItem':{'index':index,'title':title,'caption':caption,
        'binding':['collection','sector','photos'],'slug':image_url.split('/')[-1],'assetUrl':image_url,
        'declaredUrl':image_url}}


def original_capture(*,with_photo=False,object_url=PHOTO,renditions=()):
    frozen = image('green')
    frozen_sha = sha256(frozen).hexdigest()
    media = {frozen_sha:frozen}
    originals = [{'url':FROZEN,'original':frozen_sha,'image':frozen_sha}]
    if with_photo:
        originals.append({'url':object_url,'original':frozen_sha,'image':frozen_sha})
    for acquisition,raw in renditions:
        image_sha = sha256(raw).hexdigest()
        media[image_sha] = raw
        originals.append({'url':acquisition,'original':image_sha,'image':frozen_sha})
    documents = []
    raw = b'<html><main>Captured publisher guide</main></html>'
    source_sha = sha256(raw).hexdigest()
    media[source_sha] = raw
    for language,url,alternates,title in (
            ('pt',SECTOR,[{'language':'x-default','url':SECTOR},{'language':'fr','url':TRANSLATION}],'Climbing'),
            ('fr',TRANSLATION,[{'language':'x-default','url':SECTOR}],'Escalade'),
            ('pt',SIBLING,[{'language':'x-default','url':SIBLING}],'Unrelated')):
        page = {'language':language,'url':url,'coverage':{},'alternates':alternates,'originalSha256':source_sha,
                'blocks':[gallery(0,object_url,title,'Climbing below the ridge.'),gallery(1,FROZEN,'Frozen','')]}
        body = canonical(page)
        inventory = sha256(body).hexdigest()
        media[inventory] = body
        documents.append({'url':url,'language':language,'coverage':{},'inventory':inventory})
    return archive({'documents':documents,'originals':originals},media),frozen_sha


def supplement(source, *, color='blue', url=PHOTO, title='Climbing', slot=1, declared_source=None, corrupt_member=False):
    raw = image(color)
    original = sha256(raw).hexdigest()
    receipt = {'slot':slot,'title':title,'slug':'original.png','url':url,'fetchedAtUtc':'2026-12-01T10:00:00+00:00',
               'bytes':len(raw),'sha256':original}
    return archive({'schema':companions.SCHEMA,'sourceArchiveSha256':declared_source or source,'images':[receipt]},
                   {original:image('red') if corrupt_member else raw}),original


class Registration:
    def __init__(self,*attachments):
        self.attachments = attachments

    def execute(self,sql,params):
        assert 'source_capture_companion' in sql and 'source_import_runs' in sql
        assert params[0]==params[2]
        result = [{'sha256':ref,'sections':sections} for ref,sections in self.attachments]
        return type('Rows',(),{'fetchall':lambda _:result})()


class IndependentCoverage(unittest.TestCase):
    def test_publisher_classifications_leave_unrelated_rendered_whitespace_outside_literal_proof(self):
        from rockingest_engine.web_sector_reading import CATALOGUE_FIELDS

        values = dict.fromkeys(CATALOGUE_FIELDS,'') | {'#':'7','Sub Sector':'South Wall','Route Name':'Normal',
            'Style':'Adventure','Type':'Multipitch','Opened by':'M. Lopes, P. Ramos','Date':'6/24/05',
            'Bolt Conditions':'No bolts','Rebolted':'Yes:  titanium'}
        proof = dict(collection='routes',sourceSectorId='local sector',sourceRowId='row-7',datasetSha256='1'*64)
        cells = [{'column':i,'label':label,'text':value.replace('  ',' '),'status':'captured'}
                 for i,(label,value) in enumerate(values.items(),1)]
        item = {'kind':'tableRow','place':'South Wall','number':'7','status':'captured','cells':cells}
        key = ('South Wall','7')
        rows = {key:[(values,proof)]}
        assert coverage.publisher_binding(item,rows) is None
        found = coverage.publisher_classifications(item,rows)
        assert {c['label']:c['quote'] for c in found['columns']}=={'Style':'Adventure','Type':'Multipitch'}
        info = coverage.publisher_classifications(item,rows,columns=coverage.INFORMATION_COLUMNS)
        self.assertEqual({c['label']:c['quote'] for c in info['columns']},
                         {'Opened by':'M. Lopes, P. Ramos','Date':'6/24/05','Bolt Conditions':'No bolts'})
        assert coverage.publisher_classifications(item,{key:[(values,proof),(values,proof | {'sourceSectorId':'other'})]}) is None
        assert coverage.publisher_classifications(item,{key:[(values | {'Rebolted':'No'},proof)]}) is None
        assert coverage.publisher_classifications(item,{key:[(values | {'Rebolted':'Yes:\xa0titanium'},proof)]}) is None
        assert coverage.publisher_classifications(item,{key:[(values | {'Route Name':'Normal in a different sector'},proof)]}) is None

    def test_exact_columns_duplicate_headers_and_empty_cells(self):
        value = {'kind':'row','headers':['#','Sub Sector','Grade','Grade','Notes'],'rowIndex':21,'tablePath':'table:nth-of-type(3)',
                 'html':'<dl><dt>#</dt><dd>A</dd><dt>Sub Sector</dt><dd>Ridge</dd><dt>Grade</dt>'
                        '<dd>V4</dd><dt>Grade</dt><dd>6B</dd><dt>Notes</dt><dd></dd></dl>'}
        kind,row = coverage.contents(value)
        self.assertEqual((kind,row['number'],row['row']),('tableRow','A',21))
        self.assertEqual([(cell['column'],cell['label'],cell['text']) for cell in row['cells']],
                         [(1,'#','A'),(2,'Sub Sector','Ridge'),(3,'Grade','V4'),(4,'Grade','6B'),(5,'Notes','')])
        _,negative = coverage.contents({**value,'html':value['html'].replace('<dt>Notes</dt>','<dt>Other</dt>')})
        self.assertEqual(negative['status'],'table_cells_unverified')

    def test_registered_originals_remain_separate_across_publisher_translations(self):
        self.enterContext(patch.dict(os.environ,{'ENGINE_EVIDENCE_DIR':self.enterContext(TemporaryDirectory())}))
        root,frozen = original_capture()
        edition = {'id':'current','sha256':root,'original_blob':root,'media_type':'application/zip'}
        companion,original = supplement(root)
        p = Registration((companion,[SECTOR]))
        with patch.object(companions,'file_digest',wraps=companions.file_digest) as hashed:
            found = coverage.coverage(p,edition,SECTOR)
            self.assertEqual(coverage.coverage(p,edition,SECTOR),found)
            self.assertEqual(hashed.call_count,1)
        slots = {(item['locator']['sourceUrl'],item['slot']):(item,refs) for item,refs in found}
        for loc in (SECTOR,TRANSLATION):
            attached,refs = slots[loc,1]
            self.assertEqual(attached['originalProvenance']['archiveSha256'],companion)
            self.assertEqual(attached['originalSha256'],original)
            self.assertEqual(refs[1]['kind'],'source-preview')
            self.assertEqual(sha256(companions.reopen(attached['originalProvenance'])).hexdigest(),original)
            caption,_,source_sha = coverage.block_evidence(edition,refs[0])
            self.assertEqual(json.loads(caption)['locator']['sourceUrl'],loc)
            self.assertEqual(source_sha,attached['locator']['sourceSha256'])
            self.assertEqual(slots[loc,2][0]['originalProvenance']['archiveSha256'],root)
            self.assertEqual(slots[loc,2][0]['originalSha256'],frozen)
        other = coverage.coverage(p,edition,SIBLING)
        self.assertEqual(other[0][0]['originalStatus'],'capture_original_not_retained')
        self.assertEqual(other[1][0]['originalStatus'],'bound')

    def test_wrong_address_unregistered_conflicting_and_corrupt_captures_stay_parked(self):
        self.enterContext(patch.dict(os.environ,{'ENGINE_EVIDENCE_DIR':self.enterContext(TemporaryDirectory())}))
        root,frozen = original_capture(with_photo=True)
        edition = {'id':'current','sha256':root,'original_blob':root,'media_type':'application/zip'}
        valid,original = supplement(root)
        wrong_url,_ = supplement(root,url=PHOTO+'/v1/fill/resized.png')
        wrong_title,_ = supplement(root,title='Another placement')
        wrong_parent,_ = supplement(root,declared_source='f'*64)
        wrong_slot,_ = supplement(root,slot=3)
        corrupt,_ = supplement(root,corrupt_member=True)
        second,second_image = supplement(root,color='purple')
        primary = lambda ledger: next((i,r) for i,r in coverage.coverage(ledger,edition,SECTOR)
                                      if i['kind']=='gallery' and i['locator']['sourceUrl']==SECTOR and i['slot']==1)
        self.assertEqual(primary(Registration())[0]['originalSha256'],frozen)
        for ref,status in ((wrong_url,'capture_companion_exact_placement_unverified'),
                           (wrong_title,'capture_companion_exact_placement_unverified'),
                           (corrupt,'capture_companion_image_unverified')):
            with self.subTest(status=status):
                held,refs = primary(Registration((ref,[SECTOR])))
                self.assertEqual(held['originalStatus'],status)
                self.assertFalse(any(r['kind']=='source-preview' for r in refs))
        for ref,status in ((wrong_parent,'capture_companion_source_mismatch'),
                           (wrong_slot,'capture_companion_exact_placement_unverified')):
            self.assertIn(status,{i['status'] for i,_ in coverage.coverage(Registration((ref,[SECTOR])),edition,SECTOR)
                                  if i['kind']=='captureHold'})
        held,refs = primary(Registration((valid,[])))
        self.assertEqual(held['originalStatus'],'capture_companion_association_pending')
        self.assertFalse(any(r['kind']=='source-preview' for r in refs))
        held,refs = primary(Registration((valid,[SECTOR]),(second,[])))
        self.assertEqual(held['originalStatus'],'capture_original_ambiguous')
        self.assertEqual({p['originalSha256'] for p in held['originalVariants']},{frozen,original,second_image})
        variants = [r for r in refs if r['kind']==companions.VARIANT_PREVIEW]
        self.assertEqual({r['originalSha256'] for r in variants},{frozen,original})
        self.assertTrue(all(sha256(companions.reopen(r['galleryProvenance'])).hexdigest()==r['originalSha256']
                            for r in variants))

    def test_exact_publisher_renditions_distinguish_sizes_and_conflicting_raw_bodies(self):
        self.enterContext(patch.dict(os.environ,{'ENGINE_EVIDENCE_DIR':self.enterContext(TemporaryDirectory())}))
        object_url = 'https://static.wixstatic.com/media/object.gif'
        fit = object_url+'/v1/fit/'
        resized = ((fit+'w_873,h_617,q_90,enc_avif,quality_auto/object.gif', image('blue','GIF')),
                   (fit+'w_300,h_212,q_88/object.gif',image('white')),
                   (fit+'h_617,w_873,q_90,enc_avif,quality_auto/object.gif',image('red')),
                   ('https://static.wixstatic.com/media/unrelated.gif/v1/fit/w_873,h_617/object.gif',image('black')))
        for with_photo in (False,True):
            root,frozen = original_capture(object_url=object_url,renditions=resized,with_photo=with_photo)
            edition = {'id':'current','sha256':root,'original_blob':root,'media_type':'application/zip'}
            data,refs = next((item,refs) for item,refs in coverage.coverage(Registration(),edition,SECTOR)
                             if item['kind']=='gallery' and item['slot']==1)
            self.assertEqual(data['originalSha256'],frozen if with_photo else None)
            self.assertEqual(data['originalStatus'],'bound' if with_photo else 'capture_original_not_retained')
            self.assertEqual(data['renditionStatus'],'ambiguous')
            self.assertEqual(sorted(r['publisherTransform']['width'] for r in data['renditions']),[300,873,873])
            self.assertEqual(sorted(r['status'] for r in data['renditions']),
                             ['bound','capture_rendition_ambiguous','capture_rendition_ambiguous'])
            available = [r for r in refs if r['kind']==companions.RENDITION_PREVIEW]
            self.assertEqual({r['renditionSha256'] for r in available},{sha256(raw).hexdigest() for _,raw in resized[:3]})
            for ref in available:
                self.assertEqual(ref['galleryProvenance']['normalizedArchiveSha256s'],[frozen])
                self.assertEqual(sha256(companions.reopen(ref['galleryProvenance'])).hexdigest(),ref['renditionSha256'])

    @unittest.skipUnless(os.environ.get('GUIDE_CAPTURE_RAVINA') and os.environ.get('GUIDE_CAPTURE_ESPINHACO'),
                         'requires retained original capture ZIPs')
    def test_actual_ravina_and_paginated_espinhaco(self):
        for env,suffix,wanted in (('GUIDE_CAPTURE_RAVINA','ravina-do-abrigo',32),('GUIDE_CAPTURE_ESPINHACO','espinhaco',202)):
            with self.subTest(section=suffix), patch.object(coverage.blobs,'path',return_value=Path(os.environ[env])):
                sector = 'https://www.cabodaroca.pt/sectores/'+suffix
                edition={'id':'fixture','media_type':'application/zip','original_blob':'fixture'}
                result=coverage.coverage(None,edition,sector)
                rows = [(item,refs) for item,refs in result if item['kind']=='tableRow']
                self.assertEqual(len(rows),wanted)
                self.assertTrue(all(len(item['cells'])==12 for item,_ in rows))
                self.assertGreaterEqual(len({item['locator']['stateSha256'] for item,_ in rows}),2)
                if suffix=='ravina-do-abrigo':
                    photos = [(item,refs) for item,refs in result if item['kind']=='gallery' and item['slot']==1]
                    self.assertEqual(len(photos),2)
                    for photo,refs in photos:
                        self.assertEqual(len(photo['caption'].splitlines()),16)
                        self.assertEqual(photo['originalStatus'],'bound')
                        result,mime,digest = coverage.block_evidence(edition,refs[0])
                        self.assertEqual((json.loads(result)['caption'],mime,digest),
                                         (photo['caption'],'application/json',photo['locator']['sourceSha256']))
                        with self.assertRaisesRegex(HTTPException,'coverage_source_scope_mismatch'):
                            coverage.block_evidence(edition,{**refs[0],'section':'https://other.invalid/site'})
