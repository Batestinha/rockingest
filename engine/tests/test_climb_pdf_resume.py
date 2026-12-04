import copy
import unittest
from uuid import uuid4

from rockingest_engine import climb_assembly, climb_pdf_resume


def uid():
    return str(uuid4())


def record_state(source, record, revision=None):
    fields = copy.deepcopy(record['fields'])
    return {'record':{'id':record['id'],'revision':revision or record.get('revision',1),**fields},
            'contributions':[{'key':f'rocksuite:{source}:{record["id"]}','revision':record.get('revision',1),
                              'withdrawn':False,'fields':copy.deepcopy(fields)}]}


def records(climb, source, parking, region, sector):
    def record(identifier, kind, **fields):
        return {'id':identifier,'fields':{'kind':kind,'name':kind,'stage':'DEVELOPMENT_ADVANCED',
                                          'parentId':None,'media':[],'sources':[],'establishment':[],'characteristics':[],**fields},'aliases':[],'evidenceIds':[],'replaces':[],
                'publicationDate':None}
    return [record(climb,'PROBLEM',climb={'omissions':[]}),record(parking,'PARKING',sectorIds=[sector],
            sources=[{'sourceId':source,'subjectId':uid()}],spatial={'point':[-9.4,38.69],'evidenceIds':[uid()]}),
            record(region,'REGION',sources=[{'sourceId':source,'subjectId':uid()}],generated=True)]


