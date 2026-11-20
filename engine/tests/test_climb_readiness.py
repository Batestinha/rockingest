"""Current climb obligations exclude withdrawn facts and retired inventories."""
import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from rockingest_engine.climb_readiness import settled_subjects


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class CurrentClimbReadiness(unittest.TestCase):
    def setUp(self):
        url=urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname,('localhost','127.0.0.1','database-test'))
        self.assertEqual(url.path,'/rockingest_test')
        self.db=psycopg.connect(os.environ['ENGINE_DATABASE_URL'],row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''
            CREATE TEMP TABLE entities(key text,version_id uuid,citation jsonb DEFAULT '{}');
            CREATE TEMP TABLE evidence_anchors(id text,interpretation_id uuid);
            CREATE TEMP TABLE source_entity_bindings(entity_key text,source_subject_id uuid);
            CREATE TEMP TABLE facts(id uuid,version_id uuid,subject_key text,page_id uuid,field text,
                fact_sha256 text,ready boolean DEFAULT true,superseded boolean DEFAULT false,removed boolean DEFAULT false);
            CREATE TEMP TABLE decisions(fact_id uuid,fact_sha256 text,decision text,request_id uuid,actor_id uuid,
                id uuid DEFAULT gen_random_uuid());
            CREATE TEMP TABLE withdrawn_approvals(decision_id uuid);
            CREATE TEMP TABLE decision_requests(id uuid,state text,input jsonb DEFAULT '{}');
            CREATE TEMP TABLE deliveries(id uuid,state text);
            CREATE TEMP TABLE retired_reviewers(user_id uuid);
            CREATE TEMP TABLE interpretation_units(id uuid,version_id uuid,state text,revision_id uuid,evidence_blob text,page_ids jsonb);
            CREATE TEMP TABLE interpretation_publications(interpretation_id uuid,fact_id uuid);
            CREATE TEMP TABLE interpretation_projection_heads(interpretation_id uuid PRIMARY KEY,
                revision_id uuid,evidence_blob text,policy text,active_fact_ids jsonb,pending_fact_ids jsonb,required_targets jsonb);
            CREATE TEMP TABLE interpretation_reconciliations(interpretation_id uuid,subject_key text,
                protocol text DEFAULT 'native-field-reconciliation-v1',field text DEFAULT 'name');
            CREATE TEMP TABLE units(version_id uuid,kind text,receipt jsonb,input jsonb);
        ''')
        self.version,self.subject,self.page,self.fact,self.root,self.revision=[str(uuid4()) for _ in range(6)]
        self.db.execute('INSERT INTO entities(key,version_id) VALUES(%s,%s)',(self.subject,self.version))
        self.db.execute('INSERT INTO source_entity_bindings VALUES(%s,%s)',(self.subject,self.subject))
        self.db.execute("INSERT INTO facts(id,version_id,subject_key,page_id,field,fact_sha256) VALUES(%s,%s,%s,%s,'name','current')",
                        (self.fact,self.version,self.subject,self.page))
        request=str(uuid4())
        self.db.execute("INSERT INTO decision_requests VALUES(%s,'committed')",(request,))
        self.db.execute("INSERT INTO decisions VALUES(%s,'current','approved',%s)",(self.fact,request))
        self.packet={'targets':['source'],'anchors':[]}
        self.graph={'entities':[{'id':'rock','kind':'boulder','name':'Rock','label':'','parentId':None,
            'evidence':['source'],'definitionEvidence':['source']}],'claims':[],'features':[],'coverage':[]}
        self.checks={'entity:rock':'pending'}
        for mocked in (
            patch('rockingest_engine.blobs.read',return_value=json.dumps(self.packet).encode()),
            patch('rockingest_engine.interpretation.graph_for',return_value=self.graph),
            patch('rockingest_engine.interpretation.check_status',return_value=({},self.checks)),
            patch('rockingest_engine.interpretation_publish.projected_identities',return_value={'rock':{'key':self.subject}}),
        ):
            mocked.start();self.addCleanup(mocked.stop)

    def ready(self):
        return self.subject in settled_subjects(self.db,self.version,[self.subject])

    def root_row(self,state='excluded',revision=None,pages=None):
        self.db.execute('INSERT INTO interpretation_units VALUES(%s,%s,%s,%s,\'fixture\',%s)',
            (self.root,self.version,state,revision,json.dumps([self.page] if pages is None else pages)))

    def test_withdrawn_unapproved_observation_does_not_hold_current_climb(self):
        old=str(uuid4())
        self.db.execute("INSERT INTO facts(id,version_id,subject_key,page_id,field,fact_sha256,ready,removed) VALUES(%s,%s,%s,%s,'subject_relation','old',false,true)",
            (old,self.version,self.subject,self.page))
        self.assertTrue(self.ready())
        self.db.execute('UPDATE facts SET removed=false WHERE id=%s',(old,))
        self.assertFalse(self.ready(),'A current unverified relationship still blocks delivery')

    def test_withdrawn_page_does_not_wait_for_its_old_calibration(self):
        old,page=str(uuid4()),str(uuid4())
        self.db.execute("INSERT INTO facts(id,version_id,subject_key,page_id,field,fact_sha256,removed) VALUES(%s,%s,%s,%s,'latitude','old',true)",
            (old,self.version,self.subject,page))
        self.db.execute("INSERT INTO units VALUES(%s,'map_calibration',NULL,%s)",(self.version,json.dumps({'pageId':page})))
        self.assertTrue(self.ready())

    def test_retired_page_inventory_does_not_reopen_discovery(self):
        self.root_row()
        self.assertTrue(self.ready())
        self.db.execute("UPDATE interpretation_units SET state='pending'")
        self.assertFalse(self.ready(),'Current page discovery remains required')

    def test_retired_comparison_does_not_reopen_subject_verification(self):
        self.root_row(revision=self.revision,pages=[])
        self.db.execute('INSERT INTO interpretation_reconciliations(interpretation_id,subject_key) VALUES(%s,%s)',(self.root,self.subject))
        self.assertTrue(self.ready())
        self.db.execute("UPDATE interpretation_units SET state='verifying'")
        self.assertFalse(self.ready(),'A current comparison still requires its native checks')

    def test_a_reading_that_could_not_finish_holds_visibly_until_marked(self):
        # The user, 2026-11-20: "hold until marked". A reading settled at its bound holds what it did not verify, as
        # held:<root>, and as withheld too where an identity check rejected it. Under 'settle' its uncertain records
        # are review questions instead, and only the withheld one holds.
        self.db.execute('ALTER TABLE interpretation_units ADD COLUMN settled_revision_id uuid')
        self.db.execute('ALTER TABLE interpretation_units ADD COLUMN settled_reason text')
        self.root_row(state='complete',revision=self.revision)
        self.db.execute('UPDATE interpretation_units SET settled_revision_id=revision_id')
        self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s)',(self.root,self.fact))
        issues,mode=[],['hold']
        def reasons():
            why={}
            self.assertNotIn(self.subject,settled_subjects(self.db,self.version,[self.subject],why=why))
            return why[self.subject]
        with patch('rockingest_engine.interpretation.check_status',return_value=({'entity:rock':'h'},self.checks)), \
                patch('rockingest_engine.interpretation.findings',side_effect=lambda db,identifier:list(issues)), \
                patch('rockingest_engine.knowledge.validate',return_value=[]), \
                patch('rockingest_engine.interpretation_budget.settlement_mode',side_effect=lambda db:mode[0]):
            self.assertEqual(reasons(),{'held:'+self.root},'settled before the user chose hold: held the same way')
            mode[0]='settle'
            self.assertTrue(self.ready(),'under settle its uncertain rock is a review question, not work')
            issues.append({'target':'entity:rock','code':'identity','property':'record','origin':'semantic',
                           'reason':'Another reading gives this rock a different key.'})
            self.assertEqual(reasons(),{'withheld'})
            mode[0]='hold'
            self.assertEqual(reasons(),{'held:'+self.root,'withheld'})
            self.db.execute("UPDATE interpretation_units SET settled_revision_id=NULL,settled_reason='held:interpretation_review_loop'")
            self.assertEqual(reasons(),{'held:'+self.root,'withheld'},'a reading held at its bound')
            self.db.execute("UPDATE interpretation_units SET state='verifying'")
            self.assertEqual(reasons(),{'open'},'a reopened reading holds it as work')

    def test_live_publication_from_retired_root_keeps_its_native_checks(self):
        self.root_row(revision=self.revision)
        self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s)',(self.root,self.fact))
        self.assertFalse(self.ready())
        self.checks['entity:rock']='accepted'
        self.assertTrue(self.ready())

    def test_optional_field_comparison_does_not_reopen_its_read_only_identity_context(self):
        self.root_row(state='verifying')
        self.db.execute("INSERT INTO interpretation_reconciliations(interpretation_id,subject_key,field) VALUES(%s,%s,'grade')",(self.root,self.subject))
        self.assertTrue(self.ready(),'An unstarted optional comparison is not fresh source discovery')
        self.db.execute('UPDATE interpretation_units SET revision_id=%s',(self.revision,))
        self.assertTrue(self.ready(),'A grade comparison cannot change its copied subject closure')
        self.db.execute("UPDATE interpretation_reconciliations SET field='location_description'")
        self.assertFalse(self.ready(),'Whereabouts are required and retain independent verification')
        self.db.execute("UPDATE interpretation_reconciliations SET field='grade',protocol=NULL")
        self.assertFalse(self.ready(),'Only the strict one-field native protocol has this scope')

    def test_optional_comparison_cannot_bypass_requested_source_identity_recheck(self):
        self.root_row(state='verifying',revision=self.revision)
        self.db.execute("INSERT INTO interpretation_reconciliations(interpretation_id,subject_key,field) VALUES(%s,%s,'opened_at')",(self.root,self.subject))
        self.assertTrue(self.ready())
        self.db.execute("INSERT INTO interpretation_units VALUES(%s,%s,'verifying',%s,'source',%s)",
            (str(uuid4()),self.version,str(uuid4()),json.dumps([self.page])))
        self.assertFalse(self.ready(),'The original source must still verify its actual identity change')

    def test_scheduling_hints_use_exact_missing_checks_without_altering_readiness(self):
        self.root_row(state='verifying',revision=self.revision)
        self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s)',(self.root,self.fact))
        pending={}
        self.assertNotIn(self.subject,settled_subjects(self.db,self.version,[self.subject],pending_work=pending))
        self.assertEqual(pending,{self.subject:{self.root:{'revisionId':self.revision,'targets':['entity:rock']}}})
        self.checks['entity:rock']='accepted'
        pending={}
        self.assertIn(self.subject,settled_subjects(self.db,self.version,[self.subject],pending_work=pending))
        self.assertEqual(pending,{})

    def test_context_mentions_and_optional_comparisons_do_not_claim_shared_climb_priority(self):
        self.root_row(state='verifying',revision=self.revision)
        self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s)',(self.root,self.fact))
        self.graph['entities'][0]['definitionEvidence']=[]
        pending={}
        settled_subjects(self.db,self.version,[self.subject],pending_work=pending)
        self.assertEqual(pending,{})
        self.graph['entities'][0]['definitionEvidence']=['source']
        self.db.execute("INSERT INTO interpretation_reconciliations(interpretation_id,subject_key,field) VALUES(%s,%s,'grade')",(self.root,self.subject))
        pending={}
        settled_subjects(self.db,self.version,[self.subject],pending_work=pending)
        self.assertEqual(pending,{})

    def test_registered_parent_without_facts_keeps_its_defining_original_in_the_climb_queue(self):
        self.db.execute('DELETE FROM facts')
        self.root_row(state='verifying',revision=self.revision,pages=[])
        self.db.execute('UPDATE entities SET citation=%s',
                        (json.dumps({'locator':{'anchorId':'source'}}),))
        self.db.execute('INSERT INTO evidence_anchors VALUES(%s,%s)',('source',self.root))
        pending={}
        self.assertNotIn(self.subject,settled_subjects(self.db,self.version,[self.subject],pending_work=pending))
        self.assertEqual(pending[self.subject][self.root]['targets'],['entity:rock'])
        self.checks['entity:rock']='accepted'
        self.assertTrue(self.ready())
        self.checks['entity:rock']='pending'
        self.graph['entities'][0]['definitionEvidence']=[]
        self.assertTrue(self.ready(),'A context mention is not a defining-source obligation')
        self.graph['entities'][0]['definitionEvidence']=['source']
        self.db.execute("UPDATE interpretation_units SET state='excluded'")
        self.assertTrue(self.ready(),'Retired inventories do not hold unpublished identities')

    def test_accepted_child_exposes_its_actual_unverified_parent_as_required_work(self):
        self.root_row(state='verifying',revision=self.revision)
        self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s)',(self.root,self.fact))
        self.graph['entities'][0]['parentId']='sector'
        self.graph['entities'].append({**self.graph['entities'][0], 'id':'sector',
            'kind':'sector','name':'Sector','parentId':None})
        self.checks.update({'entity:rock':'accepted','entity:sector':'rejected'})
        pending={}
        self.assertNotIn(self.subject,settled_subjects(self.db,self.version,[self.subject],pending_work=pending))
        self.assertEqual(pending[self.subject][self.root]['targets'],['entity:rock','entity:sector'],
                         'Scheduling must expose the parent which actually prevents verified ancestry')
        self.assertEqual(self.checks,{'entity:rock':'accepted','entity:sector':'rejected'})

    def test_multiple_local_references_to_one_subject_keep_every_missing_target(self):
        self.root_row(state='verifying',revision=self.revision)
        self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s)',(self.root,self.fact))
        self.graph['entities'].append({**self.graph['entities'][0],'id':'alias'})
        pending={}
        with patch('rockingest_engine.interpretation_publish.projected_identities',return_value={
                'rock':{'key':self.subject},'alias':{'key':self.subject}}):
            settled_subjects(self.db,self.version,[self.subject],pending_work=pending)
        self.assertEqual(pending[self.subject][self.root]['targets'],['entity:alias','entity:rock'])

    def test_removed_observation_waits_for_coverage_even_when_subject_is_gone_from_draft(self):
        from rockingest_engine.current_publications import POLICY
        self.root_row(state='verifying',revision=self.revision)
        self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s)',(self.root,self.fact))
        self.db.execute('INSERT INTO interpretation_projection_heads VALUES(%s,%s,\'fixture\',%s,%s,%s,%s)',
            (self.root,self.revision,POLICY,json.dumps([self.fact]),json.dumps([self.fact]),json.dumps(['coverage:source'])))
        self.graph['entities']=[]
        pending={}
        with patch('rockingest_engine.interpretation_publish.projected_identities',return_value={}):
            self.assertNotIn(self.subject,settled_subjects(self.db,self.version,[self.subject],pending_work=pending))
        self.assertEqual(pending[self.subject][self.root]['targets'],['coverage:source'])

    def test_retired_projection_does_not_reopen_its_former_subject(self):
        from rockingest_engine.current_publications import POLICY
        self.root_row(revision=self.revision)
        self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s)',(self.root,self.fact))
        self.db.execute("INSERT INTO interpretation_projection_heads VALUES(%s,%s,'fixture',%s,'[]','[]','[]')",
                        (self.root,self.revision,POLICY))
        self.assertTrue(self.ready())
        self.assertEqual(self.db.execute('SELECT count(*) n FROM decisions').fetchone()['n'],1)
