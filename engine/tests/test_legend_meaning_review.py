"""Original legends must inform symbol meaning without engineering an answer."""
import copy
import json
import unittest

from psycopg.types.json import Jsonb

import test_interpretation_v2 as fixtures
from rockingest_engine import blobs,feature_context,interpretation as engine,knowledge as k,source_retrieval
from rockingest_engine.db import canonical,connect,digest


class LegendMeaningTests(unittest.TestCase):
    def sample(self):
        packet,graph=fixtures.sample()
        packet['anchors'] += [
            {'id':'photo','kind':'image','pageId':'page'},
            {'id':'legend','kind':'text','pageId':'other','text':'Amber flares identify assembly points.'}]
        packet['targets'].append('photo')
        packet.update(legendSourceContext=['legend'],legendMeaningPolicy=source_retrieval.LEGEND_MEANING_POLICY)
        graph['features']=[{'id':'mark','kind':'symbol','anchorId':'photo','label':'flare',
            'meaning':'Unknown meaning.','subjectIds':['3'],'relatedFeatures':[],
            'geometry':{'type':'point','points':[{'x':.3,'y':.4}]}}]
        return packet,graph

    def test_legend_obligation_changes_only_the_affected_image_coverage(self):
        packet,graph=self.sample();legacy=copy.deepcopy(packet);legacy.pop('legendMeaningPolicy')
        before=k.dependencies(graph,legacy);after=k.dependencies(graph,packet)
        self.assertEqual({t for t in before if before[t]!=after[t]},{'coverage:photo'})
        packet['anchors'][-1]['text']='Revised original legend qualification.'
        changed=k.dependencies(graph,packet)
        self.assertEqual({t for t in after if after[t]!=changed[t]},{'coverage:photo'})
        self.assertEqual(before['feature:mark'],changed['feature:mark'])
        self.assertEqual(before['claim:grade3'],changed['claim:grade3'])

    def test_unrelated_background_or_missing_legends_do_not_invalidate_checks(self):
        packet,graph=self.sample();before=k.dependencies(graph,packet)
        packet['anchors'].append({'id':'unrelated','kind':'text','text':'Other route history.'})
        self.assertEqual(k.dependencies(graph,packet),before)
        packet['legendSourceContext']=['absent']
        legacy=copy.deepcopy(packet);legacy.pop('legendMeaningPolicy')
        self.assertEqual(k.dependencies(graph,packet),k.dependencies(graph,legacy))

    def test_ordinary_lines_without_symbols_keep_their_existing_coverage(self):
        packet,graph=self.sample();graph['features'][0]['kind']='route_line'
        legacy=copy.deepcopy(packet);legacy.pop('legendMeaningPolicy')
        self.assertEqual(k.dependencies(graph,packet),k.dependencies(graph,legacy))

    def test_native_prompt_identifies_original_legends_and_preserves_exact_text(self):
        packet,graph=self.sample();before=copy.deepcopy(packet)
        visible=engine.prompt_packet(packet,False)
        self.assertEqual(visible['legendSourceContext'],['legend'])
        self.assertEqual(visible['legendMeaningPolicy'],source_retrieval.LEGEND_MEANING_POLICY)
        self.assertEqual(next(a['text'] for a in visible['anchors'] if a['id']=='legend'),packet['anchors'][-1]['text'])
        self.assertEqual(packet,before)


class LegendMeaningPersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.InterpretationPersistenceTests.setUp
    tearDown=fixtures.InterpretationPersistenceTests.tearDown
    fixture=fixtures.InterpretationPersistenceTests.fixture
    execute=fixtures.InterpretationPersistenceTests.execute
    next_work=fixtures.InterpretationPersistenceTests.next_work
    accepted=fixtures.InterpretationPersistenceTests.accepted

    def test_previously_supplied_legend_still_requires_one_native_meaning_review(self):
        root,work,packet,graph=self.fixture(with_topo=True)
        graph['features'].append({'id':'unexplained','anchorId':'i1','kind':'symbol','label':'flare',
            'geometry':{'type':'point','points':[{'x':.6,'y':.7}]},'subjectIds':['3'],
            'relatedFeatures':[],'meaning':'An amber flare; this image does not explain its meaning.'})
        self.execute(work,graph)
        review=self.next_work(root);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            self.assertEqual(row['state'],'complete')
            original=json.loads(blobs.read(row['evidence_blob']))
            paragraph={'id':'original-legend','kind':'text','text':'An amber flare marks the assembly point.',
                'headings':['Legends'],'pageId':packet['anchors'][0]['pageId'],'sourceSha256':digest('original-legend')}
            original['anchors'].append(paragraph)
            original.update(featureContextPolicy=source_retrieval.FEATURE_CONTEXT_POLICY,
                            legendContextPolicy=source_retrieval.LEGEND_CONTEXT_POLICY,legendSourceContext=[paragraph['id']])
            original.pop('legendMeaningPolicy',None)
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blobs.put(canonical(original)),root))
            db.execute("INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data) VALUES(%s,%s,%s,%s,'text',%s)",
                (paragraph['id'],root,paragraph['pageId'],digest(paragraph),Jsonb(paragraph)))
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(root,)).fetchall()
            inputs=db.execute('SELECT id,input FROM units WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall()
            feature_context.refresh(db,row['version_id']);feature_context.refresh(db,row['version_id'])
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            self.assertEqual(current['state'],'verifying')
            self.assertEqual(current['revision_id'],row['revision_id'])
            self.assertEqual(engine.graph_for(db,current),engine.graph_for(db,row))
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(root,)).fetchall())
            for unit in inputs:self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(unit['id'],)).fetchone()['input'],unit['input'])
            pending=db.execute("SELECT * FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(root,)).fetchall()
            self.assertEqual(len(pending),1)
            self.assertEqual(pending[0]['kind'],'review_interpretation')
            self.assertEqual(pending[0]['input']['targets'],['coverage:i1'])
            supplied=json.loads(blobs.read(pending[0]['input']['evidenceBlob']))
            self.assertEqual(supplied['targets'],packet['targets'])
            self.assertEqual(next(a['text'] for a in supplied['anchors'] if a['id']==paragraph['id']),paragraph['text'])
            self.assertEqual(supplied['legendMeaningPolicy'],source_retrieval.LEGEND_MEANING_POLICY)
            self.assertFalse(db.execute("SELECT 1 FROM topo_features WHERE interpretation_id=%s AND kind='symbol' AND ready AND NOT superseded",(root,)).fetchone())
        review=pending[0]
        disposition=[{'id':finding['id'],'status':'not_applicable',
            'reason':'In this synthetic source the legend applies to another edition; retain the image limitation.'}
            for finding in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,disposition))
        with connect() as db:
            feature_context.refresh(db,row['version_id'])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(root,)).fetchone()['state'],'complete')
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(root,)).fetchone())
