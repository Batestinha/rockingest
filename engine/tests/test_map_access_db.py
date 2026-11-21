"""The access a guide's linked maps draw, written, delivered and withdrawn; isolated PostgreSQL only."""
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import climb_work as work, guide_outline as outline, map_access, source_map_links
from rockingest_engine.db import add_unit, connect
from rockingest_engine.place_positions import _approved
import test_guide_outline as outline_tests  # the module, so its own tests are not collected here again

MAP_ID = '1SyntheticSectorMap_000000000000'
LOT = [-8.0, 40.0]
TRAIL = [[-8.006, 40.006], [-8.003, 40.003], [-8.0001, 40.0001]]  # drawn from the crag towards the car


def linked_map(lines=True):
    return {'id': MAP_ID, 'name': 'sector Praia do Exemplo', 'markers': [
        {'name': 'Praia do Exemplo', 'kind': 'place', 'point': [-8.0061, 40.0062]},
        {'name': 'Parking Exemplo', 'kind': 'parking', 'point': LOT}],
        'lines': [{'name': 'Acesso Praia do Exemplo', 'points': TRAIL}] if lines else []}


class MapAccessTests(outline_tests.GuideOutlineTests):
    """Reuses the outline fixtures; the inherited outline tests run in their own module."""


for _name in [name for name in dir(outline_tests.GuideOutlineTests) if name.startswith('test_')]:
    setattr(MapAccessTests, _name, None)


