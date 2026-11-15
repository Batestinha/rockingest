"""Synthetic source views exercise identity feedback without provider calls."""
import copy,json,unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs,interpretation as engine,knowledge as k
from rockingest_engine.db import connect,uid
import test_identity_comparisons as comparison_fixtures


class IndependentIdentityViewTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:comparison_fixtures.IdentityComparisonTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:comparison_fixtures.IdentityComparisonTests.tearDownClass.__func__(cls))
    setUp=comparison_fixtures.IdentityComparisonTests.setUp
    tearDown=comparison_fixtures.IdentityComparisonTests.tearDown
    fixture=comparison_fixtures.IdentityComparisonTests.fixture
    execute=comparison_fixtures.IdentityComparisonTests.execute
    next_work=comparison_fixtures.IdentityComparisonTests.next_work
    accepted=comparison_fixtures.IdentityComparisonTests.accepted
    finish_reviews=comparison_fixtures.IdentityComparisonTests.finish_reviews
    pair=comparison_fixtures.IdentityComparisonTests.pair

    def views(self):
        first,second,version,child,graph=self.pair()
        self.finish_reviews(second)
        return first,second,version,graph['entities'][0]['existingKey']

    def context(self,db,root):
        row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
        return row,json.loads(blobs.read(row['evidence_blob'])),engine.graph_for(db,row)

    def echo(self,db,root,key):
        fact=db.execute('''SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
            WHERE p.interpretation_id=%s AND f.subject_key=%s AND f.field='name'
            AND NOT f.superseded AND NOT f.removed ORDER BY f.created_at DESC LIMIT 1''',(root,key)).fetchone()
        view=fact['citation']['locator']['subject']
        db.execute('UPDATE entities SET parent_key=%s,citation=%s WHERE key=%s',
                   (view['parent_key'],Jsonb(view['citation']),key))
        return view

    def test_own_publication_cannot_invalidate_unchanged_native_identity_checks(self):
        first,second,version,key=self.views()
        with connect() as db:
            row,packet,graph=self.context(db,second)
            before=engine.handoff_context(db,row,packet);deps=k.dependencies(graph,before)
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(second,)).fetchall()
            facts=db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(version,)).fetchall()
            revisions=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id IN (%s,%s) ORDER BY id',(first,second)).fetchall()
            inputs=db.execute('SELECT id,input FROM units WHERE version_id=%s ORDER BY id',(version,)).fetchall()
            own=self.echo(db,second,key)
            after=engine.handoff_context(db,row,before)
            candidate=next(i for i in after['identities'] if i['key']==key)
            self.assertEqual(candidate['citation']['anchorId'],'t1')
            self.assertIsNone(candidate['parent_key'])
            self.assertNotEqual(own['parent_key'],candidate['parent_key'])
            self.assertEqual(deps,k.dependencies(graph,after))
            self.assertEqual(engine.handoff_context(db,row,after),after)
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(second,)).fetchall())
            self.assertEqual(facts,db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(version,)).fetchall())
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id IN (%s,%s) ORDER BY id',(first,second)).fetchall())
            self.assertEqual(inputs,db.execute('SELECT id,input FROM units WHERE version_id=%s ORDER BY id',(version,)).fetchall())
            self.assertEqual(db.execute('SELECT parent_key FROM entities WHERE key=%s',(key,)).fetchone()['parent_key'],own['parent_key'])

    def test_new_foreign_name_and_locator_still_renew_the_identity_obligation(self):
        first,second,_,key=self.views()
        with connect() as db:
            row,packet,graph=self.context(db,second);before=engine.handoff_context(db,row,packet)
            # A synthetic foreign-source update is the independent variable;
            # the system under test only reads it and must not hide it.
            db.execute('''UPDATE facts f SET value='"Revised Boulder C"'::jsonb,
                citation=jsonb_set(citation,'{locator,subject,citation,locator,anchorId}','"i1"'::jsonb)
                FROM interpretation_publications p WHERE p.fact_id=f.id AND p.interpretation_id=%s
                AND f.subject_key=%s AND f.field='name' AND NOT f.superseded''',(first,key))
            self.echo(db,second,key)
            after=engine.handoff_context(db,row,before)
            hint=next(i for i in after['identities'] if i['key']==key)
            self.assertEqual(hint['name'],'Revised Boulder C')
            self.assertEqual(hint['citation']['anchorId'],'i1')
            self.assertNotEqual(k.dependencies(graph,before)['entity:c'],k.dependencies(graph,after)['entity:c'])

    def foreign_parent(self,db,first,second,key):
        own=self.echo(db,second,key);parent=own['parent_key']
        binding=db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s',(parent,)).fetchone()
        cite=copy.deepcopy(db.execute('''SELECT f.citation FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
            WHERE p.interpretation_id=%s AND f.subject_key=%s AND f.field='name' LIMIT 1''',(first,key)).fetchone()['citation'])
        cite['locator']['subject']['parent_key']=parent
        identifier=uid()
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
            field,value,citation,fact_sha256,evidence_sha256,ready,recipe)
            SELECT %s,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
            'subject_relation',%s,%s,%s,evidence_sha256,true,recipe FROM facts
            WHERE id=(SELECT f.id FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
                WHERE p.interpretation_id=%s AND f.subject_key=%s AND f.field='name' LIMIT 1)''',
            (identifier,Jsonb({'relation':'parent','targetSourceSubjectId':str(binding['source_subject_id'])}),Jsonb(cite),uid(),first,key))
        db.execute('''INSERT INTO interpretation_publications(interpretation_id,target,dependency_sha256,fact_id,revision_id)
            SELECT interpretation_id,target,dependency_sha256,%s,revision_id FROM interpretation_publications
            WHERE interpretation_id=%s AND target='entity:c' LIMIT 1''',(identifier,first))
        # This synthetic foreign publication is part of the current fixture.
        db.execute('UPDATE interpretation_projection_heads SET active_fact_ids=active_fact_ids||%s WHERE interpretation_id=%s',
                   (Jsonb([identifier]),first))
        return identifier,parent

    def test_retired_foreign_parent_cannot_return_as_independent_review_context(self):
        first,second,_,key=self.views()
        with connect() as db:
            relation,parent=self.foreign_parent(db,first,second,key)
            row,packet,graph=self.context(db,second);before=engine.handoff_context(db,row,packet)
            self.assertEqual(next(i for i in before['identities'] if i['key']==key)['parent_key'],parent)
            fact=db.execute('SELECT * FROM facts WHERE id=%s',(relation,)).fetchone()
            db.execute('UPDATE interpretation_projection_heads SET active_fact_ids=active_fact_ids-%s::text WHERE interpretation_id=%s',
                       (relation,first))
            after=engine.handoff_context(db,row,before)
            self.assertIsNone(next(i for i in after['identities'] if i['key']==key)['parent_key'])
            self.assertNotEqual(k.dependencies(graph,before)['entity:c'],k.dependencies(graph,after)['entity:c'])
            self.assertEqual(fact,db.execute('SELECT * FROM facts WHERE id=%s',(relation,)).fetchone())

    def test_retired_native_definitions_are_not_offered_as_current_identity_candidates(self):
        root,work,packet,graph=self.fixture()
        self.execute(work,graph);self.finish_reviews(root)
        with connect() as db:
            row,packet,_=self.context(db,root)
            before=engine.identities(db,row['version_id'],packet)
            self.assertTrue(before)
            facts=db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall()
            db.execute("UPDATE interpretation_projection_heads SET active_fact_ids='[]' WHERE interpretation_id=%s",(root,))
            self.assertEqual(engine.identities(db,row['version_id'],packet),[])
            self.assertEqual(facts,db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall())

    def test_foreign_parent_uses_its_actual_source_key_despite_binding_aliases(self):
        first,second,version,key=self.views()
        with connect() as db:
            relation,parent=self.foreign_parent(db,first,second,key)
            alias=uid()
            db.execute('''INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
                SELECT %s,version_id,kind,name,source_label,parent_key,identity_path,citation FROM entities WHERE key=%s''',(alias,parent))
            db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) SELECT %s,source_subject_id FROM source_entity_bindings WHERE entity_key=%s',(alias,parent))
            row,packet,_=self.context(db,second);after=engine.handoff_context(db,row,packet)
            self.assertEqual(next(i for i in after['identities'] if i['key']==key)['parent_key'],parent)
            self.assertNotEqual(parent,alias)

    def test_withdrawn_foreign_parent_is_not_restored_from_the_own_index(self):
        first,second,_,key=self.views()
        with connect() as db:
            relation,parent=self.foreign_parent(db,first,second,key)
            row,packet,graph=self.context(db,second);before=engine.handoff_context(db,row,packet)
            db.execute('UPDATE facts SET ready=false WHERE id=%s',(relation,))
            after=engine.handoff_context(db,row,before)
            self.assertIsNone(next(i for i in after['identities'] if i['key']==key)['parent_key'])
            self.assertNotEqual(k.dependencies(graph,before)['entity:c'],k.dependencies(graph,after)['entity:c'])

    def test_reference_only_foreign_hint_survives_an_own_projection(self):
        first,second,_,key=self.views()
        with connect() as db:
            row,packet,_=self.context(db,second);before=engine.handoff_context(db,row,packet)
            db.execute('''UPDATE facts f SET superseded=true FROM interpretation_publications p
                WHERE p.fact_id=f.id AND p.interpretation_id=%s AND f.subject_key=%s
                AND f.field IN ('name','source_label')''',(first,key))
            self.echo(db,second,key)
            after=engine.handoff_context(db,row,before)
            self.assertEqual(next(i for i in before['identities'] if i['key']==key),next(i for i in after['identities'] if i['key']==key))

    def test_reference_only_hint_ignores_names_and_parents_published_by_its_consumer(self):
        first,second,version,key=self.views()
        with connect() as db:
            row,packet,graph=self.context(db,second);before=engine.handoff_context(db,row,packet)
            foreign=next(i for i in before['identities'] if i['key']==key)
            # Foreign topo references remain, but there is no independently
            # published definition. The next index value belongs to this
            # consumer, as happened on the Cova da Estreita photo review.
            db.execute('''UPDATE facts f SET superseded=true FROM interpretation_publications p
                WHERE p.fact_id=f.id AND p.interpretation_id=%s AND f.subject_key=%s
                AND f.field IN ('name','source_label')''',(first,key))
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(second,)).fetchall()
            own=self.echo(db,second,key)
            db.execute("UPDATE entities SET name='Consumer corrected spelling',kind='cliff' WHERE key=%s",(key,))
            after=engine.handoff_context(db,row,before)
            self.assertEqual(next(i for i in after['identities'] if i['key']==key),foreign)
            self.assertNotEqual(foreign['parent_key'],own['parent_key'])
            self.assertEqual(k.dependencies(graph,before),k.dependencies(graph,after))
            self.assertEqual(engine.handoff_context(db,row,after),after)
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(second,)).fetchall())

    def test_missing_foreign_hint_uses_current_foreign_originals_instead_of_own_index(self):
        first,second,version,key=self.views()
        with connect() as db:
            row,packet,graph=self.context(db,second)
            db.execute('''UPDATE facts f SET superseded=true FROM interpretation_publications p
                WHERE p.fact_id=f.id AND p.interpretation_id=%s AND f.subject_key=%s
                AND f.field IN ('name','source_label')''',(first,key))
            own=self.echo(db,second,key)
            db.execute("UPDATE entities SET name='Consumer corrected spelling' WHERE key=%s",(key,))
            # Provider calls in this fixture are mocked, so there is no paid
            # historical response from which to reconstruct a reference hint.
            self.assertFalse(db.execute('SELECT 1 FROM agent_attempts a JOIN units u ON u.id=a.unit_id WHERE u.version_id=%s',(version,)).fetchone())
            packet={**packet,'identities':[]}
            after=engine.handoff_context(db,row,packet)
            hint=next(i for i in after['identities'] if i['key']==key)
            self.assertEqual(hint['name'],'Boulder C')
            self.assertEqual(hint['citation']['anchorId'],'t1')
            self.assertIsNone(hint['parent_key'])
            self.assertNotEqual(own['parent_key'],hint['parent_key'])
            self.assertEqual(after['pendingIdentityContext']['sources'][key]['interpretationId'],first)

    def test_self_derived_packet_recovers_reference_hint_from_actual_paid_input(self):
        first,second,version,key=self.views()
        with connect() as db:
            row,packet,_=self.context(db,second);before=engine.handoff_context(db,row,packet)
            original=db.execute("SELECT * FROM units WHERE version_id=%s AND input->>'interpretationId'=%s AND kind='review_interpretation' ORDER BY ordinal DESC LIMIT 1",(version,second)).fetchone()
            # Provider is mocked in these fixtures, so explicitly commission
            # one historical attempt, preserving that unit's actual input.
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,1,'topo_verification',%s,'fixture','fixture',1,'{}','fixture','succeeded')''',(uid(),original['id'],uid()))
            db.execute('''UPDATE facts f SET superseded=true FROM interpretation_publications p
                WHERE p.fact_id=f.id AND p.interpretation_id=%s AND f.subject_key=%s
                AND f.field IN ('name','source_label')''',(first,key))
            own=self.echo(db,second,key)
            packet={**before,'identities':[engine.compact_identity(own) if i['key']==key else i for i in before['identities']]}
            after=engine.handoff_context(db,row,packet)
            self.assertEqual(next(i for i in after['identities'] if i['key']==key)['citation']['anchorId'],'t1')
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(original['id'],)).fetchone()['input'],original['input'])

    def test_explicit_key_outside_retrieval_budget_keeps_foreign_provenance(self):
        _,second,_,key=self.views()
        with connect() as db:
            row,packet,_=self.context(db,second);self.echo(db,second,key)
            with patch.object(engine,'identities',return_value=[]):after=engine.handoff_context(db,row,packet)
            candidate=next(i for i in after['identities'] if i['key']==key)
            self.assertEqual(candidate['citation']['anchorId'],'t1')
            self.assertIsNone(candidate['parent_key'])

    def test_own_only_projections_are_still_excluded(self):
        root,work,_,graph=self.fixture()
        self.execute(work,graph);self.finish_reviews(root)
        with connect() as db:
            row,packet,_=self.context(db,root)
            self.assertEqual(engine.handoff_context(db,row,packet)['identities'],[])

    def test_keyless_context_parent_retrieves_foreign_defining_original_without_accepting_it(self):
        from rockingest_engine.identity_views import pending_definitions
        first,second,version,key=self.views()
        with connect() as db:
            row,packet,graph=self.context(db,second)
            original,original_packet,_=self.context(db,first)
            packet['anchors'].append(copy.deepcopy(original_packet['anchors'][0]))
            graph=copy.deepcopy(graph)
            graph['entities']=[{**graph['entities'][0],'existingKey':None,
                               'evidence':['t1'],'definitionEvidence':['t1']}]
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id IN (%s,%s) ORDER BY interpretation_id,target,dependency_sha256',
                              (first,second)).fetchall()
            hints,origins=pending_definitions(db,row,packet,{},graph,[])
            self.assertIn(key,hints,'A context-only parent can discover its defining reading before knowing its key')
            self.assertEqual(hints[key]['citation']['anchorId'],'t1')
            self.assertEqual(origins[key]['interpretationId'],first)
            graph['entities'] += [{**graph['entities'][0],'id':'unrelated-'+str(n),
                'evidence':['000-unrelated-'+str(n)],'definitionEvidence':['000-unrelated-'+str(n)]}
                for n in range(80)]
            selected,_=pending_definitions(db,row,packet,{},graph,[],targets=['entity:'+graph['entities'][0]['id']])
            self.assertIn(key,selected,'Other page entries cannot crowd the selected parent out of bounded retrieval')
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id IN (%s,%s) ORDER BY interpretation_id,target,dependency_sha256',
                                             (first,second)).fetchall())
            graph['entities']=graph['entities'][:1]
            graph['entities'][0].update(evidence=['not-the-same-original'],definitionEvidence=['not-the-same-original'])
            self.assertEqual(pending_definitions(db,row,packet,{},graph,[]),({},{}),
                             'The same display name alone cannot establish a source identity candidate')
