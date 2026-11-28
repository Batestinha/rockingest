import inspect
import unittest

import test_engine as fixtures
from psycopg.types.json import Jsonb
from rockingest_engine import auto_publish, book_reading, fact_revisions, main, operation_modes, place_positions
from rockingest_engine.place_positions import observation
from rockingest_engine.db import connect, uid


class AutoPublishRules(unittest.TestCase):
    def test_flagged_facts_keep_their_whole_place_in_review(self):
        rule = inspect.getsource(auto_publish.clean_facts)
        for flag in ('subject_key NOT IN', 'structure'):
            self.assertIn(flag, rule)
        for flag in ('NOT {fact}ready', 'uncertain', 'Open review finding', 'source_alternatives'):
            self.assertIn(flag, inspect.getsource(auto_publish.doubt))

    def test_no_person_is_recorded_as_having_approved(self):
        self.assertTrue(auto_publish.REASON)
        # Whose facts it approves is the operation mode's decision, from the source's own setting.
        self.assertIn('approves_sql()', inspect.getsource(auto_publish.maintain))
        self.assertIn("coalesce({source}.auto_publish,{source}.kind='file')", inspect.getsource(operation_modes.source_automatic_sql))


UNKNOWN = {'type': 'source_alternatives', 'value': None, 'alternatives': [], 'explanation': 'The book prints a placeholder.'}
CHOICE = {'type': 'source_alternatives', 'value': None, 'alternatives': ['One', 'Other'], 'explanation': 'Two spellings.'}