def _sector_test(self):
    f = self.fixture()
    sector = self.legacy(f, 'sector', 'Praia do Exemplo')
    with connect() as db:
        db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s,auto_publish=true WHERE id=%s',
                   (work.POLICY, outline.POLICY, f['source']))
        # Plan the outline reading the fixture then answers, as climb completion does.
        outline.ensure(db, db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone())
    self.adopt_single_sector(f, [{'subjectId': sector['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'sector'},
                                 {'subjectId': f['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'boulder'}])
    with connect() as db:
        version = db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone()
        places, _ = map_access.outline_places(db, version)
        (key,) = [k for k, p in places.items() if p['kind'] == 'SECTOR']
        self.assertTrue(_approved(db, f['version'], key), 'the outline sector is a delivered, approved place')
        self.assertFalse(map_access.owns(db, version), 'nothing is owned before the map links are read')
        maps = add_unit(db, f['version'], 'map_calibration', 'linked-map-v4', {'stage': 'linked_map'})
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb({'maps': [linked_map()], 'spots': []}), maps))
        links = add_unit(db, f['version'], 'map_calibration', source_map_links.UNIT_VERSION, {'stage': source_map_links.STAGE})
        page = {'pageId': str(f['page']), 'number': 1, 'url': 'https://guide.example.org/praia', 'title': 'Praia do Exemplo',
                'links': [{'kind': 'my_map', 'mapId': MAP_ID, 'text': 'Location', 'href': 'https://www.google.com/maps/d/edit?mid=' + MAP_ID}]}
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s',
                   (Jsonb({'policy': source_map_links.POLICY, 'complete': True, 'kind': 'web', 'documents': 1, 'linkCount': 1,
                           'pages': [page]}), links))
        self.assertTrue(map_access.owns(db, version))
    return f, version, key, maps


def test_linked_map_access_is_written_delivered_kept_and_withdrawn(self):
    f, version, key, maps = _sector_test(self)
    with connect() as db:
        before = (db.execute('SELECT generation FROM climb_assembly_requests WHERE version_id=%s', (f['version'],)).fetchone()
                  or {'generation': 0})['generation']
        written = map_access.apply(db, version)
        self.assertEqual(len(written), 2)
        rows = {r['field']: r for r in db.execute('''SELECT f.*,(SELECT count(*) FROM decisions d WHERE d.fact_id=f.id) AS decided
            FROM facts f WHERE f.version_id=%s AND f.recipe=%s''', (f['version'], map_access.RECIPE)).fetchall()}
        self.assertEqual(set(rows), {'served_by_parking', 'approach_route'})
        for row in rows.values():
            self.assertEqual(row['subject_key'], key, 'access belongs to the outline sector')
            self.assertEqual(row['decided'], 1, 'delivered with its system decision')
            self.assertEqual(str(row['page_id']), str(f['page']))
            self.assertEqual(row['citation']['locator']['mapId'], MAP_ID)
            self.assertEqual(row['citation']['locator']['href'], 'https://www.google.com/maps/d/edit?mid=' + MAP_ID)
        self.assertEqual(rows['served_by_parking']['value']['parking']['point'], LOT)
        line = rows['approach_route']['value']['line']['coordinates']
        self.assertEqual(line[0], TRAIL[-1], 'the trail runs from the parking')
        self.assertEqual(rows['approach_route']['value']['parking']['point'], LOT)
        after = db.execute('SELECT generation FROM climb_assembly_requests WHERE version_id=%s', (f['version'],)).fetchone()['generation']
        self.assertGreater(after, before, 'the sector\'s climbs are asked to assemble again')
        self.assertEqual(map_access.apply(db, version), [], 'an unchanged map writes nothing')
        # The guide's map stops drawing the trail: that statement is withdrawn, the parking stays.
        db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb({'maps': [linked_map(lines=False)], 'spots': []}), maps))
        self.assertEqual(len(map_access.apply(db, version)), 1)
        state = {r['field']: r['removed'] for r in db.execute('SELECT field,removed FROM facts WHERE version_id=%s AND recipe=%s',
                                                              (f['version'], map_access.RECIPE)).fetchall()}
        self.assertEqual(state, {'served_by_parking': False, 'approach_route': True})
        retracted = db.execute('''SELECT r.payload FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
            WHERE f.version_id=%s AND f.recipe=%s AND f.field='approach_route' ''', (f['version'], map_access.RECIPE)).fetchone()['payload']
        self.assertEqual(retracted['operation'], 'retract')


def test_a_branch_pass_writes_only_settled_sectors(self):
    f, version, key, _ = _sector_test(self)
    with connect() as db:
        self.assertEqual(map_access.apply(db, version, eligible_subjects=frozenset()), [])
        self.assertEqual(len(map_access.apply(db, version, eligible_subjects=frozenset({key}))), 2)


def test_the_access_reading_leaves_drawn_trails_to_the_linked_maps(self):
    f, version, key, _ = _sector_test(self)
    from rockingest_engine import access_reading
    context = {'sectors': {'S1': {'key': key, 'name': 'Praia do Exemplo'}}, 'parkings': {}, 'climbs': {}, 'said': ''}
    reading = {'parkings': [], 'approaches': [], 'tide_sectors': [], 'climbs': []}
    with connect() as db:
        unit = add_unit(db, f['version'], 'map_calibration', 'access-reading-v1:test', {'stage': access_reading.STAGE, 'context': context})
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb({'reading': reading, 'provider': {}}), unit))
        with patch.object(access_reading, 'wanted_facts', wraps=access_reading.wanted_facts) as wanted:
            access_reading.apply(db, version)
        self.assertEqual(wanted.call_args.args[2], [], 'no drawn trail is read twice')


