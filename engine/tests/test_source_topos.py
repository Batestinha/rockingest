import io
import unittest
from unittest.mock import patch

from PIL import Image

from rockingest_engine import source_topos as topos
from rockingest_engine.db import connect, migrate


def line(*points):
    return [{'x': x, 'y': y} for x, y in points]


class Reading(unittest.TestCase):
    def test_only_saturated_colours_count_as_problem_lines(self):
        self.assertTrue(topos.coloured((255, 255, 0)))
        self.assertTrue(topos.coloured((255, 153, 0)))
        for rgb in ((0, 0, 0), (255, 255, 255), (242, 242, 242)):
            self.assertFalse(topos.coloured(rgb))

    def test_dashes_are_walked_from_one_end_to_the_other(self):
        points = [(0, 2), (0, 0), (0, 3), (0, 1)]
        ordered = topos.chain(points)
        self.assertEqual(sorted(ordered), sorted(points))
        steps = [abs(a[1] - b[1]) for a, b in zip(ordered, ordered[1:])]
        self.assertEqual(steps, [1, 1, 1])


class Matching(unittest.TestCase):
    def test_each_line_goes_to_its_own_nearest_problem(self):
        drawn = [{'page': line((0.5, 0.1), (0.5, 0.2))}, {'page': line((0.3, 0.1), (0.3, 0.2))}]
        traced = [{'subject': 'a', 'points': line((0.3, 0.1), (0.31, 0.2))}, {'subject': 'b', 'points': line((0.5, 0.1), (0.51, 0.2))}]
        self.assertEqual({index: item['subject'] for index, item in topos.match(drawn, traced).items()}, {0: 'b', 1: 'a'})

    def test_two_lines_never_claim_one_problem_and_a_far_line_stays_unmatched(self):
        drawn = [{'page': line((0.5, 0.1))}, {'page': line((0.505, 0.1))}, {'page': line((0.9, 0.9))}]
        traced = [{'subject': 'a', 'points': line((0.5, 0.1))}]
        matched = topos.match(drawn, traced)
        self.assertEqual(list(matched), [0])


