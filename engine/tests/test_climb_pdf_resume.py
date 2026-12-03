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


def uploaded_restart_case(case):
    """Use ordinary upload and scheduler with native delivery persistence and a fixture receiver."""
    from contextlib import ExitStack, nullcontext, redirect_stdout
    import hashlib
    from io import StringIO
    import os
    from types import SimpleNamespace
    from unittest.mock import patch

    import httpx

    import foreground_boulder_guide as guide
    import foreground_delivery as delivery
    from rockingest_engine import climb_approach_routing, climb_assets, climb_preparation, climb_processing
    from rockingest_engine import climb_proposals, climb_readiness, climb_retraction, pending_delivery, source_imports, source_pdf_reader
    from test_source_imports import single_page_pdf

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

    def compile_fixture(command, data):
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
        identifier = request.url.path.split('/')[-2]
        events.append(('lookup',identifier))
        receipt = receipts.get(identifier)
        return httpx.Response(200,json=receipt) if receipt else httpx.Response(404)

    def send_fixture(client, origin, headers, payload, sha):
        receipt = acknowledge_at_receiver(payload,sha)
        if len(receipts)==2:
            raise WorkerExited
        return httpx.Response(200,json=receipt)

    payload = single_page_pdf()
    sha = hashlib.sha256(payload).hexdigest()
    with case.web_intake(lambda request:httpx.Response(404)) as api, ExitStack() as stack:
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
        for module in (guide,delivery,source_pdf_reader):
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
        # Keep the actual assembly and delivery code. Only disable planning queries for this fixture.
        with patch.object(guide,'verified_assemblies',side_effect=lambda args,current,checked,obs,media,report,*r,**kw:
                guide.assemble(args.source_id,args.version_id,current,checked,obs,media,report['context'],
                               only_climbs=kw.get('only_climbs'),reader_basis=args.reader_basis)):
            try:
                source_imports.once()
            except WorkerExited:
                pass
            else:
                with case.connect() as db:
                    job = db.execute("SELECT outcome FROM source_import_runs WHERE input->>'step'='numbered_pdf'").fetchone()
                case.fail(f'fixture exited without the intended lost acknowledgement: {job} {events}')
            with case.connect() as db:
                rows = db.execute('SELECT climb_id,state,payload FROM climb_outbox ORDER BY climb_id').fetchall()
                case.assertEqual([row['state'] for row in rows],['delivered','pending','pending'])
                interrupted_key = rows[1]['payload']['idempotencyKey']
                case.assertEqual(db.execute("SELECT state FROM source_import_runs WHERE input->>'step'='numbered_pdf'").fetchone()['state'],'running')
            boundary = len(events)
            case.assertTrue(source_imports.once())
        case.assertEqual(events[boundary],('lookup',interrupted_key))
        case.assertEqual(events[boundary+1],('assemble',2))
        case.assertEqual([event[1] for event in events if event[0]=='accepted'],climbs)
        with case.connect() as db:
            final = db.execute("SELECT climb_id,state,revision,receipt,payload FROM climb_outbox WHERE state='delivered' ORDER BY climb_id").fetchall()
            case.assertEqual([(row['climb_id'],row['state'],row['revision']) for row in final],
                             [(climb,'delivered',1) for climb in climbs])
            case.assertEqual(final[1]['receipt']['idempotencyKey'],interrupted_key)
            case.assertEqual(final[1]['receipt']['payloadSha256'],receipts[interrupted_key]['payloadSha256'])
            case.assertEqual(db.execute("SELECT state FROM source_import_runs WHERE input->>'step'='numbered_pdf'").fetchone()['state'],'completed')
            recorded = db.execute('SELECT details FROM audit WHERE action=%s',(climb_assembly.UNCHANGED,)).fetchall()
            case.assertEqual({row['details']['climbId'] for row in recorded},set(climbs[:2]))
