"""Synthetic protocol/DB fixtures, never production approvals or source readings."""
import copy
import json
import os
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import rfc8785
from psycopg.types.json import Jsonb

from rockingest_engine import fact_revisions as revisions, reviewed_contract, review, versions, blobs
from rockingest_engine.db import connect, uid, digest, add_unit, stable_id
import test_engine as fixtures
from test_engine import ACTOR

FIXTURES=json.loads((Path(__file__).parents[1]/'rockingest_engine/contracts/spatial-facts.fixtures.v1.json').read_text())

class ContractTests(unittest.TestCase):
    def test_machine_envelope_preserves_the_revision_and_requires_only_a_service_actor(self):
        from jsonschema import ValidationError
        packet=copy.deepcopy(FIXTURES['wire']['payload'])
        reviewed_contract.validate_envelope(packet)
        packet.update(schemaVersion=3,contract='rockingest.approved-facts.v3')
        principal=uid()
        del packet['submittedByUserId']
        packet['submittedByPrincipalId']=principal
        approval=packet['facts'][0]['approval']
        del approval['actorUserId']
        approval.update(actorPrincipalId=principal,kind='system_derivation')
        reviewed_contract.validate_envelope(packet)
        approval['actorUserId']=principal
        with self.assertRaises(ValidationError):reviewed_contract.validate_envelope(packet)
        del approval['actorUserId']
        approval['actorPrincipalId']=uid()
        with self.assertRaisesRegex(ValueError,'reviewed_actor_mismatch'):reviewed_contract.validate_envelope(packet)

    def test_shared_cross_language_bytes_and_hashes(self):
        reviewed_contract.validate_envelope(FIXTURES['wire']['payload'])
        self.assertEqual(revisions.wire_digest(FIXTURES['wire']['payload']),FIXTURES['payloadSha256'])
        self.assertEqual(rfc8785.dumps(FIXTURES['wire']['payload']).decode(),FIXTURES['payloadCanonical'])
        for case in FIXTURES['canonicalCases']:
            self.assertEqual(rfc8785.dumps(case['value']).decode(),case['canonical'])
            self.assertEqual(revisions.wire_digest(case['value']),case['sha256'])

    def test_unknown_reference_cannot_normalize_without_justification(self):
        value=copy.deepcopy(FIXTURES['observation']);value['raw']['crs']=None
        with self.assertRaises(ValueError):reviewed_contract.validate_spatial(value)

class RevisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):fixtures.PersistenceTests.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls):fixtures.PersistenceTests.tearDownClass.__func__(cls)

    def retained_system_v2(self,db,request):
        """Recreate a historical automatic receipt only inside this synthetic migration fixture."""
        row=db.execute('SELECT * FROM decision_requests WHERE id=%s',(request,)).fetchone()
        payload=copy.deepcopy(row['payload'])
        del payload['submittedByPrincipalId']
        payload.update(schemaVersion=2,contract='rockingest.approved-facts.v2',submittedByUserId=ACTOR)
        for fact in payload['facts']:
            del fact['approval']['actorPrincipalId']
            fact['approval']['actorUserId']=ACTOR
        sha=revisions.wire_digest(payload)
        authorization=stable_id(request,'system-authorization')
        db.execute('UPDATE decision_requests SET actor_id=%s,input=%s,input_sha256=%s,payload=%s,payload_sha256=%s,authorization_id=%s WHERE id=%s',
                   (ACTOR,Jsonb({'system':row['input']['system']}),sha,Jsonb(payload),sha,authorization,request))
        db.execute('UPDATE deliveries SET payload=%s,payload_sha256=%s,authorization_id=%s WHERE id=%s',(Jsonb(payload),sha,authorization,request))
        db.execute('UPDATE decisions SET actor_id=%s WHERE request_id=%s',(ACTOR,request))
        return {'schemaVersion':2,'contract':'rockingest.approval-seal.request.v2','authorizationId':authorization,
                'payloadSha256':sha,'idempotencyKey':str(request)}

    def fixture(self):
        source,version,page,subject,observation=[uid() for _ in range(5)]
        sha=blobs.put(b'SYNTHETIC delivery fixture only: sector at 38.443000, -9.094000 WGS84')
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','SYNTHETIC delivery fixture')",(source,source))
            db.execute("INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type,capture_closed) VALUES(%s,%s,1,%s,%s,'text/plain',true)",(version,source,sha,sha))
            unit=add_unit(db,version,'page','1',{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(unit,))
            db.execute("INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256) VALUES(%s,%s,%s,1,'Synthetic fixture','Synthetic fixture',%s,%s)",(page,version,unit,sha,sha))
            db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)',(subject,source))
            revisions.observation_id(db,source,subject,'location')
            observation=str(db.execute('SELECT id FROM source_observation_identities WHERE source_id=%s',(source,)).fetchone()['id'])
        return {'source':source,'version':version,'page':page,'subject':subject,'observation':observation,'unit':unit,'sha':sha}

    def candidate(self,fixture,value=None,removed=False):
        value=copy.deepcopy(value if value is not None else FIXTURES['observation'])
        value['subject'].update(sourceSubjectId=fixture['subject'],parentSourceSubjectId=None)
        cite={'sourceDocumentId':fixture['version'],'pageId':fixture['page'],'pageNumber':1,'sourceText':'SYNTHETIC fixture',
              'imageUrl':None,'locator':{'sourceSha256':fixture['sha']}}
        cite['evidenceSha256']=digest(cite)
        identifier=uid()
        with connect() as db:
            db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,ready,removed,recipe) VALUES(%s,%s,%s,%s,%s,'sector','Synthetic sector','spatial_observation',%s,%s,%s,%s,true,%s,'test-fixture')''',
                (identifier,fixture['version'],fixture['page'],fixture['unit'],fixture['subject'],Jsonb(value),Jsonb(cite),digest(value),cite['evidenceSha256'],removed))
            f=db.execute('SELECT * FROM facts WHERE id=%s',(identifier,)).fetchone()
            revisions.materialize(db,f,subject_id=fixture['subject'],observation=fixture['observation'])
            return db.execute('SELECT * FROM facts WHERE id=%s',(identifier,)).fetchone()

    def prepare(self,fixture,fact):
        body={'requestId':uid(),'runId':fixture['version'],'decisions':[{'subjectKey':fact['subject_key'],'field':fact['field'],
            'factSha256':fact['fact_sha256'],'evidenceSha256':fact['evidence_sha256'],'decision':'approved','note':'Isolated test actor'}]}
        with connect() as db:prepared=review.prepare(db,ACTOR,fixture['source'],body)
        authorization={'schemaVersion':1,'contract':'platform.approved-delivery.v1','id':uid(),'payloadSha256':prepared['payloadSha256'],
            'idempotencyKey':body['requestId'],'approvingUserId':ACTOR,'destination':'rockdb','applicationKey':'climbing-ingest'}
        return prepared,authorization

    def test_printed_page_anchor_obeys_exact_current_review_and_retirement(self):
        from rockingest_engine.sketch_inference import page_coordinate_anchor
        f=self.fixture();value=copy.deepcopy(FIXTURES['observation']);value['role']='unknown';value['raw']['basis']='printed_coordinates'
        fact=self.candidate(f,value)
        with connect() as db:
            anchor=page_coordinate_anchor(db,f['version'],f['page'])
            self.assertEqual(anchor['observations'][0]['role'],'unknown')
            self.assertEqual(anchor['observations'][0]['sha256'],fact['fact_sha256'])
            self.assertGreaterEqual(anchor['uncertainty'],1000)
            db.execute("INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value) VALUES(%s,%s,%s,%s,'rejected',%s,%s,%s)",
                (uid(),uid(),fact['id'],ACTOR,fact['fact_sha256'],fact['evidence_sha256'],Jsonb(fact['value'])))
            self.assertIsNone(page_coordinate_anchor(db,f['version'],f['page']))
            db.execute("INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,created_at) VALUES(%s,%s,%s,%s,'approved',%s,%s,%s,now()+interval '1 second')",
                (uid(),uid(),fact['id'],ACTOR,fact['fact_sha256'],fact['evidence_sha256'],Jsonb(fact['value'])))
            self.assertIsNotNone(page_coordinate_anchor(db,f['version'],f['page']))
            db.execute('UPDATE facts SET removed=true WHERE id=%s',(fact['id'],))
            self.assertIsNone(page_coordinate_anchor(db,f['version'],f['page']))

    def commit(self,fixture,prepared,authorization):
        with patch('rockingest_engine.review.schedule_next'):
            with connect() as db:return review.commit(db,ACTOR,fixture['source'],prepared['id'],authorization)

    def test_an_approved_fact_gets_a_successor_without_rewriting_its_decision(self):
        from rockingest_engine import place_migration,place_positions
        f=self.fixture();fact=self.candidate(f);prepared,auth=self.prepare(f,fact);self.commit(f,prepared,auth)
        with connect() as db:
            first=db.execute('SELECT * FROM source_fact_revisions WHERE id=%s',(fact['delivery_revision_id'],)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            current=db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone()
            revisions.materialize(db,current,subject_id=f['subject'],observation=f['observation'],visibility='PUBLIC',successor=True)
            current=db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone()
            self.assertNotEqual(current['fact_sha256'],fact['fact_sha256'])
            request=place_positions.deliver(db,version,[current],'test')
            self.assertEqual(request,place_positions.deliver(db,version,[current],'test'))
            payload=db.execute('SELECT payload FROM deliveries WHERE id=%s',(request,)).fetchone()['payload']
            fact_out=payload['facts'][0]
            self.assertEqual((fact_out['revision'],fact_out['previousRevisionId'],fact_out['visibility'],fact_out['approval']['kind']),
                             (2,str(first['id']),'PUBLIC','system_derivation'))
            decisions=db.execute('SELECT decision,note,fact_sha256 FROM decisions WHERE fact_id=%s ORDER BY created_at',(fact['id'],)).fetchall()
            self.assertEqual(len(decisions),2);self.assertEqual(decisions[0]['fact_sha256'],fact['fact_sha256'])
            self.assertEqual(decisions[1]['note'],'Automatic: test')
            self.assertEqual(str(revisions.latest_approved(db,f['observation'])['id']),fact_out['revisionId'])

    def test_refined_spatial_subject_kind_retains_approved_predecessor_and_delivers(self):
        from rockingest_engine import place_positions
        f=self.fixture();citation=self.candidate(f)
        with connect() as db:
            db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation) VALUES(%s,%s,'place','Synthetic place','P','[]','{}')",(f['subject'],f['version']))
            db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)',(f['subject'],f['subject']))
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            value=place_positions.observation(f['subject'],'place',None,-9.09,38.44,30,'synthetic sketch')
            identifier=place_positions._store(db,version,f['subject'],value,f['source'],citation,f['unit'],'synthetic-kind')
            fact=db.execute('SELECT * FROM facts WHERE id=%s',(identifier,)).fetchone()
        prepared,auth=self.prepare(f,fact);self.commit(f,prepared,auth)
        with connect() as db:
            prior=revisions.exact_revision(db,fact)
            db.execute("UPDATE entities SET kind='sector' WHERE key=%s",(f['subject'],))
            place_positions._store(db,version,f['subject'],copy.deepcopy(value),f['source'],citation,f['unit'],'synthetic-kind')
            current=db.execute('SELECT * FROM facts WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(current['subject_kind'],'sector')
            self.assertEqual(current['value']['subject']['kind'],'sector')
            request=place_positions.deliver(db,version,[current],'synthetic refined kind')
            payload=db.execute('SELECT payload FROM deliveries WHERE id=%s',(request,)).fetchone()['payload']
            reviewed_contract.validate_envelope(payload)
            self.assertEqual(payload['facts'][0]['previousRevisionId'],str(prior['id']))
            self.assertEqual(payload['facts'][0]['revision'],2)
            self.assertEqual(revisions.exact_revision(db,fact),prior)

    def test_final_automatic_withdrawal_skips_its_unapproved_intermediate_draft(self):
        from rockingest_engine import place_positions
        f=self.fixture();fact=self.candidate(f);prepared,auth=self.prepare(f,fact);self.commit(f,prepared,auth)
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            revisions.materialize(db,fact,subject_id=f['subject'],observation=f['observation'],successor=True,reason='intermediate')
            draft=db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone()
            db.execute('UPDATE facts SET removed=true WHERE id=%s',(fact['id'],))
            revisions.materialize(db,{**draft,'removed':True},subject_id=f['subject'],observation=f['observation'],successor=True,reason='final')
            final=db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone()
            request=place_positions.deliver(db,version,[final],'synthetic final withdrawal')
            self.assertEqual(request,place_positions.deliver(db,version,[final],'synthetic final withdrawal'))
            wire=db.execute('SELECT payload FROM deliveries WHERE id=%s',(request,)).fetchone()['payload']['facts'][0]
            self.assertEqual((wire['revision'],wire['previousRevisionId'],wire['operation'],wire['value']),
                             (2,str(fact['delivery_revision_id']),'retract',None))
            self.assertIsNone(db.execute('SELECT 1 FROM decisions WHERE fact_sha256=%s',(draft['fact_sha256'],)).fetchone())
            self.assertEqual(revisions.exact_revision(db,fact)['sha256'],fact['fact_sha256'])

    def test_automatic_batch_chains_its_selected_facts_in_revision_order(self):
        from rockingest_engine import place_positions
        f=self.fixture();first=self.candidate(f);prepared,auth=self.prepare(f,first);self.commit(f,prepared,auth)
        second=self.candidate(f);value=copy.deepcopy(FIXTURES['observation']);value['role']='parking';third=self.candidate(f,value)
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            request=place_positions.deliver(db,version,[third,second],'synthetic final pair')
            items=db.execute('SELECT payload FROM deliveries WHERE id=%s',(request,)).fetchone()['payload']['facts']
            items.sort(key=lambda item:item['revision'])
            self.assertEqual([item['revision'] for item in items],[2,3])
            self.assertEqual(items[0]['previousRevisionId'],str(first['delivery_revision_id']))
            self.assertEqual(items[1]['previousRevisionId'],items[0]['revisionId'])
            self.assertEqual(request,place_positions.deliver(db,version,[third,second],'synthetic final pair'))

    def broken_automatic_chain(self,initial_approval=True):
        """Reproduce the retained pre-fix bug only in this isolated synthetic database."""
        from rockingest_engine import place_positions
        f=self.fixture();first=self.candidate(f);prepared,auth=self.prepare(f,first);self.commit(f,prepared,auth)
        if not initial_approval:
            with connect() as db:
                observation=revisions.observation_id(db,f['source'],f['subject'],'new-synthetic-position')
            f={**f,'observation':observation};first=self.candidate(f)
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            if initial_approval:
                revisions.materialize(db,first,subject_id=f['subject'],observation=f['observation'],successor=True,reason='intermediate')
                draft=db.execute('SELECT * FROM facts WHERE id=%s',(first['id'],)).fetchone()
            else:
                # The old pass made the first draft and its successor in one transaction.
                revisions.materialize(db,first,subject_id=f['subject'],observation=f['observation'],successor=True,reason='initial new position')
                draft=db.execute('SELECT * FROM facts WHERE id=%s',(first['id'],)).fetchone()
            if initial_approval:
                db.execute('UPDATE facts SET removed=true WHERE id=%s',(first['id'],))
                final_draft={**draft,'removed':True}
            else:
                value=copy.deepcopy(draft['value']);value['subject']['kind']='place'
                db.execute("UPDATE facts SET subject_kind='place',value=%s WHERE id=%s",(Jsonb(value),first['id']))
                final_draft={**draft,'subject_kind':'place','value':value}
            revisions.materialize(db,final_draft,subject_id=f['subject'],observation=f['observation'],successor=True,reason='final')
            final=db.execute('SELECT * FROM facts WHERE id=%s',(first['id'],)).fetchone()
            with patch.object(revisions,'chain_system_facts',side_effect=lambda db,facts:facts):
                request=place_positions.deliver(db,version,[final],'synthetic retained broken chain')
            self.retained_system_v2(db,request)
            db.execute("UPDATE deliveries SET state='waiting',error_code='fact_predecessor_missing' WHERE id=%s",(request,))
            row=db.execute('SELECT * FROM deliveries WHERE id=%s',(request,)).fetchone()
        return f,first,final,row

    def test_recovery_replaces_only_automatic_chain_and_preserves_failed_history(self):
        from rockingest_engine.system_delivery_recovery import recover
        from fastapi import HTTPException
        f,first,final,bad=self.broken_automatic_chain()
        with connect() as db:
            original_decisions=db.execute('SELECT * FROM decisions WHERE request_id=%s',(bad['id'],)).fetchall()
            replacement=recover(db,str(bad['id']))
            self.assertIsNotNone(replacement)
            self.assertIsNone(recover(db,str(bad['id'])))
            retained=db.execute('SELECT * FROM deliveries WHERE id=%s',(bad['id'],)).fetchone()
            self.assertEqual((retained['state'],retained['error_code']),('revoked',revisions.REPLACED_SYSTEM_CHAIN))
            self.assertEqual(retained['payload'],bad['payload']);self.assertEqual(retained['payload_sha256'],bad['payload_sha256'])
            self.assertIsNone(retained['receipt'])
            self.assertEqual(db.execute('SELECT * FROM decisions WHERE request_id=%s',(bad['id'],)).fetchall(),original_decisions)
            outgoing=db.execute('SELECT * FROM deliveries WHERE id=%s',(replacement,)).fetchone()
            old,new=bad['payload']['facts'][0],outgoing['payload']['facts'][0]
            headers={'revisionId','revision','previousRevisionId','factSha256','approval'}
            self.assertEqual({k:v for k,v in old.items() if k not in headers},{k:v for k,v in new.items() if k not in headers})
            self.assertEqual((new['revision'],new['previousRevisionId']),(2,str(first['delivery_revision_id'])))
            self.assertEqual(str(revisions.latest_approved(db,f['observation'])['id']),new['revisionId'])
            def seal(row):
                return review.proof(db,{'idempotencyKey':str(row['id']),'payloadSha256':row['payload_sha256'],'authorizationId':str(row['authorization_id'])})
            with self.assertRaises(HTTPException):seal(retained)
            seal(outgoing)

    def test_recovery_new_position_has_no_invented_initial_approval(self):
        from rockingest_engine.system_delivery_recovery import recover
        f,first,final,bad=self.broken_automatic_chain(initial_approval=False)
        with connect() as db:
            replacement=recover(db,str(bad['id']))
            wire=db.execute('SELECT payload FROM deliveries WHERE id=%s',(replacement,)).fetchone()['payload']['facts'][0]
            self.assertEqual((wire['revision'],wire['previousRevisionId']),(1,None))
            self.assertEqual((wire['operation'],wire['subjectKind'],wire['value']['subject']['kind']),('upsert','place','place'))
            self.assertIsNone(db.execute('SELECT 1 FROM decisions WHERE fact_sha256=%s',(first['fact_sha256'],)).fetchone())

    def test_recovery_leaves_human_deliveries_and_valid_pending_predecessors_alone(self):
        from rockingest_engine.system_delivery_recovery import recover
        from rockingest_engine import place_positions
        f=self.fixture();first=self.candidate(f);prepared,auth=self.prepare(f,first);self.commit(f,prepared,auth)
        with connect() as db:
            db.execute("UPDATE deliveries SET state='waiting',error_code='fact_predecessor_missing' WHERE id=%s",(prepared['id'],))
            self.assertIsNone(recover(db,prepared['id']))
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            revisions.materialize(db,first,subject_id=f['subject'],observation=f['observation'],successor=True,reason='valid successor')
            current=db.execute('SELECT * FROM facts WHERE id=%s',(first['id'],)).fetchone()
            request=place_positions.deliver(db,version,[current],'synthetic valid predecessor')
            db.execute("UPDATE deliveries SET state='waiting',error_code='fact_predecessor_missing' WHERE id=%s",(request,))
            self.assertIsNone(recover(db,request))
            self.assertEqual(db.execute('SELECT state FROM deliveries WHERE id=%s',(request,)).fetchone()['state'],'waiting')

    def test_recovery_defers_when_the_current_fact_has_changed(self):
        from rockingest_engine.system_delivery_recovery import recover
        f,first,final,bad=self.broken_automatic_chain()
        with connect() as db:
            revisions.materialize(db,final,subject_id=f['subject'],observation=f['observation'],successor=True,reason='later change')
            self.assertIsNone(recover(db,str(bad['id'])))
            self.assertEqual(db.execute('SELECT state FROM deliveries WHERE id=%s',(bad['id'],)).fetchone()['state'],'waiting')

    def test_recovery_cannot_replace_a_chain_with_a_later_delivery(self):
        from rockingest_engine.system_delivery_recovery import recover
        from rockingest_engine import place_positions
        f,first,final,bad=self.broken_automatic_chain()
        later=self.candidate(f)
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            successor=place_positions.deliver(db,version,[later],'synthetic descendant')
            self.assertIsNotNone(successor)
            self.assertIsNone(recover(db,str(bad['id'])))
            self.assertEqual(db.execute('SELECT state FROM deliveries WHERE id=%s',(bad['id'],)).fetchone()['state'],'waiting')

    def test_linked_position_does_not_revive_and_retract_its_replaced_sketch_each_pass(self):
        from rockingest_engine import place_positions as positions, linked_maps
        f=self.fixture();citation=self.candidate(f)
        with connect() as db:
            db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation) VALUES(%s,%s,'boulder','Synthetic boulder','B','[]','{}')",(f['subject'],f['version']))
            db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)',(f['subject'],f['subject']))
            # A named boulder is eligible to stay visible; an unnamed empty one is deliberately withheld.
            db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,ready,recipe) VALUES(%s,%s,%s,%s,%s,'boulder','Synthetic boulder','name',%s,%s,%s,%s,true,'test-fixture')''',
                (uid(),f['version'],f['page'],f['unit'],f['subject'],Jsonb('Synthetic boulder'),Jsonb(citation['citation']),
                 digest('Synthetic boulder'),citation['evidence_sha256']))
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            sketch=positions._store(db,version,f['subject'],positions.observation('','',None,-9.10,38.44,40,'synthetic sketch'),
                                    f['source'],citation,f['unit'],'boulder:'+f['page'])
            fact=db.execute('SELECT * FROM facts WHERE id=%s',(sketch,)).fetchone()
        prepared,auth=self.prepare(f,fact);self.commit(f,prepared,auth)
        point=[-9.09,38.44]
        def linked(db,version):
            return [positions._store(db,version,f['subject'],linked_maps._position(*point,15,'synthetic linked map'),
                                     f['source'],citation,f['unit'],'linked-map:fixture')]
        with ExitStack() as patches,connect() as db:
            for name in ['keep_marked_boulders','adopt_orphans','adopt_into_sectors','state_current_parents','withdraw_empty_sectors']:
                patches.enter_context(patch.object(positions,name))
            for name in ['sketch_inference.refit_from_siblings','label_nature.apply','access_reading.apply']:
                patches.enter_context(patch('rockingest_engine.'+name))
            patches.enter_context(patch.object(linked_maps,'apply',side_effect=linked))
            patches.enter_context(patch.object(positions,'located_sectors',return_value=[]))
            patches.enter_context(patch.object(positions,'located_markers',return_value=[
                ({**citation,'subject_key':f['subject']},-9.10,38.44,{'uncertainty':40,'method':'synthetic sketch'},
                 {'page_id':f['page'],'work_id':f['unit']})]))
            def snapshot():
                return db.execute('''SELECT (SELECT count(*) FROM source_fact_revisions r JOIN facts f ON f.id=r.fact_id WHERE f.version_id=%s) revisions,
                    (SELECT count(*) FROM deliveries WHERE version_id=%s) deliveries''',(f['version'],f['version'])).fetchone()
            positions._schedule_version(db,version,True)
            before=snapshot()
            retained=db.execute('SELECT delivery_revision_id,removed FROM facts WHERE id=%s',(sketch,)).fetchone()
            self.assertTrue(retained['removed'])
            for _ in range(2):positions._schedule_version(db,version,True)
            self.assertEqual(snapshot(),before)
            self.assertEqual(db.execute('SELECT delivery_revision_id,removed FROM facts WHERE id=%s',(sketch,)).fetchone(),retained)
            # An actual change to the winning source still creates and delivers one successor.
            point[0]= -9.08
            positions._schedule_version(db,version,True)
            self.assertEqual(snapshot(),{'revisions':before['revisions']+1,'deliveries':before['deliveries']+1})

    def test_exact_single_approval_idempotency_and_v2_seal(self):
        f=self.fixture();fact=self.candidate(f);prepared,auth=self.prepare(f,fact)
        payload=prepared['payload'];self.assertEqual(payload['schemaVersion'],2)
        self.assertEqual(payload['facts'][0]['visibility'],'PUBLIC')
        with connect() as db:self.assertIsNone(db.execute('SELECT 1 FROM decisions WHERE fact_id=%s',(fact['id'],)).fetchone())
        receipt=self.commit(f,prepared,auth);self.assertEqual(receipt,self.commit(f,prepared,auth))
        with connect() as db:
            seal=review.proof(db,{'schemaVersion':2,'contract':'rockingest.approval-seal.request.v2',
                'authorizationId':auth['id'],'payloadSha256':prepared['payloadSha256'],'idempotencyKey':prepared['id']})
            reviewed_contract.validate_schema('rockingest.approval-seal.v2',seal)
            self.assertEqual(seal['sources'],[{'sourceDocumentId':f['version'],'sha256':f['sha']}])
            if os.environ.get('SYNTHETIC_DELIVERY_FIXTURE_PATH'):
                Path(os.environ['SYNTHETIC_DELIVERY_FIXTURE_PATH']).write_text(json.dumps({'synthetic':True,'payload':payload,'authorization':auth,'seal':seal,'sourceText':blobs.read(f['sha']).decode(),'receipt':receipt}))
            self.assertEqual(seal['evidenceSha256'],revisions.wire_digest({k:v for k,v in seal.items() if k!='evidenceSha256'}))

    def test_system_withdrawal_proves_the_exact_revision_and_preserves_legacy_receipts(self):
        from rockingest_engine import place_positions
        from fastapi import HTTPException
        f=self.fixture();fact=self.candidate(f);prepared,auth=self.prepare(f,fact);self.commit(f,prepared,auth)
        with connect() as db:
            db.execute('UPDATE facts SET removed=true WHERE id=%s',(fact['id'],))
            current=db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone()
            revisions.materialize(db,current,subject_id=f['subject'],observation=f['observation'],successor=True)
            current=db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            request=place_positions.deliver(db,version,[current],'synthetic withdrawal')
            delivery=db.execute('SELECT * FROM deliveries WHERE id=%s',(request,)).fetchone()
            wire=delivery['payload']['facts'][0]
            self.assertEqual(wire['operation'],'retract');self.assertIsNone(wire['value'])
            body={'schemaVersion':3,'contract':'rockingest.approval-seal.request.v3','authorizationId':str(delivery['authorization_id']),
                  'payloadSha256':delivery['payload_sha256'],'idempotencyKey':str(request)}
            decision=db.execute('SELECT * FROM decisions WHERE id=%s',(wire['approval']['id'],)).fetchone()
            self.assertIsNone(decision['value'])
            reviewed_contract.validate_schema('rockingest.approval-seal.v3',review.proof(db,body))
            # Reconstruct the old receipt format only in this isolated fixture.
            db.execute('UPDATE decisions SET value=%s WHERE id=%s',(Jsonb(fact['value']),decision['id']))
            with self.assertRaises(HTTPException):review.proof(db,body)
            body=self.retained_system_v2(db,request)
            reviewed_contract.validate_schema('rockingest.approval-seal.v2',review.proof(db,body))
            self.assertEqual(db.execute('SELECT value FROM decisions WHERE id=%s',(decision['id'],)).fetchone()['value'],fact['value'])
            db.execute("UPDATE decision_requests SET input='{}'::jsonb WHERE id=%s",(request,))
            with self.assertRaises(HTTPException):review.proof(db,body)

    def test_competing_draft_is_rebased_and_stale_preparation_cannot_approve(self):
        f=self.fixture();first=self.candidate(f);value=copy.deepcopy(FIXTURES['observation']);value['role']='parking'
        second=self.candidate(f,value);p1,a1=self.prepare(f,first);p2,a2=self.prepare(f,second)
        with connect() as db:
            revisions.materialize(db,second,subject_id=f['subject'],observation=f['observation'],visibility='PUBLIC')
            self.assertEqual(db.execute('SELECT fact_sha256 FROM facts WHERE id=%s',(second['id'],)).fetchone()['fact_sha256'],second['fact_sha256'])
        self.commit(f,p1,a1)
        with self.assertRaises(Exception):self.commit(f,p2,a2)
        with connect() as db:
            fresh=db.execute('SELECT * FROM facts WHERE id=%s',(second['id'],)).fetchone();r=revisions.exact_revision(db,fresh)
            self.assertNotEqual(fresh['fact_sha256'],second['fact_sha256']);self.assertEqual(r['revision'],2)
            self.assertEqual(str(r['previous_revision_id']),p1['payload']['facts'][0]['revisionId'])
            self.assertEqual(db.execute('SELECT state FROM decision_requests WHERE id=%s',(p2['id'],)).fetchone()['state'],'stale')
        p3,a3=self.prepare(f,fresh);self.commit(f,p3,a3)

    def test_retraction_is_new_null_revision_and_original_approval_survives(self):
        f=self.fixture();first=self.candidate(f);p1,a1=self.prepare(f,first);self.commit(f,p1,a1)
        removal=self.candidate(f,removed=True);p2,a2=self.prepare(f,removal)
        fact=p2['payload']['facts'][0]
        self.assertEqual((fact['operation'],fact['value'],fact['revision']),('retract',None,2))
        self.commit(f,p2,a2)
        with connect() as db:
            for prepared,auth in ((p1,a1),(p2,a2)):
                seal=review.proof(db,{'schemaVersion':2,'authorizationId':auth['id'],'payloadSha256':prepared['payloadSha256'],'idempotencyKey':prepared['id']})
                self.assertEqual(seal['factCount'],1)
            self.assertEqual(db.execute('SELECT count(*) n FROM source_fact_revisions WHERE observation_id=%s',(f['observation'],)).fetchone()['n'],2)

    def test_value_field_cannot_change_inside_observation(self):
        f=self.fixture();fact=self.candidate(f)
        with self.assertRaisesRegex(ValueError,'field_changed'):
            with connect() as db:revisions.materialize(db,{**fact,'field':'hazard'},subject_id=f['subject'],observation=f['observation'])

    def test_public_revisions_offer_no_visibility_change_and_preserve_approval(self):
        f=self.fixture();first=self.candidate(f);p1,a1=self.prepare(f,first);self.commit(f,p1,a1)
        with connect() as db:old=revisions.exact_revision(db,first)
        second=self.candidate(f)
        with connect() as db:
            self.assertFalse(hasattr(review,'visibility'))
            fresh=db.execute('SELECT * FROM facts WHERE id=%s',(second['id'],)).fetchone()
            self.assertEqual(revisions.exact_revision(db,fresh)['payload']['visibility'],'PUBLIC')
            self.assertEqual(revisions.exact_revision(db,first),old)

    def test_complete_version_withdrawal_seals_both_original_and_current_documents(self):
        f=self.fixture();original=self.candidate(f);p,a=self.prepare(f,original);self.commit(f,p,a)
        with connect() as db:
            db.execute('UPDATE versions SET complete_at=now(),current=false WHERE id=%s',(f['version'],))
            new=uid();db.execute("INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type,capture_closed,complete_at) VALUES(%s,%s,2,%s,%s,'text/plain',true,now())",(new,f['source'],f['sha'],f['sha']))
            latest=db.execute('SELECT * FROM versions WHERE id=%s',(new,)).fetchone()
            versions.reconcile(db,latest)
            removal=db.execute('SELECT * FROM facts WHERE version_id=%s',(new,)).fetchone()
            revision=revisions.exact_revision(db,removal)
            self.assertEqual(revision['payload']['operation'],'retract')
            self.assertEqual(revision['payload']['previousRevisionId'],p['payload']['facts'][0]['revisionId'])
            self.assertEqual(revision['payload']['sourceVersionId'],new)
            self.assertEqual(revision['payload']['citation']['sourceDocumentId'],f['version'])
        p2,a2=self.prepare({**f,'version':new},removal);self.commit({**f,'version':new},p2,a2)
        with connect() as db:
            seal=review.proof(db,{'schemaVersion':2,'authorizationId':a2['id'],'payloadSha256':p2['payloadSha256'],'idempotencyKey':p2['id']})
            self.assertEqual({source['sourceDocumentId'] for source in seal['sources']},{f['version'],new})



