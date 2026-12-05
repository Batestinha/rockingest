"""Exercise the genuine pointer SQL and historical read boundary on disposable PostgreSQL."""
import hashlib
import json
import os
from pathlib import Path
from unittest import TestCase,skipUnless
from uuid import uuid4

from psycopg import connect
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rockingest_engine import source_appearances,website_inventory_continuity as continuity
from website_inventory_progress import inventory


@skipUnless(os.environ.get('TEST_WEBSITE_CONTINUITY_DATABASE_URL'),'explicit disposable PostgreSQL required')
class TestInventoryContinuity(TestCase):
    def setUp(self):
        self.db=connect(os.environ['TEST_WEBSITE_CONTINUITY_DATABASE_URL'],row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''
          CREATE TEMP TABLE engine_schema(version integer PRIMARY KEY);
          CREATE TEMP TABLE versions(id uuid PRIMARY KEY,source_id uuid,sha256 text,media_type text,current bool);
          CREATE TEMP TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,input_key text,input jsonb,
             ordinal bigserial,UNIQUE(version_id,kind,input_key));
          CREATE TEMP TABLE source_import_sections(version_id uuid,section text,inventory_id uuid,
             updated_at timestamptz DEFAULT now(),PRIMARY KEY(version_id,section));
          CREATE TEMP TABLE climb_assemblies(id uuid PRIMARY KEY,version_id uuid,subject_id uuid,climb_id text);
          CREATE TEMP TABLE climb_outbox(id uuid PRIMARY KEY,assembly_id uuid,source_id uuid,version_id uuid,climb_id text,payload_sha256 text,revision int,receipt jsonb,state text,payload jsonb);
          CREATE TEMP TABLE climb_requirements(version_id uuid,kind text,state text,id uuid,resource_key text,input jsonb,
             receipt jsonb,updated_at timestamptz);
          CREATE TEMP TABLE climb_reconciliation(source_id uuid,publication_observation jsonb);
          CREATE TEMP TABLE source_import_runs(version_id uuid,input jsonb,state text,attempts int,due_at timestamptz,
             outcome jsonb,updated_at timestamptz)
        ''')
        migration=Path(continuity.__file__).with_name('migration_077.sql').read_text()
        self.db.execute(migration)
        self.source,self.edition=uuid4(),uuid4()
        self.db.execute("INSERT INTO versions VALUES(%s,%s,%s,'application/zip',true)",(self.edition,self.source,'c'*64))
        self.section='https://publisher.invalid/sector'
        self.subject=uuid4()
        self.entry={'subjectId':str(self.subject),'place':'A','number':'1','name':'Original',
                    'appearances':[]}

    def write(self,basis,stage,evidence=None,*,version=None,section=None,entries=None):
        return inventory(self.db,version or self.edition,section or self.section,
                         entries if entries is not None else [self.entry],[],basis=basis,stage=stage,
                         source_evidence_basis=evidence)
    def read(self):
        return continuity.summary(self.db,self.edition,self.section)

    def test_genuine_sql_legacy_stages_crossed_inputs_and_no_proof_reactivation(self):
        old=self.write('old',3)
        optical=self.write('newer-legacy',1)
        self.write('other',3,section='other')
        prior_subject=str(uuid4())
        assembly=uuid4()
        self.db.execute('INSERT INTO climb_assemblies VALUES(%s,%s,%s,%s)',(assembly,self.edition,self.subject,prior_subject))
        seal=uuid4()
        payload={'idempotencyKey':str(seal),'sourceDocumentId':str(self.edition),'sourceId':str(self.source),'sourceSha256':'c'*64,
                 'assembly':{'id':str(assembly)},'revisionId':'revision1','operation':'UPSERT',
                 'records':[{'id':prior_subject,'fields':{'sources':[{'sourceId':str(self.source),'subjectId':str(self.subject)}]}}]}
        receipt={'idempotencyKey':str(seal),'payloadSha256':'a'*64,'operation':'UPSERT','climbId':prior_subject,'revision':1,'revisionId':'revision1'}
        self.db.execute("INSERT INTO climb_outbox VALUES(%s,%s,%s,%s,%s,%s,1,%s,'delivered',%s)",
                        (seal,assembly,self.source,self.edition,prior_subject,'a'*64,Jsonb(receipt),Jsonb(payload)))
        preview=self.write('fresh',0,'b'*64)
        state=self.read()
        self.assertEqual((state['current']['inventoryId'],state['state']),(preview,'refresh_pending'))
        self.assertEqual(state['retainedOptical']['inventoryId'],optical)
        self.assertEqual(state['retainedSettled']['inventoryId'],old)
        self.assertEqual(state['retainedOptical']['sourceEvidenceRelation'],'unknown')
        report=source_appearances.report(self.db,self.source,self.edition,section=self.section)
        self.assertEqual((report['received'],report['priorReceivedDuringRefresh'],report['allViewsChecked']),(0,1,0))
        self.assertIsNone(report['entries'][0]['ownerReceipt'])
        self.assertEqual(report['entries'][0]['priorOwnerReceipt']['binding'],'historical_same_edition_subject')
        history=source_appearances.report(self.db,self.source,self.edition,section=self.section,history_inventory=optical)
        self.assertEqual((history['state'],history['currentInventoryId'],history['inventory']['inventoryId']),
                         ('historical_not_current',preview,optical))
        self.assertNotIn('ownerReceipt',history['entries'][0])
        self.assertEqual(history['sameEditionAcknowledgments'][0]['climbId'],prior_subject)
        # Actual stage-zero rows may have no subject identity; retained receipt
        # counts must still describe old source-bound rows, never guess by name.
        no_subject=self.write('fresh-anonymous',0,'b'*64,entries=[{k:v for k,v in self.entry.items() if k!='subjectId'}])
        current=source_appearances.report(self.db,self.source,self.edition,section=self.section)
        self.assertEqual((current['sections'][0]['inventoryContinuity']['current']['inventoryId'],
                          current['priorReceivedDuringRefresh'],current['received']),(no_subject,1,0))
        self.assertIsNone(current['entries'][0]['priorOwnerReceipt'])
        wrong={**payload,'assembly':{'id':str(uuid4())}}
        self.db.execute('UPDATE climb_outbox SET payload=%s',(Jsonb(wrong),))
        self.assertEqual(source_appearances.report(self.db,self.source,self.edition,section=self.section)['priorReceivedDuringRefresh'],0)
        self.db.execute('UPDATE climb_outbox SET payload=%s',(Jsonb(payload),))
        # A fresh changed source basis may legitimately advance; the original
        # stage-zero unit cannot be reactivated by a duplicate.
        preview=self.write('fresh-current',0,'b'*64)

        for wrong in (preview,uuid4()):
            with self.assertRaises(LookupError):continuity.historical(self.db,self.edition,self.section,wrong,offset=0,limit=1)
        self.write('fresh',0,'b'*64)
        self.write('old',3)
        self.assertEqual(self.read()['current']['inventoryId'],preview)
        new=self.write('fresh',1,'b'*64)
        self.assertEqual((self.read()['state'],self.read()['current']['inventoryId']),('optics_current_delivery_pending',new))
        self.write('fresh',0,'b'*64)
        self.assertEqual(self.read()['current']['inventoryId'],new)
        final=self.write('fresh',3,'b'*64)
        self.assertEqual((self.read()['state'],self.read()['current']['inventoryId']),('current',final))
        replacement=self.write('fresh',0,'d'*64)
        self.assertEqual(self.read()['state'],'refresh_pending')
        self.assertEqual(self.read()['retainedSettled']['sourceEvidenceRelation'],'different')
        self.assertEqual(self.read()['current']['inventoryId'],replacement)

    def test_actual_g2_five_sealed_envelopes_four_heads(self):
        path=os.environ.get('TEST_WEBSITE_CONTINUITY_G2_CUT')
        if not path:
            self.skipTest('optional exact genuine G2 owner-acknowledged source cut')
        raw=Path(path).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),'f24be0a6966bdbc317ea33aecd122139f73417ebb33c37ed62860069402b2c14')
        producer=json.loads(raw)['producer']
        roster={entry['climbId']:entry['subjectId'] for entry in producer['entries'] if entry.get('climbId')}
        received=producer['outbox']
        self.assertEqual(len(received),5)
        first=received[0]['payload']
        source,version,sha=first['sourceId'],first['sourceDocumentId'],first['sourceSha256']
        self.db.execute("INSERT INTO versions VALUES(%s,%s,%s,'application/zip',true)",(version,source,sha))
        for unit in received:
            p,receipt=unit['payload'],unit['receipt']
            climb=unit['climb_id']
            root,=[r for r in p['records'] if r['id']==climb]
            subject,=[ref['subjectId'] for ref in root['fields']['sources'] if ref['sourceId']==source]
            self.assertEqual(subject,roster[climb])
            self.assertEqual(p['idempotencyKey'],unit['id'])
            self.assertEqual(receipt['payloadSha256'],unit['payload_sha256'])
            assembly=p['assembly']['id']
            self.db.execute("INSERT INTO climb_assemblies VALUES(%s,%s,%s,%s)",(assembly,version,subject,climb))
            self.db.execute("INSERT INTO climb_outbox VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            (unit['id'],assembly,source,version,climb,unit['payload_sha256'],unit['revision'],
                             Jsonb(receipt),unit['state'],Jsonb(p)))
        heads=continuity.acknowledged_subjects(self.db,source,version,roster.values())
        self.assertEqual(len(heads),4)
        self.assertEqual(sorted(v['revision'] for v in heads.values()),[1,1,1,2])
        self.assertEqual({v['climbId'] for v in heads.values()},{unit['climb_id'] for unit in received})
        # Temporary DB negative controls use a genuine payload as their starting point.
        target=received[-1]
        subject=roster[target['climb_id']]
        p=target['payload']
        altered=json.loads(json.dumps(p))
        next(r for r in altered['records'] if r['id']==target['climb_id'])['fields']['sources'].append(
            {'sourceId':source,'subjectId':str(uuid4())})
        self.db.execute("UPDATE climb_outbox SET payload=%s WHERE id=%s",(Jsonb(altered),target['id']))
        self.assertNotIn(subject,continuity.acknowledged_subjects(self.db,source,version,roster.values()))
        self.db.execute("UPDATE climb_outbox SET payload=%s WHERE id=%s",(Jsonb(p),target['id']))
        # A delivered withdrawal and two equal maximum revisions both fail closed.
        sealed=self.db.execute("SELECT * FROM climb_outbox WHERE id=%s",(target['id'],)).fetchone()
        for duplicate in (True,False):
            extra=uuid4()
            p2={**p,'idempotencyKey':str(extra),'revisionId':'new-revision','operation':'UPSERT' if duplicate else 'WITHDRAW'}
            rev=sealed['revision'] if duplicate else sealed['revision']+1
            ack={**sealed['receipt'],'idempotencyKey':str(extra),'revisionId':'new-revision','operation':p2['operation'],'revision':rev}
            self.db.execute("INSERT INTO climb_outbox VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'delivered',%s)",
                            (extra,sealed['assembly_id'],source,version,target['climb_id'],sealed['payload_sha256'],rev,Jsonb(ack),Jsonb(p2)))
            self.assertNotIn(subject,continuity.acknowledged_subjects(self.db,source,version,roster.values()))
            self.db.execute("DELETE FROM climb_outbox WHERE id=%s",(extra,))

    def test_actual_retained_cut_legacy_readback(self):
        paths=os.environ.get('TEST_WEBSITE_CONTINUITY_ACTUAL_CUTS','').split(':')
        if len(paths)!=3:
            self.skipTest('optional exact three genuine W cut files')
        first,second,third=(Path(p).read_bytes() for p in paths)
        self.assertEqual(hashlib.sha256(first).hexdigest(),'2954487702e49db88e3acaae0003387971ea2e2aaef4722ea1ad31eaa9cb9e95')
        self.assertEqual(hashlib.sha256(second).hexdigest(),'00cb3ebfd3b37b9b2ed9fb1e3c5dd631d9659e413269e4e2ee6f67d3f5f88ab0')
        self.assertEqual(hashlib.sha256(third).hexdigest(),'49a2f7675ead13a6b087d39aa4d1c38c87d0b4ebdbf1be726e460a235e6776f0')
        prior,after,current=json.loads(first),json.loads(second),json.loads(third)['current']
        data=prior['currentInput']
        section=data['section']
        old=next(row for row in prior['heads'] if row['section']==section)
        new=next(row for row in after['sectionHeads'] if row['section']==section)
        self.assertEqual((old['entries'],new['entries'],old['stage'],new['stage']),(102,102,'1','0'))
        self.assertEqual((prior['editionId'],prior['sourceId']),(after['sourceRow']['edition'],after['sourceRow']['source']))
        self.assertEqual(len(after['ownerHistory']),prior['priorOwnerVerified'])
        self.assertFalse(after['postFactsCheckpoints'])
        self.assertNotIn('sourceEvidenceBasis',data)
        self.db.execute('INSERT INTO units(id,version_id,kind,input_key,input) VALUES(%s,%s,%s,%s,%s)',
                        (old['id'],self.edition,'source_entry_inventory',old['key'],Jsonb(data)))
        self.assertEqual((current['id'],current['input_key']),(new['id'],new['digest']))
        self.assertEqual(current['source_id'],prior['sourceId'])
        preview=current['input']
        self.assertEqual((preview['stage'],preview['section']),(0,section))
        views=[v for e in preview['entries'] for v in e['appearances']]
        self.assertEqual((len(preview['entries']),len(views),sum(v.get('trace')=='awaiting_reader' for v in views)),(102,210,210))
        self.db.execute('INSERT INTO units(id,version_id,kind,input_key,input) VALUES(%s,%s,%s,%s,%s)',
                        (new['id'],self.edition,'source_entry_inventory',new['digest'],Jsonb(preview)))
        self.db.execute('INSERT INTO source_import_sections(version_id,section,inventory_id) VALUES(%s,%s,%s)',
                        (self.edition,section,new['id']))
        summary=continuity.summary(self.db,self.edition,section)
        self.assertEqual(summary['state'],'refresh_pending')
        self.assertEqual(summary['current']['sourceEvidenceBasis'],preview['sourceEvidenceBasis'])
        self.assertEqual(summary['retainedOptical']['sourceEvidenceRelation'],'unknown')
        self.assertEqual((summary['current']['inventoryId'],summary['retainedOptical']['inventoryId']),
                         (new['id'],old['id']))
        report=source_appearances.report(self.db,self.source,self.edition,section=section,limit=102)
        self.assertEqual((report['identified'],report['allViewsChecked']),(102,0))
        self.assertEqual(sum(v.get('trace')=='awaiting_reader' for e in report['entries'] for v in e['appearances']),210)
        history=continuity.historical(self.db,self.edition,section,old['id'],offset=0,limit=102)
        views=[v for e in history['entries'] for v in e['appearances']]
        self.assertEqual((len(history['entries']),len(views),sum(v.get('trace')=='verified' for v in views)),(102,210,125))
        self.assertTrue(all('publicationCheck' not in v and 'absenceChecked' not in v for v in views))
