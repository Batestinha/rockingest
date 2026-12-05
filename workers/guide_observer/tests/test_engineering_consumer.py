"""Exercise the local native handoff and durable prerequisite recovery."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import time
import unittest
from unittest.mock import patch
from uuid import UUID

from rockingest_guide_observer import __main__ as observer, engineering as state
from rockingest_guide_observer import engineering_consumer as worker
from rockingest_guide_observer import engineering_native_protocol as wire
from test_observer import A, EDITION, ORIGINAL, SOURCE, catalog, entry, page, sectors

READER = 'scripts/qualification/website_printed_grades.py'
ROUTE_A,ROUTE_B,ROUTE_C = (char*64 for char in 'abc')
ENGINEER = {'provider':'openai','model':'gpt-6.2-sol','effort':'high'}


def run_git(*args):
    return subprocess.check_output(['/usr/bin/git',*args],stderr=subprocess.DEVNULL).decode().strip()


class StopBeforeNative:
    def __init__(self):
        self.requests = []

    def propose(self, request):
        self.requests.append(request)
        raise worker.BrokerUnavailable('test_stop_before_native')


class FakeBroker:
    def __init__(self,reason=None):
        self.reason,self.requests = reason,[]

    def propose(self, request):
        self.requests.append(request)
        picked = request['refs'][0]
        evidence = [{**{key:picked[key] for key in ('workId','evidenceId')},'bytesSha256':'e'*64,
                     'sourceSha256':'d'*64,'kind':'image'}]
        result = {'contract':wire.CONTRACT,'key':request['key'],'inputSha256':wire.digest([request['key'],evidence]),
                  'status':'no_code','reason':self.reason,'output':None,'evidence':evidence,'provider':None}
        if self.reason is None:
            result.update(status='candidate',provider={'attemptId':str(UUID(int=20)),'canaryId':str(UUID(int=21)),
                          'route':ROUTE_A},output={'decision':'candidate','reason':'',
                'targets':[{'workId':request['primaryWorkId'],'namedVariant':False,'evidenceIds':[picked['evidenceId']]}],
                'edits':[{'path':READER,'baseSha256':request['readers'][0]['sha256'],'before':'threshold = 2',
                          'after':'threshold = 3'}]})
        if request.get('accessProfile')==wire.EXTENDED_PROFILE:
            result['diagnostics']=[]
        if 'responseContract' in request:
            result.update(responseContract=request['responseContract'],validation=None)
            if 'previousInvalid' in request:
                result['previousInvalid']=request['previousInvalid']
        if engineer:=request.get('engineer'):
            result.update(engineer=engineer,routeEpoch=request['routeEpoch'])
            if result['provider']:
                result['provider'].update(provider=engineer['provider'],model=engineer['model'],access='subscription',
                                          reasoningSettings=wire.engineer_settings(engineer),catalogSha256=ROUTE_B)
        return result


class ConsumerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix='reader-native-consumer-')))
        self.now = int(time())
        self.gate_path = Path(__file__).resolve().parents[1]/'engineering_gate.py'
        self.gate = wire.gate_module(self.gate_path,sha256(self.gate_path.read_bytes()).hexdigest())
        source = self.root/'baseline'
        self.bare = self.root/'candidates.git'
        run_git('init','-q','-b','main',str(source))
        run_git('init','-q','--bare',str(self.bare))
        reader = source/READER
        reader.parent.mkdir(parents=True)
        (source/'reference.json').write_text('{}\n')
        self.empty_baseline = self.commit(source)
        reader.write_text('threshold = 2\n')
        self.baseline = self.commit(source)
        run_git('-C',str(source),'push',str(self.bare),'main')
        self.repo = worker.CandidateRepo(self.bare,self.baseline,self.gate,self.root)
        self.writer = self.enterContext(closing(observer.database(self.root/'holds.sqlite')))
        self.ledger = self.enterContext(closing(state.readonly(self.root/'holds.sqlite')))
        self.db = self.enterContext(closing(state.writable(self.root/'work.sqlite')))
        self.db.executescript(worker.JOURNAL)
        with self.writer:
            source_catalog = catalog()
            source_catalog['items'][0].update(mediaType='application/zip',originalSha256=ORIGINAL)
            observer.discover_editions(self.writer,source_catalog,0)
            actor = self.writer.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone()
            observer.discover_sections(self.writer,actor,sectors(('A',A)))
        self.scope_entry = {'scope':'independent-sector','sourceId':SOURCE,'editionId':EDITION,
                            'originalSha256':ORIGINAL,'section':'A','format':'website'}
        self.scopes = {(SOURCE,EDITION,ORIGINAL,'A','website'):'independent-sector'}

    @staticmethod
    def commit(source):
        run_git('-C',str(source),'add','.')
        run_git('-C',str(source),'-c','user.name=Reader','-c','user.email=reader@invalid.test','commit','-qm','Reader fixture')
        return run_git('-C',str(source),'rev-parse','HEAD')

    def hold(self,number):
        item = entry(f'{number:x}'*64)
        item.update(number=str(number),name='Printed',holds=[],appearances=[
            {'key':f'{number+2:x}'*64,'slot':1,'originalSha256':f'{number+4:x}'*64,'holds':[
                {'key':f'{number+8:x}'*64,'kind':'appearance','code':'ambiguous_junction','locator':{'slot':1}}]}],
            evidence=[{'id':f'{number+1:x}'*64,'kind':'source-preview','capability':'fixture-image'},
                      {'id':f'{number+3:x}'*64,'kind':'captured-dom','capability':'fixture-text'}])
        return item

    def observe(self,items,*,snapshot='b'*64):
        with self.writer:
            row = self.writer.execute('SELECT * FROM sections').fetchone()
            observer.section_updates(self.writer,row,page('A',A,items,snapshot=snapshot),self.now-90)
        state.intake(self.db,self.ledger,self.now,32)

    def pump(self,broker,*,scope=None,route=ROUTE_A,repo=None,shift=0,engineer=None,route_ready=True):
        with patch.object(worker.time,'time',return_value=self.now+shift):
            return worker.consume(self.db,self.ledger,repo or self.repo,self.scopes if scope is None else scope,
                broker,'native',300,lambda:False,route_epoch=route,route_ready=route_ready,engineer=engineer)

    def test_one_legacy_invalid_response_migration_and_immutable_lineage(self):
        self.observe([self.hold(1)])
        offer=state.claim(self.db,self.ledger,'native',self.now,300)
        legacy=worker.make_request(self.gate,self.ledger,self.repo,self.scopes,offer,ROUTE_A,ENGINEER)
        original=FakeBroker().propose(legacy)
        original.update(status='no_code',reason=wire.INVALID_REASON,output=None)
        original['provider'].update(kind='reader_engineering',nativeResponseSha256='f'*64)
        worker.record_native(self.db,offer,legacy,self.now,'prepared')
        self.assertIsNone(worker.confirmed_reply(original,legacy))
        worker.record_native(self.db,offer,legacy,self.now,'no_code',reply=original)
        old=state.submit(self.db,self.ledger,{**{key:offer[key] for key in worker.WORK_FIELDS},
                            'outcome':'no_code','reason':wire.INVALID_REASON},self.now)
        self.assertIsNone(self.pump(FakeBroker(),engineer=ENGINEER,route_ready=False))
        fresh=FakeBroker('no_general_reader_change')
        result=self.pump(fresh,engineer=ENGINEER,shift=1)
        self.assertEqual(result['reason'],'no_general_reader_change')
        [request]=fresh.requests
        self.assertEqual(request['responseContract'],wire.RESPONSE_CONTRACT)
        self.assertEqual(request['previousInvalid'],{'key':legacy['key'],'resultSha256':wire.digest(original)})
        self.assertNotEqual(request['key'],legacy['key'])
        events=state.replay(self.db,0,30,offer['workId'])['records']
        claims=[e['details'] for e in events if e['kind']=='claimed']
        self.assertEqual(claims[0]['observation']['firstSeen'],claims[1]['observation']['firstSeen'])
        self.assertEqual(claims[1]['generation'],2)
        self.assertTrue(any(e['details']==old for e in events))
        self.assertIsNone(self.pump(fresh,engineer=ENGINEER,shift=2))
        self.assertEqual(len(fresh.requests),1)

    def test_generic_local_invalid_and_legitimate_no_code_do_not_reopen(self):
        self.observe([self.hold(1)])
        offer=state.claim(self.db,self.ledger,'native',self.now,300)
        state.submit(self.db,self.ledger,{**{key:offer[key] for key in worker.WORK_FIELDS},
                     'outcome':'no_code','reason':wire.INVALID_REASON},self.now)
        fake=FakeBroker()
        self.assertIsNone(self.pump(fake,shift=1))
        self.assertEqual(fake.requests,[])

    def test_exact_engineer_is_bound_to_the_request_and_durable_staging_receipt(self):
        self.observe([self.hold(1)])
        broker = FakeBroker()
        result = self.pump(broker,engineer=ENGINEER)
        self.assertEqual(result['outcome'],'candidate')
        request, = broker.requests
        self.assertEqual(request['engineer'],ENGINEER)
        changed = {**request,'engineer':{**ENGINEER,'effort':'medium'}}
        self.assertNotEqual(wire.request_key(changed),request['key'])
        with self.assertRaisesRegex(ValueError,'reader_model_input_identity_invalid'):
            wire.parse_request(self.gate,changed)
        events = state.replay(self.db,0,20,result['workId'])['records']
        [staged] = [row['details'] for row in events if row['kind']=='native_staged']
        self.assertEqual((staged['engineer'],staged['routeEpoch'],staged['canaryId']),(ENGINEER,ROUTE_A,str(UUID(int=21))))

    def test_pinned_consumer_rejects_an_unpinned_route_and_wrong_effort_receipt(self):
        self.observe([self.hold(1)])
        token = self.root/'broker-token'
        token.write_text('fixture-token-0123456789-abcdefghijk')
        token.chmod(0o600)
        service = worker.Broker('http://127.0.0.1:8123',token,20,self.gate,ENGINEER)
        with patch.object(service.opener,'open') as http:
            response = http.return_value.__enter__.return_value
            response.read.return_value = json.dumps({'routeEpoch':ROUTE_A,'routeCount':1}).encode()
            with self.assertRaisesRegex(worker.BrokerUnavailable,wire.PIN_MISMATCH):
                service.routes()
            response.read.return_value = json.dumps({'routeEpoch':ROUTE_B,'routeCount':0,'engineer':ENGINEER,
                                                    'reason':wire.PIN_UNAVAILABLE}).encode()
            self.assertEqual(service.routes()['reason'],wire.PIN_UNAVAILABLE)
        model = FakeBroker()
        self.assertIsNone(self.pump(model,engineer=ENGINEER,route_ready=False))
        self.assertEqual(model.requests,[])
        real = model.propose

        def incorrect(request):
            receipt = real(request)
            receipt['provider']['reasoningSettings']['reasoning.effort'] = 'medium'
            return receipt

        with patch.object(model,'propose',side_effect=incorrect):
            result = self.pump(model,engineer=ENGINEER)
        self.assertEqual((result['outcome'],result['reason']),('no_code',wire.PROVIDER_MISMATCH))
        self.assertEqual(run_git('--git-dir',str(self.bare),'for-each-ref','refs/heads/reader-engineering'),'')

    def test_scope_registry_reopens_legacy_with_same_age_and_a_single_new_generation(self):
        self.observe([self.hold(1)])
        offer = state.claim(self.db,self.ledger,'native',self.now,300)
        earlier = state.submit(self.db,self.ledger,{**{key:offer[key] for key in worker.WORK_FIELDS},
            'outcome':'no_code','reason':'independent_scope_unavailable'},self.now)
        path = self.root/'scopes.json'
        path.write_text('[]')
        registry = worker.ScopeSource(path,self.gate)
        broker = StopBeforeNative()
        self.assertIsNone(self.pump(broker,scope=registry.current()))
        updated = path.with_suffix('.next')
        updated.write_text(json.dumps([self.scope_entry]))
        updated.replace(path)
        for _ in range(2):
            with self.assertRaises(worker.BrokerUnavailable):
                self.pump(broker,scope=registry.current(),shift=60)
        self.assertEqual(len(broker.requests),2)
        self.assertEqual(broker.requests[0],broker.requests[1])
        records = state.replay(self.db,0,20,offer['workId'])['records']
        self.assertEqual([r['kind'] for r in records],['opened','claimed','no_code','native_prerequisite_changed','claimed','native_prepared'])
        self.assertEqual(records[3]['details']['priorSubmissionSha256'],earlier['submissionSha256'])
        self.assertEqual(records[4]['details']['observation']['firstSeen'],offer['observation']['firstSeen'])
        self.assertEqual(records[4]['details']['generation'],2)

    def test_evidence_refresh_resumes_only_after_usable_refs_exist(self):
        item = self.hold(1)
        self.observe([item])
        with self.writer:
            self.writer.execute('DELETE FROM observed_evidence')
        broker = FakeBroker('insufficient_source_evidence')
        missed = self.pump(broker)
        self.assertEqual(missed['nativePrerequisite']['kind'],'evidence')
        self.assertFalse(broker.requests)
        self.assertIsNone(self.pump(broker,shift=1))
        before = self.db.total_changes
        self.assertIsNone(self.pump(broker,shift=2))
        self.assertEqual(self.db.total_changes,before)
        self.observe([item],snapshot='c'*64)
        final = self.pump(broker,shift=3)
        self.assertEqual(final['reason'],'insufficient_source_evidence')
        self.assertNotIn('nativePrerequisite',final)
        self.observe([item],snapshot='d'*64)
        self.assertIsNone(self.pump(broker,route=ROUTE_B,shift=4))
        self.assertEqual(len(broker.requests),1)

    def test_configured_route_failure_reopens_on_exact_route_epoch_change(self):
        self.observe([self.hold(1)])
        broker = FakeBroker('native_reader_attempt_unavailable')
        failed = self.pump(broker)
        self.assertEqual(failed['nativePrerequisite'],{'kind':'routing','basis':ROUTE_A})
        self.assertIsNone(self.pump(broker,shift=1))
        broker.reason = 'no_general_reader_change'
        result = self.pump(broker,route=ROUTE_B,shift=2)
        self.assertEqual(result['reason'],'no_general_reader_change')
        self.assertIsNone(self.pump(broker,route=ROUTE_C,shift=3))
        self.assertEqual([value['routeEpoch'] for value in broker.requests],[ROUTE_A,ROUTE_B])
        self.assertNotEqual(broker.requests[0]['key'],broker.requests[1]['key'])

    def test_unsettled_request_with_changed_identity_never_dispatches_again(self):
        self.observe([self.hold(1)])
        broker = StopBeforeNative()
        with self.assertRaises(worker.BrokerUnavailable):
            self.pump(broker)
        outcome = self.pump(broker,route=ROUTE_B,shift=1)
        self.assertEqual(outcome['reason'],'native_attempt_unconfirmed')
        self.assertNotIn('nativePrerequisite',outcome)
        self.assertIsNone(self.pump(broker,route=ROUTE_C,shift=2))
        self.assertEqual(len(broker.requests),1)

    def test_uncertain_alarm_persists_and_distinct_work_continues(self):
        self.observe([self.hold(1),self.hold(2)])
        broker = FakeBroker('native_attempt_unconfirmed')
        outcome = self.pump(broker)
        alarm = state.status(self.db)['uncertainNativeAlarm']
        self.assertTrue(alarm['active'])
        self.assertFalse(alarm['redispatchAllowed'])
        self.assertEqual(alarm['workItems'],1)
        self.assertEqual(alarm['sample'][0]['workId'],outcome['workId'])
        first_seen=alarm['oldestFirstSeen']
        self.assertEqual(first_seen,alarm['sample'][0]['firstSeen'])
        broker.reason='no_general_reader_change'
        other=self.pump(broker,route=ROUTE_B,shift=1)
        self.assertNotEqual(other['workId'],outcome['workId'])
        self.assertIsNone(self.pump(broker,route=ROUTE_C,shift=2))
        self.assertEqual(len(broker.requests),2)
        self.assertEqual(state.status(self.db)['uncertainNativeAlarm'],alarm)
        # Independent current capture can withdraw this hold, not the immutable
        # no-code result; the alarm tracks current availability.
        with self.db:
            self.db.execute('UPDATE work SET available=0 WHERE id=?',(outcome['workId'],))
        self.assertFalse(state.status(self.db)['uncertainNativeAlarm']['active'])
        self.assertEqual(self.db.execute('SELECT state FROM work WHERE id=?',(outcome['workId'],)).fetchone()[0],'no_code')

    def test_baseline_change_reopens_missing_reader_without_reordering_targets(self):
        self.observe([self.hold(1)])
        empty = worker.CandidateRepo(self.bare,self.empty_baseline,self.gate,self.root)
        broker = FakeBroker()
        missed = self.pump(broker,repo=empty)
        self.assertEqual(missed['reason'],'reader_baseline_format_unavailable')
        self.assertIsNone(self.pump(broker,repo=empty,shift=1))
        result = self.pump(broker,shift=2)
        self.assertEqual((result['outcome'],result['reviewStatus']),('candidate','unreviewed'))
        self.assertEqual(state.candidate(self.db,result['workId']),result)
        candidate = result['changes']['candidate']
        self.assertEqual(run_git('--git-dir',str(self.bare),'rev-list','--parents','-n1',candidate),f'{candidate} {self.baseline}')
        self.assertEqual(run_git('--git-dir',str(self.bare),'show',candidate+':'+READER),'threshold = 3')
        self.assertEqual(run_git('--git-dir',str(self.bare),'show',candidate+':reference.json'),'{}')
        self.assertEqual(len(broker.requests),1)

    def test_transient_evidence_in_first_group_leaves_next_group_available(self):
        self.observe([self.hold(1),self.hold(2)])
        broker = FakeBroker('no_general_reader_change')
        with patch.object(broker,'propose',side_effect=worker.PreDispatchRefusal(
                'reader_engineering_source_feed_temporarily_unavailable')):
            blocked = self.pump(broker)
        self.assertEqual(blocked['outcome'],'deferred')
        other = self.pump(broker,shift=1)
        self.assertNotEqual(other['workId'],blocked['workId'])
        self.assertIsNone(self.pump(broker,shift=2))

    def test_deferral_does_not_authorize_a_second_key_after_retried_dispatch_is_lost(self):
        self.observe([self.hold(1)])
        broker = StopBeforeNative()
        with patch.object(broker,'propose',side_effect=worker.PreDispatchRefusal(
                'reader_engineering_source_feed_temporarily_unavailable')):
            deferred = self.pump(broker)
        due = deferred['retryAt']-self.now
        with self.assertRaises(worker.BrokerUnavailable):
            self.pump(broker,shift=due)
        result = self.pump(broker,route=ROUTE_B,shift=due+1)
        self.assertEqual(result['reason'],'native_attempt_unconfirmed')
        self.assertEqual(len(broker.requests),1)

    def test_structured_boundary_rejects_foreign_path_and_ambiguous_anchor(self):
        self.observe([self.hold(1)])
        offer = state.claim(self.db,self.ledger,'native',self.now,120)
        request = worker.make_request(self.gate,self.ledger,self.repo,self.scopes,offer,ROUTE_A)
        output = FakeBroker().propose(request)
        output['output']['edits'][0]['path'] = 'reference.json'
        with self.assertRaisesRegex(worker.WorkBlocked,'reader_native_receipt_invalid'):
            worker.confirmed_reply(output,request)
        legitimate = FakeBroker().propose(request)['output']
        request['readers'][0]['content'] *= 2
        with self.assertRaisesRegex(worker.WorkBlocked,'reader_edit_anchor_missing_or_ambiguous'):
            worker.exact_replacements(request,legitimate)
        self.assertEqual(run_git('--git-dir',str(self.bare),'for-each-ref','refs/heads/reader-engineering'),'')
