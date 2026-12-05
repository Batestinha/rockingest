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
          CREATE TEMP TABLE climb_assemblies(version_id uuid,subject_id uuid,climb_id text);
          CREATE TEMP TABLE climb_outbox(version_id uuid,climb_id text,payload_sha256 text,revision int,receipt jsonb,state text);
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
        self.db.execute('INSERT INTO climb_assemblies VALUES(%s,%s,%s)',(self.edition,self.subject,prior_subject))
        self.db.execute('INSERT INTO climb_outbox VALUES(%s,%s,%s,1,%s,\'delivered\')',
                        (self.edition,prior_subject,'a'*64,Jsonb({'payloadSha256':'a'*64})))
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

    def test_actual_retained_cut_legacy_readback(self):
        paths=os.environ.get('TEST_WEBSITE_CONTINUITY_ACTUAL_CUTS','').split(':')
        if len(paths)!=2:
            self.skipTest('optional exact two genuine W cut files')
        first,second=(Path(p).read_bytes() for p in paths)
        self.assertEqual(hashlib.sha256(first).hexdigest(),'2954487702e49db88e3acaae0003387971ea2e2aaef4722ea1ad31eaa9cb9e95')
        self.assertEqual(hashlib.sha256(second).hexdigest(),'00cb3ebfd3b37b9b2ed9fb1e3c5dd631d9659e413269e4e2ee6f67d3f5f88ab0')
        prior,after=json.loads(first),json.loads(second)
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
        # The postcut retains the new stage-zero ID and count, not its immutable
        # JSON. This intentionally reconstructed preview is NOT genuine bytes.
        # The historical optical unit is the exact retained raw prior projection.
        preview={'section':section,'basis':'reconstructed-current-preview','stage':0,'unresolved':[],
                 'entries':[{'subjectId':e.get('subjectId'),'place':e['place'],'number':e['number'],
                             'name':e['name'],'appearances':[]} for e in data['entries']]}
        self.db.execute('INSERT INTO units(id,version_id,kind,input_key,input) VALUES(%s,%s,%s,%s,%s)',
                        (new['id'],self.edition,'source_entry_inventory',new['digest'],Jsonb(preview)))
        self.db.execute('INSERT INTO source_import_sections(version_id,section,inventory_id) VALUES(%s,%s,%s)',
                        (self.edition,section,new['id']))
        summary=continuity.summary(self.db,self.edition,section)
        self.assertEqual((summary['current']['inventoryId'],summary['retainedOptical']['inventoryId']),
                         (new['id'],old['id']))
        history=continuity.historical(self.db,self.edition,section,old['id'],offset=0,limit=102)
        views=[v for e in history['entries'] for v in e['appearances']]
        self.assertEqual((len(history['entries']),len(views),sum(v.get('trace')=='verified' for v in views)),(102,210,125))
        self.assertTrue(all('publicationCheck' not in v and 'absenceChecked' not in v for v in views))
