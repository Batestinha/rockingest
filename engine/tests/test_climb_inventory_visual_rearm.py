"""A spent inventory may be reopened only for newly attached, exact originals."""
import unittest
import uuid
from unittest.mock import patch

from rockingest_engine import climb_inventory as inventory
from rockingest_engine import climb_inventory_visual_rearm as rearm
from rockingest_engine.fact_revisions import wire_digest


SOURCE = 'b4a2edc5-6d88-4431-b6b9-f7bc6ea46c1a'
VERSION = 'b9279493-9dc7-41ab-b926-8db18bfbcda3'
SECTOR = 'a8885d0b-964d-5d8c-86f1-b7551fafaffa'
REQUIREMENT = 'f0af358f-d97f-5c63-9e85-13fadec7a72f'
LAST_READ = '2db72b14-8ced-5e72-be2c-5144bf4bebf1'
LAST_VERIFY = 'e69cffde-c60c-5dce-a988-78b0e638a591'
ORIGINALS = [
    {'pageNumber': 9, 'sha256': 'b8c0485cbffcab332ff122ed61fd44f797efdd172cb19506ea91b7e7e18df2f7'},
    {'pageNumber': 17, 'sha256': 'ef1d43fc1daa74dd907ee7127e156c48b8d8bfe2e7f0a999943d0c8d8a7a1447'},
]
OLD = {'policy': inventory.POLICY, 'sourceDocumentId': VERSION,
       'sector': {'id': SECTOR, 'name': 'Boulder Caos'}, 'rocks': [], 'readings': [],
       'pages': [{'pageNumber': 9, 'image': True, 'textLength': 134},
                 {'pageNumber': 17, 'image': True, 'textLength': 265}]}
CURRENT = {**OLD, 'originalImages': ORIGINALS}


class Result:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.row


class FakeDb:
    def __init__(self):
        self.audit = None
        self.existing_unit = False
        self.calls = []

    def execute(self, sql, args=()):
        self.calls.append(sql)
        if 'FROM versions v JOIN sources s' in sql:
            return Result({'id': VERSION, 'source_id': SOURCE, 'sha256': 'a' * 64, 'structure': {'nodes': {}}})
        if 'SELECT paused FROM settings' in sql:
            return Result({'paused': False})
        if 'SELECT details FROM audit' in sql:
            return Result({'details': self.audit} if self.audit else None)
        if 'FROM units WHERE id=ANY' in sql:
            return Result(history())
        if 'SELECT 1 FROM units WHERE id=' in sql:
            return Result({'?column?': 1} if self.existing_unit else None)
        raise AssertionError(sql)


def history():
    rows = []
    for number in range(inventory.MAX_ROUNDS):
        reader = LAST_READ if number == 7 else str(uuid.uuid5(uuid.NAMESPACE_URL, f'peninha-read-{number}'))
        verifier = LAST_VERIFY if number == 7 else str(uuid.uuid5(uuid.NAMESPACE_URL, f'peninha-verify-{number}'))
        rows.append({'id': reader, 'kind': inventory.READ,
                     'input': {'round': number, 'inventoryInput': OLD, 'inputSha256': wire_digest(OLD)},
                     'receipt': {'summary': 'reviewed'}})
        rows.append({'id': verifier, 'kind': inventory.VERIFY,
                     'input': {'round': number, 'readUnitId': reader},
                     'receipt': {'verified': False, 'findings': [{'target': 'inventory'}]}})
    return rows


