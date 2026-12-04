"""Scoped marked description admission and its ordinary envelope fence."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

from fastapi import HTTPException
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from rockingest_engine import api, blobs, guide_capture_accounting, guide_proposal_semantics, pending_delivery
from rockingest_engine import guide_literal_offer as wire, guide_marked_delivery as marked
from rockingest_engine import guide_marked_publication as publication
from rockingest_engine.db import digest


def uid(n):
    return str(UUID(int=n))


RAW=('Boulder X′\r\n1. Crossing - 6a+\r\n  Start on the ledge and exit with\r\n'
     '  crimps. EXPO!\r\n2. Clear - 5a\r\nStand on the left.\r\n3. Walk - 4\r\n').encode()
KEY=b'a'*32
TOKEN='marked-write-qualification-only-aaaa'


def offer(raw=RAW,quote=None):
    lines,_=guide_proposal_semantics.native_pdf_lines(raw)
    selected=next(r for r in guide_proposal_semantics.pdf_fields(lines) if r['field']=='pdfDescription')
    loc={k:selected[k] for k in ('line','entryLine','endLine','byteSpan')}
    quote=quote if quote is not None else raw[slice(*loc['byteSpan'])].decode()
    item='d'*64
    accounting=guide_capture_accounting.disposition({'key':item},wire.FIELD,'coverage_hold',wire.HOLD,
                                                   **loc,subject=selected['subject'])
    return {'contract':wire.CONTRACT,'sourceId':uid(1),'editionId':uid(2),'editionSha256':'b'*64,
            'inventoryId':uid(3),'section':wire.SECTION,'field':wire.FIELD,'holdCode':wire.HOLD,'place':"X'",
            'number':'1','page':4,'location':{**loc,'captureItemKey':item,'accountingKey':accounting['key']},
            'pageSha256':sha256(raw).hexdigest(),'evidenceId':'f'*64,'jobKey':'e'*64,'quote':quote,
            'native':{'attemptId':uid(4),'canaryId':uid(5),'startedAt':int(time()),'provider':'anthropic',
                      'access':'api','route':'e'*64,'model':'test-model','nativeResponseSha256':'c'*64}}


class LiteralTests(unittest.TestCase):
    def test_prose_punctuation_keeps_whole_description(self):
        body=offer()
        self.assertEqual(marked.literal(RAW,body,'d'*64),'Start on the ledge and exit with crimps. EXPO!')
        with self.assertRaisesRegex(HTTPException,'guide_marked_literal_mismatch'):
            marked.literal(RAW,{**body,'quote':'Start on the ledge and exit with'},'d'*64)

    def test_unbounded_or_ambiguous_source_and_wrong_span_fail(self):
        for raw in (RAW.split(b'2. Clear')[0],RAW+b"Boulder X'\r\n1. Same - 6a+\r\nAgain\r\n2. Other - 6a"):
            with self.subTest(raw=raw), self.assertRaisesRegex(HTTPException,'guide_marked_description_extent_unverified'):
                marked.literal(raw,offer(raw),'d'*64)
        with self.assertRaisesRegex(HTTPException,'guide_marked_byte_span_changed'):
            marked.literal(RAW,offer(),'c'*64)

    def test_producer_reopens_native_page_in_frozen_original(self):
        import pypdfium2
        from test_lettered_boulder_pdf import small_pdf

        with TemporaryDirectory(prefix='guide-marked-original-') as name,patch.dict(os.environ,ENGINE_EVIDENCE_DIR=name):
            text_rows=[(30,740-i*20,line) for i,line in enumerate(RAW.decode().replace('′',"'").splitlines())]
            original_sha=blobs.put(small_pdf([text_rows]))
            with pypdfium2.PdfDocument(str(blobs.path(original_sha))) as pdf:
                page=pdf[0]
                text=page.get_textpage()
                raw=text.get_text_range().encode()
                text.close()
                page.close()
            row={'sha256':original_sha,'original_blob':original_sha}
            witness={'page':1,'pageSha256':sha256(raw).hexdigest()}
            self.assertEqual(marked.original(row,witness),blobs.path(original_sha))
            with self.assertRaisesRegex(HTTPException,'guide_marked_original_native_text_changed'):
                marked.original(row,{**witness,'pageSha256':'b'*64})
            with self.assertRaisesRegex(HTTPException,'guide_marked_original_digest_mismatch'):
                marked.original({**row,'sha256':'e'*64},witness)

    def test_broker_covers_native_attempt_and_exact_quote_with_signature(self):
        data=offer()
        case={k:data[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','holdCode','field','place','number','page')}
        case.update(kind='held',sourceLocation=data['location'])
        test = {'status':'literal_supported','key':data['jobKey'],'provider':data['native'],
                'output':{'decision':'propose','value':data['quote']},
                'checks':{'citations':[{'check':'semantic_literal_bound','subject':'matched','quote':data['quote'],
                'representation':'page-text','readSha256':data['pageSha256'],'sourceSha256':data['pageSha256'],
                'evidenceId':data['evidenceId'],'itemKey':data['location']['captureItemKey'],'byteSpan':data['location']['byteSpan']}]}}
        with patch.dict(os.environ,{'GUIDE_MARKED_BROKER_SIGNING_KEY_FILE':'key'}),patch.object(wire,'key_file',return_value=KEY):
            signed=wire.from_receipt(case,test)
            self.assertEqual(wire.unwrap(signed,KEY),(data,digest(data)))
            for change in ({'provider':None},{'checks':{}},{'status':'partial_requires_independent_review'}):
                self.assertIsNone(wire.from_receipt(case,{**test,**change}))
        signed['offer']['quote']='another value'
        with self.assertRaisesRegex(ValueError,'guide_marked_signature_invalid'):
            wire.unwrap(signed,KEY)

    def test_post_credential_scope_and_signature_are_separate(self):
        item=offer()
        signed=wire.signed(KEY,item)
        with TemporaryDirectory(prefix='guide-marked-test-') as name:
            path=Path(name)
            key=path/'key'
            key.write_text(KEY.hex())
            config=path/'grant'
            config.write_text(json.dumps({'token':TOKEN,'signingKeyFile':str(key),'editions':[
                {**{k:item[k] for k in ('sourceId','editionId')},'originalSha256':item['editionSha256']}],
                'routes':[{k:item['native'][k] for k in ('provider','model','route')}]}))
            env={'ENGINE_GUIDE_MARKED_GRANT_FILE':str(config),'ROCKINGEST_DETERMINISTIC_IMPORTS':'qualification'}
            expected={'offerKey':digest(item),'state':'queued','jobId':uid(16),'reason':None}
            with patch.dict(os.environ,env),patch.object(marked,'admit',return_value=expected) as admit:
                client=TestClient(api.app)
                self.assertEqual(client.post(wire.PATH,json=signed,headers={'x-guide-observer-token':TOKEN}).status_code,403)
                self.assertEqual(client.post(wire.PATH,json=signed,headers={'x-engine-token':TOKEN}).status_code,403)
                self.assertEqual(client.get(wire.PATH,headers={wire.TOKEN:TOKEN}).status_code,403)
                self.assertEqual(client.post(wire.PATH,json={'offer':item,'signature':'0'*64},
                                             headers={wire.TOKEN:TOKEN}).status_code,400)
                disallowed=deepcopy(item)
                disallowed['native']['route']='different'
                self.assertEqual(client.post(wire.PATH,json=wire.signed(KEY,disallowed),
                                             headers={wire.TOKEN:TOKEN}).status_code,403)
                self.assertFalse(admit.called)
                response=client.post(wire.PATH,json=signed,headers={wire.TOKEN:TOKEN})
                self.assertEqual(response.status_code,202)
                self.assertEqual(response.json(),expected)
                self.assertEqual(admit.call_args.args[:2],(item,digest(item)))
            with patch.dict(os.environ,{**env,'ENGINE_GUIDE_MARKED_GRANT_FILE':''}):
                self.assertEqual(TestClient(api.app).post(wire.PATH,json=signed,
                                                         headers={wire.TOKEN:TOKEN}).status_code,503)

    def test_expired_exact_replay_returns_durable_job_receipt_first(self):
        item=offer()
        item['native']['startedAt']=0
        key=digest(item)
        receipt={'deliveryId':uid(22),'payloadSha256':'a'*64,'revisionId':uid(23),'factRevisionId':uid(24)}
        job={'state':'completed','outcome':{'reason':'guide_marked_owner_acknowledged',**receipt}}
        answer={'offerKey':key,'state':'queued','reason':None,'jobId':uid(19)}
        cfg=(TOKEN,KEY,{(item['sourceId'],item['editionId'],item['editionSha256'])},set(),set())
        @contextmanager
        def db():
            yield SimpleNamespace(execute=lambda *_:SimpleNamespace(fetchone=lambda:job))
        with patch.object(marked,'connect',db),patch.object(marked,'existing',return_value={'input':{'response':answer}}), (
                patch.object(marked,'active',side_effect=AssertionError('replay may not enter write lane'))):
            self.assertEqual(marked.admit(item,key,cfg),{**answer,'jobState':'completed',
                'jobReason':'guide_marked_owner_acknowledged','receipt':receipt,'replay':True})

    def test_scoped_replay_exposes_safe_assembly_codes_and_producer_due(self):
        key='1'*64
        job={'state':'blocked','due_at':datetime.fromtimestamp(180,timezone.utc),
             'outcome':{'reason':'guide_marked_ordinary_assembly_held','retryBudgetExhausted':True,
                        'ordinaryErrors':['pending_work:line','awaiting_unverified_marking','https://invalid.test/private'],
                        'artifactPath':'/local/private/run.json','apiKey':'secret-not-for-observer'}}
        db=SimpleNamespace(execute=lambda *_:SimpleNamespace(fetchone=lambda:job))
        prior={'input':{'response':{'offerKey':key,'state':'queued','reason':None,'jobId':uid(18)}}}
        replay=marked.replay(db,prior)
        self.assertEqual(replay,{'offerKey':key,'state':'queued','reason':None,'jobId':uid(18),'jobState':'blocked',
                                'jobReason':'guide_marked_ordinary_assembly_held','jobDueAt':180,'receipt':{},'replay':True,
                                'ordinaryErrors':['pending_work:line','awaiting_unverified_marking'],
                                'additionalOrdinaryErrors':1,'retryBudgetExhausted':True})


class MarkTests(unittest.TestCase):
    def test_pending_owner_receipt_and_effective_projection_are_distinct(self):
        source,climb,head,assembly,fact=(uid(i) for i in range(90,95))
        target={'climbId':climb}
        value='Start at the ledge.'
        mark={'field':'description','reason':'DOUBTFUL','note':wire.NOTE}
        record={'id':climb,'revision':4,'fields':{'description':value},'evidenceIds':[fact],'unverified':[mark]}
        payload={'sourceId':source,'revisionId':head,'revision':2,'records':[record],
                 'assembly':{'id':assembly,'humanReview':'REQUIRED'}}
        claim={'key':f'rocksuite:{source}:{climb}','revision':4,'withdrawn':False,
               'fields':record['fields'],'claimIds':[fact],'unverified':[{**mark,'since':'2026-12-04T15:00:00Z'}]}
        holder={'record':{'id':climb,'description':''},'contributions':[],
                'pendingUpdate':{'requestId':assembly,'contribution':claim}}
        snapshot={'sourceId':source,'records':[holder],
                  'heads':[{'climb_id':climb,'revision':'2','revision_id':head,'operation':'UPSERT'}]}
        self.assertEqual(publication.outcome(snapshot,target,value,payload),
                         dict(state='pending_human_review',effectiveDescription='empty',
                              currentOwnerRevisionId=head,pendingRequestId=assembly))
        self.assertEqual(marked.owner_description(snapshot,target,value),
                         ('blocked','guide_marked_owner_description_pending'))
        different=deepcopy(snapshot)
        different['records'][0]['pendingUpdate']['contribution']['claimIds']=[uid(99)]
        self.assertEqual(publication.outcome(different,target,value,payload)['state'],'unconfirmed')
        holder.pop('pendingUpdate')
        holder['contributions']=[claim]
        holder['record']={'id':climb,'description':value,'verification':{
            'unverified':[{**mark,'sourceIds':[source]}]}}
        self.assertEqual(publication.outcome(snapshot,target,value,payload)['state'],'displayed_marked')
        holder['record'].pop('verification')
        self.assertEqual(publication.outcome(snapshot,target,value,payload)['state'],'displayed_unmarked')
        snapshot['heads'][0]['revision_id']=uid(99)
        self.assertEqual(publication.outcome(snapshot,target,value,payload)['state'],'replaced')

    def test_lost_reply_uses_only_exact_pending_receipt_lookup(self):
        import foreground_delivery

        source,climb,head,fact=(uid(i) for i in range(90,94))
        row={'id':uid(94),'source_id':source}
        target={'climbId':climb}
        result=('completed',{'reason':'guide_marked_owner_acknowledged','revisionId':head})
        own={'heads':[{'climb_id':climb,'revision_id':head,'operation':'UPSERT'}]}
        other={'heads':[{'climb_id':climb,'revision_id':uid(97),'operation':'UPSERT'}]}
        @contextmanager
        def db():
            yield None
        with (patch.object(marked,'connect',db),patch.object(marked,'pending_delivery',return_value={'revisionId':head}),
              patch.object(marked,'recorded',side_effect=[None,None,result]),
              patch.object(foreground_delivery,'deliver') as read):
            self.assertIsNone(marked.recover_pending(row,target,fact,{},owner=other))
            read.assert_not_called()
            self.assertEqual(marked.recover_pending(row,target,fact,{},owner=own),result)
            read.assert_called_once_with(row['id'],climb_id=climb,receipt_heads={climb:head})

    def test_pending_candidate_must_bind_the_exact_offer_fact_and_mark(self):
        source,climb,head,evidence,delivery=(uid(i) for i in range(90,95))
        value='Start at the ledge.'
        record={'id':climb,'fields':{'kind':'PROBLEM','description':value},'evidenceIds':[evidence],
                'unverified':[{'field':'description','reason':'DOUBTFUL','note':wire.NOTE}]}
        payload={'idempotencyKey':delivery,'revisionId':head,'records':[record],
                 'assembly':{'id':uid(95),'humanReview':'REQUIRED'}}

        def db_for(body):
            result={'id':delivery,'payload':body,'payload_sha256':digest(body)}
            return SimpleNamespace(execute=lambda sql,args:SimpleNamespace(
                fetchone=lambda:{'delivery_revision_id':evidence,'value':value},fetchall=lambda:[result]))
        row={'source_id':source,'id':uid(96)}
        target={'climbId':climb}
        self.assertEqual(marked.pending_delivery(db_for(payload),row,target,uid(97)),payload)
        changed={**payload,'records':[{**record,'evidenceIds':[uid(99)]}]}
        self.assertIsNone(marked.pending_delivery(db_for(changed),row,target,uid(97)))
        self.assertIsNone(marked.pending_delivery(db_for({**payload,'assembly':{'id':uid(95)}}),row,target,uid(97)))

    def test_owner_projection_same_description_is_unchanged_only_when_unmarked(self):
        source,climb=uid(90),uid(91)
        target={'climbId':climb}
        record={'id':climb,'description':'Start with the ledge.'}
        shown={'field':'description','reason':'DOUBTFUL','sourceIds':[source],'since':'2026-12-04T15:00:00Z'}
        owner={'sourceId':source,'records':[{'record':{**record,'verification':{'unverified':[shown]}}}]}
        self.assertEqual(marked.owner_description(owner,target,record['description']),
                         ('blocked','guide_marked_owner_description_unverified'))
        owner['records'][0]['record']['verification']['unverified']=[{**shown,'field':'grade'}]
        self.assertEqual(marked.owner_description(owner,target,record['description']),
                         ('unchanged','guide_marked_owner_already_has_value'))
        self.assertEqual(marked.owner_description(owner,target,'Different.'),
                         ('blocked','guide_marked_owner_description_present'))

    def test_exact_receipt_replays_but_only_its_current_owner_mark_authorizes_continuation(self):
        source,climb,head,delivery_id,fact,revision=(uid(i) for i in range(90,96))
        target={'climbId':climb}
        row={'source_id':source,'id':uid(96)}
        value='Start with the ledge.'
        envelope_mark={'field':'description','reason':'DOUBTFUL','note':wire.NOTE}
        record={'id':climb,'revision':4,'fields':{'kind':'PROBLEM','description':value},
                'evidenceIds':[revision],'unverified':[envelope_mark]}
        payload={'revisionId':head,'climbId':climb,'assembly':{'humanReview':'REQUIRED'},'records':[record]}
        delivery={'id':delivery_id,'payload':payload,'payload_sha256':'5'*64,
                  'receipt':{'idempotencyKey':delivery_id,'payloadSha256':'5'*64,'revisionId':head,'climbId':climb}}
        claim={'key':f'rocksuite:{source}:{climb}','revision':4,'fields':record['fields'],
               'withdrawn':False,'unverified':[envelope_mark]}
        shown={**envelope_mark,'sourceIds':[source],'since':'2026-12-04T15:00:00Z'}
        owner={'sourceId':source,'heads':[{'climb_id':climb,'operation':'UPSERT','revision_id':head}],
               'records':[{'record':{'id':climb,'description':value,'verification':{'unverified':[shown]}},
                           'contributions':[claim]}]}

        def execute(sql,params):
            if 'FROM facts' in sql:
                return SimpleNamespace(fetchone=lambda:{'delivery_revision_id':revision,'value':value})
            selected=[delivery] if params[3] in (None,head) else []
            return SimpleNamespace(fetchall=lambda:selected)
        db=SimpleNamespace(execute=execute)
        self.assertEqual(marked.accepted(db,row,target,fact,owner=owner)['deliveryId'],delivery_id)
        foreign=deepcopy(owner)
        foreign['records'][0]['record']['verification']['unverified'][0]['sourceIds']=[uid(99)]
        changed=deepcopy(owner)
        changed['heads'][0]['revision_id']=uid(98)
        superseded=deepcopy(owner)
        superseded['records'][0]['contributions'][0]['revision']+=1
        for later in (foreign,changed,superseded):
            self.assertIsNone(marked.accepted(db,row,target,fact,owner=later))
            self.assertEqual(marked.accepted(db,row,target,fact)['deliveryId'],delivery_id)

    def test_cited_exact_value_is_marked_but_unmarkable_cannot_leave(self):
        payload={'field':'description','value':'Arête.','uncertain':True,'operation':'upsert',
                 'sourceSubjectId':uid(1),'revisionId':uid(2),'verificationNote':wire.NOTE,
                 'derivation':{'recipe':wire.RECIPE+'/normal-wire-v1'}}
        root={'id':uid(4),'fields':{'kind':'PROBLEM','description':'Arête.'},'evidenceIds':[uid(2)]}
        make=lambda record: {'id':uid(4),'subjectId':uid(1),'errors':[],'records':[deepcopy(record)]}
        db=SimpleNamespace(execute=lambda *_:SimpleNamespace(fetchone=lambda:{'automatic':True}))
        version={'id':uid(3)}
        with patch.object(marked.operation_modes,'approves_doubts',return_value=True):
            candidate=make(root)
            pending_delivery.apply(db,version,candidate,[{'payload':payload}])
            self.assertEqual(candidate['humanReview'],'REQUIRED')
            self.assertTrue(pending_delivery.exact_mark(candidate['records'],uid(4),uid(2),'Arête.'))
            for changed in ({'evidenceIds':[]},{'fields':{'kind':'PROBLEM','description':'Arête. Plus more.'}},
                            {'fields':{'kind':'BOULDER','description':'Arête.'}}):
                held=make({**root,**changed})
                pending_delivery.apply(db,version,held,[{'payload':payload}])
                self.assertEqual(held['errors'],['awaiting_unverified_marking'])
                self.assertNotIn('humanReview',held)
        with patch.object(marked.operation_modes,'approves_doubts',return_value=False):
            held=make(root)
            pending_delivery.apply(db,version,held,[{'payload':payload}])
            self.assertEqual(held['errors'],['awaiting_unverified_marking'])


@unittest.skipUnless(os.environ.get('ROCKINGEST_MARKED_PENDING_SNAPSHOT_DIR'),'requires the retained private receiver snapshot')
class RetainedOwnerPublication(unittest.TestCase):
    def test_exact_owner_pending_update_does_not_make_description_effective(self):
        source=Path(os.environ['ROCKINGEST_MARKED_PENDING_SNAPSHOT_DIR'])
        observation=json.loads((source/'marked-after-first.json').read_bytes())
        readback=json.loads((source/'receiver-app-views.json').read_bytes())
        [state]=observation['ownerStates']
        pending=state['pendingUpdate']
        claim=pending['contribution']
        climb=observation['target']['climbId']
        receipt=readback['ownerDeliveries'][-1]['receipt']
        self.assertEqual((receipt['climbId'],receipt['revisionId']),
                         (climb,observation['ownerHeads'][climb]))
        value=observation['sidecarOffers'][0]['value']
        # Reconstruct only fields used to bind the owner projection from its
        # immutable request ID, contribution and independently read receipt.
        payload={'sourceId':observation['source'],'revisionId':receipt['revisionId'],'revision':receipt['revision'],
                 'assembly':{'id':pending['requestId'],'humanReview':'REQUIRED'},
                 'records':[{'id':climb,'revision':claim['revision'],'evidenceIds':claim['claimIds']}]}
        owner={'sourceId':observation['source'],'records':[state],
               'heads':[{'climb_id':climb,'revision_id':receipt['revisionId'],'revision':receipt['revision'],'operation':'UPSERT'}]}
        result=publication.outcome(owner,{'climbId':climb},value,payload)
        self.assertEqual((result['state'],result['effectiveDescription']),('pending_human_review','empty'))


@unittest.skipUnless(os.environ.get('ROCKINGEST_MARKED_TEST_DSN'),'requires an empty private PostgreSQL database')
class MarkedWorkerTests(unittest.TestCase):
    def test_scoped_intake_worker_and_normal_approval_preserve_technical_hold(self):
        from contextlib import closing

        import pypdfium2
        import foreground_boulder_guide
        import foreground_verified_text
        from test_lettered_boulder_pdf import small_pdf
        from rockingest_engine import climb_assembly, db, fact_revisions, guide_observer, review, source_appearances, source_imports
        from rockingest_engine import guide_marked_reconciliation as reconciliation, system_submitter
        from rockingest_engine.guide_capture_coverage import RECIPE

        source,version,subject,climb,actor,page_id,capture_id=(uid(i) for i in range(71,78))
        with TemporaryDirectory(prefix='guide-marked-worker-') as name,patch.dict(os.environ,{
                'ENGINE_DATABASE_URL':os.environ['ROCKINGEST_MARKED_TEST_DSN'],'ENGINE_DATABASE_POOL':'off',
                'PGOPTIONS':'-c rockingest.qualification=foreground','ROCKINGEST_DETERMINISTIC_IMPORTS':'qualification',
                'ENGINE_EVIDENCE_DIR':name,'ENGINE_GUIDE_MARKED_GRANT_FILE':'private-test-grant'}),(
                patch.object(source_imports,'reader_revision',return_value='fixture-reader')):
            with db.connect() as conn:
                self.assertIsNone(conn.execute("SELECT to_regclass('engine_schema') initial").fetchone()['initial'])
            db.migrate()
            text_rows=[(30,740-i*20,line) for i,line in enumerate(RAW.decode().replace('′',"'").splitlines())]
            source_sha=blobs.put(small_pdf([text_rows]))
            with pypdfium2.PdfDocument(str(blobs.path(source_sha))) as pdf:
                with closing(pdf[0]) as leaf,closing(leaf.get_textpage()) as layer:
                    text=layer.get_text_range()
            text_sha=blobs.put(text.encode())
            with db.connect() as conn:
                conn.execute("INSERT INTO sources(id,identity,kind,display_name,actor_id) VALUES(%s,'fixture','file','Fixture',%s)",
                             (source,actor))
                conn.execute("""INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type,capture_closed)
                    VALUES(%s,%s,1,%s,%s,'application/pdf',true)""",(version,source,source_sha,source_sha))
                conn.execute("""INSERT INTO settings(id,configuration,operation_mode,paused,proposal_review)
                    VALUES(1,'{}','automatic',false,false) ON CONFLICT(id) DO UPDATE SET operation_mode='automatic',paused=false""")
                conn.execute("INSERT INTO units(id,version_id,kind,input_key,input,receipt) VALUES(%s,%s,'pdf_capture','leaf','{}',%s)",
                             (capture_id,version,Jsonb({'textSha256':text_sha})))
                conn.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256)
                    VALUES(%s,%s,%s,1,'Fixture',%s,%s,%s)""",(page_id,version,capture_id,text,text_sha,text_sha))
                conn.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation) VALUES
                    ('rock',%s,'boulder','Rock','X''',NULL,'[]','{}'),('climb',%s,'problem','Crossing','1','rock','[]','{}')""",
                    (version,version))
                conn.execute("INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)",(subject,source))
                conn.execute("INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES('climb',%s)",(subject,))
                source_appearances.inventory(conn,version,wire.SECTION,[{'place':"X'",'number':'1','name':'Crossing','source':{'page':1},
                    'subjectId':subject,'climbId':climb,'appearances':[]}],[],basis='fixture',stage=3)
                inventory=str(conn.execute('SELECT inventory_id FROM source_import_sections').fetchone()['inventory_id'])
                base=source_imports.submit(conn,version,'numbered_pdf')
                conn.execute("UPDATE source_import_runs SET state='blocked',due_at=NULL WHERE id=%s",(base,))

            item=offer(text.encode())
            locator={'page':1,'pageId':page_id,'expectedTextSha256':text_sha}
            page_key=digest([version,RECIPE,locator])
            loc={k:item['location'][k] for k in ('line','entryLine','endLine','byteSpan')}
            parsed,_=guide_proposal_semantics.native_pdf_lines(text.encode())
            printed=next(r['subject'] for r in guide_proposal_semantics.pdf_fields(parsed) if r['field']==wire.FIELD)
            accounting=guide_capture_accounting.disposition({'key':page_key},wire.FIELD,'coverage_hold',wire.HOLD,
                                                           **loc,subject=printed)
            item.update(sourceId=source,editionId=version,inventoryId=inventory,editionSha256=source_sha,page=1,
                        evidenceId=digest([page_key,{'kind':'page-text',**locator,'quote':None,'region':None}]),
                        location={**loc,'captureItemKey':page_key,'accountingKey':accounting['key']})
            routes={tuple(item['native'][k] for k in ('provider','model','route'))}
            cfg=(TOKEN,KEY,set(),routes,{actor})
            empty_owner={'records':[],'heads':[]}
            with self.assertRaisesRegex(HTTPException,'guide_marked_scope_denied'):
                marked.admit(item,digest(item),(TOKEN,KEY,set(),routes,{uid(66)}))
            different={**item,'quote':'Start on the ledge'}
            with self.assertRaisesRegex(HTTPException,'guide_marked_literal_mismatch'):
                marked.admit(different,digest(different),cfg)
            job=marked.admit(item,digest(item),cfg)
            self.assertEqual(job['state'],'queued')
            self.assertTrue(marked.admit(item,digest(item),cfg)['replay'])

            def normal(args):
                self.assertEqual(args.deliver_climb,climb)
                with db.connect() as conn:
                    fact=conn.execute('SELECT * FROM facts').fetchone()
                    self.assertTrue(fact['uncertain'])
                    exact=fact_revisions.exact_revision(conn,fact)
                    delivery=conn.execute('SELECT * FROM deliveries').fetchone()
                    review.proof(conn,{'idempotencyKey':str(delivery['id']),'payloadSha256':delivery['payload_sha256'],
                                       'authorizationId':uid(81)})
                    root={'id':climb,'fields':{'kind':'PROBLEM','description':fact['value']},
                          'evidenceIds':[str(exact['id'])]}
                    candidate={'id':climb,'subjectId':subject,'records':[root],'errors':[]}
                    pending_delivery.apply(conn,{'id':version},candidate,[{'payload':exact['payload']}])
                    self.assertEqual(candidate['humanReview'],'REQUIRED')
                    self.assertTrue(pending_delivery.exact_mark([root],climb,str(exact['id']),fact['value']))
                return {'assembly':{'assemblyErrors':{'pending_work:line':1}}}
            with (patch.object(marked,'grant',return_value=cfg),patch.object(climb_assembly,'snapshot',return_value=empty_owner),
                  patch.object(foreground_boulder_guide,'run',side_effect=normal) as invoke,
                  patch.object(system_submitter,'principal',return_value=uid(80)),
                  patch.object(system_submitter,'authorize',return_value=uid(81))):
                self.assertTrue(source_imports.once())
                self.assertFalse(source_imports.once())
                self.assertEqual(invoke.call_count,1)
            replay=marked.admit(item,digest(item),cfg)
            self.assertEqual((replay['jobState'],replay['jobReason']),('blocked','guide_marked_ordinary_assembly_held'))
            with db.connect() as conn:
                self.assertEqual(conn.execute('SELECT count(*) AS n FROM facts').fetchone()['n'],1)
                self.assertEqual(conn.execute('SELECT count(*) AS n FROM decisions').fetchone()['n'],1)
                self.assertEqual(conn.execute('SELECT count(*) AS n FROM climb_outbox').fetchone()['n'],0)
                version_row=conn.execute('SELECT * FROM versions WHERE id=%s',(version,)).fetchone()
                placed=conn.execute('SELECT * FROM facts').fetchone()
                # Exercise the actual native writer and approval path with a
                # competing, cited output from a deterministic reader.
                for tag,value in [('competing','Stand on the left.'),('agreeing',placed['value'])]:
                    unit=db.foreground_unit(conn,version,'foreground_text_check',tag,{'policy':foreground_verified_text.RECIPE})
                    candidate={**placed,'id':db.stable_id(version,tag),'value':value,'fact_sha256':digest(value),
                               'citation':{**placed['citation'],'sourceText':value}}
                    foreground_verified_text.persist(conn,version_row,unit,candidate,subject)
            def reapprove(_):
                summary=foreground_verified_text.approve(version_row,{})
                return 'blocked',{'reason':'test_ordinary_reader_fixture','eligible':summary['autoEligible']}
            with (patch.object(system_submitter,'principal',return_value=uid(80)),
                  patch.object(system_submitter,'authorize',return_value=uid(81))):
                reports=[]
                for attempt in (1,2):
                    with db.connect() as conn:
                        later=source_imports.submit(conn,version,'numbered_pdf',fixturePass=attempt)
                    self.assertTrue(source_imports.once(reapprove))
                    with db.connect() as conn:
                        outcome=conn.execute('SELECT outcome FROM source_import_runs WHERE id=%s',(later,)).fetchone()['outcome']
                        self.assertEqual((outcome['eligible'],outcome['markedReadingReviewHolds']),(0,1))
                        report=reconciliation.decorate(conn,source_appearances.report(conn,source,version))
                        [hold]=report['entries'][0]['reviewHolds']
                        self.assertEqual((hold['code'],hold['markedRevisionId'],hold['field']),
                                         (reconciliation.KIND,str(placed['delivery_revision_id']),'description'))
                        self.assertNotEqual(hold['markedEvidence']['evidenceSha256'],hold['readerEvidence']['evidenceSha256'])
                        self.assertEqual(conn.execute('SELECT count(*) AS n FROM decisions').fetchone()['n'],1)
                        [selected]=climb_assembly.approved_rows(conn,version,[subject])
                        root={'id':climb,'fields':{'kind':'PROBLEM','description':placed['value']},
                              'evidenceIds':[str(placed['delivery_revision_id'])]}
                        candidate={'id':climb,'subjectId':subject,'records':[root],'errors':[]}
                        pending_delivery.apply(conn,version_row,candidate,[selected])
                        self.assertEqual(candidate['errors'],[reconciliation.KIND])
                        projected,_=guide_observer.entry_item(report['entries'][0],[version,wire.SECTION])
                        self.assertEqual(projected['holds'][0]['detail']['engineeringItemId'],hold['engineeringItemId'])
                        reports.append(hold)
                self.assertEqual(reports[0],reports[1])
                progress=api.import_progress(UUID(source),documentId=UUID(version))
                self.assertGreaterEqual(progress['entries'][0]['reviewHolds'][0]['ageSeconds'],0)
                with db.connect() as conn:
                    self.assertEqual(conn.execute("SELECT count(*) AS n FROM audit WHERE action='guide_marked.review_requested'")
                                     .fetchone()['n'],1)
                    conn.execute('UPDATE facts SET superseded=true WHERE value=%s',(Jsonb('Stand on the left.'),))
                # Removing the competing projection leaves one independent
                # agreement. It goes through the normal system revision chain.
                self.assertEqual(foreground_verified_text.approve(version_row,{})['autoEligible'],1)
            with db.connect() as conn:
                report=reconciliation.decorate(conn,source_appearances.report(conn,source,version))
                self.assertNotIn('reviewHolds',report['entries'][0])
                self.assertIsNotNone(conn.execute('SELECT input FROM units WHERE id=%s',(reports[0]['engineeringItemId'],)).fetchone())
                approved=climb_assembly.approved_rows(conn,version,[subject])
                [description]=[r['payload'] for r in approved if r['payload']['field']=='description']
                self.assertEqual((description['value'],description['uncertain'],description['previousRevisionId']),
                                 (placed['value'],False,str(placed['delivery_revision_id'])))
