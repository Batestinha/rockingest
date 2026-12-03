import base64
import hashlib
import json
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

import httpx

from fetch_native_evidence import BATCH_SIZE, NATIVE_PATH, collect, fetch_native_evidence


def cut(index):
    return {'climb':f'climb-{index}','revision':str(UUID(int=index)),'png':'a'*64,'background':'b'*64}


def proof(publication):
    raw=b'synthetic transport fixture'
    return {**publication,'line':str(UUID(int=20)),'semanticLayer':str(UUID(int=21)),
            'operation':str(UUID(int=22)),'layerPixels':78,'recording':hashlib.sha256(raw).hexdigest(),
            'bytes':base64.b64encode(raw).decode(),'markup':{'image':{'sha256':publication['background']}}}


def reply(rows):
    return httpx.Response(200,json={'schemaVersion':1,'recordings':rows})


class CollectionClock:
    def __init__(self):
        self.started = time.monotonic()
        self.elapsed = 0
        self.waits = []

    def monotonic(self):
        return self.started + self.elapsed

    def time(self):
        return 1_767_225_600 + self.elapsed

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.elapsed += seconds


class NativeEvidenceTests(unittest.TestCase):
    def collect(self, cuts, handler, output):
        with httpx.Client(base_url='https://provider.test',follow_redirects=False,
                          transport=httpx.MockTransport(handler)) as client:
            collect(client,cuts,output,time.monotonic()+15)

    def test_exact_cuts_are_batched_and_persisted_in_requested_order(self):
        cuts=[cut(i) for i in range(1,BATCH_SIZE+2)]
        requests=[]

        def publisher(request):
            self.assertEqual((request.method,request.url.path),('POST',NATIVE_PATH))
            submitted=json.loads(request.content)['publications']
            requests.append(submitted)
            return reply([proof(publication) for publication in reversed(submitted)])

        with TemporaryDirectory() as work:
            output=Path(work)/'native-recordings.jsonl'
            self.collect(cuts,publisher,output)
            self.assertEqual([json.loads(line) for line in output.read_bytes().splitlines()],[proof(c) for c in cuts])
            self.assertEqual(list(Path(work).iterdir()),[output])
        self.assertEqual(requests,[cuts[:BATCH_SIZE],cuts[BATCH_SIZE:]])

    def test_busy_later_batch_retries_the_same_post_and_retains_the_first_batch(self):
        cuts=[cut(i) for i in range(1,BATCH_SIZE+2)]
        requests=[]
        clock=CollectionClock()

        def publisher(request):
            self.assertEqual((request.method,request.url.path),('POST',NATIVE_PATH))
            submitted=json.loads(request.content)['publications']
            requests.append(submitted)
            self.assertFalse(output.exists())
            if len(requests)==2:
                return httpx.Response(429,headers={'Retry-After':'0'})
            return reply(list(map(proof,submitted)))

        with TemporaryDirectory() as work, patch('fetch_native_evidence.time',clock):
            output=Path(work)/'native-recordings.jsonl'
            self.collect(cuts,publisher,output)
            self.assertEqual([json.loads(line) for line in output.read_bytes().splitlines()],[proof(c) for c in cuts])
            self.assertEqual(list(Path(work).iterdir()),[output])
        self.assertEqual(requests,[cuts[:BATCH_SIZE],cuts[BATCH_SIZE:],cuts[BATCH_SIZE:]])
        self.assertGreater(clock.waits[0],0)
        self.assertEqual(len(clock.waits),1)

    def test_initial_service_error_and_interrupted_body_retry_with_date_and_backoff(self):
        requests=[]
        publication=cut(1)
        clock=CollectionClock()

        class InterruptedBody(httpx.SyncByteStream):
            def __iter__(self):
                yield b'{"incomplete":'
                raise httpx.ReadError('connection reset during response')

        def publisher(request):
            requests.append(request.content)
            if len(requests)==1:
                return httpx.Response(503,headers={'Retry-After':'Thu, 01 Jan 2026 00:00:03 GMT'})
            if len(requests)==2:
                return httpx.Response(200,headers={'Content-Type':'application/json'},stream=InterruptedBody())
            return reply([proof(publication)])

        with TemporaryDirectory() as work, patch('fetch_native_evidence.time',clock):
            output=Path(work)/'recordings.jsonl'
            self.collect([publication],publisher,output)
            self.assertEqual(json.loads(output.read_text()),proof(publication))
        self.assertEqual(len(requests),3)
        self.assertEqual(len(set(requests)),1)
        self.assertEqual(clock.waits,[3,2])

    def test_exhausted_later_batch_leaves_no_export_or_staging_file(self):
        cuts=[cut(i) for i in range(1,BATCH_SIZE+2)]
        requests=[]
        clock=CollectionClock()

        def publisher(request):
            submitted=json.loads(request.content)['publications']
            requests.append(submitted)
            if len(submitted)==BATCH_SIZE:
                return reply(list(map(proof,submitted)))
            return httpx.Response(502,headers={'Retry-After':'invalid'})

        with TemporaryDirectory() as work, patch('fetch_native_evidence.time',clock):
            root=Path(work)
            with self.assertRaisesRegex(ValueError,'after 4 attempts.*HTTP 502'):
                self.collect(cuts,publisher,root/'recordings.jsonl')
            self.assertEqual(list(root.iterdir()),[])
        self.assertEqual(requests,[cuts[:BATCH_SIZE],*[cuts[BATCH_SIZE:]]*4])
        self.assertEqual(clock.waits,[1,2,4])

    def test_retry_after_above_limit_or_deadline_never_retries_early(self):
        cases=(('120',300,ValueError,'Retry-After.*60'),('9'*5000,300,ValueError,'Retry-After.*60'),
               ('8',3,TimeoutError,'observer deadline'))
        for header,deadline,error,reason in cases:
            with self.subTest(reason=reason),TemporaryDirectory() as work:
                root=Path(work)
                requests=[]
                clock=CollectionClock()

                def publisher(request):
                    requests.append(request.content)
                    return httpx.Response(429,headers={'Retry-After':header})

                with (patch('fetch_native_evidence.time',clock),
                      httpx.Client(base_url='https://provider.test',transport=httpx.MockTransport(publisher)) as client,
                      self.assertRaisesRegex(error,reason)):
                    collect(client,[cut(1)],root/'recordings.jsonl',clock.started+deadline)
                self.assertEqual(len(requests),1)
                self.assertEqual(clock.waits,[])
                self.assertEqual(list(root.iterdir()),[])

    def test_later_batch_uses_remaining_time_from_the_original_deadline(self):
        cuts=[cut(i) for i in range(1,BATCH_SIZE+2)]
        requests=[]
        clock=CollectionClock()

        def publisher(request):
            submitted=json.loads(request.content)['publications']
            requests.append(submitted)
            if len(submitted)==BATCH_SIZE:
                clock.elapsed+=14.5
                return reply(list(map(proof,submitted)))
            return httpx.Response(503)

        with TemporaryDirectory() as work, patch('fetch_native_evidence.time',clock):
            root=Path(work)
            with self.assertRaisesRegex(TimeoutError,'observer deadline'):
                self.collect(cuts,publisher,root/'recordings.jsonl')
            self.assertEqual(list(root.iterdir()),[])
        self.assertEqual(requests,[cuts[:BATCH_SIZE],cuts[BATCH_SIZE:]])
        self.assertEqual(clock.waits,[])

    def test_transport_timeout_retries_but_protocol_and_tls_failures_are_terminal(self):
        publication=cut(1)
        for failure,expected in ((httpx.ConnectTimeout('busy'),2),(httpx.RemoteProtocolError('bad HTTP'),1),
                                 (httpx.ConnectError('certificate rejected'),1)):
            if isinstance(failure,httpx.ConnectError):
                failure.__cause__=ssl.SSLCertVerificationError('bad certificate')
            with self.subTest(error=type(failure).__name__),TemporaryDirectory() as work:
                requests=[]
                clock=CollectionClock()

                def publisher(request):
                    requests.append(request.content)
                    if len(requests)==1:
                        raise failure
                    return reply([proof(publication)])

                with patch('fetch_native_evidence.time',clock):
                    output=Path(work)/'recordings.jsonl'
                    if expected==1:
                        with self.assertRaises(type(failure)):
                            self.collect([publication],publisher,output)
                    else:
                        self.collect([publication],publisher,output)
                    self.assertEqual(output.exists(),expected==2)
                self.assertEqual(len(requests),expected)
                self.assertEqual(clock.waits,[1] if expected==2 else [])

    def test_stale_foreign_missing_and_duplicate_cut_replies_are_atomic_failures(self):
        cuts=[cut(i) for i in range(1,3)]
        first,second=map(proof,cuts)
        for rows in ([first],[first,first],[{**first,'climb':'foreign'},second],
                     [{**first,'revision':str(UUID(int=222))},second],
                     [{**first,'png':'c'*64},second],[{**first,'background':'d'*64},second]):
            with self.subTest(rows=rows), TemporaryDirectory() as work:
                root=Path(work)
                with self.assertRaisesRegex(ValueError,'incomplete|unexpected or duplicate'):
                    self.collect(cuts,lambda _:reply(rows),root/'recordings.jsonl')
                self.assertEqual(list(root.iterdir()),[])

    def test_invalid_last_batch_leaves_no_partial_export(self):
        cuts=[cut(i) for i in range(1,BATCH_SIZE+2)]

        def publisher(request):
            submitted=json.loads(request.content)['publications']
            rows=list(map(proof,submitted))
            if len(rows)==1:
                rows[0]['recording']='f'*64
            return reply(rows)

        with TemporaryDirectory() as work:
            root=Path(work)
            with self.assertRaisesRegex(ValueError,'checksum mismatch'):
                self.collect(cuts,publisher,root/'recordings.jsonl')
            self.assertEqual(list(root.iterdir()),[])

    def test_rejects_an_empty_layer_wrong_markup_or_malformed_base64(self):
        publication=cut(1)
        for invalid in ({'layerPixels':0},{'layerPixels':True},{'markup':{'image':{'sha256':'f'*64}}},
                        {'line':'different line format'},{'bytes':'not valid base64'}):
            with self.subTest(invalid=invalid), TemporaryDirectory() as work:
                value={**proof(publication),**invalid}
                with self.assertRaisesRegex(ValueError,'unattributable|invalid native recording bytes'):
                    self.collect([publication],lambda _:reply([value]),Path(work)/'recordings.jsonl')

    def test_http_failure_redirect_and_oversized_reply_leave_no_export(self):
        cases=[(httpx.Response(status),f'HTTP {status}') for status in (401,403,404,409,501)]
        cases.extend(((httpx.Response(307,headers={'Location':'https://different.test/borrow'}),'HTTP 307'),
                      (reply([proof(cut(1))]),'byte limit')))
        for response,reason in cases:
            with self.subTest(reason=reason), TemporaryDirectory() as work, patch('fetch_native_evidence.MAX_RESPONSE',32):
                requests=[]

                def publisher(request):
                    requests.append(request.url.host)
                    return response

                with self.assertRaisesRegex(ValueError,reason):
                    self.collect([cut(1)],publisher,Path(work)/'recordings.jsonl')
                self.assertEqual(requests,['provider.test'])
                self.assertEqual(list(Path(work).iterdir()),[])

    def test_duplicate_requested_cuts_and_existing_export_are_rejected_before_fetch(self):
        with TemporaryDirectory() as work:
            output=Path(work)/'recordings.jsonl'
            output.write_bytes(b'prior evidence')
            def unexpected(_):
                self.fail('unexpected fetch')
            with self.assertRaisesRegex(ValueError,'repeats a climb revision'):
                self.collect([cut(1),{**cut(1),'png':'e'*64}],unexpected,output)
            with self.assertRaises(FileExistsError):
                self.collect([cut(1)],unexpected,output)
            self.assertEqual(output.read_bytes(),b'prior evidence')

    def test_gateway_prefix_uses_the_machine_token_and_configured_ca(self):
        publication=cut(1)
        client=httpx.Client
        requests=[]

        def publisher(request):
            requests.append((str(request.url),request.headers['authorization']))
            self.assertNotIn('cookie',request.headers)
            return reply([proof(publication)])

        def client_factory(**options):
            self.assertFalse(options['follow_redirects'])
            self.assertFalse(options['trust_env'])
            return client(transport=httpx.MockTransport(publisher),**options)

        with TemporaryDirectory() as work:
            root=Path(work)
            token,ca=root/'token',root/'ca.pem'
            token.write_text('fixture-machine-token\n')
            with (patch('fetch_native_evidence.ssl.create_default_context',return_value=True) as tls,
                  patch('fetch_native_evidence.httpx.Client',side_effect=client_factory)):
                fetch_native_evidence('https://provider.test:8443/api',token,ca,[publication],
                                      root/'recordings.jsonl',time.monotonic()+15)
            tls.assert_called_once_with(cafile=ca)
        self.assertEqual(requests,[('https://provider.test:8443/api'+NATIVE_PATH,'Bearer fixture-machine-token')])

    def test_registered_scorer_uses_the_same_recording_checks_for_online_and_retained_evidence(self):
        import score_registered_boulder_guide as scorer
        edition=str(UUID(int=31))
        publication=cut(1)
        photo={'checked':[{'climbId':publication['climb'],'firstHandPhotoChecks':[{
            'publication':{'revisionId':publication['revision'],'sha256':publication['png']},
            'assetSha256':{'CLEANED':publication['background']}}]}]}
        with TemporaryDirectory() as work:
            root=Path(work)
            arguments=['scorer','--version',edition,'--baseline','existing','--gold',str(root/'gold.json'),
                       '--map-controls',str(root/'maps.json'),'--output',str(root),'--resume-photo-audit','--record']
            for peer in ('owner','catalog','rockdev'):
                arguments.extend(['--'+peer,'https://'+peer+'.test','--'+peer+'-token',str(root/(peer+'.token')),
                                  '--'+peer+'-ca',str(root/(peer+'.ca'))])
            retained=root/'retained.jsonl'
            retained.touch()
            (root/'archive-receipt.json').write_text('{}')
            (root/'photos.json').write_text(json.dumps(photo))
            cases=[(['--fetch-native-evidence'],root/'native-recordings.jsonl',True),
                   (['--recordings',str(retained)],retained,False)]
            for flags,recordings,online in cases:
                with (self.subTest(online=online),patch('sys.argv',arguments+flags),
                      patch.object(scorer,'await_reader',return_value=({'source_id':'source','sha256':'a'*64},{},{})),
                      patch.object(scorer.blobs,'path',return_value=root/'guide.pdf'),
                      patch.object(scorer,'registered_reference',return_value={'sourceVersionId':edition}),
                      patch.object(scorer,'fetch_native_evidence',create=True) as fetch,
                      patch.object(scorer,'inspect_recordings',return_value={}) as inspect,
                      patch.object(scorer,'save'),
                      patch.object(scorer.subprocess,'run') as run):
                    run.return_value.returncode=0
                    self.assertEqual(scorer.main(),0)
                    self.assertEqual(inspect.call_args.args[-1],recordings)
                    self.assertEqual(run.call_args.args[0][-2:],['--record-version',edition])
                    if online:
                        self.assertEqual(fetch.call_args.args[3:5],([publication],recordings))
                    else:
                        fetch.assert_not_called()

    def test_record_rejects_an_unchanged_png_with_a_changed_owner_background(self):
        from record_publication_checks import record_views
        publication=cut(1)
        cid=publication['climb']
        head={'climb_id':cid,'revision_id':'owner-head'}
        source={'sourceId':'source','heads':[head]}
        media={'versionId':publication['revision'],'sha256':publication['png'],
               'publication':{'photoSha256':'f'*64,'expectedClimbIds':[cid],
                              'routes':[{'climbId':cid,'labelDrawn':True}]}}
        current={**source,'records':[{'record':{'media':[media]}}]}
        row={'climbId':cid,'publication':{'revisionId':publication['revision'],'sha256':publication['png']},
             'cleanedSha256':publication['background'],'passed':True}
        db=MagicMock()
        db.execute.return_value.fetchone.return_value={'edition':'current'}
        with (patch('rockingest_engine.db.connect') as connect,
              patch('rockingest_engine.climb_assembly.snapshot',return_value=current),
              patch('rockingest_engine.climb_assembly.reconcile_inventory'),
              patch('rockingest_engine.climb_requirements.finish') as record,
              self.assertRaisesRegex(ValueError,'Target drawing changed')):
            connect.return_value.__enter__.return_value=db
            record_views('version','reference',[row],source)
        record.assert_not_called()
