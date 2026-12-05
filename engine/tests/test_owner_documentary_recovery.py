"""Exact-seal source-job continuation, independent of source/reader rerun."""
import os
import unittest
from contextlib import nullcontext
from unittest.mock import patch
from rockingest_engine import owner_documentary_recovery as recovery, owner_delivery_refusal as refusal
from rockingest_engine import source_imports,climb_assembly,operation_modes
import foreground_delivery
from test_owner_rule_refusal import RuleDB,BODY
from test_owner_refusal_provenance import envelope,Result,EDITION,CLIMB,ASSEMBLY,DELIVERY

class WatchDB(RuleDB):
    def execute(self,sql,args=()):
        if 'SELECT a.subject_id,v.media_type,v.sha256' in sql:
            return Result([{'subject_id':self.row['subject_id'],'media_type':'application/zip','sha256':self.row['sha256']}])
        if 'SELECT s.section FROM source_import_sections' in sql:
            return Result([{'section':'https://example.invalid/sector'}])
        if 'SELECT o.*,a.subject_id,v.sha256' in sql:
            return Result([self.row])
        if 'SELECT id FROM climb_outbox WHERE version_id=' in sql:
            return Result([{'id':self.row['id']}])
        if 'SELECT * FROM versions WHERE id=' in sql:
            return Result([{'id':EDITION}])
        return super().execute(sql,args)

def setup():
    row=envelope();row['payload']['records'][0]['fields']['media']=[{'documentaryPhoto':{'evidence':'bound'}}]
    row.update(subject_id='00000000-0000-4000-8000-000000000199',sha256=row['payload']['sourceSha256'],
               payload_sha256=climb_assembly.wire_digest(row['payload']))
    db=WatchDB(row)
    with patch.object(refusal,'audit',side_effect=db.append):
        assert refusal.hold_documentary(db,row,refusal.rule(422,BODY,row))
    return row,db

class Recovery(unittest.TestCase):
    def test_admits_only_exact_role_section_and_digest(self):
        row,db=setup()
        with patch.dict(os.environ,ROCKINGEST_DETERMINISTIC_IMPORTS='qualification'),patch.object(source_imports,'submit',return_value='scheduled') as submit:
            self.assertEqual(recovery.admit(db,row),'scheduled')
            submit.assert_called_once_with(db,row['version_id'],recovery.STEP+row['id'],section='https://example.invalid/sector',
                deliveryId=row['id'],assemblyId=row['assembly_id'],climbId=row['climb_id'],payloadSha256=row['payload_sha256'],subjectId=row['subject_id'])
    def test_ordinary_source_job_rechecks_not_source_reader_then_receipt_recovers(self):
        row,db=setup()
        job={'version_id':row['version_id'],'source_id':row['source_id'],'input':{
           'step':recovery.STEP+row['id'],'deliveryId':row['id'],'assemblyId':row['assembly_id'],'climbId':row['climb_id'],
           'payloadSha256':row['payload_sha256'],'subjectId':row['subject_id'],'sha256':row['sha256']}}
        pending={'receipts':[],'refusals':[{'code':'owner HTTP 422 documentary_photos_disabled'}]}
        accepted={'receipts':[{'id':row['id'],'payloadSha256':row['payload_sha256'],'climbId':row['climb_id']}]}
        def deliver(*a,**kw):
            self.assertEqual(a,(row['version_id'],));self.assertEqual(kw,{'climb_id':row['climb_id'],'current':{row['climb_id']:row['assembly_id']}})
            if row['state']=='waiting' and not getattr(self,'enabled',False):return pending
            row.update(state='delivered',receipt={'id':'accepted'})
            return accepted
        with patch.object(recovery,'connect',side_effect=lambda:nullcontext(db)),patch.object(operation_modes,'current',return_value='automatic'),                 patch.object(foreground_delivery,'deliver',side_effect=deliver) as sender,patch.object(climb_assembly,'snapshot',return_value={}),                 patch.object(climb_assembly,'reconcile_inventory') as reconcile:
            for _ in range(6):
                state,result=recovery.process(job)
                self.assertEqual(state,'waiting');self.assertEqual(result['retryOn'],'owner_capability_change')
                self.assertEqual(result['retryAfterSeconds'],900)
            self.enabled=True
            self.assertEqual(recovery.process(job)[0],'completed');self.assertEqual(sender.call_count,7)
            self.assertEqual(recovery.process(job)[0],'completed');self.assertEqual(sender.call_count,7)
            self.assertEqual(reconcile.call_count,2)
            job['input']['payloadSha256']='0'*64
            self.assertEqual(recovery.process(job)[0],'blocked');self.assertEqual(sender.call_count,7)

if __name__=='__main__':unittest.main()