class NumberedPdfResumeProofTests(unittest.TestCase):
    def fixture(self):
        source,edition,climb,parking,region,sector,other = [uid() for _ in range(7)]
        previous = [{**item,'revision':1} for item in records(climb,source,parking,region,sector)]
        version = {'source_id':source,'id':edition,'sha256':'a'*64}
        sources = [{'sourceDocumentId':edition,'sha256':version['sha256']}]
        approvals = [{'requestId':uid()}]
        assessments = [uid()]
        payload = {'sourceId':source,'sourceDocumentId':edition,'sourceSha256':version['sha256'],
                   'climbId':climb,'operation':'UPSERT','revision':1,'revisionId':uid(),'idempotencyKey':uid(),
                   'sources':sources,'approvals':approvals,'assembly':{'assessmentIds':assessments},'records':previous}
        payload_sha = climb_assembly.wire_digest(payload)
        receipt = {key:payload[key] for key in ('idempotencyKey','climbId','revisionId','revision','operation')}
        receipt.update(payloadSha256=payload_sha,complete=False)
        state = [record_state(source,item) for item in previous]
        parking_owned = state[1]['contributions'][0]['fields']
        parking_owned['sectorIds'].append(other)
        parking_owned['sources'][0]['subjectId'] = uid()
        parking_owned['spatial']['evidenceIds'] = [uid()]
        state[1]['record']['sectorIds'].append(other)
        state[2]['record']['revision'] = 2
        head = {'climb_id':climb,'revision_id':payload['revisionId'],'revision':'1','operation':'UPSERT',
                'context_ids':[parking,region]}
        after = [climb_pdf_resume.record_content(copy.deepcopy(item)) for item in previous]
        after[1]['fields']['sectorIds'].append(other)
        after[2] = climb_assembly.context_reference(state[2]['record'])
        return dict(version=version, candidate={'id':climb,'records':after,'numberedPdfBasis':'basis','retireLegacyContext':[]},
                    owner={'sourceId':source,'records':state,'heads':[head]},head=head,
                    last={'id':payload['idempotencyKey'],'payload':payload,'receipt':receipt,'payload_sha256':payload_sha,
                          'numbered_pdf_basis':'basis'},approvals=approvals,sources=sources,assessments=assessments)

    def test_owner_has_the_exact_incomplete_receipt_and_sibling_context(self):
        case = self.fixture()
        self.assertTrue(climb_pdf_resume.already_committed(**case))
        # An unchanged publication receipt does not depend on generated completion status.
        case['last']['receipt']['complete'] = True
        self.assertTrue(climb_pdf_resume.already_committed(**case))

    def test_new_source_claims_changed_heads_and_changed_basis_keep_normal_delivery(self):
        changes = {
            'reader or evidence':lambda f:f['candidate'].update(numberedPdfBasis='new'),
            'unsupported legacy reader':lambda f:f['last'].update(numbered_pdf_basis=None),
            'edition':lambda f:f['version'].update(id=uid()),
            'original':lambda f:f['version'].update(sha256='b'*64),
            'climb edit':lambda f:f['candidate']['records'][0]['fields'].update(name='New name'),
            'climb omission':lambda f:f['candidate']['records'][0]['fields']['climb']['omissions'].append({'element':'name'}),
            'owner advanced':lambda f:f['head'].update(revision_id=uid()),
            'owner withdrawn':lambda f:f['head'].update(operation='WITHDRAW'),
            'missing head':lambda f:f.update(head=None),
            'missing record':lambda f:f['owner']['records'].pop(),
            'withdrawn supporting contribution':lambda f:f['owner']['records'][2]['contributions'][0].update(withdrawn=True),
            'new supporting record':lambda f:f['candidate']['records'].append({'id':uid()}),
            'released support':lambda f:f['candidate']['records'].pop(),
            'changed approval':lambda f:f.update(approvals=[{'requestId':uid()}]),
            'changed assessment':lambda f:f.update(assessments=[uid()]),
            'new parking link':lambda f:f['candidate']['records'][1]['fields']['sectorIds'].append(uid()),
            'parking link only from another source':lambda f:f['owner']['records'][1]['contributions'][0]['fields']['sectorIds'].pop(),
            'removed parking assertion':lambda f:f['candidate']['records'][1]['fields']['sectorIds'].pop(0),
            'new parking evidence':lambda f:f['candidate']['records'][1]['evidenceIds'].append(uid()),
            'new parking measurement':lambda f:f['candidate']['records'][1]['fields']['spatial'].update(point=[-9.42,38.7]),
            'different shared parking point':lambda f:f['owner']['records'][1]['record']['spatial'].update(point=[-9.42,38.7]),
            'older region reference':lambda f:f['candidate']['records'][2].update(referenceRevision=1),
            'new region claim':lambda f:f['candidate']['records'][2]['fields'].update(sources=[{'sourceId':uid()}]),
            'wrong receiver acknowledgement':lambda f:f['last']['receipt'].update(payloadSha256='f'*64),
        }
        for name,change in changes.items():
            with self.subTest(case=name):
                fixture = self.fixture()
                change(fixture)
                self.assertFalse(climb_pdf_resume.already_committed(**fixture))

    def test_legacy_timeout_basis_reuses_only_an_exact_content_and_evidence_proof(self):
        baseline=self.fixture()
        reader=climb_pdf_resume.LegacyTimeoutBasis('new reader job','superseded reader job')
        baseline['candidate'].update(evidenceRevisionIds=[uid()],mediaSha256='a'*64)
        current,previous=climb_pdf_resume.evidence_bases(reader,baseline['candidate'])
        baseline['candidate']['numberedPdfBasis']=current
        baseline['last']['numbered_pdf_basis']=previous
        self.assertTrue(climb_pdf_resume.already_committed(**baseline,previous_basis=previous))
        for change in (
                lambda case:case['candidate']['records'][0]['fields'].update(name='Updated climb'),
                lambda case:case['candidate']['evidenceRevisionIds'].append(uid()),
                lambda case:case['head'].update(revision_id=uid())):
            fixture=copy.deepcopy(baseline)
            change(fixture)
            current,matching_previous=climb_pdf_resume.evidence_bases(reader,fixture['candidate'])
            fixture['candidate']['numberedPdfBasis']=current
            self.assertFalse(climb_pdf_resume.already_committed(**fixture,previous_basis=matching_previous))


