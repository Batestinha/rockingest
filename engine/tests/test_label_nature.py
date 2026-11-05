import unittest
from unittest.mock import patch

import jsonschema
import test_auto_publish as seeded
import test_engine as fixtures
from psycopg.types.json import Jsonb
from rockingest_engine import label_nature as labels
from rockingest_engine.db import connect, uid


class LabelNature(unittest.TestCase):
    def test_most_pages_decide_and_a_tie_stays_a_place(self):
        answers = [{'name': 'Rocky Heap', 'nature': 'terrain_feature'}, {'name': 'ROCKY HEAP ', 'nature': 'terrain_feature'}, {'name': 'Rocky Heap', 'nature': 'climbing_place'},
                   {'name': 'Even', 'nature': 'terrain_feature'}, {'name': 'Even', 'nature': 'climbing_place'},
                   {'name': 'Crag', 'nature': 'climbing_place'}, {'name': 'Elsewhere', 'nature': 'not_shown'}, {'name': 'Pair & Trio', 'nature': 'several_sectors'},
                   {'name': 'One Rock', 'nature': 'single_rock'}, {'name': 'Chapter', 'nature': 'not_a_place'},
                   {'name': 'Split', 'nature': 'single_rock'}, {'name': 'Split', 'nature': 'terrain_feature'}]
        self.assertEqual(labels.decide(answers), {'rocky heap': 'terrain_feature', 'one rock': 'single_rock', 'chapter': 'not_a_place'})

    def test_a_page_not_showing_a_name_says_nothing_about_it(self):
        self.assertEqual(labels.decide([{'name': 'Hill', 'nature': 'not_shown'}, {'name': 'Hill', 'nature': 'terrain_feature'}]), {'hill': 'terrain_feature'})

    def test_the_answer_shape_is_strict(self):
        good = {'labels': [{'name': 'A', 'nature': 'several_sectors', 'parts': ['B', 'C'], 'evidence': 'title'}]}
        jsonschema.validate(good, labels.SCHEMA)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate({'labels': [{'name': 'A', 'nature': 'sector', 'parts': [], 'evidence': ''}]}, labels.SCHEMA)

    def test_the_prompt_names_no_place_from_a_guide(self):
        self.assertNotIn('caos', labels.PROMPT.lower())


class SectorsNeedSections(unittest.TestCase):
    SECTION = ['name', 'description', 'rock_type']

    def test_a_name_with_no_section_in_a_guide_that_gives_them_stops_being_a_sector(self):
        sectors = [('Real One', self.SECTION), ('Real Two', self.SECTION), ('Real Three', self.SECTION), ('LABEL', ['name', 'access', 'spatial_observation'])]
        self.assertEqual(labels.no_section_in_guide(sectors, []), {'label'})

    def test_a_guide_without_sections_says_nothing_by_not_giving_one(self):
        self.assertEqual(labels.no_section_in_guide([('One', ['name']), ('Two', ['name']), ('Three', ['name', 'description'])], []), set())

    def test_parts_of_a_joined_heading_are_covered_by_its_section(self):
        sectors = [('Pair & TRIO', self.SECTION), ('Pair', ['name']), ('Trio', ['name']), ('Other', self.SECTION), ('Third', self.SECTION), ('Label', ['name'])]
        self.assertEqual(labels.no_section_in_guide(sectors, []), {'label'})

    def test_a_file_named_after_a_place_covers_it(self):
        sectors = [('Crag', self.SECTION), ('Wall', self.SECTION), ('Own File', ['name']), ('Inside', ['name'])]
        self.assertEqual(labels.no_section_in_guide(sectors, ['2. Own File.pdf']), {'inside'})

    def test_two_spellings_share_one_section(self):
        self.assertEqual(labels.no_section_in_guide([('Sat\u00e3 - Sat\u00e3', self.SECTION), ('SATA SATA', ['name']), ('Other', self.SECTION)], []), set())

    def test_the_names_a_person_confirmed_stay_out_of_the_rule(self):
        import inspect, json, os
        known = json.load(open(os.path.join(os.path.dirname(__file__), 'fixtures', 'known_misread_sectors.json')))
        source = inspect.getsource(labels).lower()
        for names in known['guides'].values():
            for name in names:
                self.assertNotIn(name.lower(), source)


