"""Problem homes on a database: reference boxes, printed-link homes and audited rejections (no provider calls)."""
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import fact_revisions as revisions, problem_homes
from rockingest_engine.db import add_unit, connect, uid
import test_engine


class ProblemHomesDatabaseTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: test_engine.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: test_engine.PersistenceTests.tearDownClass.__func__(cls))
    setUp = test_engine.PersistenceTests.setUp
    source = test_engine.PersistenceTests.source
    ready_fact = test_engine.PersistenceTests.ready_fact

    def sketch_page(self):
        """A sector with one boulder marker and two problems a guide filed under the sector."""
        source, fact = self.ready_fact()
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()
            page = fact['page_id']

            def entity(kind, name, label, parent):
                key = uid()
                db.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""", (key, version['id'], kind, name, label, parent, Jsonb([kind + ':' + key]), Jsonb(fact['citation'])))
                revisions.bind_subject(db, str(source['id']), {'key': key})
                return key

            def stated(key, kind, name, field, region, *, page_id=page, approved=True):
                citation = {**fact['citation'], 'pageId': str(page), 'locator': {**(fact['citation'].get('locator') or {}),
                            'region': {'x': region[0], 'y': region[1], 'width': region[2], 'height': region[3]}}}
                identifier = uid()
                db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,evidence_sha256,uncertain,ready,recipe)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,true,'fixture')""",
                           (identifier, version['id'], page_id, fact['unit_id'], key, kind, name, field, Jsonb({'value': name}), Jsonb(citation),
                            identifier.replace('-', '')[:32] * 2, fact['evidence_sha256']))
                if approved:
                    db.execute("""INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                        SELECT %s,%s,id,%s,'approved',fact_sha256,evidence_sha256,value FROM facts WHERE id=%s""",
                               (uid(), uid(), test_engine.ACTOR, identifier))

            sector = entity('sector', 'Kings of Fighter', '', None)
            boulder = entity('boulder', 'Unnamed boulder', '', sector)
            stated(boulder, 'boulder', 'Unnamed boulder', 'map_position', [0.30, 0.30, 0.06, 0.04])
            on_marker = entity('problem', 'Problem 9', '9', sector)
            stated(on_marker, 'problem', 'Problem 9', 'name', [0.32, 0.31, 0.02, 0.01])
            far = entity('problem', 'Problem 9', '9', sector)
            # The second "Problem 9" on the same page, printed far from the marker (another topo's numbering).
            stated(far, 'problem', 'Problem 9', 'name', [0.80, 0.80, 0.02, 0.01])
        return version, page, boulder, on_marker, far

    def test_homeless_problems_on_a_page_carry_their_kinds_and_boxes(self):
        version, page, boulder, on_marker, far = self.sketch_page()
        with connect() as db:
            homeless = problem_homes.homeless_problems(db, version['id'])
            self.assertEqual({str(r['key']) for r in homeless[str(page)]}, {on_marker, far})
            context = problem_homes.context_for(db, version['id'], page, homeless[str(page)])
        boulders = {item['key']: item for item in context['boulders'].values()}
        problems = {item['key']: item for item in context['problems'].values()}
        self.assertEqual(boulders[boulder]['kind'], 'marker')
        self.assertEqual(boulders[boulder]['region'], [0.3, 0.3, 0.06, 0.04])
        self.assertEqual(problems[far]['region'], [0.8, 0.8, 0.02, 0.01])

    def test_apply_homes_the_printed_link_and_audits_the_contradicted_answer_once(self):
        version, page, boulder, on_marker, far = self.sketch_page()
        with connect() as db:
            homeless = problem_homes.homeless_problems(db, version['id'])
            context = problem_homes.context_for(db, version['id'], page, homeless[str(page)])
            refs = {item['key']: ref for ref, item in context['problems'].items()}
            b = next(ref for ref, item in context['boulders'].items() if item['key'] == boulder)
            reading = {'homes': [{'problem': refs[on_marker], 'boulder': b, 'evidence': '9 printed on the outline of the boulder in box ' + b},
                                 {'problem': refs[far], 'boulder': b, 'evidence': '9 printed on the outline of the boulder in box ' + b}]}
            unit = uid()
            db.execute("""INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at) VALUES(%s,%s,'interpretation',%s,%s,%s,now())""",
                       (unit, version['id'], problem_homes.UNIT_VERSION + ':test', Jsonb({'stage': problem_homes.STAGE, 'pageId': str(page), 'context': context}),
                        Jsonb({'reading': reading, 'provider': 'fixture'})))
            with patch('rockingest_engine.place_positions.deliver'):
                problem_homes.apply(db, version)
                problem_homes.apply(db, version)
            self.assertEqual(str(db.execute('SELECT parent_key FROM entities WHERE key=%s', (on_marker,)).fetchone()['parent_key']), boulder)
            self.assertNotEqual(str(db.execute('SELECT parent_key FROM entities WHERE key=%s', (far,)).fetchone()['parent_key']), boulder)
            home = db.execute("SELECT * FROM facts WHERE subject_key=%s AND recipe=%s", (on_marker, problem_homes.RECIPE)).fetchone()
            self.assertEqual(home['citation']['pageId'], str(page))
            self.assertEqual(home['citation']['locator']['region']['x'], 0.32)
            rejected = db.execute('SELECT details FROM audit WHERE action=%s AND resource_id=%s', (problem_homes.REJECTED, far)).fetchall()
            self.assertEqual([r['details']['reason'] for r in rejected], ['contradiction'], 'once, though apply ran twice')
            self.assertEqual(rejected[0]['details']['unitId'], unit)

    def table_and_map(self):
        """A numbered problem table on one page and the sector's sketch map on another (Penoita pp.24-25)."""
        source, fact = self.ready_fact()
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()
            pages = {}
            for number in (24, 25):
                pages[number] = uid()
                captured = add_unit(db, version['id'], 'page', f'page-{number}', {})
                db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (captured,))
                db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob)
                    SELECT %s,version_id,%s,%s,'page','',blob,sha256,coalesce(image_blob,%s) FROM pages WHERE id=%s''',
                           (pages[number], captured, number, 'b' * 64, fact['page_id']))

            def entity(kind, name, label, parent):
                key = uid()
                db.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""", (key, version['id'], kind, name, label, parent, Jsonb([kind + ':' + key]), Jsonb(fact['citation'])))
                revisions.bind_subject(db, str(source['id']), {'key': key})
                return key

            def stated(key, kind, name, field, page, region=None):
                locator = {k: v for k, v in (fact['citation'].get('locator') or {}).items() if k != 'region'}
                if region:
                    locator['region'] = dict(zip(('x', 'y', 'width', 'height'), region))
                identifier = uid()
                db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,evidence_sha256,uncertain,ready,recipe)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,true,'fixture')""",
                           (identifier, version['id'], page, fact['unit_id'], key, kind, name, field, Jsonb({'value': name}),
                            Jsonb({**fact['citation'], 'pageId': str(page), 'locator': locator}), identifier.replace('-', '')[:32] * 2, fact['evidence_sha256']))
                db.execute("""INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                    SELECT %s,%s,id,%s,'approved',fact_sha256,evidence_sha256,value FROM facts WHERE id=%s""", (uid(), uid(), test_engine.ACTOR, identifier))

            sector = entity('sector', 'Bosque Encantado', '', None)
            long_rock = entity('boulder', 'Unnamed boulder', '', sector)
            stated(long_rock, 'boulder', 'Unnamed boulder', 'map_position', pages[24], [0.19, 0.61, 0.10, 0.04])
            tall_rock = entity('boulder', 'Unnamed boulder', '', sector)
            stated(tall_rock, 'boulder', 'Unnamed boulder', 'map_position', pages[24], [0.25, 0.36, 0.04, 0.08])
            listed = entity('problem', 'Abre as portas meu amor', '24', sector)
            stated(listed, 'problem', 'Abre as portas meu amor', 'name', pages[25])
            twice = [entity('problem', name, '5', sector) for name in ('Desc.', 'Outro 5')]
            for key in twice:
                stated(key, 'problem', 'Desc.', 'name', pages[25])
        return version, pages, sector, long_rock, tall_rock, listed, twice

    def test_a_table_page_is_read_on_its_sectors_map_page_by_unshared_labels(self):
        version, pages, sector, long_rock, tall_rock, listed, twice = self.table_and_map()
        with connect() as db:
            wanted = problem_homes.due(db, version['id'])
        cross = [w for w in wanted if w['key'].startswith(problem_homes.CROSS_VERSION)]
        self.assertEqual(len(cross), 1, 'no same-page reading: the table page shows no boulder')
        self.assertEqual(len(wanted), 1)
        context = cross[0]['input']['context']
        self.assertEqual((cross[0]['input']['pageId'], cross[0]['input']['mapPageId']), (str(pages[25]), str(pages[24])))
        self.assertEqual([p['key'] for p in context['problems'].values()], [listed], 'both "5"s share a label: neither is asked')
        self.assertEqual({b['key'] for b in context['boulders'].values()}, {long_rock, tall_rock})
        self.assertTrue(all(b['kind'] == 'marker' for b in context['boulders'].values()))

    def test_readings_that_disagree_place_the_problem_on_neither(self):
        version, pages, sector, long_rock, tall_rock, listed, twice = self.table_and_map()
        with connect() as db:
            context = problem_homes.due(db, version['id'])[0]['input']['context']
            refs = {item['key']: ref for ref, item in context['boulders'].items()}
            for boulder in (long_rock, tall_rock):
                reading = {'homes': [{'problem': 'P1', 'boulder': refs[boulder], 'evidence': f'the arrow labelled 24 points at the boulder in box {refs[boulder]}'}]}
                db.execute("""INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at) VALUES(%s,%s,'map_calibration',%s,%s,%s,now())""",
                           (uid(), version['id'], problem_homes.CROSS_VERSION + ':test:' + boulder,
                            Jsonb({'stage': problem_homes.STAGE, 'pageId': str(pages[25]), 'mapPageId': str(pages[24]), 'context': context}),
                            Jsonb({'reading': reading, 'provider': 'fixture'})))
            with patch('rockingest_engine.place_positions.deliver'):
                problem_homes.apply(db, version)
            self.assertEqual(str(db.execute('SELECT parent_key FROM entities WHERE key=%s', (listed,)).fetchone()['parent_key']), sector)
            reasons = [r['details']['reason'] for r in db.execute('SELECT details FROM audit WHERE action=%s AND resource_id=%s', (problem_homes.REJECTED, listed))]
            self.assertEqual(reasons, ['conflict', 'conflict'])

    def test_one_map_page_reading_homes_the_problem_by_its_label(self):
        version, pages, sector, long_rock, tall_rock, listed, twice = self.table_and_map()
        with connect() as db:
            wanted = problem_homes.due(db, version['id'])[0]
            refs = {item['key']: ref for ref, item in wanted['input']['context']['boulders'].items()}
            reading = {'homes': [{'problem': 'P1', 'boulder': refs[long_rock], 'evidence': f'the arrow labelled 24 points at the boulder in box {refs[long_rock]}'}]}
            db.execute("""INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at) VALUES(%s,%s,'map_calibration',%s,%s,%s,now())""",
                       (uid(), version['id'], wanted['key'], Jsonb(wanted['input']), Jsonb({'reading': reading, 'provider': 'fixture'})))
            with patch('rockingest_engine.place_positions.deliver'):
                problem_homes.apply(db, version)
            self.assertEqual(str(db.execute('SELECT parent_key FROM entities WHERE key=%s', (listed,)).fetchone()['parent_key']), long_rock)
            home = db.execute('SELECT * FROM facts WHERE subject_key=%s AND recipe=%s', (listed, problem_homes.RECIPE)).fetchone()
            self.assertTrue(home['verification_note'].startswith(problem_homes.CROSS_NOTE))
            self.assertEqual(problem_homes.due(db, version['id']), [], 'placed: nothing more to ask')
