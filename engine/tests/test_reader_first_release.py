import os
import json
from copy import deepcopy
from pathlib import Path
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

    def test_marked_current_sector_requires_all_capabilities_and_requeues_once(self):
        sample,entry,scope=MarkedOrdinaryAdmission().fixture()
        old=scope['section'];new=fixture.SECTOR
        def replace(value):
            if isinstance(value,str):return value.replace(old,new)
            if isinstance(value,list):return [replace(v) for v in value]
            if isinstance(value,dict):return {k:replace(v) for k,v in value.items()}
            return value
        entry,scope=replace(entry),replace(scope)
        proof=entry['websiteCliffAssociation']
        proof.update(sourceId=str(self.source),editionId=str(self.version),originalSha256=fixture.ORIGINAL)
        scope['originalSha256']=fixture.ORIGINAL
        scope['evidenceSha256']=digest({k:v for k,v in scope.items() if k!='evidenceSha256'})
        self.inventory={'section':fixture.SECTOR,'stage':3,'captureScope':scope,'entries':[entry]}
        with self.connect() as db:
            db.execute('UPDATE units SET input=%s WHERE id=%s',(Jsonb(self.inventory),self.scope['inventoryId']))
            self.baseline['application/zip']=fixture.NEW
            self.assertEqual(release.admit(db,commissioned=True),[])
            [created]=release.admit(db,commissioned=True,marked_commissioned=True)
            self.assertEqual(release.admit(db,commissioned=True,marked_commissioned=True),[])
        with patch.dict(os.environ,ROCKINGEST_QUALIFICATION_SOURCE_EDITION=str(self.version)):
            self.assertTrue(source_imports.once(lambda job:('blocked',{'reason':'source_requirements_outstanding'})))
        with self.connect() as db:
            self.assertEqual(release.admit(db,commissioned=True,marked_commissioned=True),[])
        new=next(r for r in self.jobs() if str(r['id'])==created['jobId'])
        self.assertEqual(new['input']['reader'],fixture.NEW)
        self.assertEqual(new['attempts'],1)

class MarkedOrdinaryAdmission(unittest.TestCase):
    def fixture(self):
        source,edition,subject,cliff=[str(uuid4()) for _ in range(4)]
        section='https://fixture.test/example'
        pages=[{'url':section+'/'+lang,'sha256':h*64,'language':lang} for lang,h in [('en','a'),('pt','b')]]
        image={'url':section+'/sheet.jpg','sha256':'c'*64}
        citations=[{'sourceUrl':p['url'],'sourceSha256':p['sha256'],'language':p['language']} for p in pages]
        proof={'sourceId':source,'editionId':edition,'sourceSubjectId':subject,'cliffSourceSubjectId':cliff,
             'originalSha256':'d'*64,'section':section,'number':'3','name':'Invented source row','cliffName':'Invented wall',
             'publisherRows':[{'record':{'sourceRowId':'same-publisher-row'},'locator':c} for c in citations],
             'original':{'heading':'Invented wall','printedRow':{'number':'3'},'panelId':'panel','trace':'blocked',
                 'traceRequirementId':str(uuid4()),'galleryCitations':citations,'imageUrl':image['url'],'originalSha256':image['sha256']}}
        entry={'subjectId':subject,'number':'3','name':'Invented source row','assemblyErrors':['physical_rock_unresolved'],
               'websiteCliffAssociation':proof}
        scope={'complete':True,'holds':[],'section':section,'originalSha256':'d'*64,'pages':pages,'images':[image]}
        scope['evidenceSha256']=digest(scope)
        row={'inventory':{'stage':3,'captureScope':scope,'entries':[entry]},'input':{'reader':'old','section':section,'sha256':'d'*64},
             'source_id':source,'version_id':edition,'source_sha':'d'*64,'section':section}
        return row,entry,scope
    def test_only_exact_current_marked_candidate_wakes_new_reader(self):
        row,entry,scope=self.fixture()
        self.assertFalse(release.eligible(row,'new'))
        self.assertTrue(release.eligible(row,'new',marked=True))
        self.assertFalse(release.eligible(row,'old',marked=True))
        for variant in ('source','edition','wrong_row','wrong_panel','wrong_number','accepted','verified_rock','wrong_image','wrong_page','withheld_review'):
            altered=deepcopy(row);e=altered['inventory']['entries'][0];p=e['websiteCliffAssociation']
            if variant=='source':p['sourceId']=str(uuid4())
            if variant=='edition':p['editionId']=str(uuid4())
            if variant=='wrong_row':p['sourceSubjectId']=str(uuid4())
            if variant=='wrong_panel':p['original']['heading']='different'
            if variant=='wrong_number':p['original']['printedRow']['number']='7'
            if variant=='accepted':e['ownerReceipt']={'id':str(uuid4())}
            if variant=='verified_rock':e['rock']={'name':'verified already'}
            if variant=='wrong_image':p['original']['originalSha256']='e'*64
            if variant=='wrong_page':p['publisherRows'][0]['locator']['sourceSha256']='e'*64
            if variant=='withheld_review':altered['input']['readerApproval']={'id':str(uuid4())}
            with self.subTest(variant=variant):self.assertFalse(release.eligible(altered,'new',marked=True))

    @unittest.skipUnless(os.environ.get('ROCKINGEST_MARKED_ADMISSION_DOSSIER'),'requires independent retained source dossier')
    def test_actual_source_projection_admits_but_not_without_live_capability(self):
        p=Path(os.environ['ROCKINGEST_MARKED_ADMISSION_DOSSIER'])
        raw=json.loads(p.read_bytes());scope,=json.loads((p.parent/'scopes.json').read_bytes())
        entry=raw['currentInventoryEntry'];v=raw['source']
        row={'inventory':{'stage':3,'captureScope':scope,'entries':[entry]},
             'input':{'reader':'old','section':scope['section'],'sha256':v['sha256']},
             'source_id':v['source_id'],'version_id':v['id'],'source_sha':v['sha256'],'section':scope['section']}
        self.assertFalse(release.eligible(row,'new'))
        self.assertTrue(release.eligible(row,'new',marked=True))
        self.assertFalse(release.eligible(row,'old',marked=True))
