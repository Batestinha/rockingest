"""A boulder placed where its own sector cannot be alarms: its page is read again, told why, once."""
import unittest
from unittest.mock import patch

import test_engine as fixtures
from psycopg.types.json import Jsonb
from rockingest_engine import fact_revisions, place_positions, position_contradictions as contradictions, sketch_inference, spatial
from rockingest_engine.db import add_unit, connect, uid


def printed(text):
    return spatial.observation({'basis': 'printed_coordinates', 'role': 'subject_position', 'coordinateText': text, 'sourceCrs': None,
                                'sourceDatum': None, 'sourceAxisOrder': None, 'geometryText': None, 'precisionText': None,
                                'uncertaintyText': None, 'extentText': None, 'relativeLocation': None}, '', 'boulder', None)


# Sector A near 9°26'03"W; sector B about 720 m east, near 9°25'33"W.
A1, A2 = '38°41\'33.0"N 9°26\'03.0"W', '38°41\'33.5"N 9°26\'03.0"W'
B1, B2 = '38°41\'33.0"N 9°25\'33.0"W', '38°41\'33.5"N 9°25\'33.0"W'
A3_WRONG, A3_RIGHT = '38°41\'33.2"N 9°25\'34.0"W', '38°41\'33.2"N 9°26\'04.0"W'


class PositionContradictionTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.PersistenceTests.setUp
    source = fixtures.PersistenceTests.source

    def guide(self):
        """One source version with an area, sectors A and B and a page: no capture needed."""
        source = self.source()
        self.run = uid()
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE source_id=%s AND current', (source['id'],)).fetchone()
            unit = add_unit(db, version['id'], 'page', uid(), {})
            page = uid()
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,width,height)
                VALUES(%s,%s,%s,1,'Page 1','','blob',%s,840,1190)''', (page, version['id'], unit, page))
        return source, version, page

    def k(self, key):
        return str(self.run) + ':' + key

    def entity(self, db, source, version, key, kind, parent=None):
        db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation) VALUES(%s,%s,%s,%s,%s,%s,'[]','{}')",
                   (self.k(key), version['id'], kind, key, key, parent and self.k(parent)))
        return fact_revisions.bind_subject(db, source['id'], {'key': self.k(key)})

    def position(self, db, source, version, page, key, value):
        key = self.k(key)
        unit = add_unit(db, version['id'], 'verify', uid(), {})
        identifier = uid()
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,'boulder',%s,'spatial_observation',%s,'{}',%s,%s,false,'',true,'test')''',
                   (identifier, version['id'], page, unit, key, key, Jsonb(value), identifier.replace('-', '') * 2, 'e' * 64))
        subject = str(fact_revisions.bind_subject(db, source['id'], {'key': key}))
        fact = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
        fact_revisions.materialize(db, fact, subject_id=subject, observation=str(fact_revisions.observation_id(db, source['id'], subject, identifier)))
        return identifier

    def sectors(self, db, source, version, page, a3=A3_WRONG):
        self.entity(db, source, version, 'area', 'area')
        for sector in ('A', 'B'):
            self.entity(db, source, version, sector, 'sector', 'area')
        for key, parent, text in (('a1', 'A', A1), ('a2', 'A', A2), ('b1', 'B', B1), ('b2', 'B', B2), ('a3', 'A', a3)):
            self.entity(db, source, version, key, 'boulder', parent)
            self.position(db, source, version, page, key, printed(text))

    def test_a_printed_position_nearer_another_sector_alarms_and_nothing_else_does(self):
        source, version, page = self.guide()
        with connect() as db:
            self.sectors(db, source, version, page)
            found = contradictions.find(db, version['id'])
        self.assertEqual([c['subjectKey'].split(':')[-1] for c in found], ['a3'])
        self.assertEqual(found[0]['reading'], 'stated')
        self.assertEqual(found[0]['otherSectorKey'], self.k('B'))
        self.assertGreater(found[0]['ownMetres'], 600)
        self.assertLess(found[0]['otherMetres'], 100)

    def test_a_sketch_position_far_beyond_its_sectors_anchor_alarms_but_one_beside_it_does_not(self):
        source, version, page = self.guide()
        with connect() as db:
            self.sectors(db, source, version, page, a3=A3_RIGHT)
            a = printed(A1)['normalized']['geometry']['coordinates']
            for key, metres_east in (('far', 2000.0), ('near', 120.0)):
                self.entity(db, source, version, key, 'boulder', 'A')
                lon = a[0] + metres_east / (111320 * 0.7804)
                self.position(db, source, version, page, key, place_positions.observation('', '', None, lon, a[1], 300.0, 'a sketch', level='rough'))
            found = contradictions.find(db, version['id'])
        self.assertEqual([(c['subjectKey'].split(':')[-1], c['reading']) for c in found], [('far', 'calculated')])

    def test_the_page_is_read_again_once_with_what_contradicted_and_the_alarm_is_audited(self):
        source, version, page = self.guide()
        with connect() as db:
            self.sectors(db, source, version, page)
            first = contradictions.due(db, version)
            contradictions.schedule(db, version, paused=False)
            again = contradictions.due(db, version)
            unit = db.execute('SELECT * FROM units WHERE version_id=%s AND input_key=%s', (version['id'], 'contradiction-v1:' + page)).fetchone()
            alarms = db.execute("SELECT count(*) AS n FROM audit WHERE action='positions.contradiction_alarm' AND resource_id=%s", (source['id'],)).fetchone()['n']
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]['input']['reading'], 'printed')
        self.assertIn('a3 came out', first[0]['input']['hint'])
        self.assertIn('from those of B', first[0]['input']['hint'])
        self.assertEqual(again, [])
        self.assertEqual(unit['input']['stage'], contradictions.STAGE)
        self.assertGreaterEqual(alarms, 1)

    def unit(self, db, version, page):
        contradictions.schedule(db, version, paused=False)
        return db.execute('SELECT * FROM units WHERE version_id=%s AND input_key=%s', (version['id'], 'contradiction-v1:' + page)).fetchone()

    def reading(self, text):
        return {'reading': 'printed', 'provider': 'test', 'calibration': {
            'isMap': False, 'controls': [{'coordinateText': text, 'x': .5, 'y': .5, 'beside': 'a3'}], 'scaleBar': None,
            'scaleBarMetres': None, 'north': None, 'continuesFacingPage': False, 'distanceLabels': [], 'notes': ''}}

    def test_a_second_reading_that_removes_the_contradiction_replaces_the_printed_position(self):
        source, version, page = self.guide()
        with connect() as db:
            self.sectors(db, source, version, page)
            unit = self.unit(db, version, page)
            receipt = contradictions.commit(db, unit, self.reading(A3_RIGHT))
            current = contradictions.positions(db, version['id'])[self.k('a3')]
            old = db.execute('SELECT * FROM facts WHERE subject_key=%s AND removed', (self.k('a3'),)).fetchall()
            left = contradictions.find(db, version['id'])
        self.assertEqual(receipt['resolved'], [self.k('a3')])
        self.assertEqual(left, [])
        self.assertEqual(current['value']['raw']['coordinateText'], A3_RIGHT)
        self.assertEqual([row['verification_note'] for row in old], [contradictions.CORRECTED])

    def test_a_second_reading_that_reads_the_same_digits_keeps_the_first_and_marks_it_for_the_source_page(self):
        source, version, page = self.guide()
        with connect() as db:
            self.sectors(db, source, version, page)
            unit = self.unit(db, version, page)
            receipt = contradictions.commit(db, unit, self.reading(A3_WRONG))
            contradictions.apply(db, version)
            current = contradictions.positions(db, version['id'])[self.k('a3')]
            revision = db.execute('SELECT payload FROM source_fact_revisions WHERE id=%s', (current['delivery_revision_id'],)).fetchone()['payload']
            marked_once = contradictions.apply(db, version)
        self.assertEqual(receipt['remaining'], [self.k('a3')])
        self.assertEqual(current['value']['raw']['coordinateText'], A3_WRONG)
        self.assertIn('Contradicts its sector', current['verification_note'])
        self.assertIn('Contradicts its sector', revision['verificationNote'])
        self.assertEqual(marked_once, [])

    def test_a_mark_comes_off_when_the_contradiction_has_gone(self):
        source, version, page = self.guide()
        with connect() as db:
            self.sectors(db, source, version, page)
            unit = self.unit(db, version, page)
            contradictions.commit(db, unit, self.reading(A3_WRONG))
            contradictions.apply(db, version)
            # The guide's other boulders turn out to be in B's place too: a3 now sits with its sector.
            for key in ('a1', 'a2'):
                fact = contradictions.positions(db, version['id'])[self.k(key)]
                db.execute('UPDATE facts SET removed=true WHERE id=%s', (fact['id'],))
            self.position(db, source, version, page, 'a1', printed('38°41\'33.0"N 9°25\'35.0"W'))
            contradictions.apply(db, version)
            current = contradictions.positions(db, version['id'])[self.k('a3')]
        self.assertNotIn('Contradicts its sector', current['verification_note'] or '')

    def map_guide(self, db, source, version, page):
        """a3 is a marker on the map at the middle of the page, placed by its first reading with sector B."""
        self.sectors(db, source, version, page, a3=A3_RIGHT)
        old = contradictions.positions(db, version['id'])[self.k('a3')]
        db.execute('UPDATE facts SET removed=true WHERE id=%s', (old['id'],))
        wrong = printed(A3_WRONG)['normalized']['geometry']['coordinates']
        self.position(db, source, version, page, 'a3', place_positions.observation('', '', None, wrong[0], wrong[1], 10.0, 'printed coordinates only'))
        unit = add_unit(db, version['id'], 'verify', uid(), {})
        db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
            fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,'boulder','a3','map_position',%s,'{}',%s,%s,false,'',true,'test')""",
            (uid(), version['id'], page, unit, self.k('a3'), Jsonb({'label': 'a3', 'geometry': {'type': 'box', 'points': [{'x': .49, 'y': .49}, {'x': .51, 'y': .51}]}}),
             'd' * 64, 'e' * 64))
        db.execute('INSERT INTO source_map_calibrations(page_id,version_id,work_id,calibration,status,detail) VALUES(%s,%s,%s,%s,%s,%s)',
                   (page, version['id'], unit, Jsonb(self.map_reading(A3_WRONG)), 'fitted', Jsonb({})))

    def map_reading(self, centre):
        east = '38°41\'33.2"N 9°25\'32.0"W' if centre == A3_WRONG else '38°41\'33.2"N 9°26\'02.0"W'
        return {'isMap': True, 'controls': [{'coordinateText': centre, 'x': .5, 'y': .5, 'beside': None},
                                            {'coordinateText': east, 'x': .6, 'y': .5, 'beside': None}],
                'scaleBar': None, 'scaleBarMetres': None, 'north': None, 'continuesFacingPage': False, 'distanceLabels': [], 'notes': ''}

    def test_a_map_reading_that_puts_the_marker_back_with_its_sector_replaces_the_page_reading(self):
        source, version, page = self.guide()
        with connect() as db:
            self.map_guide(db, source, version, page)
            unit = self.unit(db, version, page)
            self.assertEqual(unit['input']['reading'], 'map')
            receipt = contradictions.commit(db, unit, {'reading': 'map', 'provider': 'test', 'calibration': self.map_reading(A3_RIGHT)})
            stored = db.execute('SELECT calibration FROM source_map_calibrations WHERE page_id=%s', (page,)).fetchone()['calibration']
        self.assertEqual(receipt['resolved'], [self.k('a3')])
        self.assertEqual(stored['controls'][0]['coordinateText'], A3_RIGHT)

    def test_a_map_reading_that_still_contradicts_leaves_the_page_as_it_was(self):
        source, version, page = self.guide()
        with connect() as db:
            self.map_guide(db, source, version, page)
            unit = self.unit(db, version, page)
            receipt = contradictions.commit(db, unit, {'reading': 'map', 'provider': 'test', 'calibration': self.map_reading(A3_WRONG)})
            stored = db.execute('SELECT calibration FROM source_map_calibrations WHERE page_id=%s', (page,)).fetchone()['calibration']
        self.assertEqual(receipt['remaining'], [self.k('a3')])
        self.assertEqual(stored['controls'][0]['coordinateText'], A3_WRONG)

    def test_the_hint_goes_before_the_guides_own_words(self):
        prompt = contradictions.hinted(sketch_inference.PROMPT, 'HINT\n') + 'GUIDE TEXT'
        self.assertLess(prompt.index('HINT'), prompt.index(contradictions.DATA_HEADER))
        self.assertTrue(prompt.endswith(contradictions.DATA_HEADER + '\nGUIDE TEXT'))
        self.assertEqual(contradictions.hinted(place_positions.PROMPT, None), place_positions.PROMPT)

    def test_the_second_reading_hands_the_model_the_hint(self):
        unit = {'id': uid(), 'attempt': 0, 'version_id': uid(), 'input': {'pageId': uid(), 'stage': contradictions.STAGE, 'reading': 'printed', 'hint': 'THE HINT\n'}}
        seen = {}
        def invoke(kind, prompt, *args, **kwargs):
            seen['prompt'] = prompt
            return {'output': self.reading(A3_RIGHT)['calibration'], 'provider': 'test'}
        class Row(dict):
            pass
        with patch('rockingest_engine.provider.invoke', side_effect=invoke), \
             patch('rockingest_engine.place_positions.gridded', return_value=b''), \
             patch('rockingest_engine.db.connect') as connected:
            db = connected.return_value.__enter__.return_value
            db.execute.return_value.fetchone.side_effect = [None, {'image_blob': b'x'}]
            result = place_positions.perform(unit, {})
        self.assertIn('THE HINT', seen['prompt'])
        self.assertEqual(result['reading'], 'printed')

    def rough_sectors(self, db, source, version, page):
        self.entity(db, source, version, 'area', 'area')
        pages = [page, uid()]
        unit = add_unit(db, version['id'], 'page', uid(), {})
        db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,width,height)
            VALUES(%s,%s,%s,2,'Page 2','','blob',%s,840,1190)""", (pages[1], version['id'], unit, pages[1]))
        for index, sector in enumerate(('A', 'B')):
            self.entity(db, source, version, sector, 'sector', 'area')
            calibration = rough_calibration()
            work = add_unit(db, version['id'], 'map_calibration', uid(), {})
            db.execute('INSERT INTO source_map_calibrations(page_id,version_id,work_id,calibration,status,detail) VALUES(%s,%s,%s,%s,%s,%s)',
                       (pages[index], version['id'], work, Jsonb(calibration), 'fitted', Jsonb({})))
            for number, point in enumerate((((-7.5, 40.3), (-7.4996, 40.3002)),
                                             ((-7.4999, 40.30005), (-7.4997, 40.30015)))[index]):
                key = sector + str(number)
                self.entity(db, source, version, key, 'boulder', sector)
                self.position(db, source, version, pages[index], key,
                    place_positions.observation('', '', None, *point, 1000, calibration['sketchFit']['method'], level='rough'))
        return pages

    def test_independent_rough_sketches_raise_ambiguity_without_moving_or_hiding_anything(self):
        source, version, page = self.guide()
        with connect() as db:
            pages = self.rough_sectors(db, source, version, page)
            before = contradictions.positions(db, version['id'])
            found = contradictions.find(db, version['id'])
            self.assertEqual(len(found), 4)
            self.assertEqual({item['reading'] for item in found}, {'rough_anchor'})
            self.assertEqual(contradictions.due(db, version), [])  # Provider rollout gate.
            with patch.object(contradictions, 'ROUGH_ANCHOR_REREADS_ENABLED', True):
                contradictions.schedule(db, version, paused=False)
                self.assertEqual(contradictions.due(db, version), [])
            rows = db.execute("SELECT input FROM units WHERE version_id=%s AND input_key LIKE %s",
                              (version['id'], contradictions.ROUGH_ANCHOR_KEY + ':%')).fetchall()
            self.assertEqual({row['input']['pageId'] for row in rows}, set(pages))
            self.assertTrue(all('do not infer a region from language alone' in row['input']['hint'] for row in rows))
            self.assertEqual(contradictions.positions(db, version['id']), before)

    def test_an_old_page_reread_does_not_authorize_a_new_rough_ambiguity_mark(self):
        source, version, page = self.guide()
        with connect() as db:
            pages = self.rough_sectors(db, source, version, page)
            for page_id in pages:
                unit = add_unit(db, version['id'], 'map_calibration', contradictions.KEY + ':' + page_id, {'pageId': page_id})
                db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (unit,))
            before = contradictions.positions(db, version['id'])
            self.assertEqual(contradictions.apply(db, version), [])
            with patch.object(contradictions, 'ROUGH_ANCHOR_REREADS_ENABLED', True):
                self.assertEqual(contradictions.apply(db, version), [])
                contradictions.schedule(db, version, paused=False)
                db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE version_id=%s AND input_key LIKE %s",
                           (version['id'], contradictions.ROUGH_ANCHOR_KEY + ':%'))
                self.assertEqual(len(contradictions.apply(db, version)), 4)
                self.assertEqual(contradictions.apply(db, version), [])
            after = contradictions.positions(db, version['id'])
            self.assertEqual({key: value['value'] for key, value in before.items()}, {key: value['value'] for key, value in after.items()})

    def test_disabled_rough_detection_does_not_keep_a_resolved_legacy_mark(self):
        source, version, page = self.guide()
        with connect() as db:
            self.rough_sectors(db, source, version, page)
            key = self.k('A0')
            row = contradictions.positions(db, version['id'])[key]
            db.execute('UPDATE facts SET verification_note=%s WHERE id=%s',
                       ('Original evidence.' + contradictions.MARK + 'Old legacy distance contradiction.', row['id']))
            self.assertEqual(contradictions.apply(db, version), [str(row['id'])])
            current = contradictions.positions(db, version['id'])[key]
            self.assertEqual(current['verification_note'], 'Original evidence.')
            self.assertEqual(current['value'], row['value'])


