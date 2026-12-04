from collections import Counter
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID
from zipfile import ZipFile

from PIL import Image

from rockingest_engine import climb_assembly, climb_assets, climb_topos, source_appearances
from website_documentary_photos import documentary_captions, stage_documentary
from website_photo_sources import checked_plates


FIELD = 'source_documentary_photo'
BUNDLE = os.environ.get('ROCKINGEST_DOCUMENTARY_ASSEMBLER')


def uid(n):
    return str(UUID(int=n))


def catalogue(name, number, *, place='Ridge'):
    return {'name':name,'label':number,'place':place,'table':[{'citation':{'block':f'row-{number}'}}]}


def page(language, placements):
    url = f'https://publisher.test/{language}/ridge'
    blocks = [{'key':str(slot),'kind':'photo','text':f'{title} {caption}','sourceUrl':url,'sourceSha256':'a'*64,
               'domPath':f'gallery img:nth-of-type({slot})',
               'galleryItem':{'index':slot-1,'caption':caption,'title':title,'slug':f'photo-{slot}.jpg',
                              'assetUrl':f'https://publisher.test/plates/photo-{slot}.jpg'}}
              for slot,title,caption in placements]
    return {'language':language,'url':url,'blocks':blocks}


def archived_image(format):
    output = BytesIO()
    with Image.new('RGB',(180,120),(81,94,105)) as image:
        image.save(output,format)
    original = output.getvalue()
    checksum = sha256(original).hexdigest()
    archive = BytesIO()
    with ZipFile(archive,'w') as stored:
        stored.writestr('sha256/'+checksum,original)
    return original,checksum,archive


class CaptionSelectionTests(unittest.TestCase):
    def test_explicit_and_attributed_action_captions_resolve_only_the_exact_name(self):
        routes = [catalogue('Sparrow','7'),catalogue('Sparrow Wing','8'),catalogue('Irene Costa','9')]
        pt = page('pt',[(1,'Irene Costa - Sparrow Wing','Irene Costa na abertura da via Sparrow Wing. Foto de Rui Lima.'),
                        (2,'Irene Costa','Irene Costa no Sparrow. Foto de Rui Lima.'),
                        (3,'Irene Costa','Foto de Irene Costa.'),
                        (4,'Irene Costa','Irene Costa no setor Norte.'),
                        (5,'Sparrow Wing','Distant view with Sparrow Wing in the background.')])
        en = page('en',[(1,'Irene Costa','Irene Costa climbing Sparrow Wing. Photo by Rui Lima.'),
                        (2,'Irene Costa','Route: Sparrow. Photo by Rui Lima.'),
                        (3,'Irene Costa','Photo by Irene Costa.'),
                        (4,'Irene Costa','Irene Costa at North Sector.'),
                        (5,'Sparrow Wing','The profile next to Sparrow Wing.')])
        accepted,holds = documentary_captions([pt,en],routes,routes)
        self.assertEqual([(r['slot'],r['key'][2]) for r in accepted],[(1,'Sparrow Wing'),(2,'Sparrow')])
        self.assertEqual(holds,[])
        self.assertEqual(accepted[0]['placements'][1]['credit'],'Photo by Rui Lima.')
        self.assertEqual(accepted[0]['placements'][0]['citation']['sourceUrl'],pt['url'])

    def test_monolingual_source_and_missing_translation_are_distinct(self):
        routes = [catalogue('Ash & Ember','31'),catalogue('Ember','32')]
        en = page('en',[(1,'Route photograph','Route: Ash & Ember. Photo by N. Reed.')])
        single,holds = documentary_captions([en],routes,routes)
        self.assertEqual(single[0]['key'],('Ridge','31','Ash & Ember'))
        self.assertEqual(holds,[])
        absent = page('pt',[])
        self.assertEqual(documentary_captions([en,absent],routes,routes)[1][0]['code'],
                         'documentary_gallery_placement_conflict')
        other = page('pt',[(1,'Ember','Via: Ember.')])
        self.assertEqual(documentary_captions([en,other],routes,routes)[1][0]['code'],
                         'documentary_caption_identity_conflict')

    def test_duplicate_identity_wrong_asset_and_near_spelling_all_hold(self):
        en = page('en',[(1,'Route photograph','Route: Étoile.')])
        base = [catalogue('Étoile','31')]
        checks = (
            (base+[catalogue('Étoile','8',place='South Wall')],[en],'documentary_caption_identity_conflict'),
            ([catalogue('Etoile','31')],[en],'documentary_caption_not_matched'),
        )
        for rows,docs,code in checks:
            with self.subTest(code=code):
                placed,holds = documentary_captions(docs,rows,rows)
                self.assertFalse(placed)
                self.assertEqual(holds[0]['code'],code)
        crossed = deepcopy(en)
        crossed.update(url='https://publisher.test/pt/ridge',language='pt')
        crossed['blocks'][0]['galleryItem']['assetUrl'] = 'https://other.test/photo-1.jpg'
        self.assertEqual(documentary_captions([en,crossed],base,base)[1][0]['code'],
                         'documentary_gallery_placement_conflict')


