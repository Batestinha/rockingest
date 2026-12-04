import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import struct
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

import cv2
import numpy as np
from PIL import Image, ImageDraw

from record_publication_checks import PublicationChanged
import record_publication_checks
import unattended_website_appearances as verifier


STAMP = datetime(2026,12,4,0,0,tzinfo=timezone.utc)
FRAME = (240,150)
PATH = ((45,110),(118,60),(175,25))
OTHER = ((164,110),(115,77),(54,26))
PLACE = 'Under the arch'
PRINTED_INK = (12,160,40)
GRADE_POSITION = (159,108)
progress_report = verifier.source_appearances.report


def uid(n):
    return str(UUID(int=n))


def image_bytes(image, kind):
    stream = io.BytesIO()
    options = {'quality':97,'subsampling':0} if kind=='JPEG' else {}
    image.save(stream,format=kind,**options)
    return stream.getvalue()


def norm(path):
    return [{'x':x/FRAME[0],'y':y/FRAME[1]} for x,y in path]


def wire(path):
    metadata = b'{"version":"dp:4.25.1"}'
    tape = bytearray(b'DPREC\0'+len(metadata).to_bytes(2,'big')+metadata)
    for (x0,y0),(x1,y1) in zip(path,path[1:]):
        steps = max(abs(x1-x0),abs(y1-y0))
        for i in range(steps+1):
            message = bytearray(26)
            struct.pack_into('>HBB',message,0,22,149,1)
            struct.pack_into('>ii',message,8,round(x0+(x1-x0)*i/steps),round(y0+(y1-y0)*i/steps))
            struct.pack_into('>H',message,23,5)
            message[25] = 255
            tape.extend(message)
    tape.extend(struct.pack('>HBB3x',3,140,1))
    return bytes(tape)


class Killed(BaseException):
    pass


