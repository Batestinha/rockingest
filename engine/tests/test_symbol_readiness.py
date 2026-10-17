"""Synthetic semantic receipts only, in an isolated test database."""
import copy
import json
import unittest
from unittest.mock import patch

import test_engine as fixtures
import test_interpretation_v2 as interpretations
from rockingest_engine import blobs,feature_context,interpretation as engine,knowledge as k
from rockingest_engine.db import canonical,connect,uid


class SymbolReadinessTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.PersistenceTests.tearDownClass.__func__(cls))
    fixture=interpretations.InterpretationPersistenceTests.fixture
    execute=interpretations.InterpretationPersistenceTests.execute
    next_work=interpretations.InterpretationPersistenceTests.next_work
    accepted=interpretations.InterpretationPersistenceTests.accepted
    setUp=interpretations.InterpretationPersistenceTests.setUp
    tearDown=interpretations.InterpretationPersistenceTests.tearDown

    def source(self):
        identifier,work,packet,graph=self.fixture(with_topo=True)
        graph['features'][0]['relatedFeatures'].append('star')
        graph['features'].extend([
            {'id':'star','anchorId':'i1','kind':'symbol','label':'*',
             'geometry':{'type':'point','points':[{'x':.5,'y':.5}]},
             'subjectIds':['c'],'relatedFeatures':[],'meaning':'A synthetic unexplained star.'},
            {'id':'free','anchorId':'i1','kind':'route_line','label':'Independent line',
             'geometry':{'type':'polyline','points':[{'x':.6,'y':.2},{'x':.7,'y':.4}]},
             'subjectIds':['3'],'relatedFeatures':[],'meaning':'An independently checked synthetic line.'}])
        graph['coverage'][-1]['featureIds'].extend(['star','free'])
        self.execute(work,graph);review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(row['state'],'complete')
        return row,packet

    def facts(self,db,identifier):
        return {r['target']:r for r in db.execute('''SELECT p.target,f.* FROM interpretation_publications p
            JOIN facts f ON f.id=p.fact_id WHERE p.interpretation_id=%s ORDER BY f.id''',(identifier,)).fetchall()}

    def assert_disputed_only_withheld(self,db,row,before):
        after=self.facts(db,row['id'])
        for target in ('feature:star','feature:a','feature:b','claim:grade3'):
            self.assertFalse(after[target]['ready'],target)
            for field in ('value','citation','fact_sha256','evidence_sha256'):
                self.assertEqual(after[target][field],before[target][field])
        self.assertTrue(after['feature:free']['ready'])
        self.assertEqual(after['feature:free'],before['feature:free'])
        self.assertTrue(after['entity:c']['ready'])

    def test_new_legend_withholds_symbols_and_their_dependents_before_review_runs(self):
        row,legacy=self.source()
        legend={'id':'legend','kind':'text','text':'Synthetic legend: the red star denotes a fixed anchor.',
                'pageId':legacy['anchors'][0]['pageId'],'sourceSha256':blobs.put(b'Synthetic legend fixture')}
        enriched=copy.deepcopy(legacy);enriched['anchors'].append(legend)
        enriched.update(featureContextPolicy=feature_context.POLICY,featureSourceContext={'star':['legend']})
        with connect() as db:
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blobs.put(canonical(legacy)),row['id']))
            before=self.facts(db,row['id'])
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(row['id'],)).fetchall()
            with patch('rockingest_engine.source_retrieval.from_source',return_value=enriched),patch('rockingest_engine.source_links.enrich',side_effect=lambda db,version,packet:packet):
                feature_context.refresh(db,row['version_id'])
            self.assert_disputed_only_withheld(db,row,before)
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            self.assertEqual(current['revision_id'],row['revision_id'])
            self.assertEqual(engine.graph_for(db,current),engine.graph_for(db,row))
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(row['id'],)).fetchall())
            self.assertEqual(feature_context.withhold_disputed_symbols(db,row['version_id']),0)
            pending=db.execute("SELECT kind,input FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(str(row['id']),)).fetchall()
            self.assertEqual(len(pending),1);self.assertEqual(pending[0]['kind'],'review_interpretation')
            self.assertIn('coverage:i1',pending[0]['input']['targets'])

    def test_native_coverage_rejection_withholds_old_symbol_receipts_immediately(self):
        row,packet=self.source()
        with connect() as db:
            before=self.facts(db,row['id'])
            work=engine.work(db,row,'review_interpretation',json.loads(blobs.read(row['evidence_blob'])),
                             targets=['coverage:i1'],cycle=uid())
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
        result=self.accepted(unit)
        result['checks'][0].update(status='rejected',reason='The synthetic original legend defines a missing symbol meaning.')
        result['findings']=[k.finding('coverage:i1','meaning','missing_information',
            'Synthetic symbol meaning is missing.',['i1'],resolution='Check the original legend and correct the symbol meaning.')]
        self.execute(work,result)
        with connect() as db:
            self.assert_disputed_only_withheld(db,row,before)
            self.assertEqual(feature_context.withhold_disputed_symbols(db,row['version_id']),0)
            self.assertEqual(engine.graph_for(db,row)['features'][2]['meaning'],'A synthetic unexplained star.')
        repair=self.next_work(str(row['id']));self.assertEqual(repair['kind'],'repair_interpretation')
        with connect() as db:graph=engine.graph_for(db,row)
        corrected=copy.deepcopy(next(f for f in graph['features'] if f['id']=='star'))
        corrected['meaning']='Synthetic fixture: a fixed anchor point.'
        delta={'baseRevision':str(row['revision_id']),
               **{'upsert'+name.title():[] for name in k.COLLECTIONS},
               **{'remove'+name.title():[] for name in k.COLLECTIONS}}
        delta['upsertFeatures']=[corrected]
        self.execute(str(repair['id']),delta)
        with connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND ready AND field='topo_feature' AND value->>'meaning'=%s",
                                       (row['version_id'],corrected['meaning'])).fetchone())
            self.assertEqual(self.facts(db,row['id'])['feature:free'],before['feature:free'])
        review=self.next_work(str(row['id']))
        dispositions=[{'id':f['id'],'status':'resolved','reason':'The synthetic correction now matches the fixture legend.'}
                      for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions))
        with connect() as db:
            current=db.execute("SELECT * FROM facts WHERE version_id=%s AND ready AND field='topo_feature' AND value->>'meaning'=%s",
                               (row['version_id'],corrected['meaning'])).fetchone()
            self.assertIsNotNone(current)
            self.assertEqual(current['value']['geometry'],before['feature:star']['value']['geometry'])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['state'],'complete')

    def test_legacy_ready_symbols_are_withheld_while_a_correction_awaits_review(self):
        row,packet=self.source()
        with connect() as db:
            before=self.facts(db,row['id'])
            issue=k.finding('coverage:i1','meaning','missing_information','Synthetic missing symbol meaning.',
                            ['i1'],resolution='Read the synthetic original legend.')
            engine.save_findings(db,row,row['revision_id'],[issue],'semantic')
            work=engine.work(db,row,'repair_interpretation',json.loads(blobs.read(row['evidence_blob'])),
                             findings=engine.findings(db,row['id']),cycle=uid())
            graph=engine.graph_for(db,row)
        delta={'baseRevision':str(row['revision_id']),
               **{'upsert'+name.title():[] for name in k.COLLECTIONS},
               **{'remove'+name.title():[] for name in k.COLLECTIONS}}
        corrected=copy.deepcopy(next(f for f in graph['features'] if f['id']=='star'))
        corrected['meaning']='Synthetic corrected meaning awaiting independent review.'
        delta['upsertFeatures']=[corrected];self.execute(work,delta)
        with connect() as db:
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            self.assertNotEqual(current['revision_id'],row['revision_id'])
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s AND revision_id=%s',
                                        (row['id'],current['revision_id'])).fetchone())
            # Reproduce the retained production state from before this guard.
            db.execute('UPDATE facts SET ready=true,superseded=false WHERE id=ANY(%s::uuid[])',
                       ([f['id'] for f in before.values()],))
            self.assertEqual(feature_context.withhold_disputed_symbols(db,row['version_id']),1)
            self.assert_disputed_only_withheld(db,row,before)
            self.assertEqual(feature_context.withhold_disputed_symbols(db,row['version_id']),0)
            self.assertEqual(engine.graph_for(db,current)['features'][2]['meaning'],corrected['meaning'])
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s AND revision_id=%s',
                                        (row['id'],current['revision_id'])).fetchone())

    def test_unnamed_parent_waits_for_the_full_dependency_closure_of_its_identifying_region(self):
        identifier,work,packet,graph=self.fixture(with_topo=True,definition_policy=True)
        graph['entities'][0].update(name='',label='',evidence=['i1'],definitionEvidence=['i1'])
        graph['features'].append({'id':'rock','anchorId':'i1','kind':'map_marker','label':'The physical rock',
            'geometry':{'type':'box','points':[{'x':.1,'y':.1},{'x':.8,'y':.8}]},
            'subjectIds':['c'],'relatedFeatures':['a'],'meaning':'The rock carrying the numbered line.'})
        graph['coverage'][-1]['featureIds'].append('rock')
        self.assertEqual(self.execute(work,graph)['validation'],[])
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(row['state'],'complete')
            before=self.facts(db,row['id'])
            review_work=engine.work(db,row,'review_interpretation',json.loads(blobs.read(row['evidence_blob'])),
                                    targets=['feature:a'],cycle=uid())
            queued=db.execute('SELECT * FROM units WHERE id=%s',(review_work,)).fetchone()
        assessment=self.accepted(queued)
        assessment['checks'][0].update(status='rejected',reason='The identifying line is disputed in the synthetic original.')
        assessment['findings']=[k.finding('feature:a','meaning','identity','Synthetic disputed line identity.',
            ['i1'],resolution='Verify against the original photograph.')]
        self.execute(review_work,assessment)
        with connect() as db:
            after=self.facts(db,row['id'])
            for target in ('entity:3','claim:grade3','feature:rock'):
                self.assertFalse(after[target]['ready'],target)
                self.assertEqual(after[target]['value'],before[target]['value'])
