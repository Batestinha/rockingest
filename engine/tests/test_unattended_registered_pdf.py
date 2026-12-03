from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

from rockingest_engine import blobs
from rockingest_engine.db import digest
import unattended_registered_pdf as verifier


VERSION=str(UUID(int=1))
SOURCE=str(UUID(int=2))
CUT=str(UUID(int=3))
HEAD=str(UUID(int=4))
STAMP=datetime(2026,12,3,18,0,tzinfo=timezone.utc)
PNG='a'*64
CLEAN='b'*64
ORIGINAL='c'*64
REGISTERED_UPLOAD=verifier.registered_upload


class Interrupted(BaseException):
    """Simulate a process dying before its next durable step."""


class Clock:
    def __init__(self):
        self.value=0.
        self.sleeps=[]

    def monotonic(self):
        return self.value

    def time(self):
        return STAMP.timestamp()+self.value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.value+=seconds


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict('os.environ',{'ENGINE_EVIDENCE_DIR':str(self.root/'blobs')}))
        self.original=b'%PDF-1.6\nqualification fixture\n'
        self.expected=blobs.put(self.original)
        self.receipt={'sourceDocumentId':VERSION,'sha256':self.expected,'sizeBytes':len(self.original),
                      'objectKey':'source-copies/objects/'+self.expected}
        self.receipt['receiptSha256']=digest(self.receipt)
        self.artifacts={name:blobs.put(b'{}\n') for name in verifier.ARTIFACTS}
        self.publication={'id':UUID(int=7),'state':'blocked','updated_at':STAMP,'outcome':{}}
        self.registration=None
        self.owner={'sourceId':SOURCE,'heads':[{'climb_id':'test-climb','revision_id':HEAD}],
                    'records':[{'record':{'id':'test-climb','media':[
                        {'versionId':CUT,'sha256':PNG,'publication':{'photoSha256':CLEAN,
                         'routes':[{'climbId':'test-climb','labelDrawn':True}],'expectedClimbIds':['test-climb']}},
                        {'sha256':CLEAN,'preparation':{'verificationId':'preparation','originalSha256':ORIGINAL}},
                    ]}}]}
        self.config=self.root/'config.json'
        fields=self.root/'fields.jsonl'
        fields.write_text('{}\n')
        gold=self.root/'gold.json'
        gold.write_text(json.dumps({'originalSha256':self.expected,'sourceVersionId':VERSION,'lineAppearances':1,
                                    'fieldReference':{'file':fields.name,'sha256':verifier.sha(fields)}}))
        maps=self.root/'map-controls.json'
        maps.write_text('{}')
        self.config.write_text(json.dumps({
            'stateDirectory':str(self.root/'audit'),'gold':str(gold),'goldSha256':verifier.sha(gold),
            'mapControls':str(maps),'mapControlsSha256':verifier.sha(maps),'timeoutSeconds':90,'pollSeconds':1,
            'peers':{name:{'origin':f'https://{name}.test','tokenFile':str(self.root/(name+'.token')),
                           'caFile':str(self.root/'ca.pem')} for name in ('archive','owner','catalog','rockdev')},
        }))
        self.db=MagicMock()
        self.db.info=SimpleNamespace(host='/private/socket',port=5432,dbname='foreground',user='private-test')
        self.db.execute.return_value.fetchone.return_value={'now':STAMP}
        connection=self.enterContext(patch.object(verifier,'connect'))
        connection.return_value.__enter__.return_value=self.db
        self.enterContext(patch.object(verifier.source_imports,'check_lane'))
        self.registry=self.enterContext(patch.object(verifier,'registered_upload',side_effect=lambda *_:self.registration))
        self.jobs=self.enterContext(patch.object(verifier,'reader_status',side_effect=lambda *_:(
            {'source_id':UUID(SOURCE),'sha256':self.expected},
            {'id':UUID(int=6),'outcome':{'artifacts':self.artifacts}},self.publication,self.receipt)))
        self.peers=self.enterContext(patch.object(verifier,'read_peer',side_effect=self.read_peer))
        self.photos=self.enterContext(patch.object(verifier,'inspect_photos',side_effect=self.photo_report))
        self.native=self.enterContext(patch.object(verifier,'fetch_native_evidence',side_effect=self.native_report))
        self.enterContext(patch.object(verifier,'inspect_recordings',return_value={'checked':[]}))
        self.comparison=self.enterContext(patch.object(verifier,'score',side_effect=self.comparison_report))
        self.proofs=set()
        self.record=self.enterContext(patch.object(verifier,'record_views',side_effect=self.commit))
        self.clock=Clock()
        self.enterContext(patch.object(verifier,'time',self.clock))

    def independent(self):
        observer=verifier.Verifier(self.config)
        observer.root.mkdir(mode=0o700,exist_ok=True)
        observer.arm()
        return observer

    def intake(self, **changes):
        self.registration={'source':UUID(SOURCE),'version':UUID(VERSION),'kind':'file','scope':'page','parent_id':None,
                           'created_at':STAMP+timedelta(seconds=1),'captured_at':STAMP+timedelta(seconds=1),
                           'retired_at':None,'number':1,'sha256':self.expected,'original_blob':self.expected,
                           'media_type':'application/pdf',**changes}

    def read_peer(self, origin, path, *_):
        if origin=='https://archive.test':
            self.assertEqual(path,f'/v1/source-copies/{VERSION}/receipt?sha256={self.expected}')
            return json.dumps(self.receipt).encode()
        self.assertEqual(origin,'https://owner.test')
        return json.dumps(self.owner).encode()

    def photo_report(self,args,*,read_peer):
        args.snapshot_output.write_text(json.dumps(self.owner))
        return {'issues':[],'mapChecks':{'passed':True},
                'checked':[{'climbId':'test-climb','firstHandPhotoChecks':[
                    {'publication':{'revisionId':self.owner['records'][0]['record']['media'][0]['versionId'],'sha256':PNG},
                     'assetSha256':{'CLEANED':CLEAN}},
                ]}]}

    def native_report(self,origin,token,ca,cuts,destination,deadline,*,staging):
        self.assertEqual(cuts,[{'climb':'test-climb','revision':self.owner['records'][0]['record']['media'][0]['versionId'],
                                'png':PNG,'background':CLEAN}])
        self.assertFalse(staging.exists())
        destination.write_text('{}\n')

    def comparison_report(self,args):
        publication=verifier.load(args.run/'native-keys.json')[0]
        return {'engineeringSourceChecksPassed':True,'sourceVersion':VERSION,'sourceId':SOURCE,
                'photoReferenceSha256':verifier.sha(args.gold),'owner':{'expected':1},'variants':[],
                'entries':[{'climbId':'test-climb','number':'1','appearances':[{
                    'passed':True,'original':ORIGINAL,'cleaned':CLEAN,'nativeRevision':publication['revision'],
                    'publishedPngSha256':PNG,'ownRecordingSha256':'d'*64}]}]}

    def commit(self,version,reference,rows,snapshot,*,read_current,guard):
        guard(self.db)
        self.assertEqual(version,VERSION)
        self.assertEqual(rows[0]['cleanedSha256'],CLEAN)
        verifier.assert_current_publications(read_current(SOURCE),snapshot,rows)
        self.proofs.add((version,reference,rows[0]['publication']['revisionId'],rows[0]['preparation']))
        self.publication.update(state='completed',outcome={'identified':1,'received':1,'allViewsChecked':1,
                                                           'unresolvedSourceReadings':0})

    def test_before_intake_no_registry_match_or_write_until_new_matching_upload(self):
        observer=self.independent()
        original=observer.state['attemptId']
        self.assertEqual(observer.state['stage'],'waiting_for_intake')
        self.assertIsNone(observer.observe())
        self.jobs.assert_not_called()
        self.record.assert_not_called()
        self.intake()
        self.assertEqual(observer.run(30),0)
        state=verifier.load(observer.state_path)
        self.assertEqual(state['attemptId'],original)
        self.assertEqual(state['edition'],{'source':SOURCE,'version':VERSION})
        self.assertEqual(state['jobs']['reader'],str(UUID(int=6)))
        self.assertEqual(state['jobs']['publication'],str(UUID(int=7)))
        self.assertEqual(state['stage'],'passed')
        self.record.assert_called_once()
        self.assertEqual(self.independent().run(40),0)
        self.record.assert_called_once()

    def test_exact_identity_query_and_preexisting_incompatible_or_replaced_source(self):
        db=MagicMock()
        REGISTERED_UPLOAD(db,self.expected)
        self.assertEqual(db.execute.call_args.args[1],('file:'+self.expected,))
        observer=self.independent()
        for changes,reason in (
                ({'created_at':STAMP-timedelta(seconds=1)},'registered before'),
                ({'media_type':'application/zip'},'not a current original PDF'),
                ({'original_blob':'f'*64},'not a current original PDF')):
            with self.subTest(changes=changes):
                self.intake(**changes)
                with self.assertRaisesRegex(ValueError,reason):
                    observer.observe()
        self.intake()
        observer.observe()
        self.intake(version=UUID(int=88))
        with self.assertRaisesRegex(ValueError,'registration changed'):
            observer.observe()
        self.record.assert_not_called()

    def test_startup_is_armed_before_intake_and_expires_without_a_match(self):
        self.assertEqual(verifier.main(['--config',str(self.config)]),2)
        state=verifier.load(self.root/'audit/state.json')
        self.assertEqual(state['stage'],'failed')
        self.assertIn('deadline',state['failure']['reason'])
        self.assertEqual(sum(self.clock.sleeps),90)
        self.record.assert_not_called()

    def test_native_unavailability_is_checkpointed_and_restart_reuses_photo_evidence(self):
        first=self.independent()
        self.intake()
        self.native.side_effect=[verifier.NativeEvidenceUnavailable('HTTP 503'),None]
        with patch.object(self.clock,'sleep',side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                first.run(50)
        state=verifier.load(first.state_path)
        self.assertEqual((state['stage'],state['retries'],state['nativeAttempts']),('photos_verified',1,1))
        out=first.root/'audit-01'
        (out/'.native-recordings.part').write_text('interrupted partial response')
        self.native.side_effect=self.native_report
        self.assertEqual(self.independent().run(50),0)
        self.assertGreaterEqual(self.clock.sleeps[0],2)
        self.photos.assert_called_once()
        self.assertEqual(self.native.call_count,2)
        self.assertFalse((out/'.native-recordings.part').exists())
        self.assertEqual(verifier.load(first.state_path)['nativeAttempts'],2)

    def test_process_loss_after_attachment_replays_the_same_proof(self):
        first=self.independent()
        self.intake()

        def loss(*args,**kwargs):
            self.commit(*args,**kwargs)
            raise Interrupted()

        self.record.side_effect=loss
        with self.assertRaises(Interrupted):
            first.run(50)
        self.assertEqual(verifier.load(first.state_path)['stage'],'record_pending')
        self.assertEqual(len(self.proofs),1)
        self.record.side_effect=self.commit
        self.assertEqual(self.independent().run(50),0)
        self.assertEqual(len(self.proofs),1)
        self.photos.assert_called_once()
        self.native.assert_called_once()
        self.assertEqual(self.record.call_args_list[0].args,self.record.call_args_list[1].args)

    def test_a_replaced_cut_collects_a_new_audit_and_a_later_replay_refuses_stale_evidence(self):
        first=self.independent()
        self.intake()
        new_cut=str(UUID(int=44))
        changes=[]

        def move_cut(*args,**kwargs):
            self.native_report(*args,**kwargs)
            if not changes:
                self.owner['records'][0]['record']['media'][0]['versionId']=new_cut
                changes.append(new_cut)

        self.native.side_effect=move_cut
        self.assertEqual(first.run(50),0)
        self.assertEqual(first.state['audits'],2)
        self.assertEqual(len(self.proofs),1)
        self.assertEqual(next(iter(self.proofs))[2],new_cut)
        self.owner['records'][0]['record']['media'][0]['versionId']=CUT
        with self.assertRaises(verifier.PublicationChanged):
            self.independent().run(55)
        self.assertEqual(len(self.proofs),1)

    def test_credential_refusal_and_failed_comparison_do_not_attach(self):
        for refusal in (True,False):
            with self.subTest(refusal=refusal):
                if refusal:
                    self.native.side_effect=verifier.NativeEvidenceRefused(401)
                    expected='HTTP 401'
                else:
                    self.native.side_effect=self.native_report
                    self.comparison.side_effect=lambda args:{**self.comparison_report(args),
                                                               'engineeringSourceChecksPassed':False}
                    expected='did not pass'
                self.registration=None
                self.config.write_text(json.dumps({**json.loads(self.config.read_text()),
                                                    'stateDirectory':str(self.root/f'audit-{refusal}')}))
                observer=self.independent()
                self.intake()
                with self.assertRaisesRegex(ValueError,expected):
                    observer.run(50)
                self.record.assert_not_called()

    def test_tampered_checkpoint_and_mismatched_archive_do_not_advance(self):
        observer=self.independent()
        self.intake()
        status=observer.observe()
        changed={**self.receipt,'receiptSha256':'e'*64}
        with patch.object(verifier,'read_peer',return_value=json.dumps(changed).encode()):
            with self.assertRaisesRegex(ValueError,'archive no longer confirms'):
                observer.new_photos(status[1])
        observer.new_photos(status[1])
        (observer.root/'audit-01/native-keys.json').write_text('[]')
        with self.assertRaisesRegex(ValueError,'native-keys.json differs'):
            observer.run(50)
        self.native.assert_not_called()
        self.record.assert_not_called()