def rough_calibration():
    return {'isMap': True, 'controls': [], 'sketchFit': {'level': 'rough', 'method': 'the named locality; scale and direction are unknown',
            'transform': {'longitude': -7.5, 'latitude': 40.3}},
            'localityPlace': {'longitude': -7.5, 'latitude': 40.3, 'uncertainty': 1000}}


class RoughPageAmbiguities(unittest.TestCase):
    def test_disabled_rough_readings_do_not_suppress_a_legacy_alarm_on_the_same_page(self):
        from unittest.mock import Mock
        db = Mock()
        db.execute.return_value.fetchone.return_value = None
        legacy = {'subjectKey': 'a', 'name': 'A', 'sectorName': 'S', 'pageId': 'page', 'basis': 'printed_coordinates',
                  'reading': 'stated', 'ownMetres': 600, 'otherMetres': 1, 'otherSectorName': 'Other'}
        rough = {**legacy, 'subjectKey': 'b', 'reading': 'rough_anchor'}
        with patch.object(contradictions, 'find', return_value=[legacy, rough]), patch.object(contradictions, 'audit'):
            wanted = contradictions.due(db, {'id': 'version', 'source_id': 'source'})
        self.assertEqual([row['key'] for row in wanted], ['contradiction-v1:page'])
        self.assertEqual(wanted[0]['input']['contradictions'], [legacy])

    def inputs(self):
        calibrations = {'p1': rough_calibration(), 'p2': rough_calibration()}
        points = [('a', 'A', 'p1', (-7.5, 40.3)), ('b', 'A', 'p1', (-7.4996, 40.3002)),
                  ('c', 'B', 'p2', (-7.4999, 40.30005)), ('d', 'B', 'p2', (-7.4997, 40.30015))]
        boulders = {key: {'key': key, 'sector': sector, 'point': point, 'rough': True,
            'fact': {'page_id': page, 'value': {'normalization': {'operation': calibrations[page]['sketchFit']['method']}}}}
            for key, sector, page, point in points}
        return boulders, calibrations

    def test_two_independent_local_frames_are_flagged_even_when_each_sector_is_internally_tight(self):
        boulders, calibrations = self.inputs()
        alarms = contradictions.rough_page_ambiguities(boulders, calibrations, {})
        self.assertEqual({item['subjectKey'] for item in alarms}, set(boulders))
        self.assertTrue(all(item['reason'] == 'independent_sketches_share_generic_locality' for item in alarms))

    def test_one_real_sector_on_two_pages_does_not_alarm(self):
        boulders, calibrations = self.inputs()
        for boulder in boulders.values(): boulder['sector'] = 'A'
        self.assertEqual(contradictions.rough_page_ambiguities(boulders, calibrations, {}), [])

    def test_printed_controls_and_human_reanchored_positions_do_not_get_reinterpreted(self):
        boulders, calibrations = self.inputs()
        calibrations['p1']['controls'] = [{'coordinateText': '40°18\'N 7°30\'W'}]
        self.assertEqual(contradictions.rough_page_ambiguities(boulders, calibrations, {}), [])
        boulders, calibrations = self.inputs()
        for boulder in boulders.values():
            if boulder['sector'] == 'A':
                boulder['fact']['value']['normalization']['operation'] += '; hung on a boulder placed by hand'
        self.assertEqual(contradictions.rough_page_ambiguities(boulders, calibrations, {}), [])

    def test_a_topo_view_used_as_a_map_remains_part_of_the_diagnostic(self):
        boulders, calibrations = self.inputs()
        calibrations['p1']['isMap'] = False
        alarms = contradictions.rough_page_ambiguities(boulders, calibrations, {})
        self.assertEqual({item['subjectKey'] for item in alarms if item['isMap'] is False}, {'a', 'b'})


if __name__ == '__main__':
    unittest.main()