class Delivering(unittest.TestCase):
    def setUp(self):
        migrate()

    def test_raw_topo_delivery_is_retired_and_sends_nothing(self):
        # Since 2026-11-14 topos reach RockDB only inside reviewed climb deliveries;
        # the raw path refuses before it reads any destination.
        with patch.dict('os.environ', {}, clear=False):
            import os
            os.environ.pop('ROCKDB_APPROVED_DELIVERY_ORIGIN', None)
            with self.assertRaisesRegex(RuntimeError, 'raw_fact_delivery_retired'):
                topos.deliver_pending()

    def test_schema_tracks_each_photo_once_per_revision(self):
        with connect() as db:
            rows = db.execute("""SELECT indexdef FROM pg_indexes WHERE tablename='source_topos' AND indexdef LIKE 'CREATE UNIQUE%%'
                AND indexname<>'source_topos_pkey'""").fetchall()
        self.assertEqual([row['indexdef'].split('(')[-1] for row in rows], ['version_id, image_sha256, revision)'])

    def test_a_page_being_cleaned_is_shown_until_it_ends(self):
        import uuid
        from rockingest_engine import topo_repair
        source, version = str(uuid.uuid4()), str(uuid.uuid4())
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','Synthetic guide')", (source, source))
            db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)', (version, source))
        def row():
            with connect() as db:
                return db.execute('SELECT steps FROM topo_repair_progress WHERE version_id=%s AND page=26', (version,)).fetchone()
        with patch.object(topo_repair, 'repair_checkpoint') as checkpoint, patch.object(topo_repair._Progress, 'PROGRESS_SECONDS', 0):
            progress = topo_repair._Progress(version, 26)
            self.assertEqual(row()['steps'], 0)
            progress.step(); progress.step()
            self.assertEqual(row()['steps'], 2)
            self.assertEqual(checkpoint.call_count, 2, 'every step still yields to primary work')
            progress.close()
        self.assertIsNone(row())

    def test_a_provisional_original_never_holds_back_the_cleaned_photo(self):
        import json, os, tempfile, uuid
        from psycopg.types.json import Jsonb
        from rockingest_engine import topo_repair
        source, version = str(uuid.uuid4()), str(uuid.uuid4())
        sit = {'sourceSubjectId': 'sit', 'label': '2', 'points': [{'x': .1, 'y': .9}, {'x': .2, 'y': .1}]}
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','Synthetic guide')", (source, source))
            db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)', (version, source))
            db.execute("""INSERT INTO source_topos(id,version_id,image_sha256,revision,image_blob,payload) VALUES(%s,%s,%s,1,%s,%s)""",
                       (str(uuid.uuid4()), version, 'b' * 64, 'b' * 64, Jsonb({'page': 12, 'lines': [sit], 'provisional': True})))
        with tempfile.TemporaryDirectory() as out:
            folder = os.path.join(out, 'p012-2')
            os.makedirs(folder)
            with open(os.path.join(folder, 'repaired.jpg'), 'wb') as handle:
                handle.write(b'cleaned photo')
            with open(os.path.join(folder, 'topo.json'), 'w') as handle:
                json.dump({'imageSha256': 'a' * 64, 'width': 100, 'height': 80, 'page': 12, 'lines': [sit]}, handle)
            self.assertEqual(topo_repair.queue(version, out), 1, 'the cleaned photo goes out with the line the original showed')
        with connect() as db:
            payload = db.execute("SELECT payload FROM source_topos WHERE version_id=%s AND image_sha256=%s", (version, 'a' * 64)).fetchone()['payload']
        self.assertEqual(payload['lines'], [sit])
        self.assertNotIn('provisional', payload)

    def test_a_photo_sent_before_goes_again_with_the_lines_found_since(self):
        import json, os, tempfile, uuid
        from rockingest_engine import topo_repair
        source, version = str(uuid.uuid4()), str(uuid.uuid4())
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','Synthetic guide')", (source, source))
            db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)', (version, source))
        sit = {'sourceSubjectId': 'sit', 'label': '2', 'points': [{'x': .1, 'y': .9}, {'x': .2, 'y': .1}]}
        stand = {'sourceSubjectId': 'stand', 'label': '2', 'points': [{'x': .1, 'y': .9}, {'x': .2, 'y': .1}]}

        def plan(lines, out):
            folder = os.path.join(out, 'p012-2')
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, 'repaired.jpg'), 'wb') as handle:
                handle.write(b'same repaired photo')
            with open(os.path.join(folder, 'topo.json'), 'w') as handle:
                json.dump({'imageSha256': 'a' * 64, 'width': 100, 'height': 80, 'page': 12, 'lines': lines}, handle)
            return out

        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            self.assertEqual(topo_repair.queue(version, plan([sit], first)), 1)
            # The sit start's line moved a little in the later reading: what went out stays as it went out.
            moved = {**sit, 'points': [{'x': .11, 'y': .9}, {'x': .2, 'y': .1}]}
            self.assertEqual(topo_repair.queue(version, plan([moved, stand], second)), 1)
            self.assertEqual(topo_repair.queue(version, second), 0, 'nothing new, nothing sent')
        with connect() as db:
            rows = db.execute('SELECT revision,payload FROM source_topos WHERE version_id=%s ORDER BY revision', (version,)).fetchall()
        self.assertEqual([(row['revision'], row['payload']['lines']) for row in rows], [(1, [sit]), (2, [sit, stand])])
        self.assertEqual(rows[1]['payload']['citation'], rows[0]['payload']['citation'])


class DisplayPhotoTests(unittest.TestCase):
    def photo(self, size):
        output = io.BytesIO()
        Image.new('RGB', size, 'grey').save(output, 'JPEG')
        return output.getvalue()

    def test_small_photo_is_enlarged_keeping_its_shape(self):
        with Image.open(io.BytesIO(topos.display_photo(self.photo((501, 376))))) as image:
            self.assertEqual(image.size, (1503, 1128))
            self.assertEqual(image.format, 'JPEG')

    def test_large_photo_is_left_alone(self):
        data = self.photo((1500, 2000))
        self.assertEqual(topos.display_photo(data), data)


if __name__ == '__main__':
    unittest.main()
