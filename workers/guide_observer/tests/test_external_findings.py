"""Separate synthetic protocol controls; no provider, current production DB or owner."""
import json
from contextlib import contextmanager,closing
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import UUID

from rockingest_guide_observer import external_finding as ext, engineering as state
from rockingest_guide_observer.__main__ import database

S='10000000-0000-0000-0000-000000000001'
E='20000000-0000-0000-0000-000000000002'
O='3'*64
KEY=b'a'*32
KEYS={'independent':KEY}
NOW=int(time.time())

class ExternalFindingsTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=self.root/'store';self.store.mkdir(mode=0o700)
        self.a={'contract':ext.AUTHORITY,'sourceId':S,'editionId':E,'originalSha256':O,'sourceInventoryId':None,
            'section':None,'format':'numbered_pdf','sourceSnapshotSha256':'4'*64,'kind':'current_edition'}
        body=b'observed owner discrepancy with two independently checked receipts'
        self.hash=ext.blob_digest(body);self.bodies={self.hash:body}
        self.diagnostic={'projection':{'observed':{'receiptCount':2,'printedNumber':'1'}},'logs':[]}
        self.record={'contract':ext.RECORD,'reporterId':'independent','reportType':'current_verified','sourceAuthoritySha256':ext.digest(self.a),
            'observedAt':NOW-500,'code':'external_duplicate_receipts','row':None,'view':None,'diagnosticSha256':ext.digest(self.diagnostic),
            'evidence':[{'bytesSha256':self.hash,'sourceSha256':O,'byteSize':len(body),'mime':'text/plain','role':'public_diagnostic'}]}
    def tearDown(self):self.temp.cleanup()
    def register(self,record=None,authority=None,signature=None,bodies=None,projection=None,verify=None):
        v=record or self.record;a=authority or self.a
        return ext.register(self.store,v,signature or ext.sign(KEY,v),a,bodies or self.bodies,projection or self.diagnostic,
            trusted_keys=KEYS,verify_source=verify or (lambda seen:seen==self.a))
    def test_registration_idempotence_and_scope_negatives(self):
        marker=self.register();self.assertFalse(marker['unchanged'])
        retry=self.register(record={**self.record,'observedAt':NOW});self.assertEqual(retry,{'findingId':marker['findingId'],'firstSeen':NOW-500,'unchanged':True})
        with self.assertRaisesRegex(ext.Invalid,'signature_invalid'):self.register(signature='0'*64)
        with self.assertRaisesRegex(ext.Invalid,'source_authority_refused'):self.register(verify=lambda _:False)
        with self.assertRaisesRegex(ext.Invalid,'evidence_changed'):self.register(bodies={self.hash:b'mutated'})
        with self.assertRaisesRegex(ext.Invalid,'private_field'):self.register(projection={'projection':{'capability':'not a real token'},'logs':[]})
        with self.assertRaisesRegex(ext.Invalid,'record_invalid'):self.register(authority={**self.a,'originalSha256':'5'*64})
        self.assertEqual(len(ext.listed(self.store,S,E,KEYS)),1)
    def test_observer_ordinary_queue_restart_and_withdrawal(self):
        self.register()
        value=ext.offer(self.record,self.a,lambda ticket:ext.sign(KEY,ticket));o=value['observation']
        with self.assertRaisesRegex(ext.Invalid,'offer_scope'):
            ext.validate_offer(value,S,E,'7'*64)
        crossed=json.loads(json.dumps(value));crossed['refs'][0]['snapshot']='6'*64
        with self.assertRaisesRegex(ext.Invalid,'offer_ref'):ext.validate_offer(crossed,S,E,O)
        class Feed:
            last_request=None
            def __init__(self,items):self.items=items
            def page(self,*args):
                return {'items':self.items,'snapshot':ext.digest([x['observation']['externalFinding'] for x in self.items]),'total':len(self.items),'nextOffset':None}
        with closing(database(self.root/'observer.sqlite')) as ledger:
            with ledger:
                ledger.execute('INSERT INTO observed_editions VALUES(?,?,?,?)',(S,E,O,'application/pdf'))
                ledger.execute('INSERT INTO discovery(key,source,edition,status) VALUES(?,?,?,?)',(S+'/'+E,S,E,'active'))
            self.assertEqual(ext.poll(ledger,Feed([value]),NOW,30),'external_findings_observed')
            # Repeated unchanged scan does not rewrite original evidence/age.
            before=tuple(ledger.execute('SELECT * FROM external_findings').fetchone())
            self.assertEqual(ext.poll(ledger,Feed([value]),NOW+31,30),'external_findings_observed')
            self.assertEqual(tuple(ledger.execute('SELECT * FROM external_findings').fetchone()),before)
            with closing(state.writable(self.root/'work.sqlite')) as work:
                self.assertEqual(state.intake(work,ledger,NOW,10),1)
                self.assertEqual(state.intake(work,ledger,NOW+1,10),0)
                claim=state.claim(work,ledger,'native-engineer',NOW,60)
                self.assertEqual(claim['observation'],o);self.assertEqual(claim['ageSeconds'],500)
            with closing(state.writable(self.root/'work.sqlite')) as work:
                self.assertEqual(state.claim(work,ledger,'native-engineer',NOW+1,60),claim)
                self.assertEqual(ext.poll(ledger,Feed([]),NOW+62,30),'external_findings_observed')
                self.assertIsNone(state.current(ledger,o['holdKey']))
                self.assertEqual(state.intake(work,ledger,NOW+62,10),1)
                self.assertEqual(work.execute('SELECT first_seen,available FROM work').fetchone()[:],(NOW-500,0))
                self.assertEqual(ledger.execute('SELECT count(*) FROM external_findings').fetchone()[0],1)
    def test_stock_expanded_consumer_admits_only_independently_registered_external_scope(self):
        from test_engineering_consumer import ConsumerTests,worker,wire
        fixture=ConsumerTests('test_one_legacy_invalid_response_migration_and_immutable_lineage')
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        repo=worker.CandidateRepo(fixture.bare,fixture.baseline,fixture.gate,self.root,access_profile=wire.EXTENDED_PROFILE)
        self.a['format']='website';self.record['sourceAuthoritySha256']=ext.digest(self.a)
        self.register();value=ext.offer(self.record,self.a,lambda ticket:ext.sign(KEY,ticket))
        class Feed:
            last_request=None
            def page(self,*_):
                return {'items':[value],'snapshot':ext.digest([value['observation']['externalFinding']]),'total':1,'nextOffset':None}
        with closing(database(self.root/'observer.sqlite')) as ledger,closing(state.writable(self.root/'work.sqlite')) as work:
            with ledger:
                ledger.execute('INSERT INTO observed_editions VALUES(?,?,?,?)',(S,E,O,'application/zip'))
                ledger.execute('INSERT INTO discovery(key,source,edition,status) VALUES(?,?,?,?)',(S+'/'+E,S,E,'active'))
            ext.poll(ledger,Feed(),NOW,30);state.intake(work,ledger,NOW,10)
            offer=state.claim(work,ledger,'engineering',NOW,60)
            args=(fixture.gate,ledger,repo)
            with self.assertRaisesRegex(worker.WorkBlocked,'independent_scope_unavailable'):
                worker.make_request(*args,{},offer,route_epoch='1'*64,policy_sha256='2'*64)
            scopes={(S,E,O,None,'website'):'independent-external-scope'}
            request=worker.make_request(*args,scopes,offer,route_epoch='1'*64,policy_sha256='2'*64)
            self.assertEqual(request['externalFinding'],value['observation']['externalFinding'])
            self.assertIsNone(request['holds'][0]['inventoryId']);self.assertIsNone(request['holds'][0]['section'])
            self.assertEqual(len(request['holds']),1);self.assertEqual(request['refs'],value['refs'])
            self.assertEqual(wire.parse_request(fixture.gate,request),request)

    def test_signed_resolution_not_a_model_decision(self):
        result=self.register();marker=ext.marker_for(self.record,self.a)
        body=b'independently verified resolution evidence'
        proof={'contract':ext.RESOLUTION,'findingId':result['findingId'],'snapshot':marker['snapshot'],'reporterId':'independent','resolvedAt':NOW,'proofSha256':ext.blob_digest(body)}
        sig=ext.sign(KEY,proof)
        with self.assertRaisesRegex(ext.Invalid,'proof_changed'):
            ext.resolve(self.store,proof,sig,trusted_keys=KEYS,proof_bytes=body,verify_proof=lambda _:False)
        self.assertTrue(ext.resolve(self.store,proof,sig,trusted_keys=KEYS,proof_bytes=body,verify_proof=lambda h:h==ext.blob_digest(body)))
        self.assertFalse(ext.resolve(self.store,proof,sig,trusted_keys=KEYS,proof_bytes=body,verify_proof=lambda _:True))
        self.assertEqual(ext.listed(self.store,S,E,KEYS),[])
        self.assertIsNone(ext.selected(self.store,S,E,result['findingId'],KEYS))

