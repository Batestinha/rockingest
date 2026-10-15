import copy
import unittest
from unittest.mock import patch

import jsonschema
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, semantics, visual_coverage, workflows
from rockingest_engine.db import add_unit, audit, canonical, connect, schedule_next, uid
import test_engine
from test_recovery import constructed_page


def assessment(status='complete', accepted=True):
    return {'accepted':accepted,'issues':[] if accepted else ['Printed grades are missing.'],
        'visualCoverage':{key:{'status':status,'reason':'The source evidence in this region was checked.'}
            for key in visual_coverage.CATEGORIES}}


class VisualCoverageTests(unittest.TestCase):
    def test_accepted_review_cannot_omit_printed_attributes_or_accept_missing_coverage(self):
        schema=visual_coverage.schema(semantics.REVIEW_SCHEMA)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate({'accepted':True,'issues':[]},schema)
        missing=assessment();missing['visualCoverage']['printedAttributes']['status']='missing'
        with self.assertRaisesRegex(ValueError,'visual_coverage_incomplete'):
            visual_coverage.validate(missing)
        missing.update(accepted=False,issues=['Printed grades are missing.'])
        visual_coverage.validate(missing)

    def test_empty_photo_requires_source_based_not_present_findings(self):
        result=assessment('not_present')
        visual_coverage.validate(result)
        result['visualCoverage']['printedAttributes']['reason']=' '
        with self.assertRaisesRegex(ValueError,'reason_missing'):
            visual_coverage.validate(result)

    def test_native_image_review_receives_and_records_all_coverage_categories(self):
        unit={'id':uid(),'attempt':0,'input':{'candidateBlob':'a'*64,
            'visualBounds':dict(x=0,y=0,width=1,height=1)}}
        result={'output':assessment('not_present'),'provider':{'fixture':True}}
        with patch('rockingest_engine.blobs.read',return_value=canonical({'entities':[]})), patch(
                'rockingest_engine.provider.invoke',return_value=result) as invoke:
            self.assertEqual(semantics.review(unit,constructed_page(),{}),result)
        self.assertIn('visualCoverage',invoke.call_args.args[2]['required'])
        self.assertIn('printedAttributes',invoke.call_args.args[1])


