"""Website Raster preparation and scoped pending seals through the ordinary assets."""
from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from PIL import Image

import foreground_website_rows
from rockingest_engine import blobs, climb_assets, reader_delivery, website_catalog_frames
from rockingest_engine.fact_revisions import wire_digest
from test_reader_pending_delivery import SECTION, SUBJECT, VERSION, candidate, fact, ident


class Store:
    def __init__(self):
        self.pages = {}
        self.registrations = {}
        self.projections = {}
        self.assets = {}
        self.views = []
        self.version = VERSION

    def execute(self, query, args):
        value = None
        if 'INSERT INTO units' in query:
            if "VALUES (%s,%s,'foreground_photo_check'" in query:
                key,version,_ordinal,inputs,receipt = args
                if version==self.version['id']:
                    self.registrations.setdefault(key,(inputs.obj,receipt.obj))
            else:
                key,version,kind,_ordinal,inputs,receipt = args
                if version==self.version['id'] and kind==website_catalog_frames.KIND:
                    self.projections.setdefault(key,{'input':inputs.obj,'receipt':receipt.obj,'completed_at':True,'error_code':None})
        elif 'INSERT INTO pages' in query:
            key,version,unit,number,_title,_text,url,blob,raw,frame,width,height = args
            if version==self.version['id']:
                self.pages.setdefault(key,dict(id=key,unit_id=unit,number=number,url=url,blob=blob,sha256=raw,
                                               image_blob=frame,width=width,height=height))
        elif 'SELECT * FROM pages WHERE id' in query or 'SELECT id FROM pages WHERE id' in query:
            value = self.pages.get(args[0])
        elif 'JOIN units u ON u.id=p.unit_id' in query:
            key,edition,source,original,raw = args
            page = self.pages.get(key)
            if (edition,source,original)==(self.version['id'],self.version['source_id'],self.version['sha256']) and page and page['sha256']==raw:
                inputs,receipt = self.registrations[page['unit_id']]
                value = {**page,'registration_input':inputs,'registration':receipt}
        elif 'SELECT input,receipt,completed_at,error_code FROM units' in query:
            key,edition,kind = args
            if edition==self.version['id'] and kind==website_catalog_frames.KIND:
                value = self.projections.get(key)
        elif 'INSERT INTO climb_media_assets' in query:
            identifier,version,sha,mime,width,height,blob = args
            self.assets.setdefault(identifier,{'asset_id':identifier,'version_id':version,'sha256':sha,'mime_type':mime,
                                                'width':width,'height':height,'image_blob':blob,'receipt':None})
        elif 'FROM climb_media_assets' in query:
            value = self.assets.get(args[0])
        elif 'UPDATE climb_media_assets SET receipt' in query:
            receipt,identifier = args
            self.assets[identifier]['receipt'] = receipt.obj
            value = {'asset_id':identifier}
        elif 'SELECT u.input->' in query:
            value = {'entries':[{'subjectId':SUBJECT,'number':'14','appearances':self.views}]}
        elif 'FROM climb_requirements' in query:
            view, = (view for view in self.views if view['traceRequirementId']==args[1])
            value = {'input':{**view,'subjectId':SUBJECT,'geometrySha256':None},'state':'blocked','receipt':None}
        else:
            raise AssertionError(query)
        return SimpleNamespace(fetchone=lambda:value)


def image_bytes(color,encoding):
    output = BytesIO()
    with Image.new('RGB',(16,12),color) as image:
        image.save(output,encoding)
    return output.getvalue()


def asset_receipt(owner_post):
    body = json.loads(owner_post.content)
    assert owner_post.url.path=='/v1/climbing/assets' and owner_post.headers['authorization']=='Bearer fixture'
    from base64 import b64decode
    data = b64decode(body['imageBase64'],validate=True)
    assert sha256(data).hexdigest()==body['sha256']
    with Image.open(BytesIO(data)) as decoded:
        assert decoded.format=='JPEG' and decoded.size==(body['width'],body['height'])
    answer = {key:body[key] for key in ('assetId','sha256','width','height','mimeType')}
    answer.update(schemaVersion=1,contract='rocksuite.photo-asset.receipt.v1',byteSize=len(data))
    answer['receiptSha256'] = wire_digest(answer)
    return httpx.Response(200,json=answer)