class VisualRearmTest(unittest.TestCase):
    def test_exact_peninha_images_change_only_the_missing_attachment(self):
        self.assertTrue(rearm.changed_originals_only(OLD, CURRENT, [9, 17]))
        self.assertFalse(rearm.changed_originals_only(OLD, CURRENT, [9]))
        self.assertFalse(rearm.changed_originals_only(OLD, {**CURRENT, 'readings': [{'subjectId': 'new'}]}, [9, 17]))
        self.assertFalse(rearm.changed_originals_only(OLD, {**CURRENT, 'originalImages': ORIGINALS[:1]}, [9, 17]))
        self.assertFalse(rearm.changed_originals_only({**OLD, 'originalImages': ORIGINALS}, CURRENT, [9, 17]))
        self.assertFalse(rearm.changed_originals_only(OLD, CURRENT, [9, 9]))

    def test_preview_is_read_only_and_apply_adds_one_new_round_zero(self):
        db = FakeDb()
        req = {'id': REQUIREMENT, 'state': 'blocked', 'reason': 'climb_inventory_unverified',
               'receipt': None, 'work_ids': [u['id'] for u in history()]}
        with patch.object(rearm, 'source_rebuild_held', return_value=False), \
             patch.object(inventory, 'adopted', return_value=None), \
             patch.object(inventory, 'inputs', return_value=CURRENT), \
             patch.object(rearm.requirements, 'lookup', return_value=req), \
             patch.object(rearm.requirements, 'require', return_value=req) as attach, \
             patch.object(rearm.requirements, 'finish') as finish, \
             patch.object(rearm, 'add_unit', side_effect=lambda _db, ver, kind, key, data:
                          rearm.stable_id(ver, kind, key)) as create, \
             patch.object(rearm, 'audit') as audit:
            preview = rearm.plan(db, SOURCE, VERSION, SECTOR, [9, 17], 'operator', 'peninha-pages-9-17')
            self.assertFalse(preview['applied'])
            self.assertEqual(preview['lastVerifyUnitId'], LAST_VERIFY)
            self.assertEqual(preview['originalImages'], ORIGINALS)
            create.assert_not_called()
            finish.assert_not_called()
            audit.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'preview_changed'):
                rearm.plan(db, SOURCE, VERSION, SECTOR, [9, 17], 'operator', 'peninha-pages-9-17',
                           apply=True, expected='wrong')
            with patch.object(inventory, 'inputs', return_value={**OLD, 'originalImages': [
                    ORIGINALS[0], {**ORIGINALS[1], 'sha256': 'f' * 64}]}):
                with self.assertRaisesRegex(ValueError, 'preview_changed'):
                    rearm.plan(db, SOURCE, VERSION, SECTOR, [9, 17], 'operator', 'peninha-pages-9-17',
                               apply=True, expected=preview['planHash'])
            create.assert_not_called()
            result = rearm.plan(db, SOURCE, VERSION, SECTOR, [9, 17], 'operator', 'peninha-pages-9-17',
                                apply=True, expected=preview['planHash'])
            self.assertTrue(result['applied'])
            self.assertEqual(create.call_count, 1)
            self.assertNotIn(result['readUnitId'], req['work_ids'])
            self.assertTrue(all('UPDATE units' not in sql for sql in db.calls))
            self.assertEqual(create.call_args.args[4]['round'], 0)
            self.assertEqual(create.call_args.args[4]['inventoryInput'], CURRENT)
            self.assertEqual(attach.call_count, 1)
            self.assertEqual(attach.call_args.kwargs['work_ids'], [result['readUnitId']])
            finish.assert_called_once_with(db, REQUIREMENT, 'pending', reason=rearm.REASON)
            audit.assert_called_once()
            db.audit = audit.call_args.args[4]
            req['state'] = 'pending'
            repeated = rearm.plan(db, SOURCE, VERSION, SECTOR, [9, 17], 'operator', 'peninha-pages-9-17',
                                  apply=True, expected=preview['planHash'])
            self.assertTrue(repeated['alreadyApplied'])
            self.assertEqual(create.call_count, 1)

    def test_changed_source_or_existing_input_refuses_another_paid_read(self):
        db = FakeDb()
        req = {'id': REQUIREMENT, 'state': 'blocked', 'reason': 'climb_inventory_unverified',
               'receipt': None, 'work_ids': [u['id'] for u in history()]}
        with patch.object(rearm, 'source_rebuild_held', return_value=False), \
             patch.object(inventory, 'adopted', return_value=None), \
             patch.object(rearm.requirements, 'lookup', return_value=req), \
             patch.object(inventory, 'inputs', return_value={**CURRENT, 'readings': [{'subjectId': 'new'}]}):
            with self.assertRaisesRegex(ValueError, 'no_qualifying_evidence_change'):
                rearm.plan(db, SOURCE, VERSION, SECTOR, [9, 17], 'operator', 'changed-source')
        with patch.object(rearm, 'source_rebuild_held', return_value=False), \
             patch.object(inventory, 'adopted', return_value=None), \
             patch.object(rearm.requirements, 'lookup', return_value=req), \
             patch.object(inventory, 'inputs', return_value=CURRENT):
            db.existing_unit = True
            with self.assertRaisesRegex(ValueError, 'input_already_read'):
                rearm.plan(db, SOURCE, VERSION, SECTOR, [9, 17], 'operator', 'already-spent')


if __name__ == '__main__':
    unittest.main()