class VisualCoveragePersistenceTests(unittest.TestCase):
    setUpClass=classmethod(test_engine.PersistenceTests.setUpClass.__func__)
    tearDownClass=classmethod(test_engine.PersistenceTests.tearDownClass.__func__)
    source=test_engine.PersistenceTests.source
    ready_fact=test_engine.PersistenceTests.ready_fact

    def legacy_image(self,db,fact,finished=False):
        db.execute("UPDATE units SET input=input || %s WHERE id=%s",(
            Jsonb({'visualBounds':dict(x=0,y=0,width=1,height=1)}),fact['unit_id']))
        db.execute('UPDATE versions SET complete_at=CASE WHEN %s THEN now() ELSE NULL END WHERE id=%s',
            (finished,fact['version_id']))
        return db.execute('SELECT * FROM units WHERE id=%s',(fact['unit_id'],)).fetchone()

    def test_old_in_progress_visual_review_is_rechecked_once_and_blocks_completion(self):
        _,fact=self.ready_fact()
        with connect() as db:
            original=self.legacy_image(db,fact)
            before=copy.deepcopy(original)
            self.assertEqual(visual_coverage.pending_count(db,fact['version_id']),1)
            schedule_next(db,fact['version_id'])
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()['complete_at'])
            visual_coverage.schedule(db);visual_coverage.schedule(db)
            children=db.execute("SELECT * FROM units WHERE version_id=%s AND input ? 'visualCoverageCheck'",(fact['version_id'],)).fetchall()
            self.assertEqual(len(children),1)
            child=children[0]
            self.assertEqual(child['input']['candidateBlob'],original['input']['candidateBlob'])
            self.assertIsNone(child['receipt'])
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(original['id'],)).fetchone(),before)
            self.assertFalse(db.execute('SELECT ready FROM facts WHERE id=%s',(fact['id'],)).fetchone()['ready'])
            self.assertFalse(db.execute('SELECT superseded FROM facts WHERE id=%s',(fact['id'],)).fetchone()['superseded'])
        # Provider output is mocked only in the isolated test database.
        with patch('rockingest_engine.provider.invoke',return_value={'output':assessment(),'provider':{'fixture':True}}):
            workflows.attempt_unit(str(child['id']),0)
        with connect() as db:
            receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(child['id'],)).fetchone()['receipt']
            self.assertEqual(receipt['visualCoverageRecipe'],visual_coverage.RECIPE)
            self.assertTrue(receipt['assessment']['accepted'])
            self.assertTrue(db.execute('SELECT superseded FROM facts WHERE id=%s',(fact['id'],)).fetchone()['superseded'])
            self.assertEqual(visual_coverage.pending_count(db,fact['version_id']),0)

    def test_completed_sources_keep_existing_qualification(self):
        _,fact=self.ready_fact()
        with connect() as db:
            original=self.legacy_image(db,fact,finished=True)
            self.assertEqual(visual_coverage.pending_count(db,fact['version_id']),0)
            visual_coverage.schedule(db)
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(original['id'],)).fetchone(),original)
            self.assertIsNone(db.execute("SELECT id FROM units WHERE version_id=%s AND input ? 'visualCoverageCheck'",(fact['version_id'],)).fetchone())

    def test_context_upgrade_rechecks_subdivisions_and_crossing_feature_boxes(self):
        for x,depth,recheck in ((.2,0,False),(.48,0,True),(.2,1,True)):
            with self.subTest(depth=depth,recheck=recheck):
                _,fact=self.ready_fact()
                with connect() as db:
                    self.legacy_image(db,fact)
                    db.execute("UPDATE units SET input=jsonb_set(input,'{visualBounds}',%s)||%s,receipt=jsonb_set(receipt,'{visualCoverageRecipe}',%s) WHERE id=%s",
                        (Jsonb(dict(x=0,y=0,width=.5,height=1)),Jsonb({'visualDepth':depth}),Jsonb('visual-feature-coverage-v1'),fact['unit_id']))
                    db.execute("UPDATE facts SET citation=jsonb_set(citation,'{locator,region}',%s) WHERE id=%s",
                        (Jsonb(dict(x=x,y=.4,width=.03,height=.03)),fact['id']))
                    original=db.execute('SELECT * FROM units WHERE id=%s',(fact['unit_id'],)).fetchone()
                    self.assertEqual(visual_coverage.pending_count(db,fact['version_id']),int(recheck))
                    visual_coverage.schedule(db);visual_coverage.schedule(db)
                    checks=db.execute("SELECT input FROM units WHERE version_id=%s AND input ? 'visualCoverageCheck'",(fact['version_id'],)).fetchall()
                    self.assertEqual(len(checks),int(recheck))
                    self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(fact['unit_id'],)).fetchone(),original)
                    self.assertEqual(db.execute('SELECT ready FROM facts WHERE id=%s',(fact['id'],)).fetchone()['ready'],not recheck)
                    if recheck:
                        self.assertTrue(checks[0]['input']['visualDetail'])
                        self.assertEqual(checks[0]['input']['candidateBlob'],original['input']['candidateBlob'])

    def test_successive_upgrades_follow_existing_replacement_and_retire_only_unclaimed_duplicates(self):
        for claimed in (False,True):
            with self.subTest(claimed=claimed):
                _,fact=self.ready_fact()
                with connect() as db:
                    original=self.legacy_image(db,fact)
                    data={**original['input'],'visualDetail':True,'targetIds':[]}
                    prior=add_unit(db,fact['version_id'],'verify','visual-feature-coverage-v1:'+str(original['id']),
                        {**data,'visualCoverageCheck':'visual-feature-coverage-v1'})
                    audit(db,None,'evidence.visual_coverage_check',original['id'],
                        {'recipe':'visual-feature-coverage-v1','childUnit':prior,'targetIds':[]})
                    self.assertEqual(visual_coverage.pending_count(db,fact['version_id']),0,
                        'Pending replacement already covers this obsolete ancestor')
                    duplicate=add_unit(db,fact['version_id'],'verify',visual_coverage.RECIPE+':'+str(original['id']),
                        {**data,'visualCoverageCheck':visual_coverage.RECIPE})
                    audit(db,None,'evidence.visual_coverage_check',original['id'],
                        {'recipe':visual_coverage.RECIPE,'childUnit':duplicate,'targetIds':[]})
                    if claimed:
                        db.execute('UPDATE units SET workflow_id=%s WHERE id=%s',('claimed:'+duplicate,duplicate))
                    prior_before=db.execute('SELECT * FROM units WHERE id=%s',(prior,)).fetchone()
                    visual_coverage.schedule(db);visual_coverage.schedule(db)
                    receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(duplicate,)).fetchone()['receipt']
                    if claimed:
                        self.assertIsNone(receipt,'A claimed attempt must finish through its own durable workflow')
                    else:
                        self.assertEqual(receipt['replacedByVisualCoverageCheck'],prior)
                        self.assertNotIn('assessment',receipt)
                    self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(original['id'],)).fetchone(),original)
                    prior_after=db.execute('SELECT * FROM units WHERE id=%s',(prior,)).fetchone()
                    self.assertEqual(prior_after['input'],prior_before['input'])
                    self.assertEqual(prior_after['receipt'],prior_before['receipt'])
                    self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone(),fact)
                    self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()['complete_at'])

    def test_dense_coverage_recheck_splits_without_retiring_sibling_evidence(self):
        source,fact=self.ready_fact()
        with connect() as db:
            self.legacy_image(db,fact)
            db.execute("UPDATE pages SET width=1200,height=800 WHERE id=%s",(fact['page_id'],))
            db.execute("UPDATE facts SET citation=jsonb_set(citation,'{locator,region}',%s) WHERE id=%s",
                (Jsonb(dict(x=.7,y=.2,width=.1,height=.1)),fact['id']))
            visual_coverage.schedule(db)
            original=db.execute("SELECT * FROM units WHERE version_id=%s AND input ? 'visualCoverageCheck'",(fact['version_id'],)).fetchone()
            self.assertTrue(workflows.split_visual_work(db,original,'agent_timeout'))
            children=db.execute("SELECT * FROM units WHERE version_id=%s AND input_key LIKE %s ORDER BY input_key",
                (fact['version_id'],f"visual:{original['id']}:%")).fetchall()
            self.assertEqual(len(children),2)
            targets=[set(c['input']['targetIds']) for c in children]
            self.assertFalse(targets[0]&targets[1])
            self.assertEqual(targets[0]|targets[1],set(original['input']['targetIds']))
            self.assertIn(str(fact['id']),targets[1])
            version=db.execute('SELECT * FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()
            workflows.commit_result(db,children[0],source,version,{
                'candidateBlob':blobs.put(canonical({'entities':[]}))})
            reviewer=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='verify' AND input_key=%s",
                (fact['version_id'],str(children[0]['id']))).fetchone()
            workflows.commit_result(db,reviewer,source,version,{
                'assessment':assessment('not_present'),'facts':[],
                'visualCoverageRecipe':visual_coverage.RECIPE})
            old=db.execute('SELECT ready,superseded FROM facts WHERE id=%s',(fact['id'],)).fetchone()
            self.assertEqual(old,{'ready':False,'superseded':False})
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()['complete_at'])

    def test_prepared_and_approved_payloads_are_excluded(self):
        source,fact=self.ready_fact()
        with connect() as db:
            self.legacy_image(db,fact)
            name=db.execute("SELECT * FROM facts WHERE unit_id=%s AND field='name'",(fact['unit_id'],)).fetchone()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                (uid(),uid(),name['id'],test_engine.ACTOR,name['fact_sha256'],name['evidence_sha256'],Jsonb(name['value'])))
            db.execute('''INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input)
                VALUES(%s,%s,%s,%s,%s)''',(uid(),source['id'],test_engine.ACTOR,'a'*64,
                    Jsonb({'body':{'runId':str(fact['version_id']),'decisions':[{'factSha256':fact['fact_sha256']}]}})))
            visual_coverage.schedule(db)
            child=db.execute("SELECT input FROM units WHERE version_id=%s AND input ? 'visualCoverageCheck'",(fact['version_id'],)).fetchone()['input']
            self.assertNotIn(str(fact['id']),child['targetIds'])
            self.assertNotIn(str(name['id']),child['targetIds'])
            self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone(),fact)
            self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(name['id'],)).fetchone(),name)
