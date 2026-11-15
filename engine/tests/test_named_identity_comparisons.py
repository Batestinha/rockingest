"""Synthetic named-place sources; no production data or real provider calls."""
import copy,json,unittest

from psycopg.types.json import Jsonb

from rockingest_engine import blobs,interpretation as engine,identity_comparisons as comparisons,named_places
from rockingest_engine.db import add_unit,canonical,connect,digest,uid
import test_identity_comparisons as fixtures


class NamedPlaceDiscoveryTests(unittest.TestCase):
    def row(self,key,ordinal,*,parent=None,name='Praia da Aroeira',kind='sector',parent_subject=None):
        return dict(key=key,ordinal=ordinal,interpretation_id='root-'+key,target='entity:place',
            name=name,kind=kind,label='',parent_key=parent,parent_subject_id=parent_subject,anchor='photo-'+key)

    def test_same_name_with_unknown_parent_asks_a_comparison_without_merging(self):
        rows=[self.row('first',1,parent='cabo'),self.row('second',2)]
        before=copy.deepcopy(rows);found=named_places.discover(list(reversed(rows)))
        self.assertEqual(set(found),{'root-second'})
        candidate=found['root-second']['entity:place'][0]
        self.assertEqual(candidate['key'],'first')
        self.assertEqual(candidate['sourceAnchors'],['photo-first'])
        self.assertEqual(candidate['comparisonKind'],'named_place')
        self.assertEqual(rows,before)

    def test_homonyms_with_different_known_parents_are_not_compared(self):
        self.assertFalse(named_places.discover([self.row('a',1,parent='north'),self.row('b',2,parent='south')]))

    def test_already_bound_parent_aliases_are_compatible_without_guessing_a_key(self):
        found=named_places.discover([self.row('a',1,parent='north-a',parent_subject='same-place'),
            self.row('b',2,parent='north-b',parent_subject='same-place')])
        self.assertEqual(found['root-b']['entity:place'][0]['parentKey'],'north-a')

    def test_placeholder_names_kinds_and_same_source_readings_do_not_create_matches(self):
        self.assertFalse(named_places.discover([self.row('a',1,name='???'),self.row('b',2,name='???')]))
        self.assertFalse(named_places.discover([self.row('a',1),self.row('b',2,kind='area')]))
        one,two=self.row('a',1),self.row('b',2);two['interpretation_id']=one['interpretation_id']
        self.assertFalse(named_places.discover([one,two]))

    def test_later_view_using_the_first_key_cannot_be_asked_to_reverse_its_binding(self):
        first,other,later=self.row('a',1),self.row('b',2),self.row('a',3)
        later['interpretation_id']='third-view'
        found=named_places.discover([first,other,later])
        self.assertEqual(set(found),{'root-b'})

    def test_missing_parent_receives_all_compatible_source_choices(self):
        found=named_places.discover([self.row('a',1,parent='north'),self.row('b',2,parent='south'),self.row('c',3)])
        self.assertEqual({c['key'] for c in found['root-c']['entity:place']},{'a','b'})
        self.assertNotIn('root-b',found)


class NamedPlaceComparisonTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.IdentityComparisonTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.IdentityComparisonTests.tearDownClass.__func__(cls))
    setUp=fixtures.IdentityComparisonTests.setUp
    tearDown=fixtures.IdentityComparisonTests.tearDown
    fixture=fixtures.IdentityComparisonTests.fixture
    execute=fixtures.IdentityComparisonTests.execute
    next_work=fixtures.IdentityComparisonTests.next_work
    accepted=fixtures.IdentityComparisonTests.accepted
    finish_reviews=fixtures.IdentityComparisonTests.finish_reviews

    def pair(self):
        first,unused,packet,graph=self.fixture(with_topo=True,definition_policy=True)
        # Complete the synthetic capture setup before any provider attempt.
        text=packet['anchors'][0]['text'].replace('Boulder C.','Area Cabo da Roca. Sector Praia da Aroeira. Boulder R.')
        sha=blobs.put(text.encode());packet['anchors'][0].update(text=text,sourceSha256=sha)
        graph['entities'][0].update(kind='sector',name='Praia da Aroeira',label='',parentId='cabo',
            evidence=['i1','t1'],definitionEvidence=['i1','t1'])
        graph['entities'].append(dict(id='cabo',kind='area',name='Cabo da Roca',label='',parentId=None,
            existingKey=None,evidence=['t1'],definitionEvidence=['t1']))
        # Named-place identity tests still need the current physical ownership
        # contract: a problem belongs to a boulder, below the compared sector.
        graph['entities'][1]['parentId']='rock'
        graph['entities'].append(dict(id='rock',kind='boulder',name='Boulder R',label='R',parentId='c',
            existingKey=None,evidence=['t1'],definitionEvidence=['t1']))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(unused,))
            db.execute('UPDATE pages SET text=%s,blob=%s,sha256=%s WHERE id=%s',(text,sha,sha,packet['anchors'][0]['pageId']))
            db.execute('UPDATE versions SET sha256=%s,original_blob=%s WHERE id=%s',(sha,sha,row['version_id']))
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blobs.put(canonical(packet)),first))
            work=engine.work(db,row,'understand',packet,cycle='named-source-fixture')
        self.assertEqual(self.execute(work,graph)['validation'],[]);self.finish_reviews(first)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            key=db.execute("SELECT subject_key FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND f.field='name' AND f.value='\"Praia da Aroeira\"'::jsonb AND f.ready",(first,)).fetchone()['subject_key']
            for anchor in packet['anchors']:
                db.execute('INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data) VALUES(%s,%s,%s,%s,%s,%s)',
                    (anchor['id'],first,anchor['pageId'],digest(anchor),anchor['kind'],Jsonb(anchor)))
            second,page=uid(),uid();other=copy.deepcopy(packet);other['sourceKey']='second-named-view'
            other['targets']=['t2','i2'];text=text.removeprefix('Area Cabo da Roca. ');sha=blobs.put(text.encode())
            other['anchors'][0].update(id='t2',pageId=page,text=text,sourceSha256=sha)
            image=blobs.put(b'other isolated named-place photograph')
            other['anchors'][1].update(id='i2',pageId=page,imageSha256=image,sourceSha256=image)
            capture=add_unit(db,row['version_id'],'page','second-named-view',{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(capture,))
            db.execute('INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256) VALUES(%s,%s,%s,2,%s,%s,%s,%s)',
                (page,row['version_id'],capture,'Another named place view',text,sha,sha))
            db.execute('INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal) VALUES(%s,%s,%s,%s,%s,2)',
                (second,row['version_id'],'second-named-view',blobs.put(canonical(other)),Jsonb([page])))
            for anchor in other['anchors']:
                db.execute('INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data) VALUES(%s,%s,%s,%s,%s,%s)',
                    (anchor['id'],second,anchor['pageId'],digest(anchor),anchor['kind'],Jsonb(anchor)))
            other_graph=json.loads(json.dumps(graph).replace('"t1"','"t2"').replace('"i1"','"i2"'))
            other_graph['entities']=[e for e in other_graph['entities'] if e['id']!='cabo']
            other_graph['entities'][0]['parentId']=None
            second_row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            work=engine.work(db,second_row,'understand',other)
        self.assertEqual(self.execute(work,other_graph)['validation'],[]);self.finish_reviews(second)
        return first,second,row['version_id'],key,other_graph

    def test_capture_names_discover_comparisons_even_when_the_display_index_differs(self):
        first,second,version,key,_=self.pair()
        with connect() as db:
            revisions=db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall()
            checks=db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall()
            db.execute("UPDATE entities SET name='Later display alias' WHERE key=%s",(key,))
            self.assertEqual(comparisons.refresh(db,version),1)
            work=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL ORDER BY ordinal LIMIT 1",(second,)).fetchone()
            packet=json.loads(blobs.read(work['input']['evidenceBlob']))
            question=packet['identityComparisons']['questions'][0]
            self.assertEqual(question['candidates'][0]['name'],'Praia da Aroeira')
            self.assertEqual(question['candidates'][0]['key'],key)
            self.assertEqual({a['id'] for a in engine.attached_images(packet)},{'i1','i2'})
            self.assertFalse(db.execute('SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND f.ready AND NOT f.superseded',(second,)).fetchone())
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall())
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall())

    def test_region_definitions_receive_native_comparison_without_an_automatic_merge(self):
        first,unused,packet,graph=self.fixture(definition_policy=True)
        text='Synthetic Coast. Coastal climbing region.'
        sha=blobs.put(text.encode());packet['anchors'][0].update(text=text,sourceSha256=sha)
        graph['entities']=[{**graph['entities'][0],'kind':'region','name':'Synthetic Coast','label':'',
            'definitionEvidence':['t1']}]
        graph['claims']=[{**graph['claims'][0],'subjectId':'c','field':'description','value':'Coastal climbing region'}]
        graph['coverage'][0]['claimIds']=[graph['claims'][0]['id']]
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(unused,))
            db.execute('UPDATE pages SET text=%s,blob=%s,sha256=%s WHERE id=%s',(text,sha,sha,packet['anchors'][0]['pageId']))
            db.execute('UPDATE versions SET sha256=%s,original_blob=%s WHERE id=%s',(sha,sha,row['version_id']))
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blobs.put(canonical(packet)),first))
            work=engine.work(db,row,'understand',packet,cycle='region-source-fixture')
        self.assertEqual(self.execute(work,graph)['validation'],[]);self.finish_reviews(first)
        second=uid()
        with connect() as db:
            for anchor in packet['anchors']:
                db.execute('INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data) VALUES(%s,%s,%s,%s,%s,%s)',
                    (anchor['id'],first,anchor['pageId'],digest(anchor),anchor['kind'],Jsonb(anchor)))
            other=copy.deepcopy(packet);other['sourceKey']='second-region-definition';page=uid()
            second_text='B. '+text;second_sha=blobs.put(second_text.encode())
            other['anchors'][0].update(id='t2',pageId=page,text=second_text,sourceSha256=second_sha);other['targets']=['t2']
            capture=add_unit(db,row['version_id'],'page',other['sourceKey'],{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(capture,))
            db.execute('INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256) VALUES(%s,%s,%s,2,%s,%s,%s,%s)',
                (page,row['version_id'],capture,'Second regional definition',second_text,second_sha,second_sha))
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,%s,%s,%s,2)''',
                (second,row['version_id'],other['sourceKey'],blobs.put(canonical(other)),Jsonb([page])))
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            work=engine.work(db,current,'understand',other)
        other_graph=json.loads(json.dumps(graph).replace('"t1"','"t2"'))
        other_graph['entities'][0]['label']='B'
        self.assertEqual(self.execute(work,other_graph)['validation'],[]);self.finish_reviews(second)
        with connect() as db:
            before=db.execute('SELECT key FROM entities WHERE version_id=%s ORDER BY key',(row['version_id'],)).fetchall()
            found=named_places.candidates(db,row['version_id'])
            self.assertEqual(set(found),{second})
            self.assertEqual(found[second]['entity:c'][0]['kind'],'region')
            self.assertEqual(comparisons.refresh(db,row['version_id']),1)
            self.assertEqual(before,db.execute('SELECT key FROM entities WHERE version_id=%s ORDER BY key',(row['version_id'],)).fetchall())
            queued=db.execute("SELECT input FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(second,)).fetchone()
            supplied=json.loads(blobs.read(queued['input']['evidenceBlob']))
            self.assertEqual(supplied['identityComparisons']['questions'][0]['target'],'entity:c')
            self.assertTrue(any(text in a.get('text','') for a in supplied['anchors']))

    def test_source_proven_distinction_is_not_repeated_on_the_next_preparation(self):
        _,second,version,_,_=self.pair()
        with connect() as db:self.assertEqual(comparisons.refresh(db,version),1)
        repair=self.next_work(second);self.assertEqual(repair['kind'],'repair_interpretation')
        unchanged={'baseRevision':repair['input']['revisionId'],**{'upsert'+k.title():[] for k in engine.k.COLLECTIONS},**{'remove'+k.title():[] for k in engine.k.COLLECTIONS}}
        self.assertEqual(self.execute(str(repair['id']),unchanged)['validation'],[])
        review=self.next_work(second)
        dispositions=[dict(id=f['id'],status='not_applicable',reason='The synthetic originals establish different physical places.') for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions));self.finish_reviews(second)
        with connect() as db:
            self.assertEqual(comparisons.refresh(db,version),0)
            self.assertEqual(len({r['subject_key'] for r in db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND field='name' AND value='\"Praia da Aroeira\"'::jsonb AND ready AND NOT superseded",(version,)).fetchall()}),2)

    def test_native_correction_and_review_rebind_the_place_without_redrawing_images(self):
        first,second,version,key,graph=self.pair()
        with connect() as db:
            retained=db.execute("SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND p.target='entity:c' AND f.field='name' AND f.ready",(second,)).fetchone()
            decision=uid()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                (decision,uid(),retained['id'],uid(),retained['fact_sha256'],retained['evidence_sha256'],Jsonb(retained['value'])))
            approval=db.execute('SELECT * FROM decisions WHERE id=%s',(decision,)).fetchone()
            geometry=db.execute('SELECT id,geometry FROM topo_features WHERE interpretation_id IN (%s,%s) ORDER BY id',(first,second)).fetchall()
            self.assertEqual(comparisons.refresh(db,version),1)
        repair=self.next_work(second);self.assertEqual(repair['kind'],'repair_interpretation')
        delta={'baseRevision':repair['input']['revisionId'],**{'upsert'+k.title():[] for k in engine.k.COLLECTIONS},**{'remove'+k.title():[] for k in engine.k.COLLECTIONS}}
        delta['upsertEntities']=[{**graph['entities'][0],'existingKey':key}]
        self.assertEqual(self.execute(str(repair['id']),delta)['validation'],[])
        review=self.next_work(second);dispositions=[dict(id=f['id'],status='resolved',reason='The corrected graph uses the independently checked source key.') for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions));self.finish_reviews(second)
        with connect() as db:
            self.assertEqual({r['subject_key'] for r in db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND field='name' AND value='\"Praia da Aroeira\"'::jsonb AND ready AND NOT superseded",(version,)).fetchall()},{key,retained['subject_key']})
            self.assertEqual(retained,db.execute('SELECT * FROM facts WHERE id=%s',(retained['id'],)).fetchone())
            self.assertEqual(approval,db.execute('SELECT * FROM decisions WHERE id=%s',(decision,)).fetchone())
            self.assertFalse(named_places.candidates(db,version))
            for feature in geometry:self.assertEqual(db.execute('SELECT geometry FROM topo_features WHERE id=%s',(feature['id'],)).fetchone()['geometry'],feature['geometry'])

    def pending(self,db,root,kind):
        row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone();packet=json.loads(blobs.read(row['evidence_blob']))
        work=engine.work(db,row,kind,packet,targets=['claim:grade3'],findings=[],cycle=uid())
        db.execute('UPDATE interpretation_units SET state=%s,completed_at=NULL WHERE id=%s',
            ('repairing' if kind=='repair_interpretation' else 'verifying',root))
        return work

    def test_queued_review_acquires_new_question_without_rewriting_its_original_input(self):
        _,second,version,_,_=self.pair()
        with connect() as db:
            work=self.pending(db,second,'review_interpretation')
            original=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            self.assertEqual(comparisons.refresh(db,version),1)
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(work,)).fetchone()['input'],original['input'])
            replacement=engine.refresh_pending_handoffs(db,version,unit_id=work)[work]
            fresh=db.execute('SELECT * FROM units WHERE id=%s',(replacement,)).fetchone()
            self.assertIn('entity:c',fresh['input']['targets'])
            self.assertTrue(any(f.get('origin')=='source_identity_comparison' for f in fresh['input']['findings']))
            packet=json.loads(blobs.read(fresh['input']['evidenceBlob']))
            self.assertEqual({a['id'] for a in engine.attached_images(packet)},{'i1','i2'})
            self.assertEqual(comparisons.refresh(db,version),0)

    def test_comparison_during_paid_correction_survives_commit_and_gets_its_own_review(self):
        _,second,version,_,graph=self.pair()
        with connect() as db:
            work=self.pending(db,second,'repair_interpretation')
            original=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,1,'fact_correction',%s,'fixture','fixture',1,'{}','fixture','running')''',(uid(),work,uid()))
            self.assertEqual(comparisons.refresh(db,version),1)
            self.assertEqual(engine.refresh_pending_handoffs(db,version,unit_id=work),{})
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(work,)).fetchone()['input'],original['input'])
        delta={'baseRevision':original['input']['revisionId'],**{'upsert'+k.title():[] for k in engine.k.COLLECTIONS},**{'remove'+k.title():[] for k in engine.k.COLLECTIONS}}
        delta['upsertClaims']=[{**graph['claims'][0],'note':'A retained synthetic correction to a different field.'}]
        self.assertEqual(self.execute(work,delta)['validation'],[])
        review=self.next_work(second)
        self.assertIn('entity:c',review['input']['targets'])
        with connect() as db:
            db.execute("UPDATE agent_attempts SET state='succeeded',finished_at=now() WHERE unit_id=%s",(work,))
            packet=json.loads(blobs.read(review['input']['evidenceBlob']))
            self.assertTrue(packet['identityComparisons']['questions'])
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(work,)).fetchone()['input'],original['input'])
