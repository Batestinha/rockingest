"""At the REGION level the book reading governs; the verified outline governs from the AREA down (sidecar-e7's ruling for
the user, 2026-11-21: sectubaraog's 132 climbs held on container_outside_outline, and the class-A sources whose outline
REGION is the guide's own area name, held on context_parent_changed against the owner's book region)."""
import unittest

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


if __name__ == '__main__':
    unittest.main()
