"""Problem homes on a database: reference boxes, printed-link homes and audited rejections (no provider calls)."""
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import fact_revisions as revisions, problem_homes
from rockingest_engine.db import connect, uid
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
