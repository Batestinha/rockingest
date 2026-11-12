"""Roped grade notation on a database: derived scales and aid grades, delivered only where the grade left before."""
import unittest

from psycopg.types.json import Jsonb

from rockingest_engine import fact_revisions as revisions, roped_grades
from rockingest_engine.db import connect, uid
import test_engine


class RopedGradesDatabaseTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: test_engine.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: test_engine.PersistenceTests.tearDownClass.__func__(cls))
    setUp = test_engine.PersistenceTests.setUp
    source = test_engine.PersistenceTests.source
    ready_fact = test_engine.PersistenceTests.ready_fact

    def crag(self):
        source, fact = self.ready_fact()
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()

            def entity(kind, name, parent):
                key = uid()
                db.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
                    VALUES(%s,%s,%s,%s,'',%s,%s,%s)""", (key, version['id'], kind, name, parent, Jsonb([kind + ':' + key]), Jsonb(fact['citation'])))
                return key, revisions.bind_subject(db, str(source['id']), {'key': key})

            def stated(subject, kind, name, field, value, *, approved=False):
                key, subject_id = subject
                identifier = uid()
                db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,evidence_sha256,uncertain,ready,recipe)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,true,'fixture')""",
                           (identifier, version['id'], fact['page_id'], fact['unit_id'], key, kind, name, field, Jsonb(value), Jsonb(fact['citation']),
                            identifier.replace('-', '')[:32] * 2, fact['evidence_sha256']))
                row = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
                observation = revisions.observation_id(db, str(source['id']), subject_id, 'fixture:' + identifier)
                revisions.materialize(db, row, subject_id=subject_id, observation=str(observation))
                if approved:
                    db.execute("""INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                        SELECT %s,%s,id,%s,'approved',fact_sha256,evidence_sha256,value FROM facts WHERE id=%s""",
                               (uid(), uid(), test_engine.ACTOR, identifier))
                return identifier

            sector = entity('sector', 'Espinhaço', None)
            routes = {name: entity('route', name, sector[0]) for name in ('Sport', 'Roman', 'Aid', 'Alternatives', 'Stated', 'Delivered')}
            problem = entity('problem', 'Problem', sector[0])
            grades = {
                'Sport': stated(routes['Sport'], 'route', 'Sport', 'grade', '6b+'),
                'Roman': stated(routes['Roman'], 'route', 'Roman', 'grade', 'IV+'),
                'Aid': stated(routes['Aid'], 'route', 'Aid', 'grade', 'A1'),
                'Alternatives': stated(routes['Alternatives'], 'route', 'Alternatives', 'grade',
                                       {'type': 'source_alternatives', 'value': None, 'alternatives': [{'value': '6a'}, {'value': '6a+'}]}),
                'Stated': stated(routes['Stated'], 'route', 'Stated', 'grade', '6b'),
                'Delivered': stated(routes['Delivered'], 'route', 'Delivered', 'grade', '7a', approved=True),
                'Problem': stated(problem, 'problem', 'Problem', 'grade', '6b'),
            }
            stated(routes['Stated'], 'route', 'Stated', 'grade_system', 'UIAA')
        return version, routes, problem, grades

    def facts(self, db, subject, field):
        return db.execute("""SELECT * FROM facts WHERE subject_key=%s AND field=%s AND NOT superseded AND NOT removed""",
                          (subject[0], field)).fetchall()

    def test_french_notation_states_its_scale_and_aid_cells_their_aid_grade(self):
        version, routes, problem, grades = self.crag()
        with connect() as db:
            before = db.execute('SELECT count(*) AS n FROM deliveries WHERE version_id=%s', (version['id'],)).fetchone()['n']
            roped_grades.apply(db, version)
            sport = self.facts(db, routes['Sport'], 'grade_system')
            self.assertEqual([f['value'] for f in sport], ['FRENCH'])
            self.assertIn('«6b+»', sport[0]['verification_note'])
            self.assertEqual(sport[0]['recipe'], roped_grades.RECIPE)
            self.assertTrue(sport[0]['ready'] and sport[0]['delivery_revision_id'])
            self.assertEqual([f['value'] for f in self.facts(db, routes['Alternatives'], 'grade_system')], ['FRENCH'])
            # Roman numerals, an already stated scale and a boulder problem are left as read.
            self.assertEqual(self.facts(db, routes['Roman'], 'grade_system'), [])
            self.assertEqual([f['value'] for f in self.facts(db, routes['Stated'], 'grade_system')], ['UIAA'])
            self.assertEqual(self.facts(db, problem, 'grade_system'), [])
            # An aid-only cell is the aid grade; its free-grade reading is withdrawn.
            self.assertEqual([f['value'] for f in self.facts(db, routes['Aid'], 'aid_grade')], ['A1'])
            self.assertEqual(self.facts(db, routes['Aid'], 'grade'), [])
            # Only the grade that had left is followed by a delivery; unreviewed ones wait for the reviewer.
            after = db.execute('SELECT count(*) AS n FROM deliveries WHERE version_id=%s', (version['id'],)).fetchone()['n']
            self.assertEqual(after, before + 1)
            delivered = db.execute("""SELECT payload FROM deliveries WHERE version_id=%s ORDER BY delivered_at NULLS FIRST LIMIT 1""",
                                   (version['id'],)).fetchone()['payload']
            self.assertEqual([(f['field'], f['value']) for f in delivered['facts']], [('grade_system', 'FRENCH')])
            # A second pass changes nothing.
            self.assertEqual(roped_grades.apply(db, version), [])


if __name__ == '__main__':
    unittest.main()
