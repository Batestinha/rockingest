"""A sector's access read from its own words, quote-checked, published, and handed over from the whole-guide reading."""
import unittest

from psycopg.types.json import Jsonb

from rockingest_engine import access_reading, fact_revisions, map_access, sector_access
from rockingest_engine.db import add_unit, connect, digest, uid
import test_map_access_db as map_tests  # its fixtures; its own tests run in their own module

OWN = 'Estacionar no Parking Exemplo junto ao farol. Seguir o trilho para norte durante 10 minutos até à praia.'
FOREIGN = 'Partindo do retiro de surf, descer pela estrada de terra até à baía.'


class SectorAccessTests(map_tests.MapAccessTests):
    """Reuses the outline and linked-map fixtures."""


for _name in [name for name in dir(map_tests.MapAccessTests) if name.startswith('test_')]:
    setattr(SectorAccessTests, _name, None)


def _whole_guide_fact(db, f, key, subject, field='approach_route'):
    """A v1 statement of this sector's access, delivered, as the whole-guide reading left it."""
    fact = uid()
    citation = {'sourceDocumentId': f['version'], 'pageId': f['page'], 'pageNumber': 1, 'sourceText': FOREIGN,
                'imageUrl': None, 'locator': {}, 'evidenceSha256': f['sha']}
    value = ({'schemaVersion': 1, 'name': None, 'parking': None, 'directions': FOREIGN, 'minutes': None, 'metres': None,
              'steepnessStars': None, 'safetyStars': None, 'line': None, 'lineOrigin': None} if field == 'approach_route' else
             {'schemaVersion': 1, 'parking': {'name': 'estacionamento de Exemplo', 'point': [-8.01, 40.01], 'where': 'Exemplo'},
              'evidence': 'Estacionar no estacionamento de Exemplo'})
    db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
        fact_sha256,evidence_sha256,ready,recipe) VALUES(%s,%s,%s,%s,%s,'sector','Praia do Exemplo',%s,%s,%s,%s,%s,true,%s)''',
        (fact, f['version'], f['page'], f['unit'], key, field, Jsonb(value), Jsonb(citation), digest(fact), f['sha'], access_reading.RECIPE))
    observation = fact_revisions.observation_id(db, f['source'], subject, f'access:{field}:v1')
    fact_revisions.materialize(db, db.execute('SELECT * FROM facts WHERE id=%s', (fact,)).fetchone(), subject_id=subject,
                               observation=str(observation), visibility='MEMBERS')
    return fact


def test_a_sector_is_read_from_its_own_words_and_hands_over_from_the_whole_guide_reading(self):
    f, version, key, maps = map_tests._sector_test(self)
    with connect() as db:
        map_access.apply(db, version)  # The map's parking pin is now a known parking of this sector.
        places, structure = map_access.outline_places(db, version)
        subject = places[key]['subject']
        legacy = [s for s, node in structure['legacy'].items() if node == subject]
        old = _whole_guide_fact(db, f, key, subject)
        # As on Cabo, the whole-guide reading wrote its parking to the reading's own subject, which the outline adopts.
        old_parking = _whole_guide_fact(db, f, legacy[0], subject, 'served_by_parking')
    # The guide's own words about reaching this sector, on one of its readings.
    reading_place = {**f, 'subject': legacy[0], 'subject_kind': 'sector'}
    self.add_fact(reading_place, 'access', OWN)
    with connect() as db:
        self.assertTrue(sector_access.enabled(db, version))
        self.assertIsNone(access_reading.due(db, version), 'no new whole-guide reading once sectors are read')
        (wanted,) = sector_access.due(db, version)
        context = wanted['input']['context']
        self.assertEqual([line['text'] for line in context['said']], [OWN], "only this sector's own words")
        self.assertEqual([p['name'] for p in context['parkings'].values()], ['Parking Exemplo'])
        unit = add_unit(db, f['version'], 'map_calibration', wanted['key'], wanted['input'])
        self.assertEqual(sector_access.due(db, version), [], 'read once until its evidence changes')
        row = db.execute('SELECT * FROM units WHERE id=%s', (unit,)).fetchone()
        reading = {'approaches': [{'parking': 'P1', 'quote': 'Estacionar no Parking Exemplo junto ao farol. Seguir o trilho para norte',
                                   'minutes': 10, 'metres': None, 'steepness': None, 'safety': None},
                                  {'parking': None, 'quote': 'descer pela estrada de terra até à baía',
                                   'minutes': None, 'metres': None, 'steepness': None, 'safety': None}],
                   'parkings': [{'parking': 'P1', 'name': 'Parking Exemplo', 'quote': 'Estacionar no Parking Exemplo junto ao farol'}],
                   'tide': []}
        receipt = sector_access.commit(db, row, {'reading': reading, 'provider': {'synthetic': True}})
        self.assertEqual([r['claim']['quote'] for r in receipt['refused']], ['descer pela estrada de terra até à baía'],
                         "another sector's words are refused, never published")
        self.assertEqual(receipt['verification'], 'not_needed', 'the parking is named in its own words')
        self.assertEqual(sector_access.read_sectors(db, version), {key})
        drawn = {r['id']: r['field'] for r in db.execute('''SELECT id,field FROM facts WHERE version_id=%s AND recipe=%s AND NOT removed''',
                                                         (f['version'], map_access.RECIPE)).fetchall()}
        self.assertEqual(set(drawn.values()), {'served_by_parking', 'approach_route'})
        written = sector_access.apply(db, version)
        rows = {r['field']: r for r in db.execute('''SELECT * FROM facts WHERE version_id=%s AND recipe=%s AND NOT removed''',
                                                    (f['version'], sector_access.RECIPE)).fetchall()}
        # The guide's own map already states this parking and draws this walk from it: one parking, one approach.
        self.assertEqual(rows, {}, 'nothing the map states is stated twice')
        still = {r['id'] for r in db.execute('''SELECT id FROM facts WHERE version_id=%s AND recipe=%s AND NOT removed''',
                                             (f['version'], map_access.RECIPE)).fetchall()}
        self.assertEqual(still, set(drawn), "the guide's own map access (linked-map-access-v1) is never retired")
        retired = db.execute('SELECT removed,verification_note FROM facts WHERE id=%s', (old,)).fetchone()
        self.assertTrue(retired['removed'], "this sector's whole-guide statement is retired")
        self.assertEqual(retired['verification_note'], sector_access.GONE)
        self.assertTrue(db.execute('SELECT removed FROM facts WHERE id=%s', (old_parking,)).fetchone()['removed'],
                        "the sector's whole-guide parking (a second name for the map's) is retired: one parking stays")
        self.assertIn(old, [str(w) for w in written] + list(written))
        # Publishing again changes nothing.
        self.assertEqual(sector_access.apply(db, version), [])


SectorAccessTests.test_a_sector_is_read_from_its_own_words_and_hands_over_from_the_whole_guide_reading = \
    test_a_sector_is_read_from_its_own_words_and_hands_over_from_the_whole_guide_reading


if __name__ == '__main__':
    unittest.main()