def test_the_map_links_reading_is_due_once_and_always_settles(self):
    from rockingest_engine import source_qr
    f = self.fixture()
    with connect() as db:
        db.execute('UPDATE versions SET capture_closed=false WHERE id=%s', (f['version'],))
        self.assertEqual(source_map_links.due(db, f['version']), [], 'an open capture is not read yet')
        db.execute('UPDATE versions SET capture_closed=true WHERE id=%s', (f['version'],))
        db.execute('UPDATE pages SET image_blob=%s WHERE id=%s', ('a' * 64, f['page']))
        (chunk,) = source_map_links.due(db, f['version'])
        self.assertTrue(chunk['key'].startswith(source_qr.UNIT_VERSION + ':'), 'its images are read for QR codes first')
        self.assertEqual(chunk['input']['images'][0]['pages'][0]['pageId'], str(f['page']))
        qr_unit = add_unit(db, f['version'], source_qr.UNIT_KIND, chunk['key'], chunk['input'])
        self.assertEqual(source_map_links.due(db, f['version']), [], 'the reading waits for its QR chunks')
        source_qr.commit(db, db.execute('SELECT * FROM units WHERE id=%s', (qr_unit,)).fetchone(),
                         {'receipt': {'policy': source_qr.DETECTOR, 'complete': True, 'opencv': 'test', 'chunk': 0, 'images': []}})
        (wanted,) = source_map_links.due(db, f['version'])
        self.assertEqual(wanted, {'key': source_map_links.UNIT_VERSION, 'input': {'stage': source_map_links.STAGE}})
        unit_id = add_unit(db, f['version'], source_map_links.UNIT_KIND, wanted['key'], wanted['input'])
        self.assertEqual(source_map_links.due(db, f['version']), [], 'it is read once')
        unit = db.execute('SELECT * FROM units WHERE id=%s', (unit_id,)).fetchone()
        self.assertIsNone(source_map_links.receipt(db, f['version']), 'pending until its reading settles')
    with patch.object(source_map_links, 'links', side_effect=ValueError('captured_map_byte_limit')):
        failed = source_map_links.perform(unit, {})
    self.assertEqual(failed['receipt']['complete'], False)
    self.assertIn('captured_map_byte_limit', failed['receipt']['error'])
    result = source_map_links.perform(unit, {})
    with connect() as db:
        source_map_links.commit(db, unit, result)
        found = source_map_links.receipt(db, f['version'])
        self.assertEqual(found['unitId'], str(unit_id))
        self.assertIn(found['complete'], (True, False))
        if found['complete']:
            self.assertEqual(found['policy'], source_map_links.POLICY)
            self.assertEqual(found['linkCount'], sum(len(p['links']) for p in found['pages']))
            self.assertEqual(found['qr']['chunks'], 1)


def test_the_newest_complete_reading_is_the_one_used(self):
    f = self.fixture()
    with connect() as db:
        old = add_unit(db, f['version'], source_map_links.UNIT_KIND, 'map-links-v1', {'stage': source_map_links.STAGE})
        db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb({'policy': 'source-map-links-v1', 'complete': True, 'pages': []}), old))
        new = add_unit(db, f['version'], source_map_links.UNIT_KIND, source_map_links.UNIT_VERSION, {'stage': source_map_links.STAGE})
        self.assertEqual(source_map_links.receipt(db, f['version'])['unitId'], str(old), 'an earlier reading stands while the new one is pending')
        db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb({'policy': source_map_links.POLICY, 'complete': False, 'error': 'x'}), new))
        self.assertEqual(source_map_links.receipt(db, f['version'])['unitId'], str(old), 'and while it failed')
        db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb({'policy': source_map_links.POLICY, 'complete': True, 'pages': []}), new))
        self.assertEqual(source_map_links.receipt(db, f['version'])['unitId'], str(new))