class WhatReachesTheCatalogue(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.PersistenceTests.setUp
    source = fixtures.PersistenceTests.source
    ready_fact = fixtures.PersistenceTests.ready_fact

    def test_climb_context_automatic_review_is_scoped_and_keeps_source_and_pause_authority(self):
        source,base=self.ready_fact()
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(base['version_id'],)).fetchone()
            subject=fact_revisions.bind_subject(db,source['id'],{'key':base['subject_key']})
            fact_revisions.materialize(db,base,subject_id=subject,
                observation=fact_revisions.observation_id(db,source['id'],subject,base['field']))
            other=uid();other_fact=uid()
            db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)',(other,source['id']))
            db.execute('''INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation)
                VALUES(%s,%s,'boulder','Other synthetic rock','Synthetic source','["Other synthetic rock"]',%s)''',
                (other,version['id'],Jsonb(base['citation'])))
            db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)',(other,other))
            db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,
                citation,fact_sha256,evidence_sha256,ready,recipe)
                VALUES(%s,%s,%s,%s,%s,'boulder','Other synthetic rock','name','"Other synthetic rock"',%s,%s,%s,true,%s)''',
                (other_fact,version['id'],base['page_id'],base['unit_id'],other,Jsonb(base['citation']),
                 'a'*64,base['evidence_sha256'],base['recipe']))
            fact_revisions.materialize(db,db.execute('SELECT * FROM facts WHERE id=%s',(other_fact,)).fetchone(),
                subject_id=other,observation=fact_revisions.observation_id(db,source['id'],other,'name'))
            db.execute("UPDATE sources SET climb_workflow='requirements-v1',auto_publish=false WHERE id=%s",(source['id'],))
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            self.assertFalse(auto_publish.review_context(db,version,[subject]))
            db.execute('UPDATE sources SET auto_publish=true WHERE id=%s',(source['id'],))
            db.execute('UPDATE settings SET paused=true WHERE id=1')
            self.assertFalse(auto_publish.review_context(db,version,[subject]))
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            self.assertTrue(auto_publish.review_context(db,version,[subject]))
            self.assertFalse(auto_publish.review_context(db,version,[subject]))
            self.assertFalse(db.execute('SELECT 1 FROM decisions WHERE fact_id=%s',(other_fact,)).fetchone())
            decisions=db.execute('''SELECT d.note,q.input FROM decisions d JOIN decision_requests q ON q.id=d.request_id
                WHERE d.fact_id=%s''',(base['id'],)).fetchall()
            self.assertTrue(decisions)
            self.assertTrue(all(d['note'].startswith('Automatic:') and d['input'].get('system') for d in decisions))
            db.rollback()

    def test_busy_context_joins_the_source_queue_and_rechecks_pause_before_review(self):
        import time
        from concurrent.futures import ThreadPoolExecutor

        fixtures.save_settings(self, {'configuration': {}, 'revision': 1})
        source, base = self.ready_fact()
        with connect() as setup:
            version = setup.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            subject = fact_revisions.bind_subject(setup, source['id'], {'key': base['subject_key']})
            fact_revisions.materialize(setup, base, subject_id=subject,
                observation=fact_revisions.observation_id(setup, source['id'], subject, base['field']))
            setup.execute("UPDATE sources SET climb_workflow='requirements-v1',auto_publish=true WHERE id=%s", (source['id'],))

        with connect() as holder, connect() as reviewer, ThreadPoolExecutor(max_workers=1) as pool:
            lock = 'SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE'
            holder.execute(lock, (version['id'],))
            with self.assertRaisesRegex(ValueError, 'climb_review_source_busy'):
                auto_publish.review_context(reviewer, version, [subject])
            reviewer.execute("SET LOCAL lock_timeout='75ms'")
            with self.assertRaisesRegex(ValueError, 'climb_review_source_busy'):
                auto_publish.review_context(reviewer, version, [subject], retry_busy=True)
            self.assertEqual(reviewer.execute('SHOW lock_timeout').fetchone()['lock_timeout'], '75ms')
            reviewer.rollback()

            def handoff():
                reviewer_pid = reviewer.info.backend_pid
                future = pool.submit(auto_publish.review_context, reviewer, version, [subject], retry_busy=True)
                try:
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline and not future.done():
                        if holder.execute('SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s)) AS waiting',
                                          (reviewer_pid,)).fetchone()['waiting']:
                            break
                        time.sleep(0.01)
                    else:
                        self.fail('The deferred review did not enter the source-lock queue')
                finally:
                    holder.commit()
                return future.result(timeout=5)

            # A pause becomes visible just as the waiting review gets the lock.
            holder.execute('UPDATE settings SET paused=true WHERE id=1')
            with self.assertRaisesRegex(ValueError, 'climb_review_source_busy'):
                handoff()
            reviewer.rollback()
            self.assertFalse(holder.execute('SELECT 1 FROM decisions WHERE fact_id=%s', (base['id'],)).fetchone())
            holder.execute('UPDATE settings SET paused=false WHERE id=1')
            holder.commit()
            holder.execute(lock, (version['id'],))
            self.assertTrue(handoff())
            self.assertFalse(auto_publish.review_context(reviewer, version, [subject], retry_busy=True))

    def released(self, *facts, native=False, fresh=True, accepted=True, retired=False):
        """Fields released for each (subject, kind, field, value, uncertain) of an invented place."""
        source, base = self.ready_fact()
        with connect() as db:
            if native:
                from rockingest_engine import interpretation_publish as publication
                from rockingest_engine.db import audit
                root, revision = uid(), uid()
                db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'fixture','active') ON CONFLICT DO NOTHING", (base['version_id'],))
                db.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state)
                    VALUES(%s,%s,'fixture:climb-requirements',%s,'[]',1,'repairing')""", (root,base['version_id'],'a'*64))
                db.execute("""INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
                    VALUES(%s,%s,%s,%s,'[]')""", (revision,root,base['unit_id'],'b'*64))
                db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s', (revision,root))
                audit(db,None,'interpretation.projection_updated',root,{'recipe':publication.PUBLICATION_RECIPE,
                    'revisionId':str(revision),'readinessPolicy':publication.READINESS_POLICY,
                    'evidenceSha256':('a' if fresh else 'd')*64})
            for subject, kind, field, value, uncertain in facts:
                identifier = uid()
                db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                        fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'',true,%s)''',
                    (identifier, base['version_id'], base['page_id'], base['unit_id'], subject, kind, subject, field, Jsonb(value), Jsonb(base['citation']),
                     identifier.replace('-', '') * 2, base['evidence_sha256'], uncertain, base['recipe']))
                fact = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
                subject_id = str(uid())
                db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)', (subject_id, source['id']))
                fact_revisions.materialize(db, fact, subject_id=subject_id, observation=str(
                    fact_revisions.observation_id(db, source['id'], subject_id, identifier)))
                if native:
                    target='claim:'+str(identifier)
                    db.execute("""INSERT INTO interpretation_publications(interpretation_id,target,dependency_sha256,fact_id,revision_id)
                        VALUES(%s,%s,'c',%s,%s)""", (root,target,identifier,revision))
                    db.execute("""INSERT INTO interpretation_checks(interpretation_id,target,dependency_sha256,revision_id,work_id,status,evidence)
                        VALUES(%s,%s,'c',%s,%s,%s,'[]')""", (root,target,revision,base['unit_id'],'accepted' if accepted else 'pending'))
            if retired:
                self.assertTrue(native)
                from rockingest_engine.current_publications import POLICY
                db.execute("""INSERT INTO interpretation_projection_heads(interpretation_id,revision_id,evidence_blob,
                    policy,active_fact_ids,pending_fact_ids,required_targets) VALUES(%s,%s,%s,%s,'[]','[]','[]')""",
                    (root,revision,'a'*64,POLICY))
            rows = auto_publish.clean_facts(db, base['version_id'])
            db.rollback()
        return {(row['subject_key'], row['field']) for row in rows if row['subject_key'] != base['subject_key']}

    def test_a_printed_unknown_does_not_hold_a_problem_back(self):
        released = self.released(('s1', 'problem', 'grade', UNKNOWN, True), ('s1', 'problem', 'description', 'A wall.', False))
        self.assertIn(('s1', 'grade'), released)
        self.assertIn(('s1', 'description'), released)

    def test_a_real_doubt_stays_with_a_person_but_never_the_structure(self):
        released = self.released(('s2', 'sector', 'spellings', CHOICE, True), ('s2', 'sector', 'name', 'Sector', False),
                                 ('s2', 'sector', 'subject_relation', {'relation': 'parent'}, False),
                                 ('s2', 'sector', 'description', 'Above the road.', False))
        self.assertEqual(released, {('s2', 'name'), ('s2', 'subject_relation')})

    def test_a_doubtful_name_is_not_released_as_structure(self):
        self.assertEqual(self.released(('s3', 'boulder', 'name', CHOICE, True)), set())

    def test_verified_climbs_and_rocks_are_not_withheld_for_manual_sampling(self):
        # Exercise a subject the former one-in-twenty policy actually withheld.
        with connect() as db:
            subject = db.execute("SELECT 's'||n AS key FROM generate_series(0,5000) n "
                                 "WHERE abs(hashtext('s'||n)::bigint)%20=0 LIMIT 1").fetchone()['key']
        for kind in ('boulder', 'problem', 'route', 'pitch'):
            with self.subTest(kind=kind):
                released = self.released((subject, kind, 'subject_relation', {'relation': 'parent'}, False),
                                         (subject, kind, 'description', 'Tall.', False),
                                         (subject, kind, 'grade', '6a', False))
                self.assertEqual(released, {(subject, 'subject_relation'), (subject, 'description'), (subject, 'grade')})

    def test_removing_sampling_does_not_publish_a_conflicting_grade(self):
        released = self.released(('checked-climb', 'route', 'name', 'The climb', False),
                                 ('checked-climb', 'route', 'grade', CHOICE, True),
                                 ('checked-climb', 'route', 'description', 'A wall.', False))
        self.assertEqual(released, {('checked-climb', 'name')})

    def test_verified_climb_requirements_progress_despite_unrelated_optional_doubts(self):
        requirements = {
            'location_description': 'The rock beside the western stream',
            'rock_photo': {'type': 'topo_feature', 'kind': 'rock_photo'},
            'topo_line': {'type': 'topo_feature', 'kind': 'route_line'},
            'topo_feature': {'type': 'topo_feature', 'kind': 'map_figure'},
            'climbing_discipline': {'disciplines': ['trad']},
        }
        facts = [('climb', 'route', field, value, False) for field,value in requirements.items()]
        facts += [('climb', 'route', 'source_grade', CHOICE, True),
                  ('climb', 'route', 'grade', '6a', False),
                  ('climb', 'route', 'description', 'A corner.', False)]
        self.assertEqual(self.released(*facts, native=True), {('climb',field) for field in requirements})

    def test_requirement_exception_requires_fresh_native_independent_checks(self):
        facts = [('climb', 'route', 'source_date', CHOICE, True),
                 ('climb', 'route', 'location_description', 'Beside the western stream', False),
                 ('climb', 'route', 'climbing_discipline', {'disciplines': ['sport']}, False)]
        for options in ({}, {'native': True, 'fresh': False}, {'native': True, 'accepted': False}):
            with self.subTest(options=options):
                self.assertEqual(self.released(*facts, **options), set())

    def test_native_requirement_with_its_own_doubt_remains_unpublished(self):
        self.assertEqual(self.released(('rock', 'cliff', 'location_description', CHOICE, True),
                                      native=True), set())

    def test_historical_native_acceptance_cannot_republish_a_retired_projection(self):
        self.assertEqual(self.released(('rock', 'cliff', 'location_description', 'Beside the stream', False),
                                      native=True,retired=True),set())

    def test_current_verified_fact_can_progress_while_its_reading_repairs_other_targets(self):
        from rockingest_engine import interpretation_publish as publication
        from rockingest_engine.db import audit
        source, base = self.ready_fact()
        with connect() as db:
            subject, root, revision = uid(), uid(), uid()
            db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)', (subject,source['id']))
            fact_revisions.materialize(db,base,subject_id=subject,observation=str(
                fact_revisions.observation_id(db,source['id'],subject,str(base['id']))))
            db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'fixture','active') ON CONFLICT DO NOTHING", (base['version_id'],))
            db.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state)
                VALUES(%s,%s,'fixture:shared-reading',%s,'[]',1,'repairing')""", (root,base['version_id'],'a'*64))
            db.execute("""INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,%s,'[]')""", (revision,root,base['unit_id'],'b'*64))
            db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s', (revision,root))
            db.execute("""INSERT INTO interpretation_publications(interpretation_id,target,dependency_sha256,fact_id,revision_id)
                VALUES(%s,'claim:verified','c'::text,%s,%s)""", (root,base['id'],revision))
            db.execute("""INSERT INTO interpretation_checks(interpretation_id,target,dependency_sha256,revision_id,work_id,status,evidence)
                VALUES(%s,'claim:verified','c'::text,%s,%s,'accepted','[]')""", (root,revision,base['unit_id']))
            eligible=lambda: {str(r['id']) for r in auto_publish.clean_facts(db,base['version_id'])}
            # An accepted historical check alone cannot bypass a branch hold.
            self.assertNotIn(str(base['id']),eligible())
            audit(db,None,'interpretation.projection_updated',root,{'recipe':publication.PUBLICATION_RECIPE,
                'revisionId':str(revision),'readinessPolicy':publication.READINESS_POLICY,'evidenceSha256':'a'*64})
            self.assertIn(str(base['id']),eligible())
            # Freshness and independent acceptance are both still required.
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s', ('d'*64,root))
            self.assertNotIn(str(base['id']),eligible())
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s', ('a'*64,root))
            db.execute("UPDATE interpretation_checks SET status='pending' WHERE interpretation_id=%s", (root,))
            self.assertNotIn(str(base['id']),eligible())
            db.execute("UPDATE interpretation_checks SET status='accepted' WHERE interpretation_id=%s", (root,))
            db.execute('UPDATE facts SET ready=false WHERE id=%s', (base['id'],))
            self.assertNotIn(str(base['id']),eligible())
            db.rollback()


class ReplacedPositions(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.PersistenceTests.setUp
    source = fixtures.PersistenceTests.source
    ready_fact = fixtures.PersistenceTests.ready_fact

    def position(self, db, source, base, subject_key, subject_id, value, approved=True):
        identifier = uid()
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe)
            VALUES(%s,%s,%s,%s,%s,'boulder',%s,'spatial_observation',%s,%s,%s,%s,false,'',true,%s)''',
            (identifier, base['version_id'], base['page_id'], base['unit_id'], subject_key, subject_key, Jsonb(value), Jsonb(base['citation']),
             identifier.replace('-', '') * 2, base['evidence_sha256'], place_positions.RECIPE))
        fact = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
        observation = fact_revisions.observation_id(db, source['id'], subject_id, identifier)
        fact_revisions.materialize(db, fact, subject_id=subject_id, observation=str(observation))
        fact = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
        if approved:
            request = uid()
            db.execute("INSERT INTO decision_requests(id,source_id,actor_id,state,input,input_sha256) VALUES(%s,%s,%s,'delivered','{}',%s)",
                       (request, source['id'], uid(), request))
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s,'Automatic: test')''',
                (uid(), request, fact['id'], uid(), fact['fact_sha256'], fact['evidence_sha256'], Jsonb(value)))
        return identifier

    def test_only_the_position_chosen_this_pass_stays_current(self):
        source, base = self.ready_fact()
        with connect() as db:
            subject_id = str(uid())
            db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)', (subject_id, source['id']))
            wrong = self.position(db, source, base, 'boulder-a', subject_id, {'at': 'earlier reading'})
            never_sent = self.position(db, source, base, 'boulder-a', subject_id, {'at': 'never approved'}, approved=False)
            right = self.position(db, source, base, 'boulder-a', subject_id, {'at': 'best page'})
            version = {'id': base['version_id'], 'source_id': source['id']}
            pending = place_positions.retract_replaced(db, version, [wrong, right])
            state = {str(row['id']): row['removed'] for row in db.execute('SELECT id,removed FROM facts WHERE id=ANY(%s::uuid[])', ([wrong, never_sent, right],)).fetchall()}
            self.assertEqual(state, {wrong: True, never_sent: True, right: False})
            # Only what reached the catalogue needs withdrawing from it.
            self.assertEqual([str(row['id']) for row in pending], [wrong])
            revision = db.execute('SELECT r.payload FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id WHERE f.id=%s', (wrong,)).fetchone()['payload']
            self.assertEqual((revision['operation'], revision['value'], revision['revision']), ('retract', None, 2))
            self.assertEqual(place_positions.retract_replaced(db, version, []), pending)
            db.rollback()

    def test_integrity_repair_withdraws_only_automatic_scatter_with_an_immutable_successor(self):
        from rockingest_engine import source_integrity
        source, base = self.ready_fact()
        with connect() as db:
            subject = str(uid())
            db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)', (subject, source['id']))
            value = observation(subject, 'boulder', None, -8, 39, 300,
                                'the map the guide links to, which places others in this sector')
            automatic = self.position(db, source, base, 'automatic-rock', subject, value)
            reviewed = self.position(db, source, base, 'reviewed-rock', subject, value)
            printed = self.position(db, source, base, 'printed-rock', subject,
                                    observation(subject, 'boulder', None, -8, 39, 10, 'printed coordinates only'))
            db.execute("UPDATE decisions SET note='Actual human review' WHERE fact_id=%s", (reviewed,))
            before = db.execute('SELECT r.* FROM source_fact_revisions r JOIN facts f ON f.delivery_revision_id=r.id WHERE f.id=%s', (automatic,)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            source_integrity.repair(db, version)
            state = {str(row['id']): row['removed'] for row in db.execute('SELECT id,removed FROM facts WHERE id=ANY(%s::uuid[])', ([automatic, reviewed, printed],)).fetchall()}
            self.assertEqual(state, {automatic: True, reviewed: False, printed: False})
            self.assertEqual(db.execute('SELECT * FROM source_fact_revisions WHERE id=%s', (before['id'],)).fetchone(), before)
            current = db.execute('SELECT r.* FROM source_fact_revisions r JOIN facts f ON f.delivery_revision_id=r.id WHERE f.id=%s', (automatic,)).fetchone()
            self.assertEqual(str(current['previous_revision_id']), str(before['id']))
            self.assertEqual(current['payload']['operation'], 'retract')
            count = db.execute('SELECT count(*) n FROM deliveries WHERE version_id=%s', (version['id'],)).fetchone()['n']
            source_integrity.repair(db, version)
            self.assertEqual(db.execute('SELECT count(*) n FROM deliveries WHERE version_id=%s', (version['id'],)).fetchone()['n'], count)
            self.assertEqual(db.execute('SELECT count(*) n FROM source_fact_revisions WHERE fact_id=%s', (automatic,)).fetchone()['n'], 2)
            db.rollback()


class Belonging(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.PersistenceTests.setUp
    source = fixtures.PersistenceTests.source
    ready_fact = fixtures.PersistenceTests.ready_fact

    def entity(self, db, base, source, key, kind, parent=None):
        db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation) VALUES(%s,%s,%s,%s,'',%s,'[]',%s)",
                   (key, base['version_id'], kind, key, parent, Jsonb(base['citation'])))
        return fact_revisions.bind_subject(db, source['id'], {'key': key})

    def fact(self, db, base, source, key, kind, field, value):
        identifier = uid()
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,'',true,%s)''',
            (identifier, base['version_id'], base['page_id'], base['unit_id'], key, kind, key, field, Jsonb(value), Jsonb(base['citation']),
             identifier.replace('-', '') * 2, base['evidence_sha256'], base['recipe']))
        subject = str(fact_revisions.bind_subject(db, source['id'], {'key': key}))
        fact = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
        fact_revisions.materialize(db, fact, subject_id=subject, observation=str(fact_revisions.observation_id(db, source['id'], subject, identifier)))

    def at(self, longitude, latitude):
        return {'role': 'subject_position', 'normalized': {'geometry': {'type': 'Point', 'coordinates': [longitude, latitude]}}}

    def test_a_boulder_tied_only_to_its_area_stays_unassigned_to_a_sector(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'an-area', 'area')
            self.entity(db, base, source, 'other-area', 'area')
            sector = self.entity(db, base, source, 'a-sector', 'sector', 'an-area')
            self.entity(db, base, source, 'far-sector', 'sector', 'an-area')
            self.entity(db, base, source, 'elsewhere', 'sector', 'other-area')
            self.entity(db, base, source, 'inside', 'boulder', 'a-sector')
            self.entity(db, base, source, 'in-far', 'boulder', 'far-sector')
            self.entity(db, base, source, 'in-elsewhere', 'boulder', 'elsewhere')
            self.entity(db, base, source, 'beside', 'boulder', 'an-area')
            self.entity(db, base, source, 'distant', 'boulder', 'an-area')
            self.entity(db, base, source, 'alone', 'boulder', 'other-area')
            self.entity(db, base, source, 'no-sectors', 'area')
            self.entity(db, base, source, 'stays', 'boulder', 'no-sectors')
            for key, longitude in (('inside', -9.0), ('in-far', -9.2), ('in-elsewhere', -9.4), ('beside', -9.0003), ('distant', -9.05), ('alone', -9.0), ('stays', -9.0)):
                self.fact(db, base, source, key, 'boulder', 'spatial_observation', self.at(longitude, 38.0))
            version = {'id': base['version_id'], 'source_id': source['id']}
            self.assertEqual(place_positions.adopt_into_sectors(db, version), [])
            self.assertEqual(place_positions.adopt_into_sectors(db, version), [])
            parents = {row['key']: row['parent_key'] for row in db.execute("SELECT key,parent_key FROM entities WHERE key IN ('beside','distant','alone','stays')").fetchall()}
            self.assertEqual(parents, {'beside': 'an-area', 'distant': 'an-area', 'alone': 'other-area', 'stays': 'no-sectors'})
            self.assertIsNone(db.execute("SELECT value FROM facts WHERE subject_key='beside' AND field='subject_relation'").fetchone())
            db.rollback()

    def test_a_mutable_parent_index_cannot_publish_another_source_claim(self):
        source, base = self.ready_fact()
        with connect() as db:
            area = self.entity(db, base, source, 'an-area', 'area')
            sector = self.entity(db, base, source, 'a-sector', 'sector', 'an-area')
            self.entity(db, base, source, 'rock', 'boulder', 'a-sector')
            relation = {'contract': 'source.subject-relation.v1', 'relation': 'parent', 'schemaVersion': 1}
            self.fact(db, base, source, 'rock', 'boulder', 'subject_relation', {**relation, 'targetSourceSubjectId': str(area)})
            version = {'id': base['version_id'], 'source_id': source['id']}
            self.assertEqual(place_positions.state_current_parents(db, version), [])
            self.assertEqual(place_positions.state_current_parents(db, version), [])
            latest = db.execute("SELECT value FROM facts WHERE subject_key='rock' AND field='subject_relation' ORDER BY created_at DESC,recipe='source-guide-v1' DESC LIMIT 1").fetchone()['value']
            self.assertEqual(latest['targetSourceSubjectId'], str(area))
            db.rollback()

    def test_what_the_map_marks_as_a_boulder_stays_one(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'an-area', 'area')
            self.entity(db, base, source, 'a-sector', 'sector', 'an-area')
            for key, inner in (('marked', 'rock'), ('group', 'named-rock')):
                self.entity(db, base, source, key, 'sector', 'a-sector')
                self.fact(db, base, source, key, 'boulder', 'map_position', {'kind': 'map_marker', 'label': 'I'})
                self.fact(db, base, source, key, 'sector', 'name', key)
                self.entity(db, base, source, inner, 'boulder', key)
            self.fact(db, base, source, 'rock', 'boulder', 'description', 'Something printed.')
            self.fact(db, base, source, 'named-rock', 'boulder', 'name', 'Named')
            version = {'id': base['version_id'], 'source_id': source['id']}
            self.assertEqual(len(place_positions.keep_marked_boulders(db, version)), 1)
            self.assertEqual(place_positions.keep_marked_boulders(db, version), [])
            kinds = {row['key']: row['kind'] for row in db.execute("SELECT key,kind FROM entities WHERE key IN ('marked','group')").fetchall()}
            self.assertEqual(kinds, {'marked': 'boulder', 'group': 'sector'})
            revision = db.execute("SELECT r.payload FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id WHERE f.subject_key='marked' AND f.field='name'").fetchone()['payload']
            self.assertEqual(revision['subjectKind'], 'boulder')
            place_positions.adopt_orphans(db, version)
            self.assertEqual(db.execute("SELECT parent_key FROM entities WHERE key='rock'").fetchone()['parent_key'], 'marked')
            db.rollback()

    def test_proximity_and_catalogue_constraints_do_not_create_source_relationships(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'an-area', 'area')
            self.entity(db, base, source, 'a-sector', 'sector', 'an-area')
            self.entity(db, base, source, 'inside', 'boulder', 'a-sector')
            self.fact(db, base, source, 'inside', 'boulder', 'spatial_observation', self.at(-9.0, 38.0))
            for key, kind, longitude in (('near', 'boulder', -9.001), ('far', 'boulder', -9.1), ('climb', 'problem', -9.0005), ('unplaced', 'problem', None), ('mill', 'place', -9.0002)):
                self.entity(db, base, source, key, kind)
                self.fact(db, base, source, key, kind, 'description', 'Something printed.')
                if longitude:
                    self.fact(db, base, source, key, kind, 'spatial_observation', self.at(longitude, 38.0))
            self.entity(db, base, source, 'lump', 'boulder', 'a-sector')
            self.entity(db, base, source, 'on-a-boulder', 'boulder', 'lump')
            self.fact(db, base, source, 'on-a-boulder', 'boulder', 'description', 'Something printed.')
            self.entity(db, base, source, 'road', 'place', 'a-sector')
            self.entity(db, base, source, 'gate', 'place', 'road')
            self.fact(db, base, source, 'gate', 'place', 'description', 'Something printed.')
            version = {'id': base['version_id'], 'source_id': source['id']}
            self.assertEqual(place_positions.adopt_orphans(db, version), [])
            self.assertEqual(place_positions.adopt_orphans(db, version), [])
            parents = {row['key']: row['parent_key'] for row in db.execute(
                "SELECT key,parent_key FROM entities WHERE key IN ('near','far','climb','unplaced','on-a-boulder','mill','gate')").fetchall()}
            self.assertEqual(parents, {'near': None, 'far': None, 'climb': None, 'unplaced': None, 'on-a-boulder': 'lump', 'mill': None, 'gate': 'road'})
            db.rollback()

    def test_a_sector_with_no_name_and_nothing_in_it_is_withdrawn(self):
        source, base = self.ready_fact()
        with connect() as db:
            for key in ('leftover', 'named', 'holding'):
                self.entity(db, base, source, key, 'sector')
                self.fact(db, base, source, key, 'sector', 'spatial_observation', self.at(-9.0, 38.0))
            self.fact(db, base, source, 'named', 'sector', 'name', 'Named')
            self.entity(db, base, source, 'child', 'boulder', 'holding')
            place_positions.withdraw_empty_sectors(db, {'id': base['version_id'], 'source_id': source['id']})
            gone = {row['subject_key']: row['removed'] for row in db.execute(
                "SELECT subject_key,removed FROM facts WHERE field='spatial_observation' AND subject_key IN ('leftover','named','holding')").fetchall()}
            self.assertEqual(gone, {'leftover': True, 'named': False, 'holding': False})
            db.rollback()


class RegionFollowsTheReading(Belonging):
    def test_a_later_reading_states_the_new_region_and_withdraws_the_old(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'the-area', 'area')
            self.fact(db, base, source, 'the-area', 'area', 'name', 'The Area')
            point = observation('', '', None, -9.0, 38.0, 10.0, 'test')
            self.fact(db, base, source, 'the-area', 'area', 'spatial_observation', point)
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            live = lambda: {row['name'] for row in db.execute("""SELECT e.name FROM entities e JOIN facts f ON f.subject_key=e.key
                WHERE e.version_id=%s AND e.kind='region' AND f.field='name' AND NOT f.removed""", (version['id'],)).fetchall()}
            parent = lambda: db.execute("""SELECT p.name FROM entities e JOIN entities p ON p.key=e.parent_key WHERE e.key='the-area'""").fetchone()['name']
            book_reading.arrange_region(db, version, {'name': 'First Reading', 'kind': 'municipality'})
            self.assertEqual((live(), parent()), ({'First Reading'}, 'First Reading'))
            book_reading.arrange_region(db, version, {'name': 'first reading', 'kind': 'municipality'})
            self.assertEqual(live(), {'First Reading'})
            book_reading.arrange_region(db, version, {'name': 'Later Reading', 'kind': 'mountain_range'})
            self.assertEqual((live(), parent()), ({'Later Reading'}, 'Later Reading'))
            relations = db.execute("""SELECT f.removed,r.payload->>'operation' AS operation FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
                WHERE f.subject_key='the-area' AND f.field='subject_relation' ORDER BY f.removed""").fetchall()
            self.assertEqual([(row['removed'], row['operation']) for row in relations], [(False, 'upsert'), (True, 'retract')])
            db.rollback()


class WorkerStartup(unittest.TestCase):
    def test_main_does_not_shadow_its_module_imports(self):
        # An inner import made `threading` local to main() and crashed every worker on start.
        self.assertNotIn('threading', main.main.__code__.co_varnames)
        self.assertNotIn('time', main.main.__code__.co_varnames)


if __name__ == '__main__':
    unittest.main()
