"""Current owner completion, separately from immutable acceptance receipts."""
import inspect
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import climb_assembly as assembly, climb_owner_watch as watch
from rockingest_engine import climb_requirements as requirements, fact_revisions
from rockingest_engine.db import connect, uid
import test_climb_delivery as fixtures


class OwnerCompletionTests(fixtures.ClimbDeliveryTests):
    def _accepted(self):
        f, _, owner, original = self.ready()
        manifest = original['payload']
        receipt = {'schemaVersion': 1, 'contract': 'rocksuite.climb-receipt.v1', 'id': uid(),
                   **{k:manifest[k] for k in ('idempotencyKey','climbId','revisionId','revision','operation')},
                   'payloadSha256':original['payload_sha256'], 'complete':False,
                   'receivedAt':'2026-11-19T00:00:00Z','through':'1'}
        job = uid()
        with connect() as db:
            db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s", (f['source'],))
            db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,state,climb_id,assembly_id,input_sha256,
                generation,queued_generation,completed_generation)
                SELECT %s,%s,%s,%s,'queued',climb_id,id,dependency_sha256,7,7,7 FROM climb_assemblies WHERE id=%s''',
                (job,f['source'],f['version'],f['subject'],original['assembly_id']))
            assembly.accepted(db,original,receipt)
        owner['heads']=[{'climb_id':manifest['climbId'],'revision':manifest['revision'],
                         'revision_id':manifest['revisionId'],'operation':'UPSERT'}]
        owner['imports']=[{'id':manifest['climbId'],'complete':True}]
        return f,job,owner,original,receipt

    def _reconcile(self, f, owner):
        with patch.object(assembly,'snapshot',return_value=owner) as fetch, patch.object(watch,'enqueue') as enqueue:
            inspect.unwrap(watch.reconcile_once)(f['version'])
            fetch.assert_called_once_with(f['source'])
            enqueue.assert_not_called()

    def _assert_state(self, job, state, audit_count):
        with connect() as db:
            row = db.execute('SELECT * FROM climb_work WHERE id=%s',(job,)).fetchone()
            self.assertEqual(row['state'],state)
            events=db.execute("SELECT count(*) n FROM audit WHERE resource_id=%s AND action=%s",
                              (job,'rocksuite.climb_work.owner_completion_reconciled')).fetchone()
            self.assertEqual(events['n'],audit_count)
            return row

    def test_fresh_owner_completion_settles_idle_work_once_and_retains_immutable_receipt(self):
        f,job,owner,outbox,receipt=self._accepted()
        self._reconcile(f,{**owner,'imports':[{'id':outbox['climb_id'],'complete':False}]})
        before=self._assert_state(job,'pending',0)
        self._reconcile(f,owner)
        done=self._assert_state(job,'imported',1)
        self._reconcile(f,owner)
        self.assertEqual(done,self._assert_state(job,'imported',1))
        self.assertEqual(done['generation'],before['generation'])
        self.assertEqual(done['input_sha256'],before['input_sha256'])
        with connect() as db:
            saved=db.execute('SELECT receipt,payload_sha256 FROM climb_outbox WHERE id=%s',(outbox['id'],)).fetchone()
            self.assertEqual(saved,{'receipt':receipt,'payload_sha256':outbox['payload_sha256']})
            self.assertEqual(db.execute('SELECT inventory FROM climb_reconciliation WHERE source_id=%s',
                                       (f['source'],)).fetchone()['inventory'],owner['imports'])

    def test_fresh_owner_completion_preserves_blocked_work_and_newer_sources_or_envelopes(self):
        f,job,owner,outbox,_=self._accepted()
        head=owner['heads'][0]
        for changed in ({**head,'revision_id':uid()}, {**head,'revision':head['revision']+1},
                        {**head,'operation':'WITHDRAW'}):
            self._reconcile(f,{**owner,'heads':[changed]})
            self._assert_state(job,'pending',0)
        with connect() as db:
            db.execute("UPDATE climb_work SET blocker=%s,state='blocked' WHERE id=%s",(Jsonb(["unfinished_subject"]),job))
        self._reconcile(f,owner)
        self._assert_state(job,'blocked',0)
        with connect() as db:
            db.execute("UPDATE climb_work SET blocker='[]',state='pending',generation=8 WHERE id=%s",(job,))
        self._reconcile(f,owner)
        self.assertEqual(self._assert_state(job,'pending',0)['generation'],8)
        with connect() as db:
            db.execute('UPDATE climb_work SET generation=7 WHERE id=%s',(job,))
            need=requirements.require(db,f['version'],f['subject'],'native',{'fixture':True})
            requirements.attach(db,job,7,[need])
        self._reconcile(f,owner)
        self._assert_state(job,'pending',0)
        with connect() as db:
            db.execute('UPDATE climb_dependencies SET blocking=false WHERE work_id=%s',(job,))
            newer_id=uid()
            payload={**outbox['payload'],'idempotencyKey':newer_id,
                     'revision':outbox['revision']+1,'revisionId':uid()}
            db.execute('''INSERT INTO climb_outbox(id,assembly_id,source_id,version_id,climb_id,revision,payload,payload_sha256)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s)''',
                (newer_id,outbox['assembly_id'],f['source'],f['version'],outbox['climb_id'],
                 payload['revision'],Jsonb(payload),fact_revisions.wire_digest(payload)))
        self._reconcile(f,owner)
        self._assert_state(job,'pending',0)