def test_closed_captures_no_interpretation_run_visits_are_read_too(self):
    from rockingest_engine import knowledge
    f = self.fixture()

    def listed(db):
        return {str(row['version_id']) for row in source_map_links.unvisited(db, limit=1000000)}
    with connect() as db:
        self.assertIsNone(db.execute('SELECT 1 FROM interpretation_runs WHERE version_id=%s', (f['version'],)).fetchone())
        self.assertIn(str(f['version']), listed(db), 'a facility feed has no interpretation run, and its links are unread')
        unit = add_unit(db, f['version'], source_map_links.UNIT_KIND, source_map_links.UNIT_VERSION, {'stage': source_map_links.STAGE})
        self.assertIn(str(f['version']), listed(db), 'it stays listed until its reading settles')
        self.assertEqual([str(u) for u in source_map_links.undispatched(db, f['version'])], [str(unit)], 'a waiting reading is dispatched again')
        # An operator hold lifted to "due now" (2026-11-21: Porto's reading sat 20 min undispatched at retry_at=now()) is
        # dispatched like any unit the generic dispatcher takes; a hold still in the future is not.
        db.execute("UPDATE units SET retry_at=now()+interval '12 hours',error_code='operator_held:test' WHERE id=%s", (unit,))
        self.assertEqual(source_map_links.undispatched(db, f['version']), [], 'a held reading waits for its time')
        db.execute("UPDATE units SET retry_at=now()-interval '1 second',error_code=NULL WHERE id=%s", (unit,))
        self.assertEqual([str(u) for u in source_map_links.undispatched(db, f['version'])], [str(unit)], 'a lifted hold is dispatched')
        db.execute("UPDATE units SET retry_at=NULL WHERE id=%s", (unit,))
        db.execute("UPDATE units SET workflow_id='map-calibration:test' WHERE id=%s", (unit,))
        self.assertEqual(source_map_links.undispatched(db, f['version']), [], 'a dispatched reading is not sent twice')
        db.execute("UPDATE units SET workflow_id=NULL,receipt='{}' WHERE id=%s", (unit,))
        self.assertNotIn(str(f['version']), listed(db), 'a settled reading is done')
        other = self.fixture()
        db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,%s,'active')", (other['version'], knowledge.RECIPE))
        self.assertNotIn(str(other['version']), listed(db), 'an interpreted version is read in its own positions pass')


def test_qr_decoding_runs_while_the_ai_lane_is_paused(self):
    from rockingest_engine import source_qr, workflows
    f = self.fixture()
    with connect() as db:
        unit = add_unit(db, f['version'], source_qr.UNIT_KIND, source_qr.UNIT_VERSION + ':0:test',
                        {'stage': source_qr.STAGE, 'chunk': 0, 'images': []})
        model = add_unit(db, f['version'], 'map_calibration', 'access-reading-v1:paused-test',
                         {'stage': 'access_reading', 'context': {'sectors': {}, 'parkings': {}, 'climbs': {}, 'said': ''}})
        # The administrative pause is the settings row's; this fixture has none until a test saves one, and a missing
        # row would fail the gate's read (a TypeError), never prove the pause.
        db.execute("""INSERT INTO settings(id,configuration,paused) VALUES(1,'{}',true) ON CONFLICT(id) DO UPDATE SET paused=true""")
    try:
        # No AI gate (pause, source order, host admission) holds QR decoding back on the capture worker.
        with patch('rockingest_engine.inference_admission.admission', side_effect=AssertionError('no host admission')):
            self.assertEqual(workflows.attempt_unit(str(unit), 0), {'committed': True})
        with connect() as db:
            receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (unit,)).fetchone()['receipt']
        self.assertEqual(receipt['policy'], source_qr.DETECTOR)
        # Work that calls a model still waits for the pause to lift.
        with patch.object(workflows, 'perform', side_effect=AssertionError('no model call while paused')):
            self.assertEqual(workflows.attempt_unit(str(model), 0)['waiting'], 'administrative_pause')
    finally:
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')


for _test in (test_linked_map_access_is_written_delivered_kept_and_withdrawn, test_a_branch_pass_writes_only_settled_sectors,
              test_the_access_reading_leaves_drawn_trails_to_the_linked_maps, test_the_map_links_reading_is_due_once_and_always_settles,
              test_the_newest_complete_reading_is_the_one_used, test_closed_captures_no_interpretation_run_visits_are_read_too,
              test_qr_decoding_runs_while_the_ai_lane_is_paused):
    setattr(MapAccessTests, _test.__name__, _test)


if __name__ == '__main__':
    unittest.main()