class Producer:
    def __init__(self,test):
        self.assets = {}
        self.current = []
        test.enterContext(patch('rockingest_engine.climb_assembly.approved_rows',
                                side_effect=lambda *_:[{'payload':f} for f in self.current]))
        test.enterContext(patch('rockingest_engine.source_attachments.current_versions',return_value=[]))
        test.enterContext(patch('rockingest_engine.climb_topos.prepared',return_value={}))
        self.remember = test.enterContext(patch('rockingest_engine.climb_assets.remember',side_effect=self.stage))
        self.put = test.enterContext(patch('rockingest_engine.blobs.put',side_effect=self.put_bytes))
        self.bytes = {}

    def put_bytes(self, data):
        checksum = sha256(data).hexdigest()
        self.bytes[checksum] = data
        return checksum

    def stage(self,db,version,meta,checksum):
        asset = climb_assets.asset_id(checksum)
        self.assets.setdefault(asset,{'assetId':asset,'sha256':checksum,'byteSize':len(self.bytes[checksum]),'mimeType':'image/jpeg'})
        return asset

    def execute(self,sql,params):
        if "f.field='source_documentary_photo'" in sql:
            rows = [{'id':f['revisionId'],'source_id':uid(2),'citation':f['citation']} for f in self.current]
        elif 'FROM source_fact_revisions r' in sql or 'FROM source_maps' in sql:
            rows = []
        elif 'SELECT receipt FROM climb_media_assets' in sql:
            rows = [{'receipt':self.assets[params[0]]}] if params[0] in self.assets else []
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchall=lambda:rows,fetchone=lambda:next(iter(rows),None))

    def field(self,db,version,unit,entity,subject,cite,values,counts,*,placement):
        assert placement=='gallery:1'
        fact = {'sourceSubjectId':subject,'subjectKind':entity['kind'],'operation':'upsert','sourceVersionId':version['id'],
                'uncertain':False,'revisionId':uid(45),'field':FIELD,'value':values[FIELD],'citation':cite}
        if fact not in self.current:
            self.current.append(fact)


def materialize(db, format='JPEG', *, broken=False):
    raw,checksum,archive = archived_image(format)
    doc = page('en',[(1,'Crag photograph','Route: Ash & Ember. Photo by N. Reed.')])
    entry = catalogue('Ash & Ember','31')
    [binding],holds = documentary_captions([doc],[entry],[entry])
    assert not holds
    version = {'id':uid(7),'source_id':uid(2)}
    original = {'url':doc['blocks'][0]['galleryItem']['assetUrl'],'original':checksum,'image':checksum}
    records = {'originals':[original],'documents':[{}]}
    with ZipFile(archive) as sealed:
        plate = checked_plates(None,('sha',records),doc,archive=sealed)[1]
        photo = {'version_id':uid(7),'id':uid(21),'number':2,'sha256':'a'*64,'url':doc['url'],'text':doc['blocks'][0]['text']}
        evidence = {doc['url']:(photo,uid(26),{})}
        if broken:
            original['original'] = 'b'*64
        result = stage_documentary(db,version,{'kind':'problem'},uid(5),binding,plate,sealed,
                                  records['originals'],evidence,doc['url'],Counter(),db.field)
    return raw,result


