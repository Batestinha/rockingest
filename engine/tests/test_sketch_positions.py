"""Sketch positions: what a page prints, its facing page, the guide's own anchors, and headings."""
import unittest
from unittest.mock import patch

import test_engine as fixtures
from psycopg.types.json import Jsonb
from rockingest_engine import fact_revisions, place_positions, sketch_inference, source_integrity
from rockingest_engine.db import add_unit, connect, uid
from rockingest_engine.interpretation_publish import sector_headings


class SketchPositionTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.PersistenceTests.setUp
    source = fixtures.PersistenceTests.source
    ready_fact = fixtures.PersistenceTests.ready_fact

    def entity(self, db, base, source, key, kind, parent=None, name=None):
        db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation) VALUES(%s,%s,%s,%s,%s,%s,'[]',%s)",
                   (key, base['version_id'], kind, name or key, key, parent, Jsonb(base['citation'])))
        return fact_revisions.bind_subject(db, source['id'], {'key': key})

    def fact(self, db, base, source, key, kind, field, value, page_id=None):
        identifier = uid()
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,'',true,%s)''',
            (identifier, base['version_id'], page_id or base['page_id'], base['unit_id'], key, kind, key, field, Jsonb(value), Jsonb(base['citation']),
             identifier.replace('-', '') * 2, base['evidence_sha256'], base['recipe']))
        subject = str(fact_revisions.bind_subject(db, source['id'], {'key': key}))
        fact = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
        fact_revisions.materialize(db, fact, subject_id=subject, observation=str(fact_revisions.observation_id(db, source['id'], subject, identifier)))
        return identifier

    def page(self, db, base, number, calibration=None, status='fitted'):
        unit = add_unit(db, base['version_id'], 'page', uid(), {})
        page_id = uid()
        db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,width,height) VALUES(%s,%s,%s,%s,%s,'','blob',%s,840,1190)''',
                   (page_id, base['version_id'], unit, number, f'Page {number}', page_id))
        if calibration is not None:
            db.execute('INSERT INTO source_map_calibrations(page_id,version_id,work_id,calibration,status,detail) VALUES(%s,%s,%s,%s,%s,%s)',
                       (page_id, base['version_id'], unit, Jsonb(calibration), status, Jsonb({})))
        return page_id

    def box(self, x, y):
        return {'kind': 'map_marker', 'type': 'topo_feature', 'label': '', 'meaning': '', 'featureId': uid(), 'featureKeys': [],
                'geometry': {'type': 'box', 'points': [{'x': x - .02, 'y': y - .02}, {'x': x + .02, 'y': y + .02}]}}

    def located(self, lon, lat, metres, basis='map_link', role='subject_position'):
        return {'role': role, 'raw': {'basis': basis}, 'normalized': {'geometry': {'type': 'Point', 'coordinates': [lon, lat]}},
                'positionalUncertainty': {'horizontalMetres': metres}}

    def test_a_place_the_guide_files_boulders_under_is_a_sector(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'an-area', 'area')
            self.entity(db, base, source, 'picnic', 'place', 'an-area', name='Biodiversidade')
            self.entity(db, base, source, 'viewpoint', 'place', 'an-area')
            self.entity(db, base, source, 'bloco-1', 'boulder', 'picnic')
            self.fact(db, base, source, 'picnic', 'place', 'name', 'Biodiversidade')
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            delivered = []
            # Delivery of a kind change is the label readings' path, covered by their tests.
            with patch('rockingest_engine.label_nature._deliver_changes', side_effect=lambda db, version, changed: delivered.extend(changed)):
                changed = source_integrity.places_holding_boulders(db, version)
            self.assertEqual(delivered, changed)
            kinds = {row['key']: row['kind'] for row in db.execute("SELECT key,kind FROM entities WHERE key IN ('picnic','viewpoint')").fetchall()}
            self.assertEqual(kinds, {'picnic': 'sector', 'viewpoint': 'place'})
            self.assertEqual(len(changed), 1)
            self.assertEqual(db.execute("SELECT subject_kind FROM facts WHERE subject_key='picnic' AND field='name'").fetchone()['subject_kind'], 'sector')
            self.assertEqual(source_integrity.places_holding_boulders(db, version), [])
            db.rollback()

    def test_a_chapter_heading_stands_over_the_sectors_it_names(self):
        source, base = self.ready_fact()
        with connect() as db:
            for key, name in (('h', 'ÉDEN, CANAL & ARCA'), ('e', 'Éden'), ('c', 'Canal'), ('a', 'Arca'), ('p', 'Países Baixos')):
                self.entity(db, base, source, key, 'sector', name=name)
            self.assertEqual(sector_headings(db, base['version_id']), {'h': {'e', 'c', 'a'}})
            db.rollback()

    def test_a_coordinate_printed_beside_a_boulders_name_is_that_boulders_own(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'a-sector', 'sector')
            self.entity(db, base, source, 'punho', 'boulder', 'a-sector', name='Boulder C')
            self.entity(db, base, source, 'other', 'boulder', 'a-sector', name='Boulder B')
            self.fact(db, base, source, 'punho', 'boulder', 'name', 'Punho de Lucifer')
            self.fact(db, base, source, 'punho', 'boulder', 'map_position', self.box(.5, .8))
            self.fact(db, base, source, 'other', 'boulder', 'map_position', self.box(.5, .7))
            page = db.execute('SELECT * FROM pages WHERE id=%s', (base['page_id'],)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            calibration = {'isMap': True, 'controls': [{'coordinateText': '38°46\'44.1"N 9°23\'27.9"W', 'x': .55, 'y': .9, 'beside': 'Punho de Lúcifer'},
                                                       {'coordinateText': '38°46\'40.0"N 9°23\'20.0"W', 'x': .1, 'y': .1, 'beside': None}]}
            stored = place_positions.printed_beside(db, version, page, calibration)
            self.assertEqual(len(stored), 1)
            fact = db.execute('SELECT * FROM facts WHERE id=%s', (stored[0],)).fetchone()
            self.assertEqual((fact['subject_key'], fact['field'], fact['value']['raw']['basis'], fact['value']['role']),
                             ('punho', 'spatial_observation', 'printed_coordinates', 'subject_position'))
            self.assertAlmostEqual(fact['value']['normalized']['geometry']['coordinates'][1], 38.778917, places=5)
            self.assertEqual(fact['verification_note'], place_positions.BESIDE_NOTE)
            self.assertEqual(place_positions.printed_beside(db, version, page, calibration), [])
            db.rollback()

    def test_pages_placed_exactly_by_what_they_print_are_not_read_again(self):
        source, base = self.ready_fact()
        with connect() as db:
            exact = self.page(db, base, 2, {'isMap': True, 'controls': [{'coordinateText': 'x', 'x': .1, 'y': .1}]})
            db.execute("UPDATE source_map_calibrations SET detail=%s WHERE page_id=%s", (Jsonb({'residualMetres': 12.0}), exact))
            rough = self.page(db, base, 3, {'isMap': True, 'controls': [], 'sketchFit': {'level': 'rough'}})
            unusable = self.page(db, base, 4, {'isMap': True, 'controls': []}, status='unusable')
            unread = self.page(db, base, 5)
            self.entity(db, base, source, 'rock', 'boulder')
            for number, page_id in ((2, exact), (3, rough), (4, unusable), (5, unread)):
                self.fact(db, base, source, 'rock', 'boulder', 'map_position', self.box(.5, .5), page_id=page_id)
            due = {str(row['page_id']) for row in place_positions.calibration_pages(db, base['version_id'])}
            self.assertEqual(due, {rough, unusable, unread})
            db.rollback()

    def test_a_sector_the_guide_has_located_anchors_its_sketch_pages(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'a-sector', 'sector', name='Kings of Fighter')
            self.entity(db, base, source, 'rock', 'boulder', 'a-sector')
            self.fact(db, base, source, 'rock', 'boulder', 'map_position', self.box(.5, .5))
            self.fact(db, base, source, 'a-sector', 'sector', 'map_position', self.box(.2, .3))
            self.assertIsNone(sketch_inference.page_sector_anchor(db, base['version_id'], base['page_id']))
            self.fact(db, base, source, 'a-sector', 'sector', 'spatial_observation', self.located(-8.12, 40.69, 15.0))
            anchor = sketch_inference.page_sector_anchor(db, base['version_id'], base['page_id'])
            self.assertEqual((anchor['name'], anchor['longitude'], anchor['latitude']), ('Kings of Fighter', -8.12, 40.69))
            self.assertAlmostEqual(anchor['point']['x'], .2)
            self.assertEqual(anchor['uncertainty'], 15.0 + sketch_inference.SECTOR_SKETCH_REACH_METRES)
            # A sector only roughly placed cannot anchor anything.
            db.execute("UPDATE facts SET value=%s WHERE subject_key='a-sector' AND field='spatial_observation'", (Jsonb(self.located(-8.12, 40.69, 1000.0)),))
            self.assertIsNone(sketch_inference.page_sector_anchor(db, base['version_id'], base['page_id']))
            db.rollback()

    def test_a_position_the_sketch_cannot_vouch_for_is_withdrawn_and_its_container_follows(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'an-area', 'area')
            self.entity(db, base, source, 'a-sector', 'sector', 'an-area')
            self.entity(db, base, source, 'rock', 'boulder', 'a-sector')
            self.entity(db, base, source, 'other', 'boulder', 'a-sector')
            calculated = lambda lon, lat, metres: {**self.located(lon, lat, metres, basis='source_geometry'),
                                                   'normalization': {'recipeVersion': place_positions.RECIPE, 'warnings': []}}
            rough = self.fact(db, base, source, 'rock', 'boulder', 'spatial_observation', calculated(-8.12, 40.69, place_positions.WHEREABOUTS_METRES + 1))
            fine = self.fact(db, base, source, 'other', 'boulder', 'spatial_observation', calculated(-8.121, 40.691, 60.0))
            sector = self.fact(db, base, source, 'a-sector', 'sector', 'spatial_observation', calculated(-8.1205, 40.6905, 60.0))
            area = self.fact(db, base, source, 'an-area', 'area', 'spatial_observation', calculated(-8.1205, 40.6905, 60.0))
            db.execute('UPDATE facts SET recipe=%s WHERE id=ANY(%s::uuid[])', (place_positions.RECIPE, [rough, fine, sector, area]))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            # The boulder hanging on nothing closer than a town goes; the sector and area still stand on the other boulder.
            self.assertEqual(place_positions.retract_unplaceable(db, version), [rough])
            gone = db.execute('SELECT removed,verification_note FROM facts WHERE id=%s', (rough,)).fetchone()
            self.assertEqual((gone['removed'], gone['verification_note']), (True, place_positions.UNPLACEABLE))
            self.assertEqual([f['removed'] for f in db.execute('SELECT removed FROM facts WHERE id=ANY(%s::uuid[]) ORDER BY id', ([fine, sector, area],)).fetchall()], [False, False, False])
            # Once the last placed boulder is withdrawn, the calculated container positions go with it.
            db.execute('UPDATE facts SET removed=true WHERE id=%s', (fine,))
            self.assertEqual(sorted(place_positions.retract_unplaceable(db, version)), sorted([sector, area]))
            notes = {f['id']: f['verification_note'] for f in db.execute('SELECT id,verification_note FROM facts WHERE id=ANY(%s::uuid[])', ([sector, area],)).fetchall()}
            self.assertEqual(set(notes.values()), {place_positions.STALE_CONTAINER})
            # The withdrawals are immutable successor revisions, ready for delivery with the other replacements.
            self.assertTrue(all(db.execute("SELECT 1 FROM source_fact_revisions WHERE fact_id=%s AND payload->>'operation'='retract'", (f,)).fetchone()
                                for f in (rough, sector, area)))
            self.assertEqual(place_positions.retract_unplaceable(db, version), [])
            db.rollback()

    def test_a_container_position_that_cannot_stand_is_not_stored_and_withdrawn_every_pass(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'a-sector', 'sector')
            self.entity(db, base, source, 'rock', 'boulder', 'a-sector')
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            citation = db.execute('SELECT * FROM facts WHERE id=%s', (self.fact(db, base, source, 'a-sector', 'sector', 'name', 'A sector'),)).fetchone()
            from rockingest_engine.linked_maps import _position
            def store(lon):
                return place_positions._store(db, version, 'a-sector', _position(lon, 40.69, 60.0, 'test'), str(version['source_id']),
                                              citation, None, 'test-origin')
            def revisions(identifier):
                return db.execute("""SELECT revision,payload->>'operation' operation FROM source_fact_revisions WHERE fact_id=%s
                    ORDER BY revision""", (identifier,)).fetchall()
            # Nothing in the sector is placed: its calculated position would be withdrawn at once.
            sector = store(-8.12)
            fact = db.execute('SELECT removed,verification_note FROM facts WHERE id=%s', (sector,)).fetchone()
            self.assertEqual((fact['removed'], fact['verification_note']), (True, place_positions.STALE_CONTAINER))
            self.assertEqual(revisions(sector), [], 'never stated, so nothing to retract')
            for lon in (-8.121, -8.122):
                store(lon)
                place_positions.retract_unplaceable(db, version)
            self.assertEqual(revisions(sector), [], 'a later pass does not state and withdraw it again')
            # Once a boulder in it is placed the sector's position stands, as one revision.
            boulder = self.fact(db, base, source, 'rock', 'boulder', 'spatial_observation', self.located(-8.12, 40.69, 20.0, basis='source_geometry'))
            store(-8.123)
            self.assertEqual([row['operation'] for row in revisions(sector)], ['upsert'])
            # Its automatic delivery approves that revision, as place_positions.deliver does.
            stated = db.execute('SELECT * FROM facts WHERE id=%s', (sector,)).fetchone()
            db.execute("""INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s,'Automatic: test')""",
                (uid(), uid(), sector, uid(), stated['fact_sha256'], stated['evidence_sha256'], Jsonb(stated['value'])))
            # Its boulder withdrawn, the stated position is retracted once: no two revisions share a number.
            db.execute('UPDATE facts SET removed=true WHERE id=%s', (boulder,))
            store(-8.124)
            place_positions.retract_unplaceable(db, version)
            rows = revisions(sector)
            self.assertEqual([row['operation'] for row in rows], ['upsert', 'retract'])
            self.assertEqual(len({row['revision'] for row in rows}), len(rows))
            db.rollback()

    def test_the_facing_page_is_the_neighbour_that_prints_a_bar_or_arrow(self):
        source, base = self.ready_fact()
        with connect() as db:
            left = self.page(db, base, 10, {'isMap': True, 'controls': [], 'scaleBar': {'x1': .1, 'y1': .2, 'x2': .2, 'y2': .2}, 'scaleBarMetres': 10,
                                            'north': {'x1': .1, 'y1': .15, 'x2': .1, 'y2': .1}})
            right = self.page(db, base, 11, {'isMap': True, 'controls': [], 'continuesFacingPage': True})
            after = self.page(db, base, 12, {'isMap': True, 'controls': []})
            page = db.execute('SELECT * FROM pages WHERE id=%s', (right,)).fetchone()
            self.assertEqual(str(place_positions.facing_page(db, page)['page_id']), left)
            self.assertIsNone(place_positions.facing_page(db, db.execute('SELECT * FROM pages WHERE id=%s', (after,)).fetchone()))
            db.rollback()

    def test_a_lettered_boulder_read_from_sketch_and_topo_becomes_one(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'area', 'area')
            for key, name in (('h', 'ÉDEN, CANAL & ARCA'), ('e', 'Éden'), ('c', 'Canal'), ('a', 'Arca')):
                self.entity(db, base, source, key, 'sector', 'area', name=name)
            db.execute("UPDATE entities SET source_label='A' WHERE key IN ('sketch-a','topo-a')")
            self.entity(db, base, source, 'sketch-a', 'boulder', 'e')
            self.entity(db, base, source, 'topo-a', 'boulder', 'h')
            self.entity(db, base, source, 'topo-b', 'boulder', 'h')
            db.execute("UPDATE entities SET source_label='A' WHERE key IN ('sketch-a','topo-a')")
            db.execute("UPDATE entities SET source_label='B' WHERE key='topo-b'")
            self.entity(db, base, source, 'climb-1', 'problem', 'topo-a')
            self.fact(db, base, source, 'sketch-a', 'boulder', 'map_position', self.box(.5, .5))
            self.fact(db, base, source, 'sketch-a', 'boulder', 'source_label', 'A')
            self.fact(db, base, source, 'topo-a', 'boulder', 'name', 'MARÉS-VIVAS')
            self.fact(db, base, source, 'topo-a', 'boulder', 'source_label', 'A')
            self.fact(db, base, source, 'topo-a', 'boulder', 'description', 'Tall and steep')
            self.fact(db, base, source, 'topo-b', 'boulder', 'name', 'Lonely')
            self.fact(db, base, source, 'climb-1', 'problem', 'name', 'Fome Negra')
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            delivered = []
            with patch('rockingest_engine.label_nature._deliver_changes', side_effect=lambda db, version, changed: delivered.extend(changed)):
                changed = source_integrity.merge_lettered_duplicates(db, version)
            self.assertEqual(db.execute("SELECT parent_key FROM entities WHERE key='climb-1'").fetchone()['parent_key'], 'sketch-a')
            current = [(row['field'], row['value']) for row in db.execute("SELECT field,value FROM facts WHERE subject_key='sketch-a' AND NOT removed AND NOT superseded").fetchall()]
            self.assertIn(('name', 'MARÉS-VIVAS'), current)
            self.assertIn(('description', 'Tall and steep'), current)
            self.assertEqual(db.execute("SELECT count(*) AS n FROM facts WHERE subject_key='topo-a' AND NOT removed").fetchone()['n'], 0)
            self.assertEqual(db.execute("SELECT count(*) AS n FROM facts WHERE subject_key='topo-b' AND NOT removed").fetchone()['n'], 1)
            relation = db.execute("SELECT value FROM facts WHERE subject_key='climb-1' AND field='subject_relation' AND NOT removed").fetchone()['value']
            self.assertEqual(relation['targetSourceSubjectId'], str(fact_revisions.bind_subject(db, source['id'], {'key': 'sketch-a'})))
            self.assertEqual(sorted(delivered), sorted(changed))
            self.assertEqual(source_integrity.merge_lettered_duplicates(db, version), [])
            db.rollback()

    def test_a_sector_holding_sectors_becomes_an_area_under_its_region(self):
        source, base = self.ready_fact()
        parking = {'parking': {'name': 'Field gate', 'point': None, 'where': 'At the second house'}, 'evidence': 'Park at the second house.', 'schemaVersion': 1}
        approach = {'line': None, 'name': None, 'metres': None, 'minutes': None, 'parking': parking['parking'], 'directions': 'Follow the stream.',
                    'lineOrigin': None, 'safetyStars': None, 'schemaVersion': 1, 'steepnessStars': None}
        with connect() as db:
            region = self.entity(db, base, source, 'region', 'region', name='Uplands')
            between = self.entity(db, base, source, 'between', 'area', 'region', name='Uplands')
            self.entity(db, base, source, 'holder', 'sector', 'between', name='Big Valley')
            self.entity(db, base, source, 'other-crag', 'sector', 'between', name='Other Crag')
            self.fact(db, base, source, 'other-crag', 'sector', 'name', 'Other Crag')
            for key in ('part-a', 'part-b'):
                self.entity(db, base, source, key, 'sector', 'holder')
                self.fact(db, base, source, key, 'sector', 'subject_relation', {'contract': 'source.subject-relation.v1', 'relation': 'parent',
                          'schemaVersion': 1, 'targetSourceSubjectId': str(fact_revisions.bind_subject(db, source['id'], {'key': 'holder'}))})
            self.entity(db, base, source, 'rock', 'boulder', 'part-a')
            self.fact(db, base, source, 'between', 'area', 'subject_relation', {'contract': 'source.subject-relation.v1', 'relation': 'parent',
                      'schemaVersion': 1, 'targetSourceSubjectId': str(region)})
            self.fact(db, base, source, 'holder', 'sector', 'name', 'Big Valley')
            self.fact(db, base, source, 'holder', 'sector', 'subject_relation', {'contract': 'source.subject-relation.v1', 'relation': 'parent',
                      'schemaVersion': 1, 'targetSourceSubjectId': str(between)})
            self.fact(db, base, source, 'holder', 'sector', 'access', 'Follow the stream to the bridge.')
            self.fact(db, base, source, 'holder', 'sector', 'served_by_parking', parking)
            self.fact(db, base, source, 'holder', 'sector', 'approach_route', approach)
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            delivered = []
            with patch('rockingest_engine.label_nature._deliver_changes', side_effect=lambda db, version, changed: delivered.extend(changed)):
                changed = source_integrity.sectors_holding_sectors(db, version)
            self.assertEqual(sorted(delivered), sorted(changed))
            holder = db.execute("SELECT kind,parent_key FROM entities WHERE key='holder'").fetchone()
            self.assertEqual((holder['kind'], holder['parent_key']), ('area', 'region'))
            live = lambda key, field: [row['value'] for row in db.execute(
                'SELECT value FROM facts WHERE subject_key=%s AND field=%s AND NOT removed AND NOT superseded', (key, field)).fetchall()]
            kinds = {row['subject_kind'] for row in db.execute("SELECT subject_kind FROM facts WHERE subject_key='holder' AND NOT removed AND NOT superseded").fetchall()}
            self.assertEqual(kinds, {'area'})
            relations = live('holder', 'subject_relation')
            self.assertEqual([relation['targetSourceSubjectId'] for relation in relations], [str(region)])
            self.assertEqual(live('holder', 'access'), ['Follow the stream to the bridge.'])
            self.assertEqual(live('holder', 'served_by_parking') + live('holder', 'approach_route'), [])
            self.assertEqual((live('part-a', 'served_by_parking'), live('part-b', 'served_by_parking')), ([parking], [parking]))
            # One approach reaching two sectors has no single owner: withdrawn, its directions stay in the access text.
            self.assertEqual(live('part-a', 'approach_route') + live('part-b', 'approach_route'), [])
            # The outer area still holds its other sector, so it stays.
            self.assertEqual(len(live('between', 'subject_relation')), 1)
            self.assertEqual(db.execute("SELECT kind FROM entities WHERE key='part-a'").fetchone()['kind'], 'sector')
            self.assertEqual(source_integrity.sectors_holding_sectors(db, version), [])
            db.rollback()

    def relation(self, db, source, key):
        return {'contract': 'source.subject-relation.v1', 'relation': 'parent', 'schemaVersion': 1,
                'targetSourceSubjectId': str(fact_revisions.bind_subject(db, source['id'], {'key': key}))}

    def test_a_sector_holding_routes_of_its_own_stays_a_sector(self):
        # The owner files a route only under a sector or cliff: as an area, the sector would lose its routes.
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'region', 'region', name='Coast')
            self.entity(db, base, source, 'area', 'area', 'region', name='Cape')
            self.entity(db, base, source, 'other', 'sector', 'area', name='Other')
            self.fact(db, base, source, 'other', 'sector', 'name', 'Other')
            self.entity(db, base, source, 'holder', 'sector', 'area', name='Spine')
            self.entity(db, base, source, 'part', 'sector', 'holder', name='Bay')
            self.entity(db, base, source, 'line', 'route', 'holder', name='Crack')
            self.fact(db, base, source, 'holder', 'sector', 'name', 'Spine')
            self.fact(db, base, source, 'part', 'sector', 'subject_relation', self.relation(db, source, 'holder'))
            self.fact(db, base, source, 'line', 'route', 'subject_relation', self.relation(db, source, 'holder'))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            with patch('rockingest_engine.label_nature._deliver_changes'):
                self.assertEqual(source_integrity.sectors_holding_sectors(db, version), [])
            self.assertEqual(db.execute("SELECT kind FROM entities WHERE key='holder'").fetchone()['kind'], 'sector')
            db.rollback()

    def test_a_sector_alone_in_its_area_is_that_area(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'region', 'region', name='Coast')
            self.entity(db, base, source, 'area', 'area', 'region', name='Monte Alto')
            self.entity(db, base, source, 'holder', 'sector', 'area', name='MONTE ALTO')
            self.entity(db, base, source, 'north', 'sector', 'holder')
            self.entity(db, base, source, 'south', 'sector', 'holder')
            self.fact(db, base, source, 'area', 'area', 'name', 'Monte Alto')
            self.fact(db, base, source, 'holder', 'sector', 'name', 'MONTE ALTO')
            self.fact(db, base, source, 'holder', 'sector', 'subject_relation', self.relation(db, source, 'area'))
            self.fact(db, base, source, 'holder', 'sector', 'access', 'From the village, walk north.')
            for key in ('north', 'south'):
                self.fact(db, base, source, key, 'sector', 'subject_relation', self.relation(db, source, 'holder'))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            with patch('rockingest_engine.label_nature._deliver_changes'):
                changed = source_integrity.sectors_holding_sectors(db, version)
            self.assertTrue(changed)
            live = lambda key, field: [row['value'] for row in db.execute(
                'SELECT value FROM facts WHERE subject_key=%s AND field=%s AND NOT removed AND NOT superseded', (key, field)).fetchall()]
            area = str(fact_revisions.bind_subject(db, source['id'], {'key': 'area'}))
            for key in ('north', 'south'):
                self.assertEqual([relation['targetSourceSubjectId'] for relation in live(key, 'subject_relation')], [area])
                self.assertEqual(db.execute('SELECT parent_key FROM entities WHERE key=%s', (key,)).fetchone()['parent_key'], 'area')
            self.assertEqual(live('area', 'access'), ['From the village, walk north.'])
            self.assertEqual(db.execute("SELECT count(*) AS n FROM facts WHERE subject_key='holder' AND NOT removed AND NOT superseded").fetchone()['n'], 0)
            self.assertEqual(source_integrity.sectors_holding_sectors(db, version), [])
            db.rollback()

    def test_a_sector_alone_in_an_unnamed_area_is_that_area(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'region', 'region', name='Plains')
            self.entity(db, base, source, 'area', 'area', 'region')
            self.entity(db, base, source, 'holder', 'sector', 'area', name='Old Myth')
            self.entity(db, base, source, 'part', 'sector', 'holder', name='A')
            self.fact(db, base, source, 'area', 'area', 'subject_relation', self.relation(db, source, 'region'))
            self.fact(db, base, source, 'holder', 'sector', 'name', 'Old Myth')
            self.fact(db, base, source, 'holder', 'sector', 'subject_relation', self.relation(db, source, 'area'))
            self.fact(db, base, source, 'part', 'sector', 'subject_relation', self.relation(db, source, 'holder'))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            with patch('rockingest_engine.label_nature._deliver_changes'):
                source_integrity.sectors_holding_sectors(db, version)
            live = lambda key, field: [row['value'] for row in db.execute(
                'SELECT value FROM facts WHERE subject_key=%s AND field=%s AND NOT removed AND NOT superseded', (key, field)).fetchall()]
            self.assertEqual(live('area', 'name'), ['Old Myth'])
            self.assertEqual(db.execute("SELECT parent_key FROM entities WHERE key='part'").fetchone()['parent_key'], 'area')
            self.assertEqual(db.execute("SELECT count(*) AS n FROM facts WHERE subject_key='holder' AND NOT removed AND NOT superseded").fetchone()['n'], 0)
            db.rollback()

    def test_a_shared_name_decides_nothing(self):
        source, base = self.ready_fact()
        with connect() as db:
            region = self.entity(db, base, source, 'region', 'region', name='Rodel')
            self.entity(db, base, source, 'area', 'area', 'region', name='Rodel')
            self.entity(db, base, source, 'crag', 'sector', 'area', name='Crag')
            self.entity(db, base, source, 'holder', 'sector', 'area', name='RODEL')
            self.entity(db, base, source, 'part', 'sector', 'holder', name='Rodel')
            self.fact(db, base, source, 'part', 'sector', 'name', 'Rodel')
            self.fact(db, base, source, 'crag', 'sector', 'name', 'Crag')
            self.fact(db, base, source, 'area', 'area', 'name', 'Rodel')
            self.fact(db, base, source, 'holder', 'sector', 'name', 'RODEL')
            self.fact(db, base, source, 'holder', 'sector', 'subject_relation', self.relation(db, source, 'area'))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            with patch('rockingest_engine.label_nature._deliver_changes'):
                source_integrity.sectors_holding_sectors(db, version)
            # The area holds another sector, so the group is an area beside it, however alike the names.
            holder = db.execute("SELECT kind,parent_key FROM entities WHERE key='holder'").fetchone()
            self.assertEqual((holder['kind'], holder['parent_key']), ('area', 'region'))
            self.assertEqual(db.execute("SELECT parent_key FROM entities WHERE key='part'").fetchone()['parent_key'], 'holder')
            self.assertEqual(db.execute("SELECT count(*) AS n FROM facts WHERE subject_key='area' AND NOT removed").fetchone()['n'], 1)
            db.rollback()

    def test_a_group_inside_a_named_area_becomes_an_area_beside_it(self):
        source, base = self.ready_fact()
        with connect() as db:
            region = self.entity(db, base, source, 'region', 'region', name='Coast')
            self.entity(db, base, source, 'outer', 'area', 'region', name='Lighthouse')
            self.entity(db, base, source, 'other', 'sector', 'outer', name='Cliff')
            self.entity(db, base, source, 'group', 'sector', 'outer', name='Shipwreck Bay')
            self.entity(db, base, source, 'part', 'sector', 'group', name='Wreck')
            self.fact(db, base, source, 'part', 'sector', 'name', 'Wreck')
            self.fact(db, base, source, 'other', 'sector', 'name', 'Cliff')
            self.fact(db, base, source, 'outer', 'area', 'name', 'Lighthouse')
            self.fact(db, base, source, 'group', 'sector', 'name', 'Shipwreck Bay')
            self.fact(db, base, source, 'group', 'sector', 'subject_relation', self.relation(db, source, 'outer'))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            with patch('rockingest_engine.label_nature._deliver_changes'):
                source_integrity.sectors_holding_sectors(db, version)
            group = db.execute("SELECT kind,parent_key FROM entities WHERE key='group'").fetchone()
            self.assertEqual((group['kind'], group['parent_key']), ('area', 'region'))
            relations = [row['value']['targetSourceSubjectId'] for row in db.execute(
                "SELECT value FROM facts WHERE subject_key='group' AND field='subject_relation' AND NOT removed AND NOT superseded").fetchall()]
            self.assertEqual(relations, [str(region)])
            # The outer area keeps its own sectors and its name.
            self.assertEqual(db.execute("SELECT count(*) AS n FROM facts WHERE subject_key='outer' AND NOT removed").fetchone()['n'], 1)
            db.rollback()

    def test_a_group_with_no_region_above_stands_as_an_area_of_its_own(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'outer', 'area', name='Big Rock')
            self.entity(db, base, source, 'deserts', 'sector', 'outer', name='Deserts')
            self.entity(db, base, source, 'group', 'sector', 'outer', name='Shark')
            self.entity(db, base, source, 'part', 'sector', 'group', name='Fin')
            self.fact(db, base, source, 'part', 'sector', 'name', 'Fin')
            self.fact(db, base, source, 'deserts', 'sector', 'name', 'Deserts')
            self.fact(db, base, source, 'group', 'sector', 'name', 'Shark')
            self.fact(db, base, source, 'group', 'sector', 'subject_relation', self.relation(db, source, 'outer'))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            with patch('rockingest_engine.label_nature._deliver_changes'):
                source_integrity.sectors_holding_sectors(db, version)
            group = db.execute("SELECT kind,parent_key FROM entities WHERE key='group'").fetchone()
            self.assertEqual((group['kind'], group['parent_key']), ('area', None))
            self.assertEqual(db.execute("SELECT count(*) AS n FROM facts WHERE subject_key='group' AND field='subject_relation' AND NOT removed AND NOT superseded").fetchone()['n'], 0)
            db.rollback()

    def test_an_area_already_inside_an_area_is_put_right(self):
        source, base = self.ready_fact()
        with connect() as db:
            region = self.entity(db, base, source, 'region', 'region', name='Hills')
            self.entity(db, base, source, 'outer', 'area', 'region', name='Big Rock')
            self.entity(db, base, source, 'inner', 'area', 'outer', name='Shark')
            self.entity(db, base, source, 'fin', 'sector', 'inner', name='Fin')
            self.fact(db, base, source, 'inner', 'area', 'name', 'Shark')
            self.fact(db, base, source, 'inner', 'area', 'subject_relation', self.relation(db, source, 'outer'))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            with patch('rockingest_engine.label_nature._deliver_changes'):
                source_integrity.sectors_holding_sectors(db, version)
            # Alone in the outer area: they are one level, and the outer area holds the sector.
            self.assertEqual(db.execute("SELECT parent_key FROM entities WHERE key='fin'").fetchone()['parent_key'], 'outer')
            self.assertEqual(db.execute("SELECT count(*) AS n FROM facts WHERE subject_key='inner' AND NOT removed AND NOT superseded").fetchone()['n'], 0)
            self.assertEqual(source_integrity.sectors_holding_sectors(db, version), [])
            db.rollback()

    def test_boulders_under_a_name_that_stopped_being_a_sector_move_up_for_good(self):
        from rockingest_engine import label_nature
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'area', 'area')
            self.entity(db, base, source, 'crag', 'sector', 'area', name='High Peaks')
            label = self.entity(db, base, source, 'label', 'sector', 'crag', name='Submarine')
            self.entity(db, base, source, 'rock-c', 'boulder', 'label')
            self.fact(db, base, source, 'crag', 'sector', 'name', 'High Peaks')
            self.fact(db, base, source, 'label', 'sector', 'name', 'Submarine')
            self.fact(db, base, source, 'rock-c', 'boulder', 'subject_relation', self.relation(db, source, 'label'))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            # The rock reading withdrew the name as a sector, but left the boulder's statement pointing at it.
            db.execute("UPDATE facts SET removed=true,verification_note=%s WHERE subject_key='label'", (label_nature.ROCK_REASON,))
            with patch('rockingest_engine.label_nature._deliver_changes'):
                changed = source_integrity.withdrawn_names_hold_nothing(db, version)
            self.assertTrue(changed)
            self.assertEqual(db.execute("SELECT parent_key FROM entities WHERE key='rock-c'").fetchone()['parent_key'], 'crag')
            targets = [row['value']['targetSourceSubjectId'] for row in db.execute(
                "SELECT value FROM facts WHERE subject_key='rock-c' AND field='subject_relation' AND NOT removed AND NOT superseded").fetchall()]
            self.assertEqual(targets, [str(fact_revisions.bind_subject(db, source['id'], {'key': 'crag'}))])
            self.assertEqual(source_integrity.withdrawn_names_hold_nothing(db, version), [])
            # A withdrawn name with nothing left under it does not make its sector a holder of sectors.
            with patch('rockingest_engine.label_nature._deliver_changes'):
                self.assertEqual(source_integrity.sectors_holding_sectors(db, version), [])
            self.assertEqual(db.execute("SELECT kind FROM entities WHERE key='crag'").fetchone()['kind'], 'sector')
            db.rollback()

    def test_a_heading_joining_its_sectors_names_never_becomes_an_area(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'region', 'region', name='Hills')
            self.entity(db, base, source, 'area', 'area', 'region', name='Park')
            self.entity(db, base, source, 'heading', 'sector', 'area', name='PRISON, FORTRESS & TERRACE')
            for key, name in (('prison', 'Prison'), ('fortress', 'Fortress'), ('terrace', 'Terrace')):
                self.entity(db, base, source, key, 'sector', 'heading', name=name)
                self.fact(db, base, source, key, 'sector', 'name', name)
            self.fact(db, base, source, 'heading', 'sector', 'name', 'PRISON, FORTRESS & TERRACE')
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            with patch('rockingest_engine.label_nature._deliver_changes'):
                self.assertEqual(source_integrity.sectors_holding_sectors(db, version), [])
            self.assertEqual(db.execute("SELECT kind FROM entities WHERE key='heading'").fetchone()['kind'], 'sector')
            db.rollback()

    def test_a_sector_with_boulders_of_its_own_stays_a_sector(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'region', 'region')
            self.entity(db, base, source, 'holder', 'sector', 'region')
            self.entity(db, base, source, 'part', 'sector', 'holder')
            self.entity(db, base, source, 'rock', 'boulder', 'holder')
            self.fact(db, base, source, 'holder', 'sector', 'name', 'Holder')
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            with patch('rockingest_engine.label_nature._deliver_changes'):
                self.assertEqual(source_integrity.sectors_holding_sectors(db, version), [])
            self.assertEqual(db.execute("SELECT kind FROM entities WHERE key='holder'").fetchone()['kind'], 'sector')
            db.rollback()

    def test_boulders_under_an_area_named_like_its_one_sector_are_in_that_sector(self):
        source, base = self.ready_fact()
        with connect() as db:
            self.entity(db, base, source, 'area', 'area', name='Altos Picos')
            self.entity(db, base, source, 'sector', 'sector', 'area', name='ALTOS PICOS')
            self.entity(db, base, source, 'other', 'sector', 'area', name='Logbook')
            self.entity(db, base, source, 'rock', 'boulder', 'area')
            self.fact(db, base, source, 'rock', 'boulder', 'name', 'Boulder L')
            version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
            with patch('rockingest_engine.label_nature._deliver_changes'):
                changed = source_integrity.boulders_of_the_named_sector(db, version)
            self.assertEqual(len(changed), 1)
            self.assertEqual(db.execute("SELECT parent_key FROM entities WHERE key='rock'").fetchone()['parent_key'], 'sector')
            db.rollback()
