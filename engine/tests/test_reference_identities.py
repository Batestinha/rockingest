"""Reference-only source graphs use native comparison, never an automatic merge."""
import copy,json,unittest

from rockingest_engine import blobs,identity_comparisons as comparisons,interpretation as engine
from rockingest_engine.db import connect,uid
from test_identity_comparisons import IdentityComparisonTests as Helpers


class ReferenceIdentityTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:Helpers.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:Helpers.tearDownClass.__func__(cls))
    setUp=Helpers.setUp
    tearDown=Helpers.tearDown
    fixture=Helpers.fixture
    execute=Helpers.execute
    next_work=Helpers.next_work
    accepted=Helpers.accepted
    pair=Helpers.pair
    finish_reviews=Helpers.finish_reviews

    def reference(self,summary=False):
        first,second,version,canonical,graph=self.pair()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            defining=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            originals=json.loads(blobs.read(defining['evidence_blob']))
            old_key=db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND field='grade' AND id IN (SELECT fact_id FROM interpretation_publications WHERE interpretation_id=%s)",(version,second)).fetchone()['subject_key']
            packet['anchors'] += [a for a in originals['anchors'] if a['id'] not in {x['id'] for x in packet['anchors']}]
            packet['targets']=['i2']
            graph['entities'][0].update(evidence=['i2'],definitionEvidence=['i2'])
            graph['entities'][1].update(existingKey=old_key,evidence=['i2','t1'],definitionEvidence=['t1'])
            old_features=[f['id'] for f in graph['features']]
            marker={'id':'marker','anchorId':'i2','kind':'map_marker','label':'3',
                'geometry':{'type':'point','points':[{'x':.3,'y':.4}]},
                'subjectIds':['c','3'],'relatedFeatures':[],'meaning':'A map reference to the detailed climb.'}
            entry={**marker,'id':'summary-entry','kind':'annotation',
                'geometry':{'type':'box','points':[{'x':.1,'y':.2},{'x':.7,'y':.3}]},
                'subjectIds':['c'],'meaning':'The printed classic-problem summary entry.'}
            graph['features']=[entry] if summary else [marker]
            graph['claims']=([{**graph['claims'][0],'id':'summary','field':'climb_reference',
                'targetId':'3','subjectId':'c','value':'Alicate de Crimpar — 6c+',
                'sourceField':'CLASSIC PROBLEMS','featureId':'summary-entry','evidence':['i2']}] if summary else [])
            graph['coverage']=[{'anchorId':'i2','classification':'represented',
                'claimIds':['summary'] if summary else [],'featureIds':['summary-entry'] if summary else ['marker'],
                'reason':'An overview referencing a climb defined in the supplied original catalogue.'}]
            work=engine.work(db,row,'repair_interpretation',packet,cycle=uid())
            delta={'baseRevision':str(row['revision_id']),
                **{'upsert'+name.title():graph[name] for name in engine.k.COLLECTIONS},
                **{'remove'+name.title():[] for name in engine.k.COLLECTIONS}}
            delta.update(removeClaims=['grade3'],removeFeatures=old_features,removeCoverage=['t2'])
        self.assertEqual(self.execute(work,delta)['validation'],[])
        self.finish_reviews(second)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(second,)).fetchone()['state'],'complete')
            # Reference indexes intentionally do not assert a physical parent.
            # The checked source graph still contains its correct ancestry.
            db.execute('UPDATE entities SET parent_key=NULL WHERE key=%s',(old_key,))
            db.execute('UPDATE interpretation_units SET ordinal=0 WHERE id=%s',(second,))
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE subject_key=%s AND field='source_label' AND ready AND NOT superseded",(old_key,)).fetchone())
        return first,second,version,canonical,old_key,graph

    def test_earlier_map_reference_compares_to_later_definition_using_graph_parent_and_originals(self):
        first,second,version,canonical,old_key,_=self.reference()
        with connect() as db:
            before=db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall()
            self.assertEqual(comparisons.refresh(db,version),1)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(first,)).fetchone()['state'],'complete')
            self.assertEqual(before,db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall())
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            question=packet['identityComparisons']['questions'][0]
            self.assertEqual(question['candidates'][0]['key'],canonical)
            self.assertEqual(question['candidates'][0]['sourceRole'],'definition')
            self.assertEqual({a['id'] for a in engine.attached_images(packet)},{'i1','i2'})
            self.assertEqual(packet['targets'],['i2'])
            self.assertFalse(db.execute('SELECT 1 FROM topo_features WHERE interpretation_id=%s AND ready AND NOT superseded',(second,)).fetchone())

    def test_classic_problem_summary_reference_without_label_fact_is_compared(self):
        _,second,version,canonical,_,_=self.reference(summary=True)
        with connect() as db:
            self.assertEqual(comparisons.refresh(db,version),1)
            work=db.execute("SELECT input FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(second,)).fetchone()['input']
            self.assertIn('entity:3',work['targets'])
            self.assertFalse(db.execute("SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND f.field='climb_reference' AND f.ready AND NOT f.superseded",(second,)).fetchone())

    def test_native_reference_correction_preserves_geometry_and_defining_facts(self):
        first,second,version,canonical,old_key,graph=self.reference()
        with connect() as db:
            before=db.execute('SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s ORDER BY f.id',(first,)).fetchall()
            geometry=db.execute('SELECT geometry FROM topo_features WHERE interpretation_id=%s AND ready AND NOT superseded',(second,)).fetchone()['geometry']
            self.assertEqual(comparisons.refresh(db,version),1)
        review=self.next_work(second);assessment=self.accepted(review)
        for check in assessment['checks']:
            if check['target']=='entity:3':check['status']='rejected'
        assessment['findings']=[engine.k.finding('entity:3','record','identity',
            'The map and detailed entry identify the same synthetic climb.',['i1','i2','t1'],
            resolution='Reuse the source-defined climb key and preserve the map position.')]
        self.execute(str(review['id']),assessment)
        repair=self.next_work(second)
        delta={'baseRevision':repair['input']['revisionId'],
            **{'upsert'+name.title():[] for name in engine.k.COLLECTIONS},
            **{'remove'+name.title():[] for name in engine.k.COLLECTIONS}}
        delta['upsertEntities']=[{**graph['entities'][1],'existingKey':canonical}]
        self.assertEqual(self.execute(str(repair['id']),delta)['validation'],[])
        review=self.next_work(second)
        dispositions=[{'id':f['id'],'status':'resolved','reason':'Independently checked the original map and catalogue identity.'} for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions));self.finish_reviews(second)
        with connect() as db:
            self.assertEqual(before,db.execute('SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s ORDER BY f.id',(first,)).fetchall())
            marker=db.execute('SELECT * FROM topo_features WHERE interpretation_id=%s AND ready AND NOT superseded',(second,)).fetchone()
            self.assertEqual(marker['geometry'],geometry)
            self.assertIn(canonical,marker['relationships']['subjectKeys'])
            self.assertNotIn(old_key,marker['relationships']['subjectKeys'])
            self.assertEqual(comparisons.refresh(db,version),0)