class BecomingALandmark(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.PersistenceTests.setUp
    source = fixtures.PersistenceTests.source
    ready_fact = fixtures.PersistenceTests.ready_fact
    entity = seeded.Belonging.entity
    fact = seeded.Belonging.fact

    def answer(self, db, version_id, name, nature):
        db.execute('''INSERT INTO units(id,version_id,kind,input_key,input,receipt) VALUES(%s,%s,'map_calibration',%s,%s,%s)''',
                   (uid(), version_id, 'test:' + uid(), Jsonb({'stage': labels.STAGE, 'names': [name]}),
                    Jsonb({'labels': [{'name': name, 'nature': nature, 'parts': [], 'evidence': 'test'}]})))

    def test_a_wall_holding_routes_stays_a_place_whatever_the_page_looks_like(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'an-area', 'area')
            self.entity(db, base, source, 'wall', 'sector', 'an-area')
            self.fact(db, base, source, 'wall', 'sector', 'name', 'Big Wall')
            self.entity(db, base, source, 'a-route', 'route', 'wall')
            self.answer(db, base['version_id'], 'Big Wall', 'terrain_feature')
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            version = {**version, 'sha256': version['sha256'] or 'a' * 64}
            with patch('rockingest_engine.reviewed_contract.validate_envelope'):
                labels.apply(db, version)
            self.assertEqual(db.execute("SELECT kind FROM entities WHERE key='wall'").fetchone()['kind'], 'sector')
            db.rollback()

    def test_a_named_rock_stops_being_a_sector_and_only_what_is_acted_on_changes(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'an-area', 'area')
            for key, name, nature in (('label', 'Named Rock', 'single_rock'), ('lone', 'Lone Rock', 'single_rock'), ('chapter', 'A Chapter', 'not_a_place')):
                self.entity(db, base, source, key, 'sector', 'an-area')
                self.fact(db, base, source, key, 'sector', 'name', name)
                self.answer(db, base['version_id'], name, nature)
            self.entity(db, base, source, 'the-rock', 'boulder', 'label')
            self.fact(db, base, source, 'the-rock', 'boulder', 'name', 'Named Rock')
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            version = {**version, 'sha256': version['sha256'] or 'a' * 64}
            with patch('rockingest_engine.reviewed_contract.validate_envelope'):
                self.assertGreater(len(labels.apply(db, version)), 0)
            self.assertEqual(db.execute("SELECT kind FROM entities WHERE key='lone'").fetchone()['kind'], 'sector', 'one rock can be a whole crag')
            self.assertEqual(db.execute("SELECT parent_key FROM entities WHERE key='the-rock'").fetchone()['parent_key'], 'an-area')
            live = lambda key: db.execute('SELECT count(*) AS n FROM facts WHERE subject_key=%s AND NOT superseded AND NOT removed', (key,)).fetchone()['n']
            self.assertEqual(live('label'), 0, 'the rock is already there, so the sector was only its label')
            self.assertEqual(live('chapter'), 0)
            self.assertGreater(live('lone'), 0)
            db.rollback()

    def test_a_name_printed_with_coordinates_for_a_climb_is_not_a_sector(self):
        source, base = self.ready_fact()
        printed = {'role': 'subject_position', 'raw': {'basis': 'printed_coordinates'}, 'normalized': {'geometry': {'type': 'Point', 'coordinates': [-9.4, 38.7]}}, 'subject': {'kind': 'sector'}}
        with connect() as db:
            self.entity(db, base, source, 'an-area', 'area')
            self.entity(db, base, source, 'label', 'sector', 'an-area')
            self.fact(db, base, source, 'label', 'sector', 'name', 'Famous Climb')
            self.fact(db, base, source, 'label', 'sector', 'spatial_observation', printed)
            self.entity(db, base, source, 'rock-a', 'boulder', 'label')
            self.fact(db, base, source, 'rock-a', 'boulder', 'name', 'Boulder A')
            self.entity(db, base, source, 'the-climb', 'problem', 'rock-a')
            self.fact(db, base, source, 'the-climb', 'problem', 'name', 'Famous Climb')
            # A real sector shares a climb's name but has a section of its own.
            self.entity(db, base, source, 'real', 'sector', 'an-area')
            self.fact(db, base, source, 'real', 'sector', 'name', 'Real Place')
            self.fact(db, base, source, 'real', 'sector', 'spatial_observation', printed)
            self.fact(db, base, source, 'real', 'sector', 'access', 'Walk from the road.')
            self.entity(db, base, source, 'namesake', 'problem', 'real')
            self.fact(db, base, source, 'namesake', 'problem', 'name', 'Real Place')
            self.assertEqual([row['key'] for row in labels.located_labels(db, base['version_id'])], ['label'])
            db.execute("SAVEPOINT split_source")
            self.entity(db, base, source, 'old', 'sector', 'an-area')
            db.execute("UPDATE entities SET name='A & B (split)' WHERE key='old'")
            self.assertEqual(labels.located_labels(db, base['version_id']), [], 'a deliberately split source has been decided')
            db.execute("ROLLBACK TO SAVEPOINT split_source")
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            version = {**version, 'sha256': version['sha256'] or 'a' * 64}
            with patch('rockingest_engine.reviewed_contract.validate_envelope'):
                self.assertGreater(len(labels.apply(db, version)), 0)
            live = lambda key: db.execute('SELECT count(*) AS n FROM facts WHERE subject_key=%s AND NOT superseded AND NOT removed', (key,)).fetchone()['n']
            self.assertEqual(live('label'), 0)
            self.assertGreater(live('real'), 0)
            self.assertEqual(db.execute("SELECT parent_key FROM entities WHERE key='rock-a'").fetchone()['parent_key'], 'an-area')
            handed = db.execute("""SELECT value FROM facts WHERE subject_key='rock-a' AND field='spatial_observation' AND NOT superseded AND NOT removed""").fetchone()['value']
            self.assertEqual(handed['raw']['basis'], 'printed_coordinates')
            self.assertEqual(handed['subject']['kind'], 'boulder')
            self.assertEqual(labels.located_labels(db, base['version_id']), [])
            db.rollback()

    def test_a_name_the_guide_uses_for_the_ground_stops_being_a_sector_and_what_was_under_it_moves_up(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'real-sector', 'sector')
            self.fact(db, base, source, 'real-sector', 'sector', 'name', 'Real Sector')
            self.entity(db, base, source, 'heap', 'sector', 'real-sector')
            self.fact(db, base, source, 'heap', 'sector', 'name', 'Rock Heap')
            self.entity(db, base, source, 'rock', 'boulder', 'heap')
            self.fact(db, base, source, 'rock', 'boulder', 'name', 'A Rock')
            self.entity(db, base, source, 'kept', 'sector', 'real-sector')
            self.fact(db, base, source, 'kept', 'sector', 'name', 'Kept Sector')
            self.answer(db, base['version_id'], 'Rock Heap', 'terrain_feature')
            self.answer(db, base['version_id'], 'Kept Sector', 'climbing_place')
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            version = {**version, 'sha256': version['sha256'] or 'a' * 64}
            # The seeded facts carry an empty note that a real delivery never has; the contract is checked live.
            with patch('rockingest_engine.reviewed_contract.validate_envelope'):
                self.assertGreater(len(labels.apply(db, version)), 0)
            kinds = {row['key']: row['kind'] for row in db.execute("SELECT key,kind FROM entities WHERE key IN ('heap','kept','real-sector')").fetchall()}
            self.assertEqual(kinds, {'heap': 'place', 'kept': 'sector', 'real-sector': 'sector'})
            self.assertEqual(db.execute("SELECT parent_key FROM entities WHERE key='rock'").fetchone()['parent_key'], 'real-sector')
            revision = db.execute("""SELECT r.payload FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id WHERE f.subject_key='heap' AND f.field='name'""").fetchone()['payload']
            self.assertEqual(revision['subjectKind'], 'place')
            relation = db.execute("""SELECT value FROM facts WHERE subject_key='rock' AND field='subject_relation' AND NOT superseded AND NOT removed""").fetchone()['value']
            self.assertEqual(relation['relation'], 'parent')
            self.assertTrue(db.execute("SELECT 1 FROM deliveries WHERE version_id=%s", (base['version_id'],)).fetchone(), 'the change is delivered')
            self.assertEqual(labels.apply(db, version), [], 'a second pass changes nothing')
            db.rollback()


if __name__ == '__main__':
    unittest.main()
