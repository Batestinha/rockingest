import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

from PIL import Image, ImageDraw

from record_publication_checks import PublicationChanged
import record_publication_checks
import unattended_website_appearances as verifier


STAMP = datetime(2026,12,4,0,0,tzinfo=timezone.utc)
FRAME = (240,150)
PATH = ((45,110),(118,60),(175,25))
OTHER = ((164,110),(115,77),(54,26))
PLACE = 'Under the arch'


def uid(n):
    return str(UUID(int=n))


def image_bytes(image, kind):
    stream = io.BytesIO()
    image.save(stream,format=kind)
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
        self.original = image_bytes(rock,'JPEG')
        (self.root/'original.jpg').write_bytes(self.original)
        self.original_sha = sha256(self.original).hexdigest()
        projected = image_bytes(rock,'PNG')
        drawn = rock.copy()
        ImageDraw.Draw(drawn).line(PATH,fill='#ff0000',width=4)
        png = image_bytes(drawn,'PNG')
        self.media = {}

        def asset(number, data):
            sha = sha256(data).hexdigest()
            self.media[sha] = data
            return {'id':uid(number),'assetId':uid(number),'sha256':sha,'byteSize':len(data)}

        self.projected = asset(seed+30,projected)
        self.projected['imageView'] = {'id':self.projected['assetId'],'role':'ORIGINAL'}
        self.clean = asset(seed+31,projected)
        self.prepared_lines = [{'subjectId':self.subject,'label':'31','points':norm(PATH)}]
        self.clean['preparation'] = {'sourceId':self.source,'sourceDocumentId':self.version,'verificationId':self.preparation,
            'owner':'ROCKINGEST','sourcePages':[18],'outputSha256':self.clean['sha256'],
            'originalSha256':self.projected['sha256'],'outcome':'ALREADY_CLEAN',
            'lineMatchingSha256':verifier.wire_digest(self.prepared_lines)}
        self.clean['imageView'] = {'id':self.projected['assetId'],'role':'CLEANED','originalSha256':self.projected['sha256']}
        self.png = asset(seed+32,png)
        self.png.update(versionId=self.cut_id,publication={'photoSha256':self.clean['sha256'],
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
        self.ref.write_text(json.dumps({'schemaVersion':1,'registrationUrl':self.example+'/',
            'scope':'website','editionSha256':self.edition_sha,'section':self.section,
            'lineReference':{'file':paths.name,'sha256':sha256(paths.read_bytes()).hexdigest()},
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
        elif 'JOIN pages p' in sql:
            assert params==(self.version,self.preparation,self.original_sha)
            result = [{'receipt':{'assetId':self.clean['assetId'],'preparation':self.clean['preparation'],
                                  'outcome':'ALREADY_CLEAN','lines':self.prepared_lines},
                       'image_blob':self.projected['sha256'],'width':FRAME[0],'height':FRAME[1]}]
        elif 'SELECT id,receipt FROM climb_outbox' in sql:
            assert params==(self.source,self.version,self.climb,3,self.payload)
            result = [{'id':self.ack,'receipt':self.receipt}]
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


class WebsiteAppearanceTests(unittest.TestCase):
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