import test_interpretation_v2 as interpretation_fixtures
from rockingest_engine import interpretation, spatial_upgrade, knowledge, spatial
from test_spatial import raw

class IdentityObservationScopeTests(unittest.TestCase):
    """Synthetic source readings and actor only; no production approvals."""
    setUpClass=classmethod(lambda cls:fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.PersistenceTests.tearDownClass.__func__(cls))
    fixture=interpretation_fixtures.InterpretationPersistenceTests.fixture
    execute=interpretation_fixtures.InterpretationPersistenceTests.execute
    next_work=interpretation_fixtures.InterpretationPersistenceTests.next_work
    accepted=interpretation_fixtures.InterpretationPersistenceTests.accepted
    setUp=interpretation_fixtures.InterpretationPersistenceTests.setUp
    tearDown=interpretation_fixtures.InterpretationPersistenceTests.tearDown

    def readings(self):
        from rockingest_engine.db import canonical
        first,work,packet,graph=self.fixture()
        self.execute(work,graph);check=self.next_work(first);self.execute(str(check['id']),self.accepted(check))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            keys={r['target'].removeprefix('entity:'):r['subject_key'] for r in db.execute(
                "SELECT p.target,f.subject_key FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id WHERE p.interpretation_id=%s AND p.target LIKE 'entity:%%' AND f.field='name' AND f.ready",(first,)).fetchall()}
            second=uid();packet=copy.deepcopy(packet);packet['sourceKey']='second-source-reading'
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,%s,%s,%s,2)''',(second,row['version_id'],packet['sourceKey'],blobs.put(canonical(packet)),Jsonb(row['page_ids'])))
            other=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            second_work=interpretation.work(db,other,'understand',packet)
        graph=copy.deepcopy(graph)
        for entity in graph['entities']:entity['existingKey']=keys[entity['id']]
        self.execute(second_work,graph);check=self.next_work(second);self.execute(str(check['id']),self.accepted(check))
        with connect() as db:
            facts=db.execute("SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND field='name' AND ready AND NOT superseded ORDER BY id",(row['version_id'],keys['c'])).fetchall()
            self.assertEqual(len(facts),2)
            self.assertEqual(len({str(revisions.exact_revision(db,f)['observation_id']) for f in facts}),2)
            subject=revisions.exact_revision(db,facts[0])['payload']['sourceSubjectId']
            source=str(db.execute('SELECT source_id FROM versions WHERE id=%s',(row['version_id'],)).fetchone()['source_id'])
            legacy=revisions.observation_id(db,source,subject,'identity:name')
            for fact in facts:revisions.materialize(db,fact,subject_id=subject,observation=legacy)
            facts=db.execute('SELECT * FROM facts WHERE id=ANY(%s::uuid[]) ORDER BY id',([f['id'] for f in facts],)).fetchall()
        return {'source':source,'version':str(row['version_id'])},facts

    def prepare_batch(self,fixture,facts):
        body={'requestId':uid(),'runId':fixture['version'],'decisions':[
            {'subjectKey':f['subject_key'],'field':f['field'],'factSha256':f['fact_sha256'],
             'evidenceSha256':f['evidence_sha256'],'decision':'approved','note':'SYNTHETIC isolated actor'} for f in facts]}
        with connect() as db:return review.prepare(db,ACTOR,fixture['source'],body)

    def scoped_reading(self):
        identifier,work,packet,graph=self.fixture()
        self.execute(work,graph);check=self.next_work(identifier)
        self.execute(str(check['id']),self.accepted(check))
        with connect() as db:
            version=db.execute('SELECT version_id FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['version_id']
            facts=db.execute('SELECT * FROM facts WHERE version_id=%s AND ready AND NOT superseded AND NOT removed ORDER BY id',(version,)).fetchall()
            self.assertTrue(facts)
            return str(version),facts

    def test_scoped_source_does_not_wait_for_version_or_retained_history_locks(self):
        from rockingest_engine import observation_scope
        self.readings()  # Another source still has legacy identities.
        version,facts=self.scoped_reading()
        with connect() as db:
            original=[revisions.exact_revision(db,f) for f in facts]
        with connect() as busy:
            busy.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE',(version,))
            busy.execute('LOCK TABLE facts,source_fact_revisions IN ACCESS EXCLUSIVE MODE')
            with connect() as db:
                db.execute("SET LOCAL lock_timeout='100ms'")
                db.execute("SET LOCAL statement_timeout='1s'")
                self.assertFalse(observation_scope.pending(db,version))
                self.assertEqual(observation_scope.refresh(db,version),0)
        with connect() as db:
            self.assertEqual(db.execute('SELECT * FROM facts WHERE version_id=%s AND ready AND NOT superseded AND NOT removed ORDER BY id',(version,)).fetchall(),facts)
            for old in original:
                self.assertEqual(db.execute('SELECT * FROM source_fact_revisions WHERE id=%s',(old['id'],)).fetchone(),old)
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s',(version,)).fetchone()['n'],0)

    def test_new_legacy_observation_is_detected_after_an_empty_pass(self):
        from rockingest_engine import observation_scope
        version,facts=self.scoped_reading()
        with connect() as db:
            self.assertFalse(observation_scope.pending(db,version))
            self.assertEqual(observation_scope.refresh(db,version),0)
            fact=next(f for f in facts if f['field']=='name')
            revision=revisions.exact_revision(db,fact)
            source=str(db.execute('SELECT source_id FROM versions WHERE id=%s',(version,)).fetchone()['source_id'])
            subject=revision['payload']['sourceSubjectId']
            legacy=revisions.observation_id(db,source,subject,'identity:name')
            revisions.materialize(db,fact,subject_id=subject,observation=legacy)
        with connect() as db:
            self.assertTrue(observation_scope.pending(db,version))
            self.assertEqual(observation_scope.refresh(db,version),1)
            self.assertFalse(observation_scope.pending(db,version))
            current=db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone()
            self.assertEqual(current['fact_sha256'],fact['fact_sha256'])
            self.assertEqual(current['value'],fact['value'])

    def test_two_independent_readings_can_share_one_human_approval_after_legacy_upgrade(self):
        from rockingest_engine import observation_scope
        fixture,facts=self.readings()
        with self.assertRaisesRegex(Exception,'competing_observation_revisions'):self.prepare_batch(fixture,facts)
        with connect() as db:
            original=[revisions.exact_revision(db,f) for f in facts]
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id IN (SELECT id FROM interpretation_units WHERE version_id=%s) ORDER BY interpretation_id,target,dependency_sha256',(fixture['version'],)).fetchall()
            self.assertTrue(observation_scope.pending(db,fixture['version']))
            self.assertFalse(interpretation.completion(db,fixture['version']))
            self.assertEqual(observation_scope.refresh(db,fixture['version']),2)
            self.assertEqual(observation_scope.refresh(db,fixture['version']),0)
            self.assertFalse(observation_scope.pending(db,fixture['version']))
            self.assertTrue(interpretation.completion(db,fixture['version']))
            fresh=db.execute('SELECT * FROM facts WHERE id=ANY(%s::uuid[]) ORDER BY id',([f['id'] for f in facts],)).fetchall()
            for old,new in zip(facts,fresh):
                for key in ('value','citation','evidence_sha256','subject_key','subject_kind','subject_name','ready','uncertain','verification_note'):
                    self.assertEqual(new[key],old[key])
            for old in original:self.assertEqual(db.execute('SELECT * FROM source_fact_revisions WHERE id=%s',(old['id'],)).fetchone(),old)
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id IN (SELECT id FROM interpretation_units WHERE version_id=%s) ORDER BY interpretation_id,target,dependency_sha256',(fixture['version'],)).fetchall())
        prepared=self.prepare_batch(fixture,fresh)
        self.assertEqual(len({f['observationId'] for f in prepared['payload']['facts']}),2)
        authorization={'schemaVersion':1,'contract':'platform.approved-delivery.v1','id':uid(),
            'payloadSha256':prepared['payloadSha256'],'idempotencyKey':prepared['id'],'approvingUserId':ACTOR,
            'destination':'rockdb','applicationKey':'climbing-ingest'}
        with patch('rockingest_engine.review.schedule_next'):
            with connect() as db:receipt=review.commit(db,ACTOR,fixture['source'],prepared['id'],authorization)
        self.assertEqual(len(receipt['decisionIds']),2);self.assertEqual(len(receipt['deliveryIds']),1)

    def test_prepared_and_approved_legacy_readings_keep_their_exact_payload(self):
        from rockingest_engine import observation_scope
        fixture,facts=self.readings();prepared=self.prepare_batch(fixture,[facts[0]])
        with connect() as db:
            original=revisions.exact_revision(db,facts[0]);self.assertEqual(observation_scope.refresh(db,fixture['version']),1)
            current=db.execute('SELECT * FROM facts WHERE id=%s',(facts[0]['id'],)).fetchone()
            self.assertEqual(current['fact_sha256'],facts[0]['fact_sha256'])
            self.assertEqual(revisions.exact_revision(db,current),original)
            self.assertFalse(observation_scope.pending(db,fixture['version']))
        authorization={'schemaVersion':1,'contract':'platform.approved-delivery.v1','id':uid(),
            'payloadSha256':prepared['payloadSha256'],'idempotencyKey':prepared['id'],'approvingUserId':ACTOR,
            'destination':'rockdb','applicationKey':'climbing-ingest'}
        with patch('rockingest_engine.review.schedule_next'):
            with connect() as db:review.commit(db,ACTOR,fixture['source'],prepared['id'],authorization)
        with connect() as db:
            self.assertEqual(observation_scope.refresh(db,fixture['version']),0)
            self.assertEqual(db.execute('SELECT * FROM source_fact_revisions WHERE id=%s',(original['id'],)).fetchone(),original)

    def test_same_reading_in_a_new_capture_continues_its_approved_revision(self):
        from rockingest_engine import observation_scope
        from rockingest_engine.db import canonical
        fixture,facts=self.readings()
        with connect() as db:
            observation_scope.refresh(db,fixture['version'])
            old=db.execute('SELECT * FROM facts WHERE id=%s',(facts[0]['id'],)).fetchone()
        prepared=self.prepare_batch(fixture,[old])
        authorization={'schemaVersion':1,'contract':'platform.approved-delivery.v1','id':uid(),
            'payloadSha256':prepared['payloadSha256'],'idempotencyKey':prepared['id'],'approvingUserId':ACTOR,
            'destination':'rockdb','applicationKey':'climbing-ingest'}
        with patch('rockingest_engine.review.schedule_next'):
            with connect() as db:review.commit(db,ACTOR,fixture['source'],prepared['id'],authorization)
        with connect() as db:
            original=db.execute('''SELECT i.* FROM interpretation_units i JOIN interpretation_publications p
                ON p.interpretation_id=i.id WHERE p.fact_id=%s LIMIT 1''',(old['id'],)).fetchone()
            graph=copy.deepcopy(interpretation.graph_for(db,original))
            bindings={r['target'].removeprefix('entity:'):str(r['source_subject_id']) for r in db.execute('''
                SELECT p.target,b.source_subject_id FROM interpretation_publications p
                JOIN facts f ON f.id=p.fact_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
                WHERE p.interpretation_id=%s AND f.field='name' ''',(original['id'],)).fetchall()}
            packet=json.loads(blobs.read(original['evidence_blob']))
            page,version,identifier=uid(),uid(),uid()
            for anchor in packet['anchors']:anchor['pageId']=page
            for entity in graph['entities']:
                entity['existingKey']=None;entity['existingSourceSubjectId']=bindings[entity['id']]
            previous=db.execute('SELECT * FROM versions WHERE id=%s',(fixture['version'],)).fetchone()
            db.execute('UPDATE versions SET current=false,complete_at=now() WHERE id=%s',(fixture['version'],))
            db.execute('''INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type,capture_closed)
                VALUES(%s,%s,2,%s,%s,'text/plain',true)''',(version,fixture['source'],previous['sha256'],previous['original_blob']))
            packet.update(revisions.source_history(db,version))
            capture=add_unit(db,version,'page','1',{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(capture,))
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256)
                VALUES(%s,%s,%s,1,'Synthetic next capture','Synthetic next capture',%s,%s)''',
                (page,version,capture,previous['original_blob'],previous['sha256']))
            db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,%s,'active')",(version,knowledge.RECIPE))
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,%s,%s,%s,1)''',(identifier,version,original['source_key'],blobs.put(canonical(packet)),Jsonb([page])))
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            work=interpretation.work(db,row,'understand',packet)
        self.execute(work,graph);check=self.next_work(identifier);self.execute(str(check['id']),self.accepted(check))
        with connect() as db:
            current=db.execute('''SELECT r.* FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
                WHERE f.version_id=%s AND r.observation_id=%s AND f.ready''',
                (version,prepared['payload']['facts'][0]['observationId'])).fetchone()
            self.assertIsNotNone(current)
            self.assertEqual(current['revision'],2)
            self.assertEqual(str(current['previous_revision_id']),prepared['payload']['facts'][0]['revisionId'])
            self.assertEqual(current['payload']['sourceSubjectId'],prepared['payload']['facts'][0]['sourceSubjectId'])

class GeographicPublicationTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.PersistenceTests.tearDownClass.__func__(cls))
    fixture=interpretation_fixtures.InterpretationPersistenceTests.fixture
    execute=interpretation_fixtures.InterpretationPersistenceTests.execute
    next_work=interpretation_fixtures.InterpretationPersistenceTests.next_work
    accepted=interpretation_fixtures.InterpretationPersistenceTests.accepted
    setUp=interpretation_fixtures.InterpretationPersistenceTests.setUp
    tearDown=interpretation_fixtures.InterpretationPersistenceTests.tearDown

    def test_completed_legacy_geography_gets_one_native_coverage_review(self):
        identifier,work,packet,graph=self.fixture()
        self.execute(work,graph);pending=self.next_work(identifier);self.execute(str(pending['id']),self.accepted(pending))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            packet['anchors'][0]['text']+=' GPS 38.44, -9.09 WGS84'
            from rockingest_engine.db import canonical
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blobs.put(canonical(packet)),identifier))
            before=db.execute('SELECT count(*) n FROM interpretation_revisions WHERE interpretation_id=%s',(identifier,)).fetchone()['n']
            spatial_upgrade.refresh(db,row['version_id']);spatial_upgrade.refresh(db,row['version_id'])
            pending=db.execute("SELECT * FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(identifier,)).fetchall()
            self.assertEqual(len(pending),1);self.assertEqual(pending[0]['kind'],'review_interpretation')
            self.assertIn('coverage:t1',pending[0]['input']['targets'])
            self.assertEqual(db.execute('SELECT count(*) n FROM interpretation_revisions WHERE interpretation_id=%s',(identifier,)).fetchone()['n'],before)
            self.assertIsNone(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='spatial_observation'",(row['version_id'],)).fetchone())

    def test_native_location_is_normalized_only_after_independent_check(self):
        identifier,work,packet,graph=self.fixture()
        packet['anchors'][0]['text']+=' Boulder C: WGS84 38.44, -9.09'
        from rockingest_engine.db import canonical
        with connect() as db:
            packet_blob=blobs.put(canonical(packet))
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(packet_blob,identifier))
            db.execute("UPDATE units SET input=jsonb_set(input,'{evidenceBlob}',%s) WHERE id=%s",(Jsonb(packet_blob),work))
        location={**graph['claims'][0],'id':'location','subjectId':'c','field':'location','value':'38.44, -9.09',
                  'spatial':raw(coordinateText='38.44, -9.09',sourceCrs=None,sourceDatum='WGS84',sourceAxisOrder='latitude_longitude'),'existingObservationId':None}
        graph['claims'].append(location);graph['coverage'][0]['claimIds'].append('location')
        result=self.execute(work,graph);self.assertEqual(result['validation'],[])
        with connect() as db:self.assertIsNone(db.execute("SELECT 1 FROM facts WHERE unit_id=%s",(work,)).fetchone())
        pending=self.next_work(identifier);self.execute(str(pending['id']),self.accepted(pending))
        with connect() as db:
            facts=db.execute("SELECT f.* FROM facts f JOIN interpretation_units i ON i.version_id=f.version_id WHERE i.id=%s AND f.field='spatial_observation' AND NOT f.superseded",(identifier,)).fetchall()
            self.assertEqual(len(facts),1);fact=facts[0]
            self.assertEqual(fact['subject_kind'],'boulder')
            self.assertEqual(fact['value']['normalized']['geometry']['coordinates'],[-9.09,38.44])
            self.assertEqual(revisions.exact_revision(db,fact)['payload']['value'],fact['value'])
