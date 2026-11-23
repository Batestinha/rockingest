"""A drawn topo is final. A photograph goes out on its original; cleaning replaces that image later
(user, 2026-11-20 and 2026-11-23)."""
import unittest
from unittest.mock import patch

from rockingest_engine import climb_assets as assets

SHA = 'a' * 64


class Rows(list):
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


class Db:
    def __init__(self, photograph):
        self.photograph = photograph

    def execute(self, sql, params=None):
        if 'climb_media_assets' in sql:
            return Rows([{'receipt': {'sha256': SHA, 'byteSize': 10, 'mimeType': 'image/png'}}])
        if 'climb_photo_check' in sql:
            return Rows([{'receipt': {'photograph': self.photograph}}] if self.photograph != 'none' else [])
        return Rows([])


def value(kind, subject='s1', asset='a1'):
    return {'subjectId': subject, 'kind': kind, 'assetId': asset, 'id': asset, 'attribution': 'Guide p. 3'}


class Drawn(unittest.TestCase):
    def photos(self, values, photograph=None, topoes=None):
        with patch.object(assets, 'attachments', return_value=values), \
                patch('rockingest_engine.climb_topos.prepared', return_value=topoes or {}):
            return assets.photos(Db(photograph), 'v')

    def test_a_drawn_sketch_is_delivered_as_the_original_and_owes_nothing(self):
        media, pending = self.photos([value('TOPO')])
        self.assertEqual(pending, [])
        view = media[0]['media']
        self.assertEqual((view['kind'], view['imageView']['role'], view['imageView']['processing']), ('TOPO', 'ORIGINAL', 'READY'))
        self.assertNotIn('preparation', view, 'it never claims a rendering proof')

    def test_a_picture_the_photo_check_judged_not_a_photograph_still_waits(self):
        # Spot check of all 19 such images (2026-11-20): 8 were whole guide pages with photographs carrying printed lines.
        media, pending = self.photos([value('PHOTO')], photograph=False)
        self.assertEqual((pending, media[0]['media']['imageView']['processing']), (['s1'], 'PENDING'))

    def test_a_photograph_is_delivered_on_its_original_until_cleaning_replaces_it(self):
        media, pending = self.photos([value('PHOTO')], photograph=True)
        self.assertEqual(pending, [], 'the original goes out; cleaning is not a hold')
        view = media[0]['media']['imageView']
        self.assertEqual((view['role'], view['processing']), ('ORIGINAL', 'PENDING'))
        _media, pending = self.photos([value('PHOTO')], photograph='none')
        self.assertEqual(pending, ['s1'], 'not yet known to be a drawing')

    def test_a_subject_with_a_sketch_and_an_uncleaned_photo_delivers_both_originals(self):
        media, pending = self.photos([value('TOPO', asset='sketch'), value('PHOTO', asset='photo')], photograph=True)
        self.assertEqual(pending, [])
        roles = {(item['media']['id'], item['media']['imageView']['role']) for item in media}
        self.assertEqual(roles, {('sketch', 'ORIGINAL'), ('photo', 'ORIGINAL')})


if __name__ == '__main__':
    unittest.main()


import os
from urllib.parse import urlsplit
from uuid import uuid4


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class JudgedAgainOnce(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE versions(id uuid PRIMARY KEY,current boolean);
            CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,version_id uuid,state text,blocker jsonb,generation integer,updated_at timestamptz);
            CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,created_at timestamptz DEFAULT now());''')
        self.version = str(uuid4())
        self.db.execute('INSERT INTO versions VALUES(%s,true)', (self.version,))
        assets._drawn_checked.update(at=None, after=None)

    def test_media_held_climbs_are_woken_a_window_at_a_time_then_done(self):
        held = sorted(str(uuid4()) for _ in range(5))
        for climb in held:
            self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s,%s,1,now())', (climb, self.version, 'blocked', '["unfinished_media:s1"]'))
        other = str(uuid4())
        self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s,%s,1,now())', (other, self.version, 'blocked', '["awaiting_human_review:facts"]'))
        self.assertEqual(assets.maintain_drawn_wake(self.db, clock=lambda: 0), 0, 'off until switched on')
        assets._drawn_checked.update(at=None, after=None)
        assets.switch_drawn_wake(self.db, True, 'e7', 'request-1')
        with patch.object(assets, 'DRAWN_WAKE_PER_PASS', 3):
            self.assertEqual(assets.maintain_drawn_wake(self.db, clock=lambda: 0), 3)
            self.assertEqual(assets.maintain_drawn_wake(self.db, clock=lambda: 1), 0, 'paced')
            self.assertEqual(assets.maintain_drawn_wake(self.db, clock=lambda: 700), 2)
            self.assertEqual(assets.maintain_drawn_wake(self.db, clock=lambda: 1400), 0, 'done')
        generations = {r['id']: r['generation'] for r in self.db.execute('SELECT id::text,generation FROM climb_work').fetchall()}
        self.assertEqual([generations[c] for c in held], [2] * 5)
        self.assertEqual(generations[other], 1)