class Fixture:
    def __init__(self,test,seed=10,*,existing=False,extra=False,drawing_path=PATH,second_photo=False,install=True):
        self.root = Path(test.enterContext(TemporaryDirectory()))
        self.state = self.root/'state'
        self.state.mkdir(mode=0o700)
        self.config = self.root/'config.json'
        self.source,self.version,self.subject,self.climb,self.head,self.cut_id = [uid(seed+i) for i in range(6)]
        self.preparation,self.trace,self.ack = [uid(seed+i) for i in range(6,9)]
        self.example = f'https://publisher-{seed}.test'
        self.section = self.example+'/climbing'
        self.ref = self.root/'reference.json'
        self.edition_sha = f'{seed:064x}'
        rock = Image.new('RGB',FRAME,(86,91,67) if second_photo else (72,77,83))
        ImageDraw.Draw(rock).rectangle((13,25,26,135),fill=(124,108,74))
        marked = rock.copy()
        painter = ImageDraw.Draw(marked)
        painter.line(drawing_path,fill=PRINTED_INK,width=4)
        painter.text(GRADE_POSITION,'6c+',fill=(245,245,245))
        grade_box = painter.textbbox(GRADE_POSITION,'6c+')
        self.marked = marked
        self.clean_image = rock
        self.original = image_bytes(marked,'JPEG')
        (self.root/'original.jpg').write_bytes(self.original)
        self.original_sha = sha256(self.original).hexdigest()
        with Image.open(io.BytesIO(self.original)) as raw:
            frame = raw.convert('RGB')
        self.registered_frame = sha256(image_bytes(frame,'PNG')).hexdigest()
        jpeg = io.BytesIO()
        frame.save(jpeg,'JPEG',quality=92)
        projected = jpeg.getvalue()
        self.page,self.photo_revision = uid(seed+40),uid(seed+41)
        self.crop = [0,0,1,1]
        self.association = verifier.stable_id('rocksuite-photo-association',self.photo_revision,self.photo_revision,
                                              verifier.wire_digest(self.crop))
        drawn = rock.copy()
        ImageDraw.Draw(drawn).line(drawing_path,fill='#ff0000',width=4)
        png = image_bytes(drawn,'PNG')
        self.media = {}

        def asset(number, data):
            sha = sha256(data).hexdigest()
            self.media[sha] = data
            return {'id':uid(number),'assetId':uid(number),'sha256':sha,'byteSize':len(data)}

        self.projected = asset(seed+30,projected)
        self.projected['id'] = self.projected['assetId'] = verifier.asset_id(self.projected['sha256'])
        self.projected.update(kind='PHOTO',provider='CATALOG',status='READY',mimeType='image/jpeg')
        self.projected['imageView'] = {'id':self.projected['assetId'],'role':'ORIGINAL'}
        self.clean = asset(seed+31,image_bytes(rock,'PNG'))
        self.clean.update(kind='PHOTO',provider='CATALOG',status='READY')
        self.catalog_receipt = {'schemaVersion':1,'contract':'rocksuite.photo-asset.receipt.v1',
            'assetId':self.projected['assetId'],'sha256':self.projected['sha256'],
            'width':FRAME[0],'height':FRAME[1],'mimeType':'image/jpeg','byteSize':len(projected)}
        self.catalog_receipt['receiptSha256'] = verifier.wire_digest(self.catalog_receipt)
        self.prepared_lines = [{'subjectId':self.subject,'label':'31','points':norm(drawing_path)}]
        self.clean['preparation'] = {'sourceId':self.source,'sourceDocumentId':self.version,'verificationId':self.preparation,
            'owner':'ROCKINGEST','sourcePages':[18],'outputSha256':self.clean['sha256'],
            'originalSha256':self.projected['sha256'],'outcome':'ALREADY_CLEAN',
            'lineMatchingSha256':verifier.wire_digest(self.prepared_lines)}
        self.clean['imageView'] = {'id':self.projected['assetId'],'role':'CLEANED','originalSha256':self.projected['sha256']}
        self.png = asset(seed+32,png)
        self.publication_image = drawn
        self.png.update(kind='TOPO',provider='ROCKDEV',status='READY',versionId=self.cut_id,publication={'photoSha256':self.clean['sha256'],
            'expectedClimbIds':[self.climb],'routes':[{'climbId':self.climb,'labelDrawn':True,'number':1,
                                                      'start':drawing_path[0],'color':'#ff0000'}]})
        self.record = {'id':self.climb,'stage':'ESTABLISHED','kind':'ROUTE',
                       'sources':[{'sourceId':self.source,'subjectId':self.subject}],
                       'climb':{'drawings':[{'label':'31','photoId':self.clean['assetId'],
                                             'photoSha256':self.clean['sha256'],'points':norm(drawing_path)}]},
                       'media':[self.projected,self.clean,self.png]}
        self.snapshot = {'sourceId':self.source,'records':[{'record':self.record}],
                         'heads':[{'climb_id':self.climb,'revision_id':self.head,'revision':'3','operation':'UPSERT'}],
                         'imports':[{'id':self.climb,'complete':False}],
                         'aliases':[[f'climbing_ingest:{self.source}:{self.subject}',self.climb]]}
        self.payload = 'a'*64
        self.receipt = {'id':uid(seed+9),'operation':'UPSERT','revision':3,'revisionId':self.head,'climbId':self.climb,
                        'idempotencyKey':self.ack,'payloadSha256':self.payload}
        self.view = {'slot':1,'number':'31','originalSha256':self.original_sha,'trace':'verified','visibility':'visible',
                     'traceRequirementId':self.trace,'source':{'sourceUrl':self.section},
                     'cleanPhoto':{'assetId':self.clean['assetId'],'verificationId':self.preparation}}
        self.row = {'section':self.section,'place':PLACE,'number':'31','subjectId':self.subject,'climbId':self.climb,
                    'appearances':[self.view],'ownerReceipt':{'revision':3,'payloadSha256':self.payload}}
        self.trace_evidence = {'subjectId':self.subject,'slot':1,'number':'31','originalSha256':self.original_sha,
                               'source':self.view['source'],'geometrySha256':'b'*64}
        routes = {'31':{'extent':'full','points':[[x*1000/FRAME[0],y*1000/FRAME[0]] for x,y in drawing_path]}}
        if extra:
            routes['39'] = deepcopy(routes['31'])
        paths = self.root/'paths.json'
        paths.write_text(json.dumps({'1':{'slot':1,'originalSha256':self.original_sha,'frame':[1000,625],'routes':routes}}))
        line_sha = sha256(paths.read_bytes()).hexdigest()
        frame_scale = 1000/FRAME[0]
        self.grade_box = grade_box
        self.marking_file = self.root/'markings.json'
        colour = cv2.cvtColor(np.array([[PRINTED_INK]],dtype=np.uint8),cv2.COLOR_RGB2LAB)[0,0].tolist()
        self.marking_file.write_text(json.dumps({'sourceEdition':self.edition_sha,'sourceLineFile':line_sha,
            'sources':{'en':{'url':self.section}},
            'plates':{'1':{'slot':1,'place':PLACE,'rawSha256':self.original_sha,'frame':[1000,625],
                'naturalControls':[[90,170],[900,90],[900,520]],'routes':{
                    number:{'sourcePath':route['points'],'gradeBox':[x*frame_scale for x in grade_box],
                            'sourceInkLab':colour} for number,route in routes.items()}}}}))
        self.ref.write_text(json.dumps({'schemaVersion':2,'registrationUrl':self.example+'/',
            'scope':'website','editionSha256':self.edition_sha,'section':self.section,
            'lineReference':{'file':paths.name,'sha256':line_sha},
            'markingReference':{'file':self.marking_file.name,'sha256':sha256(self.marking_file.read_bytes()).hexdigest()},
            'plates':[{'slot':1,'place':PLACE,'originalFile':'original.jpg','numbers':list(routes)}]}))
        self.config.write_text(json.dumps({'stateDirectory':str(self.state),'reference':str(self.ref),
            'referenceSha256':sha256(self.ref.read_bytes()).hexdigest(),'allowExistingEdition':existing,
            'peers':{name:{'origin':f'https://{name}-{seed}.test','tokenFile':str(self.root/(name+'.token')),
                           'caFile':str(self.root/'ca.pem')} for name in ('owner','publicOwner','catalog','rockdev')}}))
        self.registration = self.register() if existing else None
        self.proofs = {}
        self.owner_reads = 0
        self.native_requests = 0
        self.proof_traces = []
        self.locked_sections = []
        self.callbacks = {}
        self.public_callbacks = {}
        self.public_reads = []
        self.public_overrides = {}
        self.path = drawing_path
        self.photos = [self]
        self.transient = 0
        self.info = SimpleNamespace(host='/private/socket',port=5432,dbname='foreground',user='verifier')
        if install:
            self.install(test)

    def second_view(self,test,seed=300,*,select=True):
        extra=Fixture(test,seed,drawing_path=((61,123),(76,78),(125,22)),second_photo=True,install=False)
        slot = 2
        extra.trace_evidence.update(subjectId=self.subject,slot=slot,source={'sourceUrl':self.section})
        extra.view.update(slot=slot,source={'sourceUrl':self.section})
        extra.prepared_lines[0]['subjectId'] = self.subject
        extra.clean['preparation'].update(sourceId=self.source,sourceDocumentId=self.version,sourcePages=[19],
            lineMatchingSha256=verifier.wire_digest(extra.prepared_lines))
        extra.png['publication']['expectedClimbIds'] = [self.climb]
        extra.png['publication']['routes'][0]['climbId'] = self.climb
        self.record['media'].extend(extra.record['media'])
        self.record['climb']['drawings'].extend(extra.record['climb']['drawings'])
        self.row['appearances'].append(extra.view)
        self.media.update(extra.media)
        self.photos.append(extra)
        if select:
            wrapper = verifier.load(self.ref)
            path = self.root/wrapper['lineReference']['file']
            gold = verifier.load(path)
            extra_gold = verifier.load(extra.root/'paths.json')['1']
            path.write_text(json.dumps({**gold,'2':{**extra_gold,'slot':slot}}))
            wrapper['lineReference']['sha256'] = sha256(path.read_bytes()).hexdigest()
            marks = verifier.load(self.marking_file)
            extra_marks = verifier.load(extra.marking_file)['plates']['1']
            marks['plates']['2'] = {**extra_marks,'slot':slot}
            marks['sourceLineFile'] = wrapper['lineReference']['sha256']
            self.marking_file.write_text(json.dumps(marks))
            wrapper['markingReference']['sha256'] = sha256(self.marking_file.read_bytes()).hexdigest()
            (self.root/'second.jpg').write_bytes(extra.original)
            wrapper['plates'].append({'slot':slot,'place':PLACE,'originalFile':'second.jpg','numbers':['31']})
            self.replace_reference(wrapper)
        return extra

    def replace_reference(self, wrapper):
        self.ref.write_text(json.dumps(wrapper))
        config = verifier.load(self.config)
        config['referenceSha256'] = sha256(self.ref.read_bytes()).hexdigest()
        self.config.write_text(json.dumps(config))

    def install(self,test):
        connection = test.enterContext(patch.object(verifier,'connect'))
        connection.return_value.__enter__.return_value = self
        test.enterContext(patch('rockingest_engine.db.connect',connection))
        test.enterContext(patch.object(verifier.source_imports,'check_lane'))
        test.enterContext(patch.object(verifier.source_appearances,'report',side_effect=self.report))
        test.enterContext(patch.object(verifier,'read_peer',side_effect=self.get))
        test.enterContext(patch.object(verifier,'fetch_native_evidence',side_effect=self.native))
        test.enterContext(patch('rockingest_engine.climb_assembly.reconcile_inventory'))
        test.enterContext(patch('rockingest_engine.climb_requirements.require',side_effect=self.require))
        test.enterContext(patch('rockingest_engine.climb_requirements.finish',side_effect=self.finish))

    def register(self, **changes):
        self.registration = {'source':self.source,'version':self.version,'created_at':STAMP+timedelta(seconds=1),
            'captured_at':STAMP+timedelta(seconds=1),'sha256':self.edition_sha,
            'original_blob':self.edition_sha,'media_type':'application/zip'} | changes
        return self.registration

    def report(self,db,source,version,*,section,limit):
        assert (source,version,section)==(self.source,self.version,self.section)
        return {'totalEntries':1,'entries':[deepcopy(self.row)]}

    def all_views_checked(self):
        # Exercise the reachable progress projection using the exact requirements written by record_views.
        statement_rows=[
            [{'id':self.version,'sha256':self.edition_sha}],
            [{'input':{'section':self.section,'entries':[deepcopy(self.row)],'unresolved':[]},'updated_at':STAMP}],
            [{'climb_id':self.climb,'payload_sha256':self.payload,'revision':3}],
            [{'resource_key':photo.trace,'input':self.proofs[photo.cut_id],'receipt':self.proofs[photo.cut_id]}
             for photo in self.photos if photo.cut_id in self.proofs],
            [{'publication_observation':{'sourceVersion':self.version,'publishedDrawings':{
                self.climb:[[photo.cut_id,photo.png['sha256']] for photo in self.photos]}}}],
            [],
        ]
        results=iter(statement_rows)
        class Cursor(list):
            def fetchall(self):
                return self

            def fetchone(self):
                return next(iter(self),None)

        def execute(query,parameters):
            return Cursor(next(results))
        return progress_report(SimpleNamespace(execute=execute),self.source)['allViewsChecked']

    def execute(self, sql, params=()):
        if 'FROM sources s LEFT JOIN' in sql:
            assert params[2]==self.example+'/'
            result = [self.registration] if self.registration else []
        elif 'SELECT clock_timestamp()' in sql:
            result = [{'now':STAMP}]
        elif 'climb_requirements WHERE' in sql:
            assert params[0]==self.version
            photo, = [photo for photo in self.photos if photo.trace==params[1]]
            result = [{'input':photo.trace_evidence,
                       'receipt':{k:photo.trace_evidence[k] for k in ('geometrySha256','originalSha256')}}]
        elif "kind='climb_topo_verify'" in sql:
            assert params[0]==self.version
            photo, = [photo for photo in self.photos if photo.preparation==params[1]]
            result = [{'receipt':{'assetId':photo.clean['assetId'],'preparation':photo.clean['preparation'],
                                  'outcome':'ALREADY_CLEAN','lines':photo.prepared_lines},
                       'input':{'assetId':photo.projected['assetId'],'originalSha256':photo.projected['sha256'],
                                'imageBlob':photo.projected['sha256'],'sourcePages':photo.clean['preparation']['sourcePages']}}]
        elif 'FROM pages p JOIN units c' in sql:
            assert params[0]==self.version
            photo, = [photo for photo in self.photos if photo.clean['preparation']['sourcePages']==[params[1]]]
            url = self.example+f'/original-{params[1]}.jpg'
            result = [{'id':photo.page,'sha256':photo.original_sha,'number':params[1],'image_blob':photo.registered_frame,
                       'width':FRAME[0],'height':FRAME[1],'url':url,
                       'registration':{'originalSha256':photo.original_sha,'imageSha256':photo.registered_frame,'sourceUrl':url}}]
        elif 'FROM climb_media_assets' in sql:
            photo, = [photo for photo in self.photos if params==(photo.projected['assetId'],)]
            result = [{'sha256':photo.projected['sha256'],'image_blob':photo.projected['sha256'],'mime_type':'image/jpeg',
                       'width':FRAME[0],'height':FRAME[1],'receipt':photo.catalog_receipt}]
        elif 'SELECT id,receipt,payload FROM climb_outbox' in sql:
            assert params==(self.source,self.version,self.climb,3,self.payload)
            result = [{'id':self.ack,'receipt':self.receipt,
                       'payload':{'sourceDocumentId':self.version,'records':[
                           {'id':self.climb,'evidenceIds':[photo.photo_revision for photo in self.photos]}]}}]
        elif 'FROM source_fact_revisions r' in sql:
            photo, = [photo for photo in self.photos if photo.page==params[2]]
            assert params==([p.photo_revision for p in self.photos],self.version,photo.page,self.subject,self.version,photo.page)
            result = [{'id':photo.photo_revision,'value':{'imageSha256':photo.registered_frame,
                       'geometry':{'type':'box','points':[{'x':0,'y':0},{'x':1,'y':1}]}}}]
        elif 'FROM climb_photo_associations' in sql:
            photo, = [photo for photo in self.photos if params==([photo.association],photo.projected['assetId'])]
            result = [{'id':photo.association,'revision_id':photo.photo_revision,'crop':photo.crop}]
        elif 'FOR SHARE OF v,s' in sql:
            assert params==(self.version,self.source)
            result = [{'id':self.version}]
        elif 'FROM source_import_sections s' in sql:
            if 'FOR SHARE OF s' in sql:
                self.locked_sections.extend(params[1])
            result = [{'input':{'section':self.section,'entries':[self.row]}}]
        elif 'SELECT payload_sha256 FROM climb_outbox' in sql:
            assert params==(self.version,self.climb,self.head)
            result = [{'payload_sha256':self.payload}]
        elif sql.startswith('UPDATE source_import_runs') or sql.startswith('SELECT pg_notify'):
            result = []
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchall=lambda:result,fetchone=lambda:next(iter(result),None),rowcount=0)

    def get(self,origin,path,_token,_ca,_limit,*,body=None):
        if path.endswith('/public-appearance-cuts'):
            assert origin==f'https://publicOwner-{UUID(self.source).int}.test'
            assert f'/{self.source}/' in path
            query = json.loads(body)
            assert (query['sourceDocumentId'],query['sourceSha256'])==(self.version,self.edition_sha)
            self.public_reads.append(query['targets'])
            if callback := self.public_callbacks.get(len(self.public_reads)):
                callback()
            results=[]
            for target in query['targets']:
                photo, = [p for p in self.photos if p.clean['assetId']==target['cleanedAssetId']]
                assert (target['receiptId'],target['revisionId'],target['idempotencyKey'],target['payloadSha256'],
                        target['originalSha256'],target['preparationId'])==(
                        self.receipt['id'],self.receipt['revisionId'],self.ack,self.payload,
                        photo.projected['sha256'],photo.preparation)
                result = self.public_overrides.get(photo.preparation,{'status':'ready','cut':{
                    **self.cut_receipt(photo.png),'byteSize':photo.png['byteSize'],
                    'route':photo.png['publication']['routes'][0]}})
                results.append({'target':target,**result})
            return json.dumps({**query,'sourceId':self.source,'targets':results}).encode()
        if '/assembly-snapshot' in path:
            assert f'/{self.source}/' in path
            self.owner_reads += 1
            if callback := self.callbacks.get(self.owner_reads):
                callback()
            return json.dumps(self.snapshot).encode()
        return self.media[path.rsplit('/',1)[1]]

    @staticmethod
    def cut_receipt(item):
        return dict(mediaId=item['id'],assetId=item['assetId'],revisionId=item['versionId'],pngSha256=item['sha256'])

    def native(self,_origin,_token,_ca,cuts,destination,_deadline,*,staging):
        self.native_requests += 1
        if self.transient:
            self.transient -= 1
            raise verifier.NativeEvidenceUnavailable('busy')
        cut, = cuts
        photo, = [photo for photo in self.photos if photo.cut_id==cut['revision']]
        assert cut=={'climb':self.climb,'revision':photo.cut_id,'png':photo.png['sha256'],
                     'background':photo.clean['sha256']}
        data = wire(photo.path)
        tape = {**cut,'line':uid(1),'semanticLayer':uid(2),'operation':uid(3),'layerPixels':700,
            'recording':sha256(data).hexdigest(),'bytes':base64.b64encode(data).decode(),
            'markup':{'image':{'sha256':photo.clean['sha256'],'width':FRAME[0],'height':FRAME[1]},
                      'strokes':[{'points':norm(photo.path)}]}}
        destination.write_text(json.dumps(tape)+'\n')

    def require(self,_db,version,key,kind,basis):
        assert (version,kind)==(self.version,'source_appearance_publication')
        self.proof_traces.append(key)
        photo, = [photo for photo in self.photos if photo.trace==key]
        return {'id':photo.cut_id,'receipt':self.proofs.get(photo.cut_id)}

    def finish(self,_db,identifier,state,*,receipt):
        assert state=='verified'
        self.proofs[identifier] = receipt
        photo, = [photo for photo in self.photos if photo.cut_id==identifier]
        photo.view['publicationCheck'] = receipt

    def start(self):
        observer = verifier.Verifier(self.config)
        observer.arm()
        return observer

    def replace_media(self, peer, image):
        body = image_bytes(image,'PNG')
        checksum = sha256(body).hexdigest()
        self.media[checksum] = body
        if peer=='catalog':
            self.clean.update(sha256=checksum,byteSize=len(body))
            self.clean['preparation']['outputSha256'] = checksum
            self.png['publication']['photoSha256'] = checksum
            self.record['climb']['drawings'][0]['photoSha256'] = checksum
        else:
            self.png.update(sha256=checksum,byteSize=len(body))

    def replace_frozen_controls(self,edit):
        controls = verifier.load(self.marking_file)
        edit(controls)
        self.marking_file.write_text(json.dumps(controls))
        wrapper = verifier.load(self.ref)
        wrapper['markingReference']['sha256'] = sha256(self.marking_file.read_bytes()).hexdigest()
        self.replace_reference(wrapper)