def uploaded_restart_case(case, fault='worker_exit'):
    """Use ordinary upload and scheduler with native delivery persistence and a fixture receiver."""
    from contextlib import ExitStack, nullcontext, redirect_stdout
    import hashlib
    from io import StringIO
    import json
    import os
    from pathlib import Path
    from subprocess import TimeoutExpired
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    from unittest.mock import patch

    import httpx

    import foreground_boulder_guide as guide
    import foreground_delivery as delivery
    from rockingest_engine import blobs, climb_approach_routing, climb_assets, climb_preparation, climb_processing
    from rockingest_engine import climb_proposals, climb_readiness, climb_retraction, pending_delivery, source_imports, source_pdf_reader
    from rockingest_engine import source_pdf_scan_resume
    from test_source_imports import single_page_pdf

    map_fault = fault in ('map_ocr_timeout','exhausted_map_ocr_timeout')
    worker_crash = fault=='worker_exit' or map_fault

    class WorkerExited(BaseException):
        pass

    boulder = 'Fixture boulder'
    climbs = sorted(uid() for _ in range(3))
    subjects = {climb:uid() for climb in climbs}
    parking,region,sector,other = [uid() for _ in range(4)]
    pin = {climb:str(number) for number,climb in enumerate(climbs,1)}
    observations = {'pages':1,'maps':[],'photos':[],'issues':[],'sharedRouteChecks':{'policy':guide.POLICY},
                    'problems':[{'variant':False,'variants':[],'rock':boulder,'number':pin[climb],'page':1,'panel':1,
                                 'sharedSections':[]} for climb in climbs]}
    fields = [{'subjectId':subjects[c],'rock':boulder,'number':pin[c],'field':'source_label'} for c in climbs]
    photos = [{'rock':boulder,'number':pin[c],'page':1,'panel':1} for c in climbs]
    owner = {'sourceId':None,'heads':[],'records':[],'imports':[]}
    original_records = {}
    receipts = {}
    events = []
    compile_process = climb_assembly.compiler
    timeout_triggered = False
    interrupted_key = None
    uncertain_lookups = 2 if fault in ('assembler_timeout','legacy_terminal') else 0

    def compile_fixture(command, data):
        nonlocal timeout_triggered
        if (not worker_crash and command=='validate' and data['climbId']==climbs[-1]
                and (not timeout_triggered or fault=='exhausted_timeout')):
            timeout_triggered = True
            if fault=='legacy_terminal':
                raise TimeoutExpired(['older compiler invocation'],90)
            return compile_process(command,data)
        if command=='validateGraph':
            return data['payload']
        if command!='assemble':
            return data
        # All three use a parking record and a region. The same reader can
        # later see both parking links and reference the already held region.
        live = {item['record']['id']:item['record'] for item in data['snapshot']['records']}
        result = []
        for climb in climbs:
            proposed = copy.deepcopy(original_records[climb])
            if region in live:
                proposed[1]['fields']['sectorIds'] = live[parking]['sectorIds'][:]
                proposed[2] = climb_assembly.context_reference(live[region])
            result.append({'id':climb,'subjectId':subjects[climb],'records':proposed,'errors':[],'missing':[],
                           'dependencies':[],'dependencySha256':'b'*64,'retireLegacyContext':[]})
        events.append(('assemble',len(data['snapshot']['heads'])))
        return result

    def acknowledge_at_receiver(payload, sha):
        identifier = payload['idempotencyKey']
        case.assertNotIn(identifier,receipts)
        receipt = {key:payload[key] for key in ('idempotencyKey','climbId','revisionId','revision','operation')}
        receipt.update(payloadSha256=sha,complete=False)
        receipts[identifier] = receipt
        climb = payload['climbId']
        head = {'climb_id':climb,'revision_id':payload['revisionId'],'revision':str(payload['revision']),
                'operation':payload['operation'],'context_ids':[item['id'] for item in payload['records'] if item['id']!=climb]}
        existing = {item['record']['id']:item for item in owner['records']}
        for item in payload['records']:
            if 'referenceRevision' not in item:
                state = record_state(owner['sourceId'],item)
                if item['id']==parking and len(owner['heads'])>=1:
                    state['record']['sectorIds'] = [sector,other]
                    state['contributions'][0]['fields']['sectorIds'] = [sector,other]
                existing[item['id']] = state
        owner['records'] = list(existing.values())
        owner['heads'] = [item for item in owner['heads'] if item['climb_id']!=climb]+[head]
        owner['imports'] = [{'id':item['climb_id'],'complete':False} for item in owner['heads']]
        events.append(('accepted',climb,identifier))
        return receipt

    def lookup_fixture(request):
        nonlocal uncertain_lookups
        identifier = request.url.path.split('/')[-2]
        events.append(('lookup',identifier))
        if identifier==interrupted_key and uncertain_lookups:
            uncertain_lookups -= 1
            return httpx.Response(503)
        receipt = receipts.get(identifier)
        return httpx.Response(200,json=receipt) if receipt else httpx.Response(404)

    def send_fixture(client, origin, headers, payload, sha):
        nonlocal interrupted_key
        receipt = acknowledge_at_receiver(payload,sha)
        if len(receipts)==2:
            interrupted_key = payload['idempotencyKey']
            if worker_crash:
                raise WorkerExited
        return httpx.Response(200,json=receipt)

    payload = single_page_pdf()
    sha = hashlib.sha256(payload).hexdigest()
    with case.web_intake(lambda request:httpx.Response(404)) as api, ExitStack() as stack:
        if fault=='legacy_terminal':
            from test_scoped_reader_updates import OLD,NEW,install,observed_scope,trusted_file

            stack.enter_context(patch.object(source_imports,'reader_revision',return_value=OLD))
        if fault in ('assembler_timeout','exhausted_timeout'):
            directory = stack.enter_context(TemporaryDirectory())
            sample = Path(directory)/'slow.mjs'
            sample.write_text('setTimeout(() => console.log("{}"), 5000);')
            stack.enter_context(patch.object(climb_assembly,'BUNDLE',sample))
            stack.enter_context(patch.object(climb_assembly,'ASSEMBLER_TIMEOUT_SECONDS',.25))
        with case.connect() as db:
            db.execute('''ALTER TABLE sources ADD COLUMN publication_date date;
                ALTER TABLE versions ADD COLUMN publication_date date;
                ALTER TABLE audit ADD COLUMN created_at timestamptz DEFAULT now();
                CREATE TABLE upload_sessions(id uuid PRIMARY KEY,request_id uuid UNIQUE,actor_id uuid,manifest jsonb,
                  manifest_sha256 text,committed_bytes bigint DEFAULT 0,state text DEFAULT 'active',source_id uuid,
                  updated_at timestamptz DEFAULT now());
                CREATE TABLE upload_chunks(upload_id uuid,offset_bytes bigint,sha256 text,size_bytes integer);
                CREATE TABLE climb_assemblies(id uuid PRIMARY KEY,version_id uuid,climb_id text,subject_id uuid,
                  dependency_sha256 text,candidate jsonb,state text);
                CREATE TABLE climb_outbox(id uuid PRIMARY KEY,assembly_id uuid,source_id uuid,version_id uuid,climb_id text,
                  revision bigint,payload jsonb,payload_sha256 text,receipt jsonb,state text DEFAULT 'pending',error_code text,
                  delivered_at timestamptz);
                CREATE TABLE climb_record_revisions(source_id uuid,record_id text,revision bigint,content_sha256 text,
                  accepted_revision bigint, PRIMARY KEY(source_id,record_id));
                CREATE TABLE climb_work(source_id uuid,climb_id text,assembly_id uuid,state text,last_progress_at timestamptz,updated_at timestamptz);''')
        stack.enter_context(patch.dict(os.environ,ROCKDB_APPROVED_DELIVERY_ORIGIN='https://owner.test'))
        for module in (guide,delivery,source_pdf_reader,source_pdf_scan_resume):
            stack.enter_context(patch.object(module,'connect',case.connect))
        for module,name,value in [
            (guide,'owner_deliveries_paused',False),(delivery,'owner_deliveries_paused',False),(delivery,'token','test-token'),
            (guide,'capture_source',{}),(guide,'read_source',observations),(guide,'register_inventory',None),
            (guide,'verify',(fields,{})),(guide,'read_ink',(photos,{})),(guide,'prepare_context',{'maps':[{'rocks':[boulder]}]}),
            (guide,'prepare_assets',{}),(guide,'table_cells',([],[],[])),(climb_assets,'photos',([],[])),
            (climb_readiness,'settled_subjects',list(subjects.values())),(climb_assembly,'approved_rows',[]),
            (climb_assembly,'processing_holds',[]),(climb_assembly,'reference_book_region',None),
            (climb_processing,'only_work',False),(climb_processing,'reflect_failed_work',None),
            (climb_preparation,'prepare',None),(climb_approach_routing,'pin_physical_revisions',None),
            (pending_delivery,'apply',None),(climb_assembly,'verify_before_post',None),
            (climb_assets,'acknowledge_maps',None),(climb_retraction,'is_retraction',False),
            (climb_proposals,'review_held',False),(climb_assembly,'processing_gate',True),
            (climb_assembly,'inventory_current',True),(climb_assembly,'bound_rows',[]),
            (climb_assembly,'reconcile_inventory',None),
        ]:
            stack.enter_context(patch.object(module,name,return_value=value))
        if map_fault:
            import numbered_guide_map
            from foreground_context import read_map
            from test_pdf_map_ocr_timeout import controllable_tesseract, map_fixture

            work=Path(stack.enter_context(TemporaryDirectory()))
            sleeping=controllable_tesseract(work)
            rgb,map_bytes=map_fixture()

            def optical_context(*_):
                seconds=.25 if sleeping.exists() else getattr(numbered_guide_map,'ROW_OCR_SECONDS',7)
                with patch.object(numbered_guide_map,'ROW_OCR_SECONDS',seconds,create=True):
                    measured=read_map(rgb,{},page=2,map_bytes=map_bytes)
                case.assertEqual(measured['controls'][0]['printed'],['38°34\'17.1"N','9°11\'29.2"W'])
                events.append(('map_read',len(owner['heads'])))
                return {'maps':[{**measured,'rocks':[boulder]}]}  # The fixture already supplies the boulder's approved position.

            stack.enter_context(patch.dict(os.environ,PATH=str(work)+os.pathsep+os.environ.get('PATH','')))
            stack.enter_context(patch.object(guide,'prepare_context',side_effect=optical_context))
        stack.enter_context(patch.object(climb_assembly,'compiler',side_effect=compile_fixture))
        stack.enter_context(patch.object(climb_assembly,'snapshot',side_effect=lambda source:copy.deepcopy(owner)))
        stack.enter_context(patch.object(climb_assembly,'send_contribution',side_effect=send_fixture))
        stack.enter_context(patch.object(delivery,'producer_seals',side_effect=nullcontext))
        # Patch only the delivery module's client alias so the upload API remains real.
        client = httpx.Client(transport=httpx.MockTransport(lookup_fixture))
        stack.enter_context(client)
        fixture_http = SimpleNamespace(Client=lambda **_:nullcontext(client),HTTPError=httpx.HTTPError,
            TransportError=httpx.TransportError,HTTPStatusError=httpx.HTTPStatusError,ConnectError=httpx.ConnectError)
        stack.enter_context(patch.object(delivery,'httpx',fixture_http))
        stack.enter_context(redirect_stdout(StringIO()))
        stack.enter_context(patch.object(guide,'publication_outcome',side_effect=lambda *args: (
            copy.deepcopy(owner),{'after':len(owner['heads']),'awaitingVerification':len(owner['heads'])})))
        manifest = {'fileName':'Resume guide.pdf','mediaType':'application/pdf','sizeBytes':len(payload),
                    'chunkSizeBytes':8388608,'chunkSha256s':[sha],'expectedSha256':sha}
        upload = api.post('/uploads',json={'requestId':uid(),'manifest':manifest}).json()['uploadId']
        case.assertEqual(api.put(f'/uploads/{upload}/chunks/0',content=payload,headers={'x-upload-sha256':sha}).status_code,200)
        completed = api.post(f'/uploads/{upload}/complete')
        case.assertEqual(completed.status_code,200,completed.text)
        owner['sourceId'] = completed.json()['capture']['id']
        shared = records(climbs[0],owner['sourceId'],parking,region,sector)[1:]
        for climb in climbs:
            own = records(climb,owner['sourceId'],parking,region,sector)[0]
            original_records[climb] = [own,*shared]
        with case.connect() as db:
            for table,ddl in [('agent_attempts','id uuid,unit_id uuid'),('provider_spend_entries','attempt_id uuid,settled_microusd bigint')]:
                db.execute(f'CREATE TABLE {table}({ddl})')
        case.assertTrue(source_imports.once())
        def job():
            with case.connect() as db:
                return db.execute("""SELECT id,version_id,state,attempts,due_at,outcome,basis FROM source_import_runs
                    WHERE input->>'step'='numbered_pdf' AND state<>'superseded'""").fetchone()

        def allow_due():
            with case.connect() as db:
                db.execute("UPDATE source_import_runs SET due_at=now() WHERE id=%s",(job()['id'],))

        def expire_wait():
            case.assertFalse(source_imports.once(), 'reader ran before its backoff')
            allow_due()

        # Keep the actual assembly and delivery code. Only disable planning queries for this fixture.
        with patch.object(guide,'verified_assemblies',side_effect=lambda args,current,checked,obs,media,report,*r,**kw:
                guide.assemble(args.source_id,args.version_id,current,checked,obs,media,report['context'],
                               only_climbs=kw.get('only_climbs'),reader_basis=args.reader_basis)):
            if worker_crash:
                with case.assertRaises(WorkerExited):
                    source_imports.once()
                with case.connect() as db:
                    rows = db.execute('SELECT state FROM climb_outbox ORDER BY climb_id').fetchall()
                case.assertEqual([row['state'] for row in rows],['delivered','pending','pending'])
                case.assertEqual(job()['state'],'running')
                boundary = len(events)
                interrupted_job=job()
                if map_fault:
                    sleeping.touch()
                case.assertTrue(source_imports.once())
                if map_fault:
                    for attempt in range(2,source_imports.MAX_ATTEMPTS+1):
                        attempted_job=job()
                        exhausted=attempt==source_imports.MAX_ATTEMPTS
                        case.assertEqual(attempted_job['id'],interrupted_job['id'])
                        case.assertEqual(attempted_job['attempts'],attempt)
                        case.assertEqual(attempted_job['state'],'blocked' if exhausted else 'waiting')
                        outcome=attempted_job['outcome']
                        error=outcome['errors']
                        case.assertEqual((error['type'],error['phase'],error['code']),
                                         ('TimeoutExpired','verify guide context','guide_map_ocr_timeout'))
                        case.assertEqual(error['optical']['operation'],'read_map_coordinate')
                        case.assertEqual(error['optical']['pageSegmentationMode'],7)
                        case.assertEqual(error['optical']['region'],{'x':169,'y':125,'width':125,'height':16})
                        case.assertEqual(error['mapImage'],{'page':2,'nativePixels':[720,450],
                                                           'imageSha256':hashlib.sha256(map_bytes).hexdigest()})
                        report=json.loads(blobs.read(outcome['artifacts']['run.json']))
                        case.assertEqual(report['error'],error)
                        case.assertEqual(report['originalSha256'],sha)
                        case.assertEqual(outcome['firstFailure']['reason'],'worker_exited')
                        case.assertEqual(outcome['latestFailure']['optical'],error['optical'])
                        case.assertEqual([event[1] for event in events if event[0]=='accepted'],climbs[:2])
                        if exhausted:
                            case.assertEqual((attempted_job['state'],attempted_job['due_at']),('blocked',None))
                            case.assertEqual(outcome['retryOn'],'source_or_reader_change')
                            case.assertTrue(outcome['retryBudgetExhausted'])
                            case.assertFalse(source_imports.once())
                            break
                        case.assertEqual(outcome['retryOn'],'service_recovery')
                        expire_wait()
                        if fault=='map_ocr_timeout':
                            sleeping.unlink()
                            case.assertTrue(source_imports.once())
                            case.assertEqual(job()['id'],interrupted_job['id'])
                            break
                        case.assertTrue(source_imports.once())
                    with case.connect() as db:
                        decisions=db.execute("""SELECT details FROM audit WHERE resource_id=%s AND
                            action='source_import.guide_map_ocr_timeout' ORDER BY created_at""",(interrupted_job['id'],)).fetchall()
                        edition_rows=db.execute("SELECT id,sha256 FROM versions WHERE source_id=%s",(owner['sourceId'],)).fetchall()
                    case.assertEqual(len(edition_rows),1)
                    edition,=edition_rows
                    case.assertEqual(edition['sha256'],sha)
                    case.assertTrue(all(entry['details']['versionId']==str(edition['id']) for entry in decisions))
                    if fault=='exhausted_map_ocr_timeout':
                        case.assertEqual([entry['details']['state'] for entry in decisions],['waiting','waiting','blocked'])
                        return
                    case.assertEqual([entry['details']['state'] for entry in decisions],['waiting'])
                    case.assertEqual(events[boundary:boundary+2],[('lookup',interrupted_key),('map_read',2)])
            else:
                case.assertTrue(source_imports.once())
                original_job=job()
                first=original_job['outcome']
                run_artifact=json.loads(blobs.read(first['artifacts']['run.json']))
                case.assertEqual(run_artifact['error']['type'],'TimeoutExpired')
                case.assertEqual(run_artifact['error']['phase'],'deliver sealed climbs and reconcile receipts')
                if fault=='legacy_terminal':
                    case.assertEqual(original_job['state'],'blocked')
                    case.assertIsNone(original_job['due_at'])
                    case.assertEqual(first['retryOn'],'source_reader_or_publication_change')
                    case.assertFalse(source_imports.once())
                    stack.enter_context(patch.object(source_imports,'reader_revision',return_value=NEW))
                    with case.connect() as db:
                        scope=observed_scope(db,owner['sourceId'],original_job['version_id'],sha,'numbered PDF',
                                             original_job['id'],format_name='numbered_pdf')
                    path=stack.enter_context(TemporaryDirectory(prefix='legacy-reader-approval-'))
                    stack.enter_context(install(path,trusted_file(scope)))
                    with case.connect() as db:
                        approved=source_imports.admit_reader_update(db)
                        case.assertEqual(source_imports.admit_reader_update(db),approved)
                        case.assertEqual(len(approved),1)
                        case.assertIn('jobId',approved[0])
                    case.assertNotEqual(job()['basis'],original_job['basis'])
                    with case.connect() as db:
                        saved=db.execute("SELECT state,attempts,outcome FROM source_import_runs WHERE id=%s",
                                         (original_job['id'],)).fetchone()
                    case.assertEqual(saved,{'state':'superseded','attempts':1,'outcome':first})
                else:
                    case.assertEqual((original_job['state'],original_job['attempts']),('waiting',1))
                    case.assertEqual(first['retryOn'],'service_recovery')
                    case.assertEqual(first['reason'],'climb_assembler_timeout')
                    case.assertEqual(run_artifact['error']['operation'],'validate')
                    case.assertEqual(first['firstFailure']['runArtifactSha256'],first['artifacts']['run.json'])
                    expire_wait()
                if fault=='exhausted_timeout':
                    for attempt in range(2,source_imports.MAX_ATTEMPTS+1):
                        case.assertTrue(source_imports.once())
                        case.assertEqual(job()['attempts'],attempt)
                        if attempt<source_imports.MAX_ATTEMPTS:
                            case.assertEqual(job()['state'],'waiting')
                            expire_wait()
                    terminal=job()
                    case.assertEqual((terminal['state'],terminal['due_at']),('blocked',None))
                    case.assertTrue(terminal['outcome']['retryBudgetExhausted'])
                    case.assertEqual(terminal['outcome']['retryOn'],'source_or_reader_change')
                    case.assertEqual(terminal['outcome']['latestFailure']['operation'],'validate')
                    case.assertFalse(source_imports.once())
                    case.assertEqual([event[1] for event in events if event[0]=='accepted'],climbs[:2])
                    with case.connect() as db:
                        decisions=db.execute("""SELECT details FROM audit WHERE action='source_import.assembler_timeout'
                            ORDER BY created_at""").fetchall()
                    case.assertEqual([e['details']['state'] for e in decisions],['waiting']*3+['blocked'])
                    return

                before_lookup=len(events)
                case.assertTrue(source_imports.once())
                waiting=job()
                case.assertEqual(events[before_lookup:],[('lookup',interrupted_key)])
                case.assertEqual(waiting['state'],'waiting')
                case.assertEqual(waiting['outcome']['reason'],'climb_receipt_lookup_pending')
                case.assertNotEqual(waiting['outcome']['latestFailure']['reason'],'climb_assembler_timeout')
                expire_wait()
                boundary=len(events)
                case.assertTrue(source_imports.once())

        if fault=='assembler_timeout':
            with case.connect() as db:
                record,=db.execute("""SELECT details FROM audit WHERE action='source_import.assembler_timeout'
                                      AND resource_id=%s""",(original_job['id'],)).fetchall()
            case.assertEqual(record['details']['operation'],'validate')
            case.assertEqual(record['details']['retryOn'],'service_recovery')
            case.assertEqual(record['details']['runArtifactSha256'],first['artifacts']['run.json'])
        case.assertEqual(events[boundary],('lookup',interrupted_key))
        case.assertEqual(events[boundary+(2 if map_fault else 1)],('assemble',2))
        case.assertEqual([event[1] for event in events if event[0]=='accepted'],climbs)
        with case.connect() as db:
            final = db.execute("SELECT climb_id,state,revision,receipt,payload FROM climb_outbox WHERE state='delivered' ORDER BY climb_id").fetchall()
            case.assertEqual([(row['climb_id'],row['state'],row['revision']) for row in final],
                             [(climb,'delivered',1) for climb in climbs])
            case.assertEqual(final[1]['receipt']['idempotencyKey'],interrupted_key)
            case.assertEqual(final[1]['receipt']['payloadSha256'],receipts[interrupted_key]['payloadSha256'])
            case.assertEqual(job()['state'],'completed')
            recorded = db.execute('SELECT details FROM audit WHERE action=%s',(climb_assembly.UNCHANGED,)).fetchall()
            case.assertEqual({row['details']['climbId'] for row in recorded},set(climbs[:2]))