class WebsiteCatalogFrameTests(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(self.enterContext(TemporaryDirectory(prefix='website-catalog-frame-')))
        self.enterContext(patch.object(blobs,'root',return_value=self.scratch))
        self.db = Store()
        self.rendered = {}

    def prepare(self, archive, items):
        plates, entries = {}, []
        for slot,page,item,raw_size in items:
            plates[slot] = {'original':item,'gallery':{'index':slot-1,'slug':str(slot)},'pageNumber':page,
                            'reading':{'pixels':list(raw_size)},'supplementReceipt':None}
            entries.append(dict(slot=slot,number='14',extent='partial',trace='blocked',visibility='visible',
                 originalSha256=item['original'],traceRequirementId=ident(50+slot),source={'block':slot},
                 issues=[{'code':'ambiguous_junction'}]))
        self.db.views = entries
        inventory = [{'subjectId':SUBJECT,'number':'14','appearances':entries}]
        return foreground_website_rows.prepare_pending_gallery_frames(
            self.db,self.db.version,SECTION,inventory,plates,lambda _plate:archive,self.rendered)

    def stage(self, identifiers):
        client = httpx.Client(transport=httpx.MockTransport(asset_receipt))
        with (client, patch.object(climb_assets.httpx,'Client',return_value=nullcontext(client)),
              patch.object(climb_assets,'connect',return_value=nullcontext(self.db)),
              patch.object(climb_assets,'token',return_value='fixture'),
              patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://catalog.test'})):
            for identifier in sorted(identifiers):
                climb_assets.stage(self.db.assets[identifier],wake=False)

    def synthetic(self):
        path = self.scratch/'source.zip'
        items = []
        with ZipFile(path,'w') as archive:
            for slot,color in enumerate(((112,54,10),(74,114,142)),1):
                raw,frame = [image_bytes(color,encoding) for encoding in ('JPEG','PNG')]
                pair = [sha256(data).hexdigest() for data in (raw,frame)]
                for digest,data in zip(pair,(raw,frame),strict=True):
                    archive.writestr('sha256/'+digest,data)
                items.append((slot,40+slot,{'original':pair[0],'image':pair[1],'url':f'{SECTION}/{slot}.jpg'},(16,12)))
        return path,items

    def test_pending_only_ordinary_registration_asset_staging_and_mixed_same_photo(self):
        path,items = self.synthetic()
        with ZipFile(path) as archive, patch.object(climb_assets,'source_photo_jpeg',wraps=climb_assets.source_photo_jpeg) as jpeg:
            identifiers = self.prepare(archive,items)
            self.assertEqual(len(identifiers),2)
            prepared = candidate()
            pending = lambda sample: reader_delivery.missing_line(
                self.db,VERSION,sample,[fact(9,SUBJECT,'source_label','14')],SECTION)
            self.assertIsNone(pending(prepared), 'no Catalog receipt before ordinary staging')
            self.assertTrue(foreground_website_rows.record_pending_gallery_receipts(
                self.db,VERSION,SECTION,[{'subjectId':SUBJECT,'number':'14','appearances':self.db.views}]))
            self.assertEqual(self.db.views[0]['pendingPhotoProjectionHold']['code'],'pending_gallery_catalog_receipt_unverified')
            self.stage(identifiers)
            binding = pending(prepared)
            self.assertEqual(len(binding['readings']),2)
            self.assertEqual(prepared['records'][0]['fields']['media'],[])
            first,second = [item['frame'] for item in binding['readings']]
            self.assertNotEqual(first['projectedPhotoSha256'],items[0][2]['image'])
            self.assertEqual(jpeg.call_count,2)

            # A normal full-crop attachment consumes the same bytes and
            # retains its explicit full crop on the existing association.
            projection = climb_assets.render_photo_asset(self.db,VERSION['id'],
                {'image_blob':items[0][2]['image']},(0,0,1,1),None,self.rendered)
            self.assertEqual(jpeg.call_count,2)
            self.assertEqual((projection['assetId'],projection['crop']),(first['catalogAssetId'],[0,0,1,1]))
            self.rendered.clear()
            self.assertEqual(self.prepare(archive,items),identifiers)
            self.assertEqual(jpeg.call_count,2)

        root = prepared['records'][0]['fields']
        clean = {'kind':'PHOTO','assetId':ident(400),'sha256':'f'*64,
                 'preparation':{'originalSha256':first['projectedPhotoSha256']}}
        root['media'].append(clean)
        drawing = {'photoId':clean['assetId'],'photoSha256':clean['sha256']}
        root['climb']['drawings'].append(drawing)
        existing = deepcopy(root)
        reader_delivery.bind_line(prepared,pending(prepared))
        self.assertEqual(root['climb']['processing'][0]['source']['projectedPhotoSha256'],second['projectedPhotoSha256'])
        self.assertEqual(root['climb']['drawings'],existing['climb']['drawings'])
        self.assertEqual(root['media'],existing['media'])
        with patch.object(reader_delivery,'automatic_source',return_value=True):
            self.assertTrue(reader_delivery.recheck(self.db,VERSION,prepared,[fact(9,SUBJECT,'source_label','14')],{}))
            self.db.assets[second['catalogAssetId']]['receipt'] = None
            self.assertFalse(reader_delivery.recheck(self.db,VERSION,prepared,[fact(9,SUBJECT,'source_label','14')],{}))

    def test_wrong_edition_role_crop_frame_size_or_receipt_stays_held(self):
        path,items = self.synthetic()
        with ZipFile(path) as archive:
            ids = self.prepare(archive,items)
        self.stage(ids)
        first = self.db.views[0]
        read = lambda: website_catalog_frames.registered_frame(self.db,VERSION,SECTION,first)
        accepted = read()
        self.assertIsNotNone(accepted)
        self.assertIsNone(website_catalog_frames.registered_frame(self.db,{**VERSION,'id':ident(999)},SECTION,first))
        self.assertIsNone(website_catalog_frames.registered_frame(self.db,VERSION,SECTION+'/other',first))
        self.assertIsNone(website_catalog_frames.registered_frame(self.db,VERSION,SECTION,{**first,'panel':{'id':'crop'}}))
        # The byte-addressed Catalog row may have first been registered by
        # another version. Our edition has its own validated immutable proof.
        with patch.dict(self.db.assets[accepted['catalogAssetId']],{'version_id':ident(800)}):
            self.assertEqual(read(),accepted)
        basis = website_catalog_frames.registered_input(self.db,VERSION,SECTION,first)
        proof = self.db.projections[website_catalog_frames.projection_key(VERSION,basis)]['receipt']
        staged = self.db.assets[accepted['catalogAssetId']]
        for target,key,value in ((proof,'crop',[0,0,.8,1]),
                                 (first['galleryFrame'],'stagedFrameSha256','0'*64),
                                 (first['galleryFrame'],'pageId',self.db.views[1]['galleryFrame']['pageId']),
                                 (staged,'mime_type','image/png'),(staged,'width',100),
                                 (staged,'image_blob',items[1][2]['image']),
                                 (staged['receipt'],'receiptSha256','c'*64),
                                 (staged['receipt'],'byteSize',100),
                                 (staged,'receipt',None)):
            with self.subTest(key=key), patch.dict(target,{key:value}):
                self.assertIsNone(read())
        # A conflicting proof cannot be replaced by another projection under
        # the same immutable input key.
        with patch.dict(proof,{'crop':[0,0,.8,1]}), ZipFile(path) as archive:
            self.assertEqual(len(self.prepare(archive,items)),1)
            self.assertEqual(self.db.views[0]['pendingPhotoProjectionHold']['code'],'pending_gallery_projection_unverified')

    @unittest.skipUnless(os.environ.get('ROCKINGEST_SCOPED_PENDING_GALLERY_LINEAGE') and
                         os.environ.get('ROCKINGEST_SCOPED_PENDING_GALLERY_ARCHIVE'),'requires the retained raw gallery trio')
    def test_genuine_archive_slot_bytes_match_independently_exported_catalog(self):
        metadata = json.loads(Path(os.environ['ROCKINGEST_SCOPED_PENDING_GALLERY_LINEAGE']).read_bytes())
        self.db.version = {**VERSION,'sha256':metadata['originalArchiveSha256'],
                           'id':'a0a99ded-fd95-4997-97d9-8be0aeed98d5'}
        with ZipFile(os.environ['ROCKINGEST_SCOPED_PENDING_GALLERY_ARCHIVE']) as archive:
            manifest = archive.read('manifest.json')
            self.assertEqual(sha256(manifest).hexdigest(),metadata['sourceOnlySubsetManifestSha256'])
            originals = {item['original']:item for item in json.loads(manifest)['originals']}
            items=[]
            for slot,source in metadata['photoSlots'].items():
                item = originals[source['raw']]
                self.assertEqual((item['image'],item['url']),(source['registered'],source['publisherUrl']))
                with Image.open(BytesIO(archive.read('sha256/'+item['original']))) as image:
                    items.append((int(slot),400+int(slot),item,image.size))
            identifiers = self.prepare(archive,items)
        self.assertEqual(identifiers,{item['canonicalCatalogAssetId'] for item in metadata['photoSlots'].values()})
        self.stage(identifiers)
        for view in self.db.views:
            source = metadata['photoSlots'][str(view['slot'])]
            frame = website_catalog_frames.registered_frame(self.db,self.db.version,SECTION,view)
            self.assertEqual((frame['pageId'],frame['projectedPhotoSha256'],frame['catalogAssetId']),
                             (source['pageId'],source['canonicalCatalog'],source['canonicalCatalogAssetId']))
            self.assertNotEqual(frame['projectedPhotoSha256'],source['registered'])