class WebsiteAppearanceTests(unittest.TestCase):
    def test_two_current_photos_of_one_received_climb_attach_and_replay_independently(self):
        f = Fixture(self,150,existing=True)
        other = f.second_view(self)
        observer = f.start()
        f.row['appearanceHolds'] = [{'slot':2,'code':'pending_hidden_mark'}]
        self.assertFalse(observer.step(1000))
        self.assertEqual(observer.state['rows']['0']['status'],'attached')
        self.assertEqual(observer.state['rows']['1']['reason'],'source_appearance_slot_is_not_unique')
        self.assertEqual(f.proof_traces,[f.trace])
        self.assertNotIn('publicationCheck',other.view)
        self.assertEqual(f.all_views_checked(),0)

        f.row.pop('appearanceHolds')
        observer = f.start()
        self.assertEqual(observer.state['rows']['1']['originalSha256'],other.original_sha)
        self.assertFalse(observer.step(1000))
        self.assertTrue(observer.step(1000))
        self.assertEqual(f.proof_traces,[f.trace,other.trace])
        self.assertEqual(set(f.proofs),{f.cut_id,other.cut_id})
        self.assertEqual(f.native_requests,2)
        self.assertEqual(f.all_views_checked(),1)
        self.assertEqual(f.start().run(time.monotonic()+3),0)
        self.assertEqual(f.native_requests,2)

        # A new owner publication on only one background must consume one comparison.
        old = other.cut_id
        other.cut_id = other.png['versionId'] = uid(827)
        self.assertEqual(f.all_views_checked(),0)
        observer = f.start()
        self.assertFalse(observer.step(1000))
        self.assertTrue(observer.step(1000))
        self.assertEqual(f.proof_traces,[f.trace,other.trace,other.trace])
        self.assertEqual(set(f.proofs),{f.cut_id,old,other.cut_id})
        self.assertEqual(f.native_requests,3)

    def test_existing_single_view_checkpoint_replays_with_an_unselected_second_photo(self):
        f = Fixture(self,185,existing=True)
        observer=f.start()
        self.assertFalse(observer.step(1000))
        self.assertTrue(observer.step(1000))
        old=deepcopy(observer.state)
        old['schemaVersion']=1
        for row in old['rows'].values():
            del row['slot'],row['originalSha256']
        verifier.save(observer.state_path,old)
        f.second_view(self,select=False)
        observer=f.start()
        self.assertEqual(observer.state['attemptId'],old['attemptId'])
        self.assertEqual(observer.state['schemaVersion'],2)
        self.assertTrue(observer.step(1000))
        self.assertEqual(f.native_requests,1)
        self.assertEqual(f.proof_traces,[f.trace])

    def test_duplicate_reference_and_swapped_original_are_refused(self):
        f = Fixture(self,220)
        f.second_view(self)
        wrapper = verifier.load(f.ref)
        for invalid in [
                [wrapper['plates'][0],wrapper['plates'][0]],
                [wrapper['plates'][0]|{'originalFile':'second.jpg'},wrapper['plates'][1]]]:
            with self.subTest(invalid=invalid):
                f.replace_reference({**wrapper,'plates':invalid})
                with self.assertRaises(ValueError):
                    f.start()
        self.assertFalse(f.proofs)

    def test_swapped_placement_and_ambiguous_same_slot_remain_unverified(self):
        for case in ('swap','duplicate','panels','trace-reuse'):
            with self.subTest(case=case):
                f = Fixture(self,230,existing=True)
                other = f.second_view(self)
                if case=='swap':
                    f.view['slot'],other.view['slot']=2,1
                elif case=='duplicate':
                    f.row['appearances'].append(deepcopy(f.view))
                elif case=='panels':
                    f.view['panel']={'id':'left'}
                    f.row['appearances'].append({**f.view,'panel':{'id':'right'},'traceRequirementId':uid(797)})
                else:
                    other.view['traceRequirementId']=f.trace
                observer=f.start()
                self.assertFalse(observer.step(1000))
                self.assertNotIn(f.cut_id,f.proofs)
                self.assertEqual(observer.state['rows']['0']['reason'],
                    {'swap':'source_appearance_differs_from_frozen_reference',
                     'trace-reuse':'source_trace_is_reused_by_multiple_appearances'}.get(case,'source_appearance_slot_is_not_unique'))
                if case in ('panels','duplicate'):
                    self.assertIn(other.cut_id,f.proofs)

    def test_distinct_owner_publications_on_one_target_record_both_conflicts(self):
        f = Fixture(self,250,existing=True)
        other = f.second_view(self)
        sector,cliff = uid(701),uid(702)
        clone={**f.png,'id':uid(703),'assetId':uid(703),'versionId':uid(704),'sha256':'d'*64}
        f.record['media'].remove(f.png)
        f.snapshot['records'].extend([
            {'record':{'id':sector,'kind':'SECTOR','revision':7,'media':[f.png]}},
            {'record':{'id':cliff,'kind':'CLIFF','revision':3,'media':[clone]}}])
        f.public_overrides[f.preparation] = {'status':'public_card_ambiguous','count':2,
            'cuts':[f.cut_receipt(item) for item in (f.png,clone)]}
        observer=f.start()
        self.assertFalse(observer.step(1000))
        status=observer.state['rows']['0']
        self.assertEqual(status['reason'],'receiver_has_multiple_public_cards_for_this_appearance')
        self.assertEqual(status['conflict']['projectionCount'],2)
        self.assertEqual(status['conflict']['backgroundSha256'],f.clean['sha256'])
        self.assertEqual({(p['recordId'],p['kind'],p['recordRevision'],p['publishedRevisionId'],p['publishedSha256'])
                          for cut in status['conflict']['projections'] for p in cut['contexts']},{
            (sector,'SECTOR',7,f.cut_id,f.png['sha256']),(cliff,'CLIFF',3,clone['versionId'],clone['sha256'])})
        self.assertEqual(f.proof_traces,[other.trace])

    def test_public_card_change_during_attach_stops_proof_and_current_replay_is_idempotent(self):
        f = Fixture(self,260,existing=True)
        f.public_callbacks[2] = lambda:f.public_overrides.update({f.preparation:{'status':'public_card_unavailable'}})
        observer=f.start()
        self.assertFalse(observer.step(1000))
        self.assertFalse(f.proofs)
        self.assertEqual(observer.state['rows']['0']['reason'],'receiver_public_card_unavailable')
        self.assertEqual(f.native_requests,1)
        self.assertEqual(f.public_reads[0],f.public_reads[1])
        f.public_overrides.clear()
        observer=f.start()
        self.assertFalse(observer.step(1000))
        self.assertTrue(observer.step(1000))
        self.assertEqual(f.native_requests,2)
        self.assertTrue(verifier.valid_sha(f.proofs[f.cut_id]['publicCardSha256']))
        self.assertEqual(f.proof_traces,[f.trace])

    def test_incomplete_hidden_cut_does_not_poison_public_selection_or_replay(self):
        f = Fixture(self,275,existing=True)
        clone={**f.png,'id':uid(773),'assetId':uid(773),'versionId':uid(774),'sha256':'d'*64}
        f.snapshot['records'].append({'record':{'id':uid(775),'kind':'CLIFF','revision':19,'media':[clone]}})
        observer=f.start()
        self.assertFalse(observer.step(1000))
        self.assertTrue(observer.step(1000))
        f.snapshot['records'].pop()
        self.assertTrue(f.start().step(1000))
        self.assertEqual(f.proof_traces,[f.trace])
        self.assertEqual(f.native_requests,1)

    def test_unavailable_or_divergent_public_target_cannot_attest_stored_media(self):
        for seed,status in ((770,'delivery_not_current'),(890,'public_record_unavailable'),
                            (1110,'public_card_binding_mismatch'),(1280,'divergent_png'),(1510,'invalid_target')):
            with self.subTest(status=status):
                f = Fixture(self,seed,existing=True)
                if status=='divergent_png':
                    f.public_overrides[f.preparation] = {'status':'ready','cut':{
                        **f.cut_receipt(f.png),'pngSha256':'e'*64,'byteSize':f.png['byteSize'],
                        'route':f.png['publication']['routes'][0]}}
                elif status=='invalid_target':
                    target=verifier.public_target((f.row,f.view,{'receipt':f.receipt,'preparation':f.clean['preparation'],
                        'frame':{'assetId':f.projected['assetId'],'projectedSha256':f.projected['sha256']}}))
                    f.public_overrides[f.preparation]={'status':'ready','target':{**target,'receiptId':uid(422)}}
                else:
                    f.public_overrides[f.preparation] = {'status':status}
                observer=f.start()
                if status=='invalid_target':
                    with self.assertRaisesRegex(ValueError,'different delivery or photo target'):
                        observer.step(1000)
                else:
                    self.assertFalse(observer.step(1000))
                    self.assertEqual(observer.state['rows']['0']['reason'],
                        'public_card_not_in_current_receiver_snapshot' if status=='divergent_png' else 'receiver_'+status)
                self.assertFalse(f.proofs)
                self.assertEqual(f.native_requests,0)

    def test_explicit_frozen_jpeg_bound_leaves_authenticated_and_non_jpeg_limits_intact(self):
        f = Fixture(self,280)
        config=verifier.load(f.ref)
        with patch.object(verifier,'MAX_PIXELS',32_000), patch.object(verifier,'MAX_FROZEN_JPEG_PIXELS',42_000):
            with self.assertRaisesRegex(ValueError,'exceeds its pixel bound'):
                f.start()
            f.replace_reference(config|{'sourceJpegPixelLimit':43_000})
            with self.assertRaisesRegex(ValueError,'Invalid frozen publisher JPEG pixel bound'):
                f.start()
            f.replace_reference(config|{'sourceJpegPixelLimit':40_000})
            observer=f.start()
            reference, = observer.references.values()
            producer={'size':FRAME,'frame':{'registeredSha256':f.registered_frame,
                'projectedSha256':f.projected['sha256'],'projectedBytes':f.projected['byteSize']}}
            self.assertEqual(verifier.prove_projection(reference,producer),
                (f.projected['sha256'],f.projected['byteSize']))
            with self.assertRaisesRegex(ValueError,'exceeds its pixel bound'):
                verifier.photo_samples(image_bytes(f.clean_image,'PNG'),source_jpeg_limit=40_000)
        self.assertFalse(f.proofs)

    def test_tiny_native_grade_retains_positive_support_lost_in_the_overview(self):
        from verify_website_source_markings import grade_signal,native_grade_comparison

        clean = np.full((60,83,3),(100,87,74),np.uint8)
        original = clean.copy()
        cv2.putText(original,'7c+',(20,36),cv2.FONT_HERSHEY_SIMPLEX,.44,(255,255,255),1,cv2.LINE_8)
        overview = cv2.resize(original,(22,16),interpolation=cv2.INTER_AREA)
        self.assertLess(grade_signal(overview,3)[0].sum(),8)
        regions = [(patch,12) for patch in (original,original,clean,clean)]
        result = native_grade_comparison(regions,(3600,2400),None)
        self.assertGreaterEqual(result['nativeSourceGradePixels'],8)
        self.assertEqual(result['projectedGradeSupport'],1)
        self.assertEqual(result['publishedGrade'],0)
        with self.assertRaisesRegex(ValueError,'insufficient distinguishable ink'):
            native_grade_comparison([(clean,12),*regions[1:]],(3600,2400),None)
        shifted = np.roll(original,14,axis=1)
        with self.assertRaisesRegex(ValueError,'does not retain the frozen native grade'):
            native_grade_comparison([regions[0],(shifted,12),*regions[2:]],(3600,2400),None)

    def test_paired_renderer_outline_only_explains_new_supported_pixels(self):
        from verify_website_source_markings import native_grade_comparison

        clean = np.full((64,105,3),(101,86,74),np.uint8)
        original = clean.copy()
        for start,end in [((27,21),(27,43)),((27,21),(22,26)),((21,43),(32,43))]:
            cv2.line(original,start,end,(250,250,250),2,cv2.LINE_8)
        cv2.putText(original,'b',(35,43),cv2.FONT_HERSHEY_SIMPLEX,.72,(250,250,250),2,cv2.LINE_AA)
        published = clean.copy()
        cv2.line(published,(24,16),(24,46),(255,255,255),8,cv2.LINE_8)
        cv2.line(published,(24,16),(24,46),(255,0,227),3,cv2.LINE_8)
        renderer = {'contract':'rocksuite.topo-publication.v2','renderer':'rocksuite.topo-renderer.v2',
                    'routes':[{'color':'#ff00e3'}]}

        def compare(underlay,image,evidence):
            return native_grade_comparison([(patch,10) for patch in (original,original,underlay,image)],
                                           (2400,1600),evidence)

        allowed = compare(clean,published,renderer)
        self.assertGreater(allowed['rawPublishedGrade'],.25)
        self.assertEqual(allowed['publishedGrade'],0)
        self.assertGreater(allowed['rendererOutlinePixels'],0)
        for unsupported in (None,{**renderer,'routes':[{'color':'#0000ff'}]}):
            self.assertGreater(compare(clean,published,unsupported)['publishedGrade'],.25)
        restored = published.copy()
        restored[:,34:] = original[:,34:]
        self.assertGreater(compare(clean,restored,renderer)['publishedGrade'],.25)
        self.assertGreater(compare(original,published,renderer)['cleanGrade'],.25)

    def test_restoring_grade_on_clean_or_publication_refuses_attachment(self):
        for peer in ('catalog','rockdev'):
            with self.subTest(peer=peer):
                f = Fixture(self)
                observer = f.start()
                f.register()
                restored = (f.clean_image if peer=='catalog' else f.publication_image).copy()
                restored.paste(f.marked.crop(f.grade_box),f.grade_box[:2])
                f.replace_media(peer,restored)
                self.assertFalse(observer.step(1000))
                row = observer.state['rows']['0']
                self.assertIsNotNone(row['comparison'],row['reason'])
                self.assertFalse(row['comparison']['sourceMarkings']['checks']['gradeRemoved'])
                self.assertFalse(row['comparison']['passed'])
                self.assertFalse(f.proofs)

    def test_restoring_a_segment_or_the_whole_stroke_fails_while_minority_noise_passes(self):
        for area,expected in [((39,54,123,116),False),((0,0,*FRAME),False),((44,110,45,111),True)]:
            with self.subTest(area=area):
                f = Fixture(self)
                observer = f.start()
                f.register()
                dirty = f.clean_image.copy()
                dirty.paste(f.marked.crop(area),area[:2])
                f.replace_media('catalog',dirty)
                observer.step(1000)
                marks = observer.state['rows']['0']['comparison']['sourceMarkings']
                self.assertEqual(marks['checks']['strokeRemoved'],expected)
                self.assertEqual(bool(f.proofs),expected)

    def test_damage_to_untouched_rock_refuses_a_cut_with_clean_stroke_and_grade(self):
        f = Fixture(self)
        observer = f.start()
        f.register()
        damaged = f.publication_image.copy()
        ImageDraw.Draw(damaged).rectangle((18,36,25,46),fill=(165,90,90))
        f.replace_media('rockdev',damaged)
        self.assertFalse(observer.step(1000))
        checks = observer.state['rows']['0']['comparison']['sourceMarkings']['checks']
        self.assertEqual(checks,{'strokeRemoved':True,'gradeRemoved':True,'rockPreserved':False})
        self.assertFalse(f.proofs)

    def test_incomplete_or_foreign_controls_are_refused_at_arm(self):
        for edit,reason in (
            (lambda c:c['plates']['1']['routes']['31'].pop('gradeBox'),'printed grade box'),
            (lambda c:c['plates']['1'].update(naturalControls=[[10,20]]),'at least three'),
            (lambda c:c['sources']['en'].update(url='https://publisher.test/other'),'different website section'),
            (lambda c:c.update(sourceEdition='b'*64),'different edition'),
        ):
            with self.subTest(reason=reason):
                f = Fixture(self)
                f.replace_frozen_controls(edit)
                with self.assertRaisesRegex(ValueError,reason):
                    f.start()
                self.assertFalse(f.proofs)
                self.assertEqual(f.native_requests,0)

    def test_unmeasurable_source_marks_refuse_a_comparison(self):
        for edit,reason in (
            (lambda c:c['plates']['1']['routes']['31'].update(sourceInkLab=[255,255,255]),'stroke colour is unmeasurable'),
            (lambda c:c['plates']['1']['routes']['31'].update(gradeBox=[500,140,540,170]),'grade has insufficient'),
        ):
            with self.subTest(reason=reason):
                f = Fixture(self)
                f.replace_frozen_controls(edit)
                observer = f.start()
                f.register()
                self.assertFalse(observer.step(1000))
                self.assertIn(reason,observer.state['rows']['0']['reason'])
                self.assertFalse(f.proofs)

    def test_path_only_checkpoint_is_not_replayed_as_a_marking_comparison(self):
        f = Fixture(self)
        observer = f.start()
        checkpoint = verifier.load(observer.state_path)
        checkpoint.pop('comparisonPolicy')
        verifier.save(observer.state_path,checkpoint)
        with self.assertRaisesRegex(ValueError,'different inputs'):
            f.start()
        self.assertFalse(f.proofs)
    def test_partial_section_attaches_ready_row_before_unrelated_row_is_available(self):
        f = Fixture(self,extra=True)
        observer = f.start()
        self.assertFalse(observer.step(1000))
        self.assertEqual(observer.state['stage'],'waiting_for_intake')
        f.register()
        self.assertFalse(observer.step(1000))
        self.assertEqual(observer.state['rows']['0']['status'],'attached')
        self.assertEqual(observer.state['rows']['1']['reason'],'waiting_for_source_row')
        self.assertEqual(len(f.proofs),1)
        self.assertFalse(f.start().step(1000))
        self.assertEqual(f.native_requests,1)

    def test_independent_receiver_existing_edition_and_crash_after_proof_commit(self):
        f = Fixture(self,60,existing=True)
        observer = f.start()
        attach = observer.attach
        def crash(*args):
            attach(*args)
            raise Killed()
        with patch.object(observer,'attach',side_effect=crash), self.assertRaises(Killed):
            observer.step(1000)
        self.assertEqual(verifier.load(observer.state_path)['rows']['0']['status'],'record_pending')
        observer = f.start()
        with patch.object(observer,'attach',side_effect=AssertionError('duplicate attachment')):
            self.assertTrue(observer.step(1000))
            self.assertTrue(observer.step(1000))
        self.assertEqual(observer.state['stage'],'appearances_compared')
        self.assertEqual(len(f.proofs),1)
        self.assertEqual(f.native_requests,1)

    def test_wrong_own_native_recording_is_never_attached(self):
        f = Fixture(self)
        observer = f.start()
        f.register()
        f.path = OTHER
        self.assertFalse(observer.step(1000))
        result = observer.state['rows']['0']
        self.assertEqual(result['status'],'comparison_failed')
        self.assertIn('attributed source path',result['reason'])
        self.assertFalse(f.proofs)

    def test_swapped_stored_line_does_not_count_even_with_the_right_native_path(self):
        f = Fixture(self)
        observer = f.start()
        f.register()
        f.record['climb']['drawings'][0]['points'] = norm(OTHER)
        self.assertFalse(observer.step(1000))
        self.assertIn('Stored receiver line',observer.state['rows']['0']['reason'])
        self.assertFalse(f.proofs)

    def test_fresh_authenticated_head_is_checked_immediately_before_proof(self):
        f = Fixture(self)
        observer = f.start()
        f.register()
        f.callbacks[2] = lambda:f.snapshot['heads'][0].update(revision_id=uid(998),revision='4')
        self.assertFalse(observer.step(1000))
        self.assertEqual('receiver_head_differs_from_current_producer_receipt',observer.state['rows']['0']['reason'])
        self.assertFalse(f.proofs)

    def test_source_trace_pointer_race_blocks_proof_and_rejects_an_extra_entry(self):
        f = Fixture(self)
        observer = f.start()
        f.register()
        f.callbacks[2] = lambda:f.view.update(traceRequirementId=uid(999))
        self.assertFalse(observer.step(1000))
        self.assertFalse(f.proofs)
        self.assertIn('changed before attachment',observer.state['rows']['0']['reason'])
        self.assertEqual(f.locked_sections,[f.section])
        duplicate = f.row | {'climbId':uid(995),'subjectId':uid(996)}
        current = {'input':{'section':f.section,'entries':[f.row,duplicate]}}
        row = {'sourceView':{'section':f.section,'subjectId':f.subject,'place':PLACE},'climbId':f.climb,'number':'31'}
        with self.assertRaises(PublicationChanged):
            record_publication_checks.exact_source_view(row,[current])

    def test_transient_retry_survives_restart_and_comparison_is_current(self):
        f = Fixture(self)
        observer = f.start()
        f.register()
        f.transient = 1
        self.assertFalse(observer.step(1000))
        self.assertEqual(observer.state['rows']['0']['retries'],1)
        observer = f.start()
        self.assertFalse(observer.step(1000))
        self.assertEqual(f.native_requests,1)
        observer.save_row('0',retryAfterUnix=0)
        self.assertFalse(observer.step(1000))
        self.assertTrue(observer.step(1000))
        f.snapshot['heads'][0]['operation'] = 'WITHDRAW'
        self.assertFalse(observer.step(1000))
        self.assertNotEqual(observer.state['stage'],'appearances_compared')

    def test_old_or_different_edition_fails_closed(self):
        f = Fixture(self)
        f.register(created_at=STAMP-timedelta(seconds=1))
        with self.assertRaisesRegex(ValueError,'Arm before registration'):
            f.start()
        f = Fixture(self,60,existing=True)
        observer = f.start()
        f.register(sha256='3'*64,original_blob='3'*64)
        with self.assertRaisesRegex(ValueError,'different or unsupported sealed edition'):
            observer.step(1000)

    def test_conflicting_unrelated_preparations_do_not_poison_a_ready_target(self):
        f = Fixture(self,92)
        observer = f.start()
        f.register()
        clones = [deepcopy(f.clean),deepcopy(f.clean)]
        for clone in clones:
            clone['id'] = clone['assetId'] = uid(900)
        clones[1]['preparation']['verificationId'] = uid(800)
        for i,clone in enumerate(clones):
            f.snapshot['records'].append({'record':{'id':uid(400+i),'media':[clone]}})
        self.assertFalse(observer.step(1000))
        self.assertTrue(observer.step(1000))
        self.assertEqual(len(f.proofs),1)

    def test_conflicting_bytes_of_a_relevant_asset_hold_before_native_work(self):
        f = Fixture(self,96)
        observer = f.start()
        f.register()
        clone = deepcopy(f.projected)
        clone['sha256'] = 'f'*64
        f.snapshot['records'].append({'record':{'id':uid(400),'media':[clone]}})
        with self.assertRaisesRegex(verifier.EvidenceConflict,'conflicting_identity_or_bytes_for_this_photo'):
            observer.run(time.monotonic()+3)
        self.assertEqual(observer.state['rows']['0']['status'],'evidence_conflict')
        self.assertEqual(f.native_requests,0)
        self.assertFalse(f.proofs)

    def test_incomplete_or_wrong_full_frame_associations_stop_only_when_definitive(self):
        f = Fixture(self)
        observer = f.start()
        f.register()
        run = observer.run
        f.crop = [0,.15,1,.85]
        with self.assertRaisesRegex(verifier.EvidenceConflict,'no_unique_full_frame_photo_association'):
            run(time.monotonic()+3)
        self.assertEqual(observer.state['rows']['0']['status'],'evidence_conflict')
        self.assertEqual(f.native_requests,0)
        self.assertFalse(f.proofs)

    def test_direct_and_historical_projections_are_byte_exact_and_cached(self):
        f = Fixture(self)
        original = f.root/'original.jpg'
        expected = f.projected['sha256'],f.projected['byteSize']
        before = verifier.projected_frame.cache_info().misses
        for registered in (f.original_sha,f.registered_frame):
            self.assertEqual(verifier.projected_frame(original,f.original_sha,registered,FRAME),expected)
            self.assertEqual(verifier.projected_frame(original,f.original_sha,registered,FRAME),expected)
        self.assertEqual(verifier.projected_frame.cache_info().misses-before,2)
        with self.assertRaisesRegex(verifier.EvidenceConflict,'not_the_full_frozen_photo'):
            verifier.projected_frame(original,f.original_sha,f.registered_frame,(FRAME[0]-1,FRAME[1]))
        with self.assertRaisesRegex(ValueError,'has changed'):
            verifier.projected_frame(original,'0'*64,f.registered_frame,FRAME)

    def test_prepared_photo_must_cite_the_same_source_climb(self):
        f = Fixture(self)
        observer = f.start()
        f.register()
        f.prepared_lines[0]['subjectId'] = uid(994)
        f.clean['preparation']['lineMatchingSha256'] = verifier.wire_digest(f.prepared_lines)
        self.assertFalse(observer.step(1000))
        self.assertEqual(observer.state['rows']['0']['reason'],'clean_preparation_does_not_bind_this_source_photo')
        self.assertEqual(f.native_requests,0)
        self.assertFalse(f.proofs)

    def test_changed_durable_comparison_cannot_attach_after_restart(self):
        f = Fixture(self)
        observer = f.start()
        f.register()
        with patch.object(observer,'attach',side_effect=Killed), self.assertRaises(Killed):
            observer.step(1000)
        checkpoint = verifier.load(observer.state_path)
        checkpoint['rows']['0']['comparison']['nativeRecording']['recordingSha256'] = 'e'*64
        verifier.save(observer.state_path,checkpoint)
        with self.assertRaisesRegex(ValueError,'integrity check'):
            f.start()
        self.assertFalse(f.proofs)


if __name__=='__main__':
    unittest.main()
