"""Exercise the normal supervisor roles without claiming independent evidence."""
from contextlib import closing,redirect_stderr,redirect_stdout
from io import StringIO
import importlib.util
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1]/'engineering_review_service.py'
SPEC = importlib.util.spec_from_file_location('engineering_review_service',SCRIPT)
service = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(service)
READER = 'scripts/qualification/website_printed_grades.py'
ORIGINAL = 'a'*64
CATALOGUE = 'https://publisher.test/sector/espinhaco'


def git(*args):
    return subprocess.check_output(['/usr/bin/git',*args],stderr=subprocess.DEVNULL).decode().strip()


class WebsiteMeasurementTests(unittest.TestCase):
    def setUp(self):
        self.placements = [
            {'slot':9,'slug':'short','assetUrl':'https://publisher.test/short','originalUrl':None,'originalSha256':None},
            {'slot':42,'slug':'historical','assetUrl':'https://publisher.test/placed','originalUrl':'https://publisher.test/frozen',
             'originalSha256':'d'*64},
        ]
        self.source = {'primaryUrl':CATALOGUE,'archiveManifestSha256':'b'*64,'slots':self.placements,
                       'documents':[{'url':CATALOGUE,'inventorySha256':'c'*64,'tableRows':1}]}
        self.originals = {self.placements[1]['originalUrl']:'d'*64}
        self.raw = {'catalogue':{'tableClimbs':[{'place':'Espinhaço','label':'5','name':'Tomatada',
                                                'table':[{'citation':{'sourceUrl':CATALOGUE}}]}],
                                 'legendOnlyReadings':[],'unresolvedLegends':[]},'placements':self.placements,
                    'photos':[{'slot':42,'slug':'historical','sourceUrl':CATALOGUE,'imageUrl':self.placements[1]['originalUrl'],
                               'originalSha256':'d'*64,'frozenManifestSha256':'b'*64,'evidenceSource':'frozen'}],
                    'inventory':[{'place':'Espinhaço','number':'5','name':'Tomatada',
                                  'appearances':[{'slot':42,'number':'e','trace':'blocked','overlaidKey':{'photoGlyphs':[]},
                                                  'issues':[{'code':'overlaid_photo_key_glyph_unlocated'}]}]}],
                    'appearanceHolds':[{'slot':42,'code':'overlaid_photo_key_rows_unreadable'}]}

    def test_sparse_placements_preserve_coverage_and_real_view_hold(self):
        coverage = service.website.validate_raw(service.gate,self.raw,self.source,self.originals)
        self.assertEqual((coverage['measuredSlots'],coverage['unmeasuredSlots']),([42],[9]))
        side = {'raw':self.raw,'coverage':coverage}
        observation = service.website.target_observation({'row':['Espinhaço','5',None],'view':[42,None,None]},side)
        self.assertEqual(observation['appearances'][0]['holdCodes'],['overlaid_photo_key_glyph_unlocated'])
        self.assertEqual(service.website.target_observation({'row':['Espinhaço','5',None],'view':[9,None,None]},side)['state'],
                         'unmeasured_view')
        self.assertEqual(service.website.target_observation({'code':'overlaid_photo_key_rows_unreadable'},side),
                         {'state':'section_hold_observed','count':1,'slots':[42]})

    def test_wrong_physical_slot_and_incomplete_catalogue_cannot_be_replayed(self):
        raw = {**self.raw,'photos':[{**self.raw['photos'][0],'slot':9}]}
        with self.assertRaisesRegex(service.website.MeasurementError,'website_measurement_original_association_differs'):
            service.website.validate_raw(service.gate,raw,self.source,self.originals)
        source = {**self.source,'documents':[{**self.source['documents'][0],'tableRows':2}]}
        with self.assertRaisesRegex(service.website.MeasurementError,'website_measurement_catalogue_coverage_incomplete'):
            service.website.validate_raw(service.gate,self.raw,source,self.originals)


class ReviewServiceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix='reader-review-supervisor-')))
        self.work = self.root/'checkout'
        self.staging = self.root/'staging.git'
        self.checker = self.root/'checker.git'
        for path in (self.work,self.staging,self.checker):
            args = ['init','-q',*([] if path==self.work else ['--bare']),str(path)]
            git(*args)
        base_file = self.work/READER
        base_file.parent.mkdir(parents=True)
        base_file.write_text('threshold = 2\n')
        self.baseline = self.commit()
        base_file.write_text('threshold = 3\n')
        self.candidate = self.commit()
        git('-C',str(self.work),'push',str(self.checker),f'{self.baseline}:refs/heads/baseline')
        git('-C',str(self.work),'push',str(self.staging),f'{self.baseline}:refs/heads/baseline')
        self.coordinator = self.root/'coordinator.sqlite'
        with closing(sqlite3.connect(self.coordinator)) as db,db:
            db.execute('CREATE TABLE events(sequence INTEGER PRIMARY KEY, work_id TEXT, kind TEXT, details TEXT)')
        self.paths = {name:self.root/name for name in ('state','control','reviews','artifacts','pins','packages','fonts')}
        for path in self.paths.values():
            path.mkdir(mode=0o750)
        (self.paths['control']/'activity.lock').touch()
        self.scope = {'id':'ravina-sector','sourceId':'source-ravina','editionId':'edition-ravina','originalSha256':ORIGINAL,
                      'section':'Independent Ravina'}
        self.config = self.root/'review.json'
        self.config.write_text(json.dumps({'contract':service.CONTRACT,'stateDirectory':str(self.paths['state']),
            'control':str(self.paths['control']),'reviewDirectory':str(self.paths['reviews']),'baseline':self.baseline,
            'checkerId':'fixture-reviewer','coordinatorState':str(self.coordinator),'stagingGit':str(self.staging),
            'checkerGit':str(self.checker),'artifactDirectory':str(self.paths['artifacts']),
            'pinDirectory':str(self.paths['pins']),'artifactUid':os.geteuid(),
            'qualification':{'profile':service.website.PROFILE,'scope':self.scope,
                             'archive':{'path':str(self.root/'not-a-source.zip'),'sha256':ORIGINAL},
                             'fonts':{'path':str(self.paths['fonts']),'sha256':'b'*64},
                             'sitePackages':str(self.paths['packages']),'seconds':30,'runnerId':'fixture-runner'}}))

    def commit(self):
        git('-C',str(self.work),'add','.')
        git('-C',str(self.work),'-c','user.name=Reader','-c','user.email=reader@invalid.test','commit','-qm','Reader fixture')
        return git('-C',str(self.work),'rev-parse','HEAD')

    def handoff(self,*,format_name='website',identity='c'*64,**extra):
        changes = {'contract':service.gate.CONTRACT,'baseline':self.baseline,'candidate':self.candidate,'formats':[format_name],
                   'affectedSectors':[self.scope['id']],'targets':[{'scope':self.scope['id'],'row':['Cliff','1',None],
                      'view':[1,None,None],'code':'physical_rock_unresolved'}]}
        branch = f'reader-engineering/{identity}/{self.candidate}'
        active = {**{key:self.scope[key] for key in ('sourceId','editionId','originalSha256','section')},'workId':identity,
                  'scope':self.scope['id'],'format':format_name,'holdKey':'d'*64,'itemKey':'e'*64}
        result = {'contract':service.review.HANDOFF_CONTRACT,'workId':identity,'generation':1,'submissionSha256':'f'*64,
                  'outcome':'candidate','ownerStatus':'no_observed_owner_receipt','changes':changes,'affected':[active],
                  'branch':branch,'gateRequestSha256':service.gate.digest(changes),'reviewStatus':'unreviewed',**extra}
        git('-C',str(self.work),'push',str(self.staging),f'{self.candidate}:refs/heads/{branch}')
        with closing(sqlite3.connect(self.coordinator)) as db,db:
            db.execute('INSERT INTO events(work_id,kind,details) VALUES(?,?,?)',(identity,'candidate',json.dumps(result)))
        return result

    def invoke(self,role='review',*options,now=100):
        output,errors = StringIO(),StringIO()
        with redirect_stdout(output), redirect_stderr(errors), patch.object(signal,'signal'), patch.object(service.time,'time',return_value=now):
            code = service.main([role,'--config',str(self.config),'--once',*options])
        self.assertEqual(code,0,errors.getvalue())
        return json.loads(output.getvalue())

    def test_scoped_profile_requires_an_independently_pinned_source_manifest(self):
        value = json.loads(self.config.read_text())
        plan = value['qualification']
        source = self.paths['artifacts']/'source.json'
        manifest = {'contract':service.website.SOURCE_CONTRACT,'scope':self.scope,'primaryUrl':CATALOGUE,
                    'archiveManifestSha256':'b'*64,'documents':[{'url':CATALOGUE,'inventorySha256':'c'*64,'tableRows':1}],
                    'slots':[{'slot':42,'assetUrl':'https://publisher.test/historical','slug':'historical',
                              'originalUrl':'https://capture.test/historical','originalSha256':'d'*64}]}
        source.write_bytes(service.gate.canonical(manifest))
        plan.update(profile=service.website.SCOPED_PROFILE,sourceManifest={'path':str(source),'sha256':service.gate.digest(manifest)})
        self.config.write_text(json.dumps(value))
        resolved = service.config(self.config)['qualification']
        self.assertEqual(resolved['source']['slots'],manifest['slots'])
        source.write_bytes(service.gate.canonical({**manifest,'primaryUrl':'https://other.test/sector'}))
        with self.assertRaisesRegex(service.ServiceError,'independent_website_source_manifest_digest_differs'):
            service.config(self.config)

    def test_default_off_and_operator_pause_leave_no_checker_work(self):
        self.handoff()
        self.assertEqual(self.invoke()['status'],'disabled')
        (self.paths['control']/'pause').touch()
        self.assertEqual(self.invoke('review','--enable')['status'],'paused')
        self.assertFalse((self.paths['state']/'review-supervisor.sqlite').exists())

    def test_waits_when_the_authorized_input_ledger_has_not_started(self):
        self.coordinator.unlink()
        result = self.invoke('review','--enable')
        self.assertEqual(result['reason'],'trusted_work_feed_or_state_unavailable')
        self.assertFalse((self.paths['state']/'review-supervisor.sqlite').exists())

    def test_unsupported_format_and_candidate_selected_executable_never_dispatch(self):
        self.handoff(format_name='numbered_pdf')
        self.handoff(identity='d'*64,program='/not-authorized',trust='/not-authorized')
        with patch.object(service.website,'pair') as adapter:
            unsupported = self.invoke('review','--enable')
            self.assertEqual(unsupported['status'],'unsupported_prerequisite')
            self.assertEqual(unsupported['reason'],'numbered_pdf_has_no_independent_qualification_adapter')
            rejected = self.invoke('review','--enable')
            self.assertEqual(rejected['status'],'rejected')
            self.assertEqual(rejected['reason'],'candidate_handoff_has_unexpected_fields')
            adapter.assert_not_called()
        replay = self.invoke('status')
        self.assertEqual([row['status'] for row in replay['records']],['unsupported_prerequisite','rejected'])

    def test_checker_pins_exact_single_parent_objects_and_retries_durably(self):
        submission = self.handoff()
        with patch.object(service.website,'pair',side_effect=service.website.MeasurementError('test_stopped_before_reading')) as adapter:
            first = self.invoke('review','--enable')
            self.assertEqual(first['status'],'missing_prerequisite')
            self.assertEqual(first['reason'],'test_stopped_before_reading')
            self.assertEqual(self.invoke('review','--enable',now=101)['status'],'idle')
            self.assertEqual(adapter.call_count,1)
            self.assertEqual(self.invoke('review','--enable',now=140),first)
            self.assertEqual(adapter.call_count,2)
        pinned = git('--git-dir',str(self.checker),'rev-parse',f"refs/reader-checker/{first['jobId']}")
        self.assertEqual(pinned,submission['changes']['candidate'])
        self.assertEqual(git('--git-dir',str(self.checker),'rev-list','--parents','-n1',pinned),f'{pinned} {self.baseline}')
        self.assertEqual(git('--git-dir',str(self.checker),'show',f'{pinned}:{READER}'),'threshold = 3')
        replay = self.invoke('status')
        self.assertEqual(len(replay['records']),1)
        self.assertEqual(list(self.paths['reviews'].iterdir()),[])

    def test_nothing_supplied_by_candidate_can_mark_review_checked(self):
        self.handoff(program=None)
        result = self.invoke('review','--enable')
        self.assertEqual(result['status'],'rejected')
        self.assertEqual(list(self.paths['reviews'].iterdir()),[])
        self.assertEqual(self.invoke('publish')['status'],'disabled')

    def test_arriving_independent_pin_reconciles_binding_without_manufacturing_evidence(self):
        candidate = self.handoff()
        pair_sha = '1'*64
        # Test the pin transport only. No raw reading, attestation, or gate
        # result is manufactured by this test.
        with patch.object(service,'raw_pair',return_value=pair_sha), patch.object(service.review,'review') as decision:
            waiting = self.invoke('review','--enable')
            self.assertEqual(waiting['reason'],'independent_gate_pin_pending')
            pin = {'contract':service.PIN,'jobId':waiting['jobId'],'pairSha256':'2'*64,'baseline':self.baseline,
                   'candidate':self.candidate,'gateRequestSha256':candidate['gateRequestSha256'],
                   'trust':{'path':'not-yet-available.json','sha256':'3'*64}}
            path = self.paths['pins']/(waiting['jobId']+'.json')
            path.write_text(json.dumps(pin))
            self.assertEqual(self.invoke('review','--enable',now=131)['reason'],'independent_pin_binds_different_measurements')
            path.write_text(json.dumps({**pin,'pairSha256':pair_sha}))
            self.assertEqual(self.invoke('review','--enable',now=220)['reason'],'independent_gate_manifest_unavailable')
            decision.assert_not_called()
        self.assertEqual(list(self.paths['reviews'].iterdir()),[])

    def test_publisher_waits_for_receipt_even_if_journal_claims_it_passed(self):
        review_state = self.paths['state']/'review-supervisor.sqlite'
        with closing(service.database(review_state,service.WORK)) as db,db:
            db.execute("INSERT INTO history(job_id,at,status,details) VALUES(?,0,'checked',?)",('a'*64,json.dumps({
                'decision':'passed','reviewId':'e'*64,'baseline':self.baseline,'checkerId':'fixture-reviewer'})))
        publish_state = self.root/'publishing'
        publish_state.mkdir()
        self.config = self.root/'publication.json'
        self.config.write_text(json.dumps({'contract':service.CONTRACT,'stateDirectory':str(publish_state),
            'control':str(self.paths['control']),'reviewDirectory':str(self.paths['reviews']),'baseline':self.baseline,
            'checkerId':'fixture-reviewer','reviewState':str(review_state),'reviewerUid':os.geteuid(),
            'gitDir':str(self.checker),'gitRemote':str(self.staging),'gitConfig':None,'apiTokenFile':None,
            'baseBranch':'baseline','apiOrigin':'http://127.0.0.1:1','repository':'fixture/isolated'}))
        result = self.invoke('publish','--enable')
        self.assertEqual(result['status'],'pending')
        self.assertEqual(result['publication']['reason'],'independent_publisher_unavailable')
        self.assertFalse((publish_state/'publication.sqlite').exists())
        self.assertEqual(self.invoke('publication-status')['records'][0]['receipt'],{
            'reviewId':result['reviewId'],'status':result['status'],'publication':result['publication']})
