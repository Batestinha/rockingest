import copy
import unittest

from rockingest_engine.fact_revisions import wire_digest
from rockingest_engine.inventory_visual_review import original_input


class InventoryVisualReviewTests(unittest.TestCase):
    def setUp(self):
        original = {'pages': [{'pageNumber': 3, 'image': True}, {'pageNumber': 2, 'image': False},
                              {'pageNumber': 1, 'image': True}], 'readings': [{'grade': None}]}
        self.read = {'inventoryInput': original, 'inputSha256': wire_digest(original)}
        self.verify = copy.deepcopy(self.read)
        self.images = {1: '1' * 64, 3: '3' * 64}

    def test_restores_only_missing_images_in_page_order(self):
        result = original_input(self.read, self.verify, self.images)
        self.assertEqual(result.pop('originalImages'),
                         [{'pageNumber': 1, 'sha256': '1' * 64}, {'pageNumber': 3, 'sha256': '3' * 64}])
        self.assertEqual(result, self.read['inventoryInput'])
        self.assertNotIn('originalImages', self.read['inventoryInput'])

    def test_refuses_changed_or_previously_attached_input(self):
        for reason in ('independent verifier input differs', 'both hashes stale', 'already attached'):
            with self.subTest(reason=reason):
                read, verify = copy.deepcopy((self.read, self.verify))
                if reason == 'independent verifier input differs':
                    verify['inventoryInput']['readings'][0]['grade'] = '6a'
                elif reason == 'both hashes stale':
                    read['inputSha256'] = verify['inputSha256'] = '0' * 64
                else:
                    read['inventoryInput']['originalImages'] = [{'pageNumber': 1, 'sha256': '1' * 64}]
                with self.assertRaisesRegex(ValueError, 'legacy_inventory_input_invalid'):
                    original_input(read, verify, self.images)

    def test_refuses_missing_extra_or_wrong_digest_page_evidence(self):
        for pages in ({1: '1' * 64}, {**self.images, 2: '2' * 64}, {**self.images, 3: None}):
            with self.subTest(pages=pages), self.assertRaisesRegex(ValueError, 'originals_missing'):
                original_input(self.read, self.verify, pages)


class InventoryVisualReviewDatabaseTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch

        # Database preservation and native read/verify are real. This fixture
        # supplies the independently accepted current interpretation projection.
        outline = patch('rockingest_engine.guide_outline.adopted', return_value={'structure': {}})
        current = patch('rockingest_engine.climb_inventory.current_reading',
                        return_value={'name': None, 'grade': '6a+', 'label': '9', 'rockId': None})
        for fixture in (outline, current):
            fixture.start()
            self.addCleanup(fixture.stop)

    @classmethod
    def setUpClass(cls):
        import os
        from rockingest_engine.db import migrate

        if os.environ.get('ENGINE_DATABASE_URL') != 'postgres://postgres@127.0.0.1/rockingest_test':
            raise unittest.SkipTest('Requires isolated PostgreSQL')
        migrate()

    def _fixture(self, db):
        from psycopg.types.json import Jsonb
        from rockingest_engine.db import add_unit, uid
        from rockingest_engine import climb_inventory as inv

        source, version, sector, hold, subject = (uid() for _ in range(5))
        sha, blob = 'a' * 64, 'b' * 64
        db.execute("""INSERT INTO sources(id,identity,kind,display_name,climb_workflow,climb_inventory_policy)
                   VALUES(%s,%s,'web','fixture','requirements-v1',%s)""", (source, source, inv.POLICY))
        db.execute("""INSERT INTO versions(id,source_id,number,sha256,capture_closed)
                   VALUES(%s,%s,1,%s,true)""", (version, source, sha))
        db.execute("INSERT INTO climb_source_rebuilds(id,source_id,reason) VALUES(%s,%s,'fixture')", (hold, source))
        page_unit = add_unit(db, version, 'page', 'fixture', {})
        db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob)
                   VALUES(%s,%s,%s,1,'fixture','OCR name',%s,%s,%s)""", (uid(), version, page_unit, blob, blob, blob))
        data = {'pages': [{'pageNumber': 1, 'image': True}], 'readings': [{'subjectId': subject}],
                'rocks': [], 'sector': {'id': sector}}
        old = {'climbs': [{'id': 'c1', 'rockId': None, 'kind': 'PROBLEM', 'label': '9', 'name': 'OCR name',
                           'grade': None, 'evidence': [{'pageNumber': 1, 'quote': 'OCR name'}]}],
               'readings': [{'subjectId': subject, 'disposition': 'SAME_CLIMB', 'climbId': 'c1',
                             'facts': 'MISMATCH', 'reason': 'OCR text'}], 'summary': ''}
        old_sha = wire_digest(old)
        base = {'policy': inv.POLICY, 'round': 0, 'sectorSubjectId': sector,
                'inventoryInput': data, 'inputSha256': wire_digest(data)}
        read = add_unit(db, version, inv.READ, 'old-read', base)
        verify = add_unit(db, version, inv.VERIFY, 'old-verify', {**base, 'readUnitId': read})
        db.execute("UPDATE units SET receipt=%s WHERE id=%s", (Jsonb(old), read))
        db.execute("UPDATE units SET receipt=%s WHERE id=%s", (Jsonb({'verified': True}), verify))
        structure = inv.structure_for(sector, verify, old)
        db.execute("""INSERT INTO climb_inventories(version_id,sector_subject_id,policy,input_sha256,read_unit_id,
                   verify_unit_id,inventory,inventory_sha256,structure) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                   (version, sector, inv.POLICY, wire_digest(data), read, verify, Jsonb(old), old_sha, Jsonb(structure)))
        new = copy.deepcopy(old)
        new['climbs'][0].update(name=None, grade='6a+')
        new['readings'][0].update(facts='MATCH', reason='Original raster')
        return (source, version, sha, sector, old_sha, verify), hold, new, blob

    def _read_and_verify(self, db, scope, hold, proposal, image, *, approved=True):
        from unittest.mock import patch
        from rockingest_engine import climb_inventory as inv, inventory_visual_review as review
        from rockingest_engine import climb_work, workflows

        plan = review.preview(db, *scope)
        identifier = review.queue(db, scope, hold, plan['planHash'], 'fixture')
        self.assertEqual(identifier, review.queue(db, scope, hold, plan['planHash'], 'fixture'))
        candidates = db.execute('SELECT u.id FROM units u WHERE u.id=%s AND ' + climb_work.preparation_sql(),
                                (identifier,)).fetchall()
        self.assertEqual(len(candidates), 1)
        responses = ({**proposal, 'provider': {'attemptId': 'reader'}},
                     {'verified': approved, 'findings': [], 'summary': '', 'provider': {'attemptId': 'verifier'}})
        with patch('rockingest_engine.provider.invoke', side_effect=[{'output': {k: v for k, v in r.items() if k != 'provider'}, 'provider': r['provider']}
                         for r in responses]) as model:
            for kind in (inv.READ, inv.VERIFY):
                u = db.execute("""SELECT * FROM units WHERE version_id=%s AND kind=%s
                    AND left(input_key,14)='visual-review:'""", (scope[1], kind)).fetchone()
                self.assertTrue(review.ready(db, u))
                result = workflows.perform(u, None, None)
                workflows.commit_result(db, u, None, None, result)
            self.assertEqual([c.kwargs['image_blobs'] for c in model.call_args_list], [[image], [image]])
            self.assertNotEqual(model.call_args_list[0].args[1], model.call_args_list[1].args[1])
        return identifier

    def test_real_pg_dry_pair_and_hash_bound_adoption_preserve_hold_and_history(self):
        from rockingest_engine import climb_inventory as inv, inventory_visual_review as review
        from rockingest_engine.db import connect

        with connect() as db:
            scope, hold, proposal, image = self._fixture(db)
            db.commit()
            self._read_and_verify(db, scope, hold, proposal, image)
            old = inv.adopted(db, scope[1], scope[3])
            self.assertEqual(old['inventory_sha256'], scope[4])
            with self.assertRaisesRegex(ValueError, 'adoption_pin_changed'):
                review.adoption(db, scope, hold, expected='wrong', by='fixture')
            approval = review.adoption(db, scope, hold)['approvalHash']
            done = review.adoption(db, scope, hold, expected=approval, by='fixture')
            self.assertTrue(done['applied'])
            self.assertTrue(review.adoption(db, scope, hold, expected=approval, by='fixture')['alreadyApplied'])
            self.assertTrue(review._hold(db, scope[0], hold))
            self.assertEqual(inv.adopted(db, scope[1], scope[3])['inventory'], proposal)
            old_audit = db.execute('SELECT details FROM audit WHERE action=%s', (review.SUPERSEDED,)).fetchone()
            self.assertEqual(old_audit['details']['prior']['inventory'], old['inventory'])
            self.assertEqual(old_audit['details']['prior']['verifyUnitId'], scope[5])
            current = inv.requirement(db, {'id': scope[1]}, scope[3])
            self.assertEqual(current['receipt']['verificationId'], done['verifyUnitId'])
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox').fetchone()['n'], 0)

    def test_real_pg_refuses_unverified_roster_changes_and_moved_original(self):
        from rockingest_engine import climb_inventory as inv, inventory_visual_review as review
        from rockingest_engine.db import connect

        with connect() as db:
            for error in ('unverified', 'ownership', 'moved original', 'current facts'):
                with self.subTest(error=error):
                    scope, hold, proposal, image = self._fixture(db)
                    db.commit()
                    if error == 'ownership':
                        proposal['climbs'][0]['label'] = '99'
                    if error == 'current facts':
                        proposal['climbs'][0]['grade'] = '7a'
                    self._read_and_verify(db, scope, hold, proposal, image, approved=error != 'unverified')
                    if error == 'moved original':
                        approval = review.adoption(db, scope, hold)['approvalHash']
                        db.execute('UPDATE pages SET image_blob=%s WHERE version_id=%s', ('c' * 64, scope[1]))
                        with self.assertRaisesRegex(ValueError, 'unfinished'):
                            review.adoption(db, scope, hold, expected=approval, by='fixture')
                    else:
                        with self.assertRaisesRegex(ValueError, 'verification_invalid|ownership_change|current_facts_differ'):
                            review.adoption(db, scope, hold)
                    self.assertEqual(inv.adopted(db, scope[1], scope[3])['inventory_sha256'], scope[4])

    def test_real_pg_duplicate_operator_transactions_keep_one_read(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from rockingest_engine import inventory_visual_review as review
        from rockingest_engine.db import connect

        with connect() as db:
            scope, hold, _, _ = self._fixture(db)
            expected = review.preview(db, *scope)['planHash']
        go = Barrier(2)

        def request():
            with connect() as db:
                go.wait(timeout=5)
                return review.queue(db, scope, hold, expected, 'fixture')

        with ThreadPoolExecutor(max_workers=2) as clients:
            one, two = clients.submit(request), clients.submit(request)
            self.assertEqual(one.result(timeout=5), two.result(timeout=5))
        with connect() as db:
            self.assertEqual(db.execute("""SELECT count(*) n FROM units WHERE version_id=%s
                AND left(input_key,14)='visual-review:'""", (scope[1],)).fetchone()['n'], 1)
