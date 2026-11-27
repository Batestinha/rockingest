"""At the REGION level the book reading governs; the verified outline governs from the AREA down (sidecar-e7's ruling for
the user, 2026-11-21: sectubaraog's 132 climbs held on container_outside_outline, and the class-A sources whose outline
REGION is the guide's own area name, held on context_parent_changed against the owner's book region)."""
import unittest
import unittest.mock

from psycopg.types.json import Jsonb

import test_engine as fixtures
from rockingest_engine import book_reading, climb_preparation, fact_revisions
from rockingest_engine.db import connect, uid
from rockingest_engine.place_positions import observation


class BookRegionGoverns(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.PersistenceTests.setUp
    source = fixtures.PersistenceTests.source
    ready_fact = fixtures.PersistenceTests.ready_fact

    def test_book_reading_uses_original_pages_when_an_upload_starts_with_an_archive(self):
        from contextlib import nullcontext
        from rockingest_engine.db import add_unit, stable_id
        from unittest.mock import patch

        with connect() as db, patch.object(book_reading, 'PUBLISH_REGIONS', False):
            sources, versions = [], []
            for minute, name in enumerate(('archive.zip', 'guide.pdf', 'map.pdf')):
                source, version = uid(), uid()
                db.execute("""INSERT INTO sources(id,identity,kind,display_name,created_at)
                    VALUES(%s,%s,'file',%s,'2000-01-01'::timestamptz + make_interval(mins=>%s))""",
                           (source, source, name, minute))
                db.execute('INSERT INTO versions(id,source_id,number,capture_closed) VALUES(%s,%s,1,true)', (version, source))
                sources.append(source)
                versions.append(version)
            pages = []
            for version in versions[1:]:
                page = uid()
                capture = add_unit(db, version, 'capture', 'cover', {})
                db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256)
                    VALUES(%s,%s,%s,1,'Cover','The guide','fixture',%s)""", (page, version, capture, 'a'*64))
                pages.append(page)
            batch = next(b for b in book_reading.batches(db) if str(b[0]['id']) == sources[0])
            key = 'book-v2:pages:' + stable_id(*pages)
            def planned():
                return db.execute('SELECT id,version_id,input FROM units WHERE version_id=%s AND input_key=%s',
                                  (versions[1], key)).fetchone()
            with patch.object(book_reading, 'batches', return_value=[batch]), patch.object(book_reading, '_open', return_value=False):
                db.execute('UPDATE settings SET paused=true WHERE id=1')
                book_reading.maintain(db)
                self.assertIsNone(planned())
                db.execute('UPDATE settings SET paused=false WHERE id=1')
                legacy = add_unit(db, versions[0], 'map_calibration', 'book-v2:' + stable_id(*sources),
                                  {'stage': 'book', 'sourceIds': sources})
                db.execute("""UPDATE units SET attempt=3,error_code='provider_rate_limited',
                            retry_at=now()+interval '1 hour' WHERE id=%s""", (legacy,))
                book_reading.maintain(db)
                self.assertIsNone(planned(), 'the existing attempt owns its retry')
                db.execute("UPDATE units SET receipt='{}' WHERE id=%s", (legacy,))
                book_reading.maintain(db)
                work = planned()
                self.assertIsNotNone(work, 'the two PDFs need a book reading')
                self.assertEqual(work['input'], {'pageId':pages[0], 'stage':'book', 'sourceIds':sources[1:]})
                book_reading.maintain(db)
                self.assertEqual(planned()['id'], work['id'])

            # A legacy ticket may still include the archive when it reaches execution.
            book = {'title': 'Guide', 'parts': [{'file': name, 'area': None} for name in ('guide.pdf', 'map.pdf')],
                    'region': {'name': 'Coast', 'kind': 'coast', 'stated': True, 'evidence': 'Cover'}}
            with patch('rockingest_engine.db.connect', return_value=nullcontext(db)), \
                    patch('rockingest_engine.provider.invoke', return_value={'output': {'books': [book]}, 'provider': {}}):
                result = book_reading.perform({'id':legacy, 'attempt':3, 'input':{'sourceIds':sources}}, {})
            self.assertEqual(set(result['sources'].values()), set(sources[1:]))
            db.rollback()

    def outline(self, db, base, source, *, book='Serra da Estrela', book_entity=False, outline_region='Pedra do Urso'):
        """An adopted outline REGION over an AREA, the book reading's region, and optionally its stated entity."""
        version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
        region, area = 'outline-region-' + uid(), 'outline-area-' + uid()
        for key, kind, name, parent in ((region, 'region', outline_region, None), (area, 'area', 'Pedra do Urso', region)):
            db.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
                VALUES(%s,%s,%s,%s,'',%s,'[]',%s)""", (key, version['id'], kind, name, parent, Jsonb(base['citation'])))
            subject = fact_revisions.bind_subject(db, source['id'], {'key': key})
            db.execute('INSERT INTO guide_outline_nodes(entity_key,version_id,node_id,subject_id) VALUES(%s,%s,%s,%s)',
                       (key, version['id'], key, subject))
            self.recipe_fact(db, base, source, key, kind, 'name', name, 'guide-outline-v1')
        region_subject = db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s', (region,)).fetchone()
        self.recipe_fact(db, base, source, area, 'area', 'subject_relation',
                         {'contract': 'source.subject-relation.v1', 'relation': 'parent', 'schemaVersion': 1,
                          'targetSourceSubjectId': str(region_subject['source_subject_id'])}, 'guide-outline-v1')
        self.recipe_fact(db, base, source, area, 'area', 'spatial_observation', observation('', '', None, -7.6, 40.3, 10.0, 'test'),
                         base['recipe'])
        db.execute("""INSERT INTO guide_outlines(version_id,policy,input_sha256,read_unit_id,verify_unit_id,outline,outline_sha256,structure)
            VALUES(%s,'guide-outline-v1','x',%s,%s,'{"nodes":[]}','y','{"nodes":{}}')""", (version['id'], base['unit_id'], base['unit_id']))
        db.execute("""INSERT INTO source_regions(source_id,reading_version,work_id,name,kind,stated,evidence,book,agent_name)
            VALUES(%s,2,%s,%s,'mountain_range',false,'','Pedra do Urso',%s)""", (source['id'], base['unit_id'], book, book))
        if book_entity:
            key = 'book-region-' + uid()
            db.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
                VALUES(%s,%s,'region',%s,'',NULL,'[]',%s)""", (key, version['id'], book, Jsonb(base['citation'])))
            fact_revisions.bind_subject(db, source['id'], {'key': key})
            self.recipe_fact(db, base, source, key, 'region', 'name', book, 'source-guide-v1')
            book_entity = key
        return version, region, area, book_entity

    def recipe_fact(self, db, base, source, key, kind, field, value, recipe):
        identifier = uid()
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,'',true,%s)''',
            (identifier, base['version_id'], base['page_id'], base['unit_id'], key, kind, key, field, Jsonb(value), Jsonb(base['citation']),
             identifier.replace('-', '') * 2, base['evidence_sha256'], recipe))
        subject = str(fact_revisions.bind_subject(db, source['id'], {'key': key}))
        fact = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
        fact_revisions.materialize(db, fact, subject_id=subject, observation=str(fact_revisions.observation_id(db, source['id'], subject, identifier)))
        return identifier

    def parent_name(self, db, key):
        return db.execute('SELECT p.name FROM entities e JOIN entities p ON p.key=e.parent_key WHERE e.key=%s', (key,)).fetchone()['name']

    def live(self, db, key):
        return sorted((row['field'], row['recipe']) for row in db.execute(
            'SELECT field,recipe FROM facts WHERE subject_key=%s AND NOT removed AND NOT superseded', (key,)).fetchall())

    def test_the_outline_region_yields_and_its_area_goes_under_the_book_region_it_states(self):
        source, base = self.ready_fact()
        with connect() as db:
            version, region, area, _ = self.outline(db, base, source)
            result = book_reading.govern_outline_region(db, version)
            self.assertEqual((result['region'], result['yielding'], result['moved']), ('Serra da Estrela', ['Pedra do Urso'], ['Pedra do Urso']))
            self.assertEqual(self.parent_name(db, area), 'Serra da Estrela')
            # The outline's region and the relation that pointed at it stay as history, withdrawn with the ruling's note.
            self.assertEqual(self.live(db, region), [])
            notes = {row['verification_note'] for row in db.execute(
                "SELECT verification_note FROM facts WHERE (subject_key=%s OR (subject_key=%s AND field='subject_relation' AND recipe='guide-outline-v1'))",
                (region, area)).fetchall()}
            self.assertEqual(notes, {book_reading.OUTLINE_REGION_YIELDS})
            self.assertIn(('subject_relation', 'source-guide-v1'), self.live(db, area))
            self.assertIsNone(book_reading.govern_outline_region(db, version), 'once nothing yields, nothing is written')
            db.rollback()

    def test_an_existing_book_region_takes_the_area_and_no_second_region_is_stated(self):
        source, base = self.ready_fact()
        with connect() as db:
            version, region, area, book = self.outline(db, base, source, book_entity=True)
            book_reading.govern_outline_region(db, version)
            self.assertEqual(db.execute('SELECT parent_key FROM entities WHERE key=%s', (area,)).fetchone()['parent_key'], book)
            regions = db.execute("""SELECT count(DISTINCT e.key) n FROM entities e JOIN facts f ON f.subject_key=e.key AND f.field='name'
                AND NOT f.removed WHERE e.version_id=%s AND e.kind='region'""", (version['id'],)).fetchone()['n']
            self.assertEqual(regions, 1)
            db.rollback()

    def test_an_outline_region_named_as_the_book_s_never_yields(self):
        source, base = self.ready_fact()
        with connect() as db:
            version, region, area, _ = self.outline(db, base, source, book='serra da estrela', outline_region='Serra da Estrela')
            self.assertEqual(book_reading.yielding_outline_regions(db, version), [])
            self.assertIsNone(book_reading.govern_outline_region(db, version))
            self.assertEqual(self.parent_name(db, area), 'Serra da Estrela')
            db.rollback()

    def test_the_preview_proves_no_write_and_names_what_would_move(self):
        source, base = self.ready_fact()
        with connect() as db:
            book = 'Serra da Estrela ' + uid()[:8]
            version, region, area, _ = self.outline(db, base, source, book=book)
            db.commit()
        before = self.digest()
        with connect() as db:
            found = [row for row in book_reading.preview_outline_regions(db) if row['bookRegion'] == book]
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]['moved'], found[0]['bookRegionExists']), (['Pedra do Urso'], False))
        self.assertEqual(before, self.digest())
        with connect() as db:
            db.execute('SET TRANSACTION READ ONLY')
            with self.assertRaises(Exception):
                book_reading.govern_outline_region(db, version)

    def digest(self):
        with connect() as db:
            return {table: db.execute("SELECT count(*) AS n,md5(coalesce(string_agg(row_to_json(t)::text,'' ORDER BY row_to_json(t)::text),'')) "
                                      "AS sha FROM " + table + ' t').fetchone()
                    for table in ('facts', 'entities', 'source_fact_revisions', 'climb_work', 'audit')}

    def test_the_book_region_is_a_container_only_once_the_switch_is_on(self):
        source, base = self.ready_fact()
        with connect() as db:
            version, region, area, book = self.outline(db, base, source, book_entity=True)
            subject = str(db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s', (book,)).fetchone()['source_subject_id'])
            book_reading.switch_outline_regions(db, False, 'test', uid())
            self.assertIsNone(climb_preparation.book_region_subject(db, version))
            book_reading.switch_outline_regions(db, True, 'test', uid())
            self.assertEqual(climb_preparation.book_region_subject(db, version), subject)
            self.assertTrue(book_reading.outline_regions_on(db))
            with self.assertRaises(ValueError):
                book_reading.switch_outline_regions(db, True, '', uid())
            db.rollback()

    def decide(self, db, fact_id, note, *, lapsed=False):
        fact = db.execute('SELECT * FROM facts WHERE id=%s', (fact_id,)).fetchone()
        db.execute("""INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note)
            VALUES(%s,%s,%s,%s,'approved',%s,%s,%s,%s)""", (uid(), uid(), fact_id, uid(), ('0' * 64) if lapsed else fact['fact_sha256'],
                                                          fact['evidence_sha256'], Jsonb(fact['value']), note))

    def old_relation(self, db, area):
        return db.execute("SELECT id FROM facts WHERE subject_key=%s AND field='subject_relation' AND recipe='guide-outline-v1'",
                          (area,)).fetchone()['id']

    def with_actor(self, db, source):
        db.execute('UPDATE sources SET actor_id=%s WHERE id=%s', (uid(), source['id']))

    def retraction_decided(self, db, fact_id):
        return db.execute("""SELECT d.note FROM facts f JOIN decisions d ON d.fact_id=f.id AND d.fact_sha256=f.fact_sha256
            WHERE f.id=%s AND f.removed""", (fact_id,)).fetchone()

    def test_the_withdrawal_of_an_automatically_approved_old_parent_is_delivered_and_decided(self):
        """Vale das Acácias, 2026-11-21: the area's old outline relation was approved (Automatic) and withdrawn, but its
        withdrawal was never delivered, so the approved upsert stayed in force beside the new parent: source_parent_conflict."""
        source, base = self.ready_fact()
        with connect() as db:
            self.with_actor(db, source)
            version, region, area, _ = self.outline(db, base, source, book_entity=True)
            old = self.old_relation(db, area)
            self.decide(db, old, 'Automatic: the independently verified guide outline')
            result = book_reading.govern_outline_region(db, version)
            self.assertEqual(result['moved'], ['Pedra do Urso'])
            self.assertGreaterEqual(result['delivered'], 1)
            self.assertEqual(self.retraction_decided(db, old)['note'], 'Automatic: ' + book_reading.OUTLINE_REGION_YIELDS)
            db.rollback()

    def test_a_person_approved_old_parent_is_never_overridden_and_is_listed(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.with_actor(db, source)
            version, region, area, _ = self.outline(db, base, source, book_entity=True)
            old = self.old_relation(db, area)
            self.decide(db, old, 'Reviewed in Rockdev: this area sits in Pedra do Urso')
            result = book_reading.govern_outline_region(db, version)
            self.assertEqual((result['moved'], result['heldForReview']), ([], [str(old)]))
            self.assertEqual(self.parent_name(db, area), 'Pedra do Urso')
            self.assertFalse(db.execute('SELECT removed FROM facts WHERE id=%s', (old,)).fetchone()['removed'])
            self.assertTrue(db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='sources.book_region_person_held'",
                                       (version['id'],)).fetchone())
            db.rollback()

    def test_a_lapsed_person_approval_does_not_hold_the_rule(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.with_actor(db, source)
            version, region, area, _ = self.outline(db, base, source, book_entity=True)
            old = self.old_relation(db, area)
            self.decide(db, old, 'Reviewed in Rockdev', lapsed=True)
            result = book_reading.govern_outline_region(db, version)
            self.assertEqual(result['moved'], ['Pedra do Urso'])
            self.assertIsNotNone(self.retraction_decided(db, old))
            db.rollback()

    def test_a_source_governed_before_its_changes_were_delivered_gets_them_delivered_by_the_next_pass(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.with_actor(db, source)
            version, region, area, _ = self.outline(db, base, source, book_entity=True)
            old = self.old_relation(db, area)
            with unittest.mock.patch.object(book_reading, 'deliver_governed', return_value=0):
                book_reading.govern_outline_region(db, version)  # as 16e did: withdrawn, never delivered
            self.assertIsNone(self.retraction_decided(db, old))
            book_reading.switch_outline_regions(db, True, 'test', uid())
            self.assertIsNone(book_reading.maintain_outline_regions(db, version), 'nothing left to yield')
            self.assertIsNotNone(self.retraction_decided(db, old))
            db.rollback()

    # pdurso / Vale das Acácias (2026-11-21, after 16g): the outline had left the book region reading UNRESOLVED ("Serra da Estrela is not printed"), and climb_work.context dropped every such parent: the moved area had none (source_parent_unresolved) and the assembler generated a region "Pedra do Urso · region" over the owner's area.
    def test_the_book_region_is_kept_as_a_parent_the_outline_left_unresolved_once_it_governs(self):
        from rockingest_engine import climb_work
        source, base = self.ready_fact()
        with connect() as db:
            version, region, area, book = self.outline(db, base, source, book_entity=True)
            subject = lambda key: str(db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s',
                                                 (key,)).fetchone()['source_subject_id'])
            area_subject, book_subject = subject(area), subject(book)
            structure = {'nodes': {}, 'legacy': {book_subject: None}, 'legacyRocks': {}}

            def reader(db, version_id, batch):
                return [{'revision_id': 'r-area', 'created_at': 1, 'payload': {
                    'operation': 'upsert', 'field': 'subject_relation', 'sourceSubjectId': area_subject,
                    'value': {'relation': 'parent', 'targetSourceSubjectId': book_subject}}}] if area_subject in batch else []
            off, _rows = climb_work.context(db, version['id'], area_subject, structure, reader=reader)
            self.assertNotIn(book_subject, off, 'before the switch: as the outline says')
            book_reading.switch_outline_regions(db, True, 'test', uid())
            on, _rows = climb_work.context(db, version['id'], area_subject, structure, reader=reader)
            self.assertIn(book_subject, on)
            db.rollback()

    def test_the_governed_book_region_asks_its_map_question_over_the_places_it_holds(self):
        """16e asked the book region's map question over its own subject alone: the one page that prints its name. An
        absence read from that page says nothing of the guide's other maps (57 climbs of five sources waited on it,
        2026-11-21). It is asked over every place it holds, once per source."""
        from rockingest_engine import climb_assessment, climb_omission_evidence as original
        source, base = self.ready_fact()
        with connect() as db:
            version, region, area, book = self.outline(db, base, source, book_entity=True)
            version = db.execute("UPDATE versions SET capture_closed=true WHERE id=%s RETURNING *", (version['id'],)).fetchone()
            subject = lambda key: str(db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s',
                                                 (key,)).fetchone()['source_subject_id'])
            book_subject, area_subject = subject(book), subject(area)
            rejected = subject(region)
            structure = {'nodes': {}, 'legacy': {book_subject: None, rejected: None}, 'legacyRocks': {}}
            book_reading.switch_outline_regions(db, True, 'test', uid())
            record = {'id': uid(), 'evidenceIds': ['e1'], 'fields': {
                'kind': 'REGION', 'name': 'Serra da Estrela', 'generated': False, 'media': [],
                'sources': [{'sourceId': str(source['id']), 'subjectId': book_subject}],
                'spatial': {'footprint': None, 'evidenceIds': []}}}
            asked = []

            def omissions(db, version, target, assessment_id=None, **_):
                asked.append(target)
                return None
            with unittest.mock.patch('rockingest_engine.climb_work.outline_structure', return_value=structure), \
                    unittest.mock.patch('rockingest_engine.climb_approach_routing.prepare'), \
                    unittest.mock.patch('rockingest_engine.access_omission.settle'), \
                    unittest.mock.patch('rockingest_engine.map_access.untied_note'), \
                    unittest.mock.patch.object(climb_assessment, 'omissions', omissions):
                candidate = {'records': [record], 'errors': []}
                climb_preparation.prepare(db, version, candidate, [])
            self.assertEqual(candidate['errors'], ['container_map_assessment_pending:' + record['id']])
            (target,) = asked
            self.assertIn(area_subject, target['dependencies'], 'the places the book region holds')
            self.assertNotIn(rejected, target['dependencies'], 'a reading the outline rejected is not one of them')
            questions = original.questions(db, version, target)
            self.assertEqual([q['elements'] for q in questions], [['guidebook_map']])
            self.assertTrue(questions[0]['pages'], 'the question has originals to ask about')
            self.assertIn(area_subject, questions[0]['subjectIds'], "the guide's places are part of the question")
            own = original.questions(db, version, {**target, 'dependencies': [book_subject]})
            self.assertEqual(own[0]['subjectIds'], [book_subject], 'before: only the region itself (16e)')
            db.rollback()

    def test_no_second_relation_when_one_to_the_book_region_is_in_force(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.with_actor(db, source)
            version, region, area, book = self.outline(db, base, source, book_entity=True)
            target = str(db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s', (book,)).fetchone()['source_subject_id'])
            self.recipe_fact(db, base, source, area, 'area', 'subject_relation',
                             {'contract': 'source.subject-relation.v1', 'relation': 'parent', 'schemaVersion': 1, 'targetSourceSubjectId': target},
                             'source-guide-v1')
            book_reading.govern_outline_region(db, version)
            live = db.execute("""SELECT count(*) n FROM facts WHERE subject_key=%s AND field='subject_relation' AND NOT removed
                AND value->>'targetSourceSubjectId'=%s""", (area, target)).fetchone()['n']
            self.assertEqual(live, 1)
            db.rollback()


if __name__ == '__main__':
    unittest.main()


class WakesSkipClimbsAlreadyQueued(unittest.TestCase):
    def test_a_climb_waiting_to_be_judged_is_not_bumped_again(self):
        import inspect
        self.assertIn('generation<=completed_generation', inspect.getsource(book_reading.wake_region_holds))
