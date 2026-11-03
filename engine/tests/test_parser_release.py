import inspect
import unittest

from rockingest_engine import parser_candidates, parser_release
from rockingest_engine.db import connect, migrate


class ParserReleaseRules(unittest.TestCase):
    def test_registering_is_not_part_of_the_parser_identity(self):
        # Adding it there would stop fresh pages on every code change to this file.
        self.assertNotIn('parser_release', inspect.getsource(parser_candidates.parser_identity))


class ParserBaseline(unittest.TestCase):
    OLD, NEW = 'a' * 40, 'b' * 40
    OLD_IMAGE, NEW_IMAGE = 'sha256:' + 'a' * 64, 'sha256:' + 'b' * 64

    def setUp(self):
        migrate()
        with connect() as db:
            db.execute('DELETE FROM parser_releases')
            db.execute("""INSERT INTO parser_releases(id,parser_version,code_sha256,commit_sha,image_id,receipt_blob)
                VALUES(gen_random_uuid(),'v',%s,%s,%s,'x')""", (parser_candidates.parser_identity()['codeSha256'], self.OLD, self.OLD_IMAGE))

    def active(self, db):
        return db.execute('SELECT * FROM parser_releases WHERE retired_at IS NULL').fetchall()

    def test_a_release_becomes_the_only_active_baseline_and_repeating_it_changes_nothing(self):
        with connect() as db:
            self.assertTrue(parser_release.register(db, self.NEW, self.NEW_IMAGE)['registered'])
            rows = self.active(db)
            self.assertEqual([(r['commit_sha'], r['image_id']) for r in rows], [(self.NEW, self.NEW_IMAGE)])
            self.assertFalse(parser_release.register(db, self.NEW, self.NEW_IMAGE)['registered'])

    def test_rolling_back_reactivates_the_earlier_identity(self):
        with connect() as db:
            parser_release.register(db, self.NEW, self.NEW_IMAGE)
            parser_release.register(db, self.OLD, self.OLD_IMAGE)
            parser_release.register(db, self.NEW, self.NEW_IMAGE)
            self.assertEqual([r['commit_sha'] for r in self.active(db)], [self.NEW])

    def test_bad_identities_are_refused(self):
        with connect() as db:
            with self.assertRaises(ValueError):
                parser_release.register(db, 'main', self.NEW_IMAGE)


if __name__ == '__main__':
    unittest.main()