class DocumentaryProducerTests(unittest.TestCase):
    def test_ordinary_gallery_asset_and_photo_projection_are_idempotent(self):
        db = Producer(self)
        original,first = materialize(db)
        again,second = materialize(db)
        self.assertEqual((original,first),(again,second))
        self.assertEqual(first['assetSha256'],first['originalSha256'])
        self.assertEqual(len(db.assets),1)
        self.assertEqual(len(db.current),1)
        self.assertEqual(first['placements'][0]['credit'],'Photo by N. Reed.')
        self.assertEqual(db.current[0]['citation']['locator']['documentaryPhoto']['originalSha256'],first['originalSha256'])
        self.assertEqual(climb_topos.groups(climb_assets.attachments(db,uid(7))),{})
        [attachment],pending = climb_assets.photos(db,uid(7))
        self.assertEqual(pending,[])
        self.assertIsNone(attachment['drawing'])
        self.assertEqual(attachment['media']['kind'],'PHOTO')
        self.assertEqual(attachment['media']['attribution'],'Route: Ash & Ember. Photo by N. Reed.')
        self.assertEqual(attachment['media']['documentaryPhoto']['evidenceId'],db.current[0]['revisionId'])
        self.assertEqual(attachment['media']['documentaryPhoto']['originalSha256'],first['originalSha256'])
        for key in ('imageView','preparation','publication'):
            self.assertNotIn(key,attachment['media'])

    def test_wrong_documentary_source_revision_or_catalog_receipt_supplies_no_attachment(self):
        db = Producer(self)
        _,photo = materialize(db)
        raw = db.current[0]['citation']['locator']['documentaryPhoto']
        raw['assetSha256'] = 'f'*64
        self.assertEqual(climb_assets.photos(db,uid(7)),([],[]))
        raw['assetSha256'] = photo['assetSha256']
        db.assets[photo['assetId']]['assetId'] = uid(46)
        self.assertEqual(climb_assets.photos(db,uid(7)),([],[]))

    def test_png_is_projected_from_exact_original_and_mismatched_bytes_are_held(self):
        db = Producer(self)
        raw,photo = materialize(db,'PNG')
        self.assertEqual(sha256(raw).hexdigest(),photo['originalSha256'])
        self.assertNotEqual(photo['assetSha256'],photo['originalSha256'])
        self.assertTrue(db.bytes[photo['assetSha256']].startswith(b'\xff\xd8\xff'))
        with self.assertRaises((ValueError,KeyError)):
            materialize(db,broken=True)
        self.assertEqual(len(db.assets),1)

    def test_bad_optional_member_does_not_discard_other_gallery_readings(self):
        _,good,archive = archived_image('JPEG')
        unknown = 'd'*64
        doc = page('en',[(1,'Ash & Ember','Route: Ash & Ember.'),(2,'General view','The wall at sunset.')])
        originals = [{'url':b['galleryItem']['assetUrl'],'original':sha,'image':sha}
                     for b,sha in zip(doc['blocks'],(unknown,good),strict=True)]
        failures = {1:None}
        with ZipFile(archive) as sealed:
            plates = checked_plates(None,('sha',{'originals':originals,'documents':[{}]}),doc,archive=sealed,
                                    documentary_errors=failures)
        self.assertIn(unknown,failures[1])
        self.assertEqual(list(plates),[2])

    def test_media_progress_does_not_count_an_old_stage_receipt(self):
        db = Producer(self)
        _,photo = materialize(db)
        row = {'subjectId':uid(5),'climbId':uid(55),'documentaryPhotos':[dict(photo,status='received')],'appearances':[],
               'place':'Ridge','number':'31'}

        class ReportDb:
            def execute(self,sql,_):
                rows = [{'id':uid(7)}] if 'FROM versions' in sql else []
                if 'FROM source_import_sections' in sql:
                    rows = [{'input':{'section':'Ridge','entries':[row],'unresolved':[],
                             'documentaryMediaHolds':[{'slot':5,'code':'documentary_original_unavailable'}]},
                             'updated_at':'same'}]
                class Result(list):
                    def fetchone(self):return next(iter(self),None)
                    def fetchall(self):return self
                return Result(rows)

        report = source_appearances.report(ReportDb(),uid(2))
        self.assertEqual(report['documentaryMedia'],{'documented':1,'supplied':1,'received':0,'pending':1,
                                                      'sourceUnresolved':1,'holds':1})
        self.assertEqual(report['allViewsChecked'],0)
        self.assertEqual(report['unresolvedSourceReadings'],0)

    @unittest.skipUnless(BUNDLE,'requires the committed local climb assembler bundle')
    def test_normal_assembler_keeps_a_documentary_photo_plain_and_preserves_owned_geometry(self):
        db = Producer(self)
        _,photo = materialize(db)
        documentary, _ = climb_assets.photos(db,uid(7))
        rows = []

        def fact(subject,kind,field,value):
            seq = len(rows)+1
            row = {'sourceSubjectId':uid(subject),'subjectKind':kind,'field':field,'value':value,
                   'operation':'upsert','observationId':uid(100+seq),'revisionId':uid(200+seq),'revision':1,
                   'previousRevisionId':None,'sourceVersionId':uid(7),'retractionReason':None,'visibility':'PUBLIC',
                   'uncertain':False,'verificationNote':None,
                   'derivation':{'origin':'SOURCE','recipe':'test','inputs':[],'scannerDerived':False},
                   'citation':{'sourceDocumentId':uid(7),'pageId':uid(28),'pageNumber':1,'sourceText':'Evidence',
                               'imageUrl':None,'locator':{},'evidenceSha256':'a'*64},
                   'approval':{'kind':'fact_decision'}}
            rows.append({'sequence':seq,'receivedAt':'2026-12-01T10:00:00Z','fact':row})
            return row['revisionId']

        for subject,kind,name in ((1,'area','Area'),(3,'sector','Sector'),(4,'boulder','Rock'),(5,'problem','Ash & Ember')):
            fact(subject,kind,'name',name)
        for subject,kind,parent in ((3,'sector',1),(4,'boulder',3),(5,'problem',4)):
            fact(subject,kind,'subject_relation',{'schemaVersion':1,'contract':'source.subject-relation.v1',
                                                 'relation':'parent','targetSourceSubjectId':uid(parent)})
        fact(5,'problem',FIELD,db.current[0]['value'])
        reviewed = rows[-1]['fact']
        claim = reviewed['revisionId'] = db.current[0]['revisionId']
        reviewed['citation']['evidenceSha256'] = db.current[0]['citation']['evidenceSha256']
        snapshot = {'sourceId':uid(2),'aliases':[],'records':[],'heads':[],'imports':[],'boundaryRecords':[]}
        packet = {'sourceId':uid(2),'rows':rows,'snapshot':snapshot,'settledSubjectIds':[uid(x) for x in (1,3,4,5)],
                  'pendingMediaSubjects':[],'photos':documentary}
        with patch.object(climb_assembly,'BUNDLE',Path(BUNDLE)):
            [plain] = climb_assembly.compiler('assemble',packet)
            self.assertTrue(plain['records'],plain['errors'])
            self.assertIn('line',plain['missing'])
            self.assertIn('photograph',plain['missing'])
            root = plain['records'][0]
            self.assertIn(claim,root['evidenceIds'])
            self.assertEqual(root['fields']['climb']['drawings'],[])
            self.assertEqual(root['fields']['media'][0]['assetId'],photo['assetId'])
            source_alias = [f'climbing_ingest:{uid(2)}:{uid(5)}',root['id']]
            snapshot['aliases'].append(source_alias)
            snapshot['heads'].append({'climb_id':root['id'],'revision':'4','revision_id':uid(83),'operation':'UPSERT',
                                      'context_ids':[]})
            snapshot['imports'].append({'id':root['id'],'complete':False})
            legacy = deepcopy(documentary[0])
            del legacy['media']['documentaryPhoto']
            legacy['media']['id'] = legacy['media']['assetId'] = uid(44)
            legacy['media']['sha256'] = 'c'*64
            legacy['media']['imageView'] = {'id':uid(45),'role':'CLEANED','originalSha256':'d'*64,'processing':'READY'}
            legacy['drawing'] = {'photoId':uid(44),'photoSha256':'c'*64,'label':'31',
                                 'points':[{'x':.2,'y':.8},{'x':.6,'y':.2}]}
            existing = deepcopy(root['fields'])
            existing.update(id=root['id'],revision=4,media=[legacy['media']])
            existing['climb']['drawings'] = [legacy['drawing']]
            snapshot['records'].append({'record':existing,'createdByHuman':False,'contributions':[],
                                        'corrections':{},'independent':False})
            packet['photos'] = [legacy,*documentary]
            [upgraded] = climb_assembly.compiler('assemble',packet)
            self.assertEqual(upgraded['id'],root['id'])
            self.assertEqual(upgraded['records'][0]['fields']['climb']['drawings'],[legacy['drawing']])
            self.assertEqual(upgraded['records'][0]['fields']['media'],[legacy['media'],documentary[0]['media']])
            self.assertEqual(climb_assembly.compiler('assemble',packet),[upgraded])
            foreign = deepcopy(documentary[0])
            foreign['media']['documentaryPhoto']['evidenceId'] = uid(87)
            packet['photos'] = [legacy,foreign]
            [held] = climb_assembly.compiler('assemble',packet)
            self.assertEqual(held['records'][0]['fields']['media'],[legacy['media']])
            drawn = deepcopy(documentary[0])
            drawn['drawing'] = {**legacy['drawing'],'photoId':photo['assetId'],'photoSha256':photo['assetSha256']}
            packet['photos'] = [legacy,drawn]
            [held] = climb_assembly.compiler('assemble',packet)
            self.assertEqual(held['records'][0]['fields']['media'],[legacy['media']])


if __name__=='__main__':
    unittest.main()
