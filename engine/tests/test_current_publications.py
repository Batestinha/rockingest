"""Historical approvals do not make superseded native readings current."""
import copy
import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rockingest_engine import current_publications as current
from rockingest_engine.climb_assembly import approved_rows


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class ProjectionHeads(unittest.TestCase):
    def setUp(self):
        url=urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname,('localhost','127.0.0.1','database-test'))
        self.assertEqual(url.path,'/rockingest_test')
        self.db=psycopg.connect(os.environ['ENGINE_DATABASE_URL'],row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''
          CREATE TEMP TABLE facts(id uuid PRIMARY KEY,version_id uuid,subject_key text,page_id uuid,
            field text,value jsonb,superseded boolean DEFAULT false);
          CREATE TEMP TABLE interpretation_publications(interpretation_id uuid,target text,fact_id uuid);
          CREATE TEMP TABLE interpretation_projection_heads(interpretation_id uuid PRIMARY KEY,
            revision_id uuid,evidence_blob text,policy text,active_fact_ids jsonb,pending_fact_ids jsonb,
            required_targets jsonb,updated_at timestamptz DEFAULT now());
          CREATE TEMP TABLE source_fact_revisions(id uuid,fact_id uuid,observation_id uuid,revision integer,
            payload jsonb,sha256 text,created_at timestamptz DEFAULT now());
          CREATE TEMP TABLE decisions(id uuid,fact_id uuid,fact_sha256 text,decision text,actor_id uuid,
            evidence_sha256 text,request_id uuid,created_at timestamptz DEFAULT now());
          CREATE TEMP TABLE decision_requests(id uuid,authorization_id uuid,payload_sha256 text,input jsonb,state text);
          CREATE TEMP TABLE deliveries(id uuid,state text);
        ''')
        self.root,self.version,self.subject=[str(uuid4()) for _ in range(3)]
        self.row={'id':self.root,'revision_id':str(uuid4()),'evidence_blob':'source'}
        self.coverage={'coverage:source'}

    def fact(self,target='entity:rock',field='subject_relation',value=None,published=True,key=None):
        identifier,revision,observation,request=[str(uuid4()) for _ in range(4)]
        value=value or {'relation':'parent','targetSourceSubjectId':str(uuid4())}
        self.db.execute('INSERT INTO facts(id,version_id,subject_key,page_id,field,value) VALUES(%s,%s,%s,%s,%s,%s)',
                        (identifier,self.version,key or self.subject,str(uuid4()),field,Jsonb(value)))
        if published:self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s,%s)',(self.root,target,identifier))
        payload={'sourceSubjectId':self.subject,'field':field,'value':value,'citation':{'sourceText':'Synthetic evidence','locator':{}}}
        self.db.execute("INSERT INTO source_fact_revisions(id,fact_id,observation_id,revision,payload,sha256) VALUES(%s,%s,%s,1,%s,'approved')",
                        (revision,identifier,observation,Jsonb(payload)))
        self.db.execute("INSERT INTO decision_requests VALUES(%s,%s,'payload','{}','committed')",(request,str(uuid4())))
        self.db.execute("INSERT INTO decisions(id,fact_id,fact_sha256,decision,actor_id,evidence_sha256,request_id) VALUES(%s,%s,'approved','approved',%s,'source',%s)",
                        (str(uuid4()),identifier,str(uuid4()),request))
        return identifier

    def advance(self,emitted=(),verified=(),deps=None,checks=None,blocked=()):
        current.advance(self.db,self.row,set(emitted),set(verified),deps or {'entity:rock':'new','coverage:source':'coverage'},
                        checks or {'entity:rock':'accepted','coverage:source':'accepted'},set(blocked),self.coverage)

    def active(self):
        return {str(r['id']) for r in self.db.execute('SELECT f.id FROM facts f WHERE '+current.active_sql()).fetchall()}

    def head(self):
        return self.db.execute('SELECT * FROM interpretation_projection_heads WHERE interpretation_id=%s',(self.root,)).fetchone()

    def test_verified_replacement_removes_old_parent_from_assembly_but_preserves_approval(self):
        old=self.fact();new=self.fact();before=self.db.execute('SELECT * FROM decisions ORDER BY id').fetchall()
        self.advance([new],['entity:rock'])
        self.assertEqual(self.active(),{new})
        self.assertEqual(len(approved_rows(self.db,self.version)),1)
        self.assertEqual(self.db.execute('SELECT * FROM decisions ORDER BY id').fetchall(),before)
        self.assertFalse(self.db.execute('SELECT superseded FROM facts WHERE id=%s',(old,)).fetchone()['superseded'])

    def test_unverified_or_budget_disputed_edit_cannot_retire_parent(self):
        old=self.fact();new=self.fact()
        self.advance([new],checks={'entity:rock':'pending','coverage:source':'accepted'})
        self.assertEqual(self.active(),{old,new})

    def test_verified_empty_projection_can_remove_a_parent_without_inventing_another(self):
        old=self.fact()
        self.advance(verified=['entity:rock'])
        self.assertEqual(self.active(),set())
        self.assertEqual(approved_rows(self.db,self.version),[])
        self.assertEqual(self.db.execute('SELECT count(*) n FROM decisions WHERE fact_id=%s',(old,)).fetchone()['n'],1)

    def test_removed_photo_waits_for_current_source_coverage(self):
        photo=self.fact('feature:photo','rock_photo',{'imageSha256':'original'})
        deps={'entity:rock':'same','coverage:source':'changed','claim:grade':'optional'}
        self.advance(deps=deps,checks={'entity:rock':'accepted','coverage:source':'pending'})
        self.assertEqual(self.active(),{photo})
        self.assertEqual(self.head()['pending_fact_ids'],[photo])
        self.assertEqual(self.head()['required_targets'],['coverage:source'])
        self.advance(deps=deps,checks={'entity:rock':'accepted','coverage:source':'accepted','claim:grade':'pending'})
        self.assertEqual(self.active(),set(),'Optional grade work does not undo verified source coverage')

    def test_graph_failure_or_unresolved_removal_finding_cannot_retire_evidence(self):
        photo=self.fact('feature:photo','rock_photo',{'imageSha256':'original'})
        for blocked in [{'graph'},{'feature:photo'},{'coverage:source'}]:
            self.advance(blocked=blocked)
            self.assertIn(photo,self.active())

    def rekey(self,emitted,identities):
        deps={'entity:largo':'relation','claim:grau':'same','claim:comprimento':'same','coverage:source':'coverage'}
        checks={'entity:largo':'accepted','coverage:source':'accepted'}
        return current.advance(self.db,self.row,set(emitted),{'entity:largo'},deps,checks,set(),self.coverage,
                               identities=identities)

    def test_a_re_keyed_entity_does_not_keep_its_unchecked_claims_on_the_old_subject(self):
        # Cabo da Roca root 98f02c7d, pitch largo-superior (2026-11-20): grade and height verified for the old subject,
        # the parent relation re-read for the new one; this revision checked neither claim.
        new_key=str(uuid4())
        grade=self.fact('claim:grau','grade','6a');height=self.fact('claim:comprimento','height','25 m')
        self.fact('entity:largo')
        relation=self.fact('entity:largo',key=new_key)
        retired=self.rekey([relation],{'entity:largo':new_key,'claim:grau':new_key,'claim:comprimento':new_key})
        self.assertEqual(self.active(),{relation},'Nothing of largo-superior stays on its old subject')
        self.assertNotIn(grade,self.active());self.assertNotIn(height,self.active())
        self.assertEqual(self.head()['pending_fact_ids'],[relation],'The current subject is held')
        self.assertTrue({'claim:grau','claim:comprimento'}<=set(self.head()['required_targets']),
                        'until its grade and height are checked for the identity it now has')
        self.assertIn(self.subject,retired,'The old subject is re-assembled, with nothing of the entity left')

    def test_without_a_projected_current_identity_the_old_claims_stay(self):
        grade=self.fact('claim:grau','grade','6a')
        self.rekey([],{'claim:grau':str(uuid4())})
        self.assertIn(grade,self.active(),'Nothing replaces them yet: assembly holds the split instead')

    def test_an_unchanged_identity_keeps_carrying_its_unchecked_claims(self):
        grade=self.fact('claim:grau','grade','6a');relation=self.fact('entity:largo')
        self.rekey([relation],{'entity:largo':self.subject,'claim:grau':self.subject})
        self.assertEqual(self.active(),{grade,relation})
        self.assertEqual(self.head()['pending_fact_ids'],[])

    def test_other_reading_and_independent_human_fact_are_untouched(self):
        old=self.fact();human=self.fact(published=False)
        other=self.fact();self.db.execute('UPDATE interpretation_publications SET interpretation_id=%s WHERE fact_id=%s',(str(uuid4()),other))
        self.advance(verified=['entity:rock'])
        self.assertEqual(self.active(),{human,other})
        self.assertNotIn(old,self.active())

    def test_unproductive_republish_never_resurrects_retired_facts_or_rewrites_head(self):
        self.fact();self.advance(verified=['entity:rock'])
        before=self.head()
        self.advance(verified=['entity:rock'])
        self.assertEqual(self.head(),before)
        self.advance(checks={'entity:rock':'pending'})
        self.assertEqual(self.active(),set())


class NativeProjectionIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import test_engine
        test_engine.PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        import test_engine
        test_engine.PersistenceTests.tearDownClass.__func__(cls)

    def setUp(self):
        from test_interpretation_v2 import InterpretationPersistenceTests
        InterpretationPersistenceTests.setUp(self)
        self.addCleanup(InterpretationPersistenceTests.tearDown,self)

    def test_historical_approved_parent_is_not_reimported_after_verified_removal(self):
        from rockingest_engine import blobs,knowledge as k,interpretation_publish as publisher
        from rockingest_engine.db import connect,canonical,uid,add_unit
        from test_interpretation_v2 import InterpretationPersistenceTests
        identifier,work,packet,graph=InterpretationPersistenceTests.fixture(self)
        sector={**graph['entities'][0],'id':'sector','kind':'sector','name':'Synthetic sector','parentId':None}
        graph['entities'].append(sector);graph['entities'][0]['parentId']='sector'
        def revision(db,g):
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            w=add_unit(db,row['version_id'],'review_interpretation','projection-'+uid(),{})
            revision_id=uid()
            db.execute("INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation) VALUES(%s,%s,%s,%s,'[]')",
                       (revision_id,identifier,w,blobs.put(canonical(g))))
            db.execute("UPDATE interpretation_units SET revision_id=%s,state='verifying' WHERE id=%s",(revision_id,identifier))
            return db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone(),w
        with connect() as db:
            row,w=revision(db,graph);deps=k.dependencies(graph,packet)
            publisher.publish(db,row,graph,packet,{t:'accepted' for t in deps},deps,w,set())
            fact=db.execute("SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND p.target='entity:c' AND f.field='subject_relation'",(identifier,)).fetchone()
            self.assertIsNotNone(fact)
            source=db.execute('SELECT source_id FROM versions WHERE id=%s',(row['version_id'],)).fetchone()['source_id']
            request,actor=uid(),uid()
            db.execute("INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input,payload,payload_sha256,state,authorization_id) VALUES(%s,%s,%s,'input','{}','{}','payload','committed',%s)",(request,source,actor,uid()))
            db.execute("INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note) VALUES(%s,%s,%s,%s,'approved',%s,%s,%s,'Synthetic historical approval')",
                       (uid(),request,fact['id'],actor,fact['fact_sha256'],fact['evidence_sha256'],Jsonb(fact['value'])))
            self.assertEqual(len(approved_rows(db,row['version_id'])),1)
            changed=copy.deepcopy(graph)
            projections=publisher.projected_identities(row,graph,packet)
            for entity in changed['entities']:entity['existingKey']=projections[entity['id']]['key']
            changed['entities'][0]['parentId']=None
            row,w=revision(db,changed);deps=k.dependencies(changed,packet);checks={t:'accepted' for t in deps}
            checks['entity:c']='pending'
            publisher.publish(db,row,changed,packet,checks,deps,w,set())
            self.assertEqual(len(approved_rows(db,row['version_id'])),1,'A draft is not retirement authority')
            checks['entity:c']='accepted'
            with patch('rockingest_engine.interpretation_budget.settled_notes',return_value={'entity:c':'Budget uncertainty'}):
                publisher.publish(db,row,changed,packet,checks,deps,w,{'entity:c'})
            self.assertEqual(len(approved_rows(db,row['version_id'])),1,'Budget settlement cannot dismiss an unresolved removal finding')
            publisher.publish(db,row,changed,packet,checks,deps,w,set())
            self.assertEqual(approved_rows(db,row['version_id']),[],'The checked parent-less reading must stop reimporting its old parent')
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions WHERE fact_id=%s',(fact['id'],)).fetchone()['n'],1)
            self.assertFalse(db.execute('SELECT superseded FROM facts WHERE id=%s',(fact['id'],)).fetchone()['superseded'])
            self.assertIsNone(db.execute('SELECT parent_key FROM entities WHERE key=%s',(fact['subject_key'],)).fetchone()['parent_key'],
                              'The candidate hierarchy must not reinstall the retired parent')
            generation=db.execute('SELECT generation FROM climb_assembly_requests WHERE version_id=%s',(row['version_id'],)).fetchone()['generation']
            publisher.publish(db,row,changed,packet,checks,deps,w,set())
            self.assertEqual(db.execute('SELECT generation FROM climb_assembly_requests WHERE version_id=%s',(row['version_id'],)).fetchone()['generation'],generation,
                             'Unchanged projection must not enqueue more assembly work')
