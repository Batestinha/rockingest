import os
import unittest
from uuid import uuid4
from unittest.mock import patch
from psycopg.types.json import Jsonb

import test_scoped_reader_updates as fixture
from rockingest_engine import reader_first_release as release, source_imports
from rockingest_engine.db import digest


@unittest.skipUnless(os.environ.get('ROCKINGEST_RECOVERY_TEST_DB_FILE'),'requires private PostgreSQL')
class ReaderFirstRelease(unittest.TestCase):
    def setUp(self):
        # The pre-existing scoped-admission fixture predates the companion receipt column.
        # Its initial setup has no components; create the real column before testing this path.
        with patch.object(source_imports,'scoped_components'):
            fixture.ScopedAdmissionTests.setUp(self)
        with self.connect() as db:
            db.execute("ALTER TABLE units ADD COLUMN receipt jsonb")
            db.execute("ALTER TABLE versions ADD COLUMN capture_closed boolean DEFAULT false")
            db.execute("ALTER TABLE settings ADD COLUMN operation_mode text DEFAULT 'automatic'")
            db.execute("UPDATE source_import_runs SET state='blocked',outcome=%s WHERE id=%s",
                       (Jsonb({'reason':'source_requirements_outstanding'}),self.prior))
            fields={'section':fixture.SECTOR,'originalSha256':fixture.ORIGINAL,'holds':[],'complete':True}
            scope={**fields,'evidenceSha256':digest(fields)}
            proof={'scopeSha256':scope['evidenceSha256']}
            self.inventory={'section':fixture.SECTOR,'stage':3,'captureScope':scope,
                'entries':[{'subjectId':str(uuid4()),'assemblyErrors':['pending_work:location','container_map_assessment_pending:sector'],
                    'websiteLocationProof':{**proof,'proofSha256':digest(proof)}}]}
            db.execute('UPDATE units SET input=%s WHERE id=%s',(Jsonb(self.inventory),self.scope['inventoryId']))

    def jobs(self):
        return fixture.ScopedAdmissionTests.jobs(self)

    def test_only_changed_current_input_is_reconciled_once(self):
        before={str(row['id']):row for row in self.jobs()}
        with self.connect() as db:
            self.assertEqual(release.admit(db,commissioned=True),[])
        self.baseline['application/zip']=fixture.NEW
        with self.connect() as db:
            self.assertEqual(release.admit(db,commissioned=False),[])
            [result]=release.admit(db,commissioned=True)
            self.assertEqual(release.admit(db,commissioned=True),[])
        after={str(row['id']):row for row in self.jobs()}
        self.assertEqual(after[self.prior]['state'],'superseded')
        new=after[result['jobId']]
        self.assertEqual(new['input']['reader'],fixture.NEW)
        self.assertEqual(new['input']['readerFirstAssessmentRecheck']['baselineJobId'],self.prior)
        self.assertEqual(new['input']['linkedMap'],'archived-map')
        self.assertEqual({key:after[key] for key in before if key!=self.prior},{key:before[key] for key in before if key!=self.prior})
        with patch.dict(os.environ,ROCKINGEST_QUALIFICATION_SOURCE_EDITION=str(self.version)):
            def ordinary(row):
                self.assertEqual(str(row['id']),result['jobId'])
                return 'blocked',{'reason':'source_requirements_outstanding'}
            self.assertTrue(source_imports.once(ordinary))
            self.assertFalse(source_imports.once(lambda _: self.fail('unchanged release executed twice')))
        with self.connect() as db:
            self.assertEqual(release.admit(db,commissioned=True),[])
        self.assertEqual(len(self.jobs()),len(before)+1)

    def test_changed_source_or_missing_proof_does_not_wake(self):
        self.baseline['application/zip']=fixture.NEW
        before=self.jobs()
        self.inventory['entries'][0]['websiteLocationProof']['scopeSha256']='2'*64
        with self.connect() as db:
            db.execute('UPDATE units SET input=%s WHERE id=%s',(Jsonb(self.inventory),self.scope['inventoryId']))
            self.assertEqual(release.admit(db,commissioned=True),[])
        self.assertEqual(self.jobs(),before)

    def test_inventory_replacement_before_first_claim_is_fail_closed(self):
        self.baseline['application/zip']=fixture.NEW
        with self.connect() as db:
            [result]=release.admit(db,commissioned=True)
            replacement=uuid4()
            db.execute("INSERT INTO units(id,version_id,kind,input) VALUES(%s,%s,'source_entry_inventory','{}')",(replacement,self.version))
            db.execute('UPDATE source_import_sections SET inventory_id=%s WHERE version_id=%s AND section=%s',
                       (replacement,self.version,fixture.SECTOR))
        with patch.dict(os.environ,ROCKINGEST_QUALIFICATION_SOURCE_EDITION=str(self.version)):
            self.assertFalse(source_imports.once(lambda _:self.fail('stale release executed')))
        self.assertEqual(next(row for row in self.jobs() if str(row['id'])==result['jobId'])['attempts'],0)
