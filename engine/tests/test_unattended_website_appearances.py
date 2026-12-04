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
    def __init__(self,test,seed=10,*,existing=False,extra=False):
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
        rock = Image.new('RGB',FRAME,(72,77,83))
        ImageDraw.Draw(rock).rectangle((13,25,26,135),fill=(124,108,74))
        marked = rock.copy()
        painter = ImageDraw.Draw(marked)
        painter.line(PATH,fill=PRINTED_INK,width=4)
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
        ImageDraw.Draw(drawn).line(PATH,fill='#ff0000',width=4)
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
        self.prepared_lines = [{'subjectId':self.subject,'label':'31','points':norm(PATH)}]
        self.clean['preparation'] = {'sourceId':self.source,'sourceDocumentId':self.version,'verificationId':self.preparation,
            'owner':'ROCKINGEST','sourcePages':[18],'outputSha256':self.clean['sha256'],
            'originalSha256':self.projected['sha256'],'outcome':'ALREADY_CLEAN',
            'lineMatchingSha256':verifier.wire_digest(self.prepared_lines)}
        self.clean['imageView'] = {'id':self.projected['assetId'],'role':'CLEANED','originalSha256':self.projected['sha256']}
        self.png = asset(seed+32,png)
        self.publication_image = drawn
        self.png.update(kind='TOPO',provider='ROCKDEV',status='READY',versionId=self.cut_id,publication={'photoSha256':self.clean['sha256'],
            'expectedClimbIds':[self.climb],'routes':[{'climbId':self.climb,'labelDrawn':True,'number':1,
                                                      'start':PATH[0],'color':'#ff0000'}]})
        self.record = {'id':self.climb,'stage':'ESTABLISHED','kind':'ROUTE',
                       'sources':[{'sourceId':self.source,'subjectId':self.subject}],
                       'climb':{'drawings':[{'label':'31','photoId':self.clean['assetId'],
                                             'photoSha256':self.clean['sha256'],'points':norm(PATH)}]},
                       'media':[self.projected,self.clean,self.png]}
        self.snapshot = {'sourceId':self.source,'records':[{'record':self.record}],
                         'heads':[{'climb_id':self.climb,'revision_id':self.head,'revision':'3','operation':'UPSERT'}],
                         'imports':[{'id':self.climb,'complete':False}],
                         'aliases':[[f'climbing_ingest:{self.source}:{self.subject}',self.climb]]}
        self.payload = 'a'*64
        self.receipt = {'operation':'UPSERT','revision':3,'revisionId':self.head,'climbId':self.climb,
                        'idempotencyKey':self.ack,'payloadSha256':self.payload}
        self.view = {'slot':1,'number':'31','originalSha256':self.original_sha,'trace':'verified','visibility':'visible',
                     'traceRequirementId':self.trace,'source':{'sourceUrl':self.section},
                     'cleanPhoto':{'assetId':self.clean['assetId'],'verificationId':self.preparation}}
        self.row = {'section':self.section,'place':PLACE,'number':'31','subjectId':self.subject,'climbId':self.climb,
                    'appearances':[self.view],'ownerReceipt':{'revision':3,'payloadSha256':self.payload}}
        self.trace_evidence = {'subjectId':self.subject,'slot':1,'number':'31','originalSha256':self.original_sha,
                               'source':self.view['source'],'geometrySha256':'b'*64}
        routes = {'31':{'extent':'full','points':[[x*1000/FRAME[0],y*1000/FRAME[0]] for x,y in PATH]}}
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
                           'caFile':str(self.root/'ca.pem')} for name in ('owner','catalog','rockdev')}}))
        self.registration = self.register() if existing else None
        self.proofs = {}
        self.owner_reads = 0
        self.native_requests = 0
        self.proof_traces = []
        self.locked_sections = []
        self.callbacks = {}
        self.path = PATH
        self.transient = 0
        self.info = SimpleNamespace(host='/private/socket',port=5432,dbname='foreground',user='verifier')
        self.install(test)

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

    def execute(self, sql, params=()):
        if 'FROM sources s LEFT JOIN' in sql:
            assert params[2]==self.example+'/'
            result = [self.registration] if self.registration else []
        elif 'SELECT clock_timestamp()' in sql:
            result = [{'now':STAMP}]
        elif 'climb_requirements WHERE' in sql:
            assert params==(self.version,self.trace)
            result = [{'input':self.trace_evidence,
                       'receipt':{k:self.trace_evidence[k] for k in ('geometrySha256','originalSha256')}}]
        elif "kind='climb_topo_verify'" in sql:
            assert params==(self.version,self.preparation)
            result = [{'receipt':{'assetId':self.clean['assetId'],'preparation':self.clean['preparation'],
                                  'outcome':'ALREADY_CLEAN','lines':self.prepared_lines},
                       'input':{'assetId':self.projected['assetId'],'originalSha256':self.projected['sha256'],
                                'imageBlob':self.projected['sha256'],'sourcePages':[18]}}]
        elif 'FROM pages p JOIN units c' in sql:
            assert params==(self.version,18)
            result = [{'id':self.page,'sha256':self.original_sha,'number':18,'image_blob':self.registered_frame,
                       'width':FRAME[0],'height':FRAME[1],'url':self.example+'/original.jpg',
                       'registration':{'originalSha256':self.original_sha,'imageSha256':self.registered_frame,
                                       'sourceUrl':self.example+'/original.jpg'}}]
        elif 'FROM climb_media_assets' in sql:
            assert params==(self.projected['assetId'],)
            result = [{'sha256':self.projected['sha256'],'image_blob':self.projected['sha256'],'mime_type':'image/jpeg',
                       'width':FRAME[0],'height':FRAME[1],'receipt':self.catalog_receipt}]
        elif 'SELECT id,receipt,payload FROM climb_outbox' in sql:
            assert params==(self.source,self.version,self.climb,3,self.payload)
            result = [{'id':self.ack,'receipt':self.receipt,
                       'payload':{'sourceDocumentId':self.version,'records':[{'id':self.climb,'evidenceIds':[self.photo_revision]}]}}]
        elif 'FROM source_fact_revisions r' in sql:
            assert params==([self.photo_revision],self.version,self.page,self.subject,self.version,self.page)
            result = [{'id':self.photo_revision,'value':{'imageSha256':self.registered_frame,
                       'geometry':{'type':'box','points':[{'x':0,'y':0},{'x':1,'y':1}]}}}]
        elif 'FROM climb_photo_associations' in sql:
            assert params==([self.association],self.projected['assetId'])
            result = [{'id':self.association,'revision_id':self.photo_revision,'crop':self.crop}]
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

    def get(self,origin,path,_token,_ca,_limit):
        if '/assembly-snapshot' in path:
            assert f'/{self.source}/' in path
            self.owner_reads += 1
            if callback := self.callbacks.get(self.owner_reads):
                callback()
            return json.dumps(self.snapshot).encode()
        return self.media[path.rsplit('/',1)[1]]

    def native(self,_origin,_token,_ca,cuts,destination,_deadline,*,staging):
        self.native_requests += 1
        if self.transient:
            self.transient -= 1
            raise verifier.NativeEvidenceUnavailable('busy')
        cut, = cuts
        assert cut=={'climb':self.climb,'revision':self.cut_id,'png':self.png['sha256'],
                     'background':self.clean['sha256']}
        data = wire(self.path)
        tape = {**cut,'line':uid(1),'semanticLayer':uid(2),'operation':uid(3),'layerPixels':700,
            'recording':sha256(data).hexdigest(),'bytes':base64.b64encode(data).decode(),
            'markup':{'image':{'sha256':self.clean['sha256'],'width':FRAME[0],'height':FRAME[1]},
                      'strokes':[{'points':norm(self.path)}]}}
        destination.write_text(json.dumps(tape)+'\n')

    def require(self,_db,version,key,kind,basis):
        assert (version,kind)==(self.version,'source_appearance_publication')
        self.proof_traces.append(key)
        return {'id':self.cut_id,'receipt':self.proofs.get(self.cut_id)}

    def finish(self,_db,identifier,state,*,receipt):
        assert state=='verified'
        self.proofs[identifier] = receipt
        self.view['publicationCheck'] = receipt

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
        self.ref.write_text(json.dumps(wrapper))
        config = verifier.load(self.config)
        config['referenceSha256'] = sha256(self.ref.read_bytes()).hexdigest()
        self.config.write_text(json.dumps(config))


class WebsiteAppearanceTests(unittest.TestCase):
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