class ExternalFindingHttpTest(ExternalFindingsTest):
    def test_actual_scoped_router_and_source_mismatch(self):
        from fastapi import FastAPI,HTTPException
        from fastapi.responses import JSONResponse
        from fastapi.testclient import TestClient
        from rockingest_engine import guide_external_findings as api,guide_observer as observer
        peer_token='x'*48
        scope={'signingKey':b'b'*32,'editions':((S,E),),'sources':(),'originals':(),'intakeActors':()}
        row={'id':UUID(E),'source_id':UUID(S),'current':True,'sha256':O,'original_blob':O,
             'capture_closed':True,'media_type':'application/pdf','retired_at':None,'actor_id':UUID(S),'parent_id':None,
             'inventoried':False,'archived_pdf':True}
        @contextmanager
        def reading():yield None
        keyfile=self.root/'keys.json'
        keyfile.write_text(json.dumps({'independent':KEY.hex()}));keyfile.chmod(0o600)
        app=FastAPI();app.include_router(api.router)
        @app.middleware('http')
        async def boundary(request,call_next):return await observer.boundary(request,call_next)
        @app.exception_handler(HTTPException)
        async def error(request,exc):return JSONResponse({'error':exc.detail},exc.status_code)
        with patch.dict(os.environ,{'GUIDE_EXTERNAL_FINDINGS_ROOT':str(self.store),'GUIDE_EXTERNAL_FINDINGS_KEYS_FILE':str(keyfile)}),              patch.object(observer,'grants',return_value=(peer_token.encode(),scope)),              patch.object(observer,'reading',reading),patch.object(observer,'edition_row',side_effect=lambda db,s,e:row if (str(s),str(e))==(S,E) else None):
            api.configured()
            self.a=api.source_authority(None,row,None)
            self.record['sourceAuthoritySha256']=ext.digest(self.a)
            self.register()
            other={**self.record,'reportType':'historical_reconstruction'}
            # Historical observations are retained independently but not presented
            # as the current ordinary source feed.
            historic_a={**self.a,'kind':'retained_historical'}
            other['sourceAuthoritySha256']=ext.digest(historic_a)
            self.register(record=other,authority=historic_a,verify=lambda a:a==historic_a)
            with TestClient(app) as client:
                base=observer.PREFIX+'/editions/'+S+'/'+E+'/external-findings'
                header={observer.TOKEN_HEADER:peer_token}
                self.assertEqual(client.get(base).status_code,403)
                self.assertEqual(client.post(base,headers=header,json={}).status_code,403)
                page=client.get(base,headers=header).json()
                self.assertEqual(page['total'],1)
                offer=page['items'][0];o,refs=ext.validate_offer(offer,S,E,O)
                marker=o['externalFinding'];ref=refs[0]
                endpoint=base+'/'+marker['findingId']+'/evidence/'+ref['evidenceId']
                params={'item':ref['itemKey'],'snapshot':marker['snapshot']}
                with_cap={**header,observer.CAPABILITY_HEADER:ref['capability']}
                result=client.get(endpoint,headers=with_cap,params=params)
                self.assertEqual((result.status_code,result.content),(200,self.bodies[self.hash]))
                self.assertEqual(result.headers['X-External-Finding-Id'],marker['findingId'])
                self.assertEqual(result.headers['X-External-Finding-Evidence-Set-Sha256'],marker['evidenceSetSha256'])
                self.assertEqual(client.get(endpoint,headers=header,params=params).status_code,403)
                self.assertEqual(client.get(endpoint,headers=with_cap,params={**params,'snapshot':'9'*64}).status_code,403)
                diagnostic=client.get(endpoint.replace('/evidence/','/reader-diagnostics/'),headers=with_cap,params=params)
                self.assertEqual(diagnostic.status_code,200);self.assertIsNone(diagnostic.json()['inventoryId'])
                self.assertEqual(diagnostic.json()['projection']['checkedSource'],self.diagnostic['projection'])
                self.assertEqual(client.get(base.replace(S,'30000000-0000-0000-0000-000000000003'),headers=header).status_code,404)
                row['sha256']=row['original_blob']='8'*64
                self.assertEqual(client.get(endpoint,headers=with_cap,params=params).status_code,409)
                self.assertEqual(client.get(base,headers=header).json()['total'],0)

if __name__=='__main__':unittest.main()
