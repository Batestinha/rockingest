"""Schema-71 transaction and race checks on an isolated PostgreSQL database."""
import concurrent.futures
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import climb_inventory as inventory
from rockingest_engine import climb_inventory_visual_rearm as rearm
from rockingest_engine.db import connect, stable_id, uid
from rockingest_engine.fact_revisions import wire_digest


ORIGINALS = [{'pageNumber': 9, 'sha256': 'b8c0485cbffcab332ff122ed61fd44f797efdd172cb19506ea91b7e7e18df2f7'},
             {'pageNumber': 17, 'sha256': 'ef1d43fc1daa74dd907ee7127e156c48b8d8bfe2e7f0a999943d0c8d8a7a1447'}]


class VisualRearmPostgresTest(unittest.TestCase):
    def test_schema_71_preview_race_history_and_stale_image(self):
        source, version, sector, subject, work = (uid() for _ in range(5))
        outline_read, outline_verify = uid(), uid()
        old = {'policy': inventory.POLICY, 'sourceDocumentId': version,
               'sector': {'id': sector, 'name': 'Synthetic Boulder Caos'}, 'rocks': [], 'readings': [],
               'pages': [{'pageNumber': 9, 'image': True, 'textLength': 134},
                         {'pageNumber': 17, 'image': True, 'textLength': 265}]}
        old_sha = wire_digest(old)
        req_input = {'policy': inventory.POLICY, 'sourceDocumentId': version, 'sectorSubjectId': sector}
        requirement_id, req_sha = rearm.requirements.identity(
            version, inventory.resource(version, sector), inventory.REQUIREMENT, req_input)
        units = []
        with connect() as db:
            db.execute("INSERT INTO settings(id,configuration) VALUES(1,'{}') ON CONFLICT DO NOTHING")
            db.execute('''INSERT INTO sources(id,identity,kind,display_name,climb_workflow,
                structure_policy,climb_inventory_policy) VALUES(%s,%s,'file','Synthetic Peninha',
                'requirements-v1',%s,%s)''',
                (source, 'test-inventory-rearm:' + source, rearm.outline.POLICY, inventory.POLICY))
            db.execute('''INSERT INTO versions(id,source_id,number,sha256,capture_closed)
                VALUES(%s,%s,1,%s,true)''', (version, source, 'a' * 64))
            for identifier, kind in [(outline_read, 'climb_outline_read'), (outline_verify, 'climb_outline_verify')]:
                db.execute('''INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at)
                    VALUES(%s,%s,%s,%s,'{}','{}',now())''', (identifier, version, kind, identifier))
            structure = {'nodes': {sector: {'kind': 'SECTOR', 'name': 'Synthetic Boulder Caos'}}}
            db.execute('''INSERT INTO guide_outlines(version_id,policy,input_sha256,read_unit_id,
                verify_unit_id,outline,outline_sha256,structure) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)''',
                (version, rearm.outline.POLICY, 'b' * 64, outline_read, outline_verify,
                 Jsonb({'nodes': []}), 'b' * 64, Jsonb(structure)))
            for original in ORIGINALS:
                page_id, page_unit = uid(), uid()
                db.execute('''INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at)
                    VALUES(%s,%s,'page',%s,'{}','{}',now())''', (page_unit, version, page_unit))
                db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob)
                    VALUES(%s,%s,%s,%s,'Synthetic page','short OCR',%s,%s,%s)''',
                    (page_id, version, page_unit, original['pageNumber'], 'c' * 64,
                     'd' * 64, original['sha256']))
            for number in range(inventory.MAX_ROUNDS):
                read_id, verify_id = uid(), uid()
                units.extend([read_id, verify_id])
                db.execute('''INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at)
                    VALUES(%s,%s,%s,%s,%s,%s,now())''',
                    (read_id, version, inventory.READ, sector + ':' + old_sha + ':' + str(number),
                     Jsonb({'policy': inventory.POLICY, 'sectorSubjectId': sector, 'round': number,
                            'inventoryInput': old, 'inputSha256': old_sha}), Jsonb({'summary': 'reviewed'})))
                db.execute('''INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at)
                    VALUES(%s,%s,%s,%s,%s,%s,now())''',
                    (verify_id, version, inventory.VERIFY, read_id,
                     Jsonb({'policy': inventory.POLICY, 'sectorSubjectId': sector, 'round': number,
                            'readUnitId': read_id, 'inventoryInput': old, 'inputSha256': old_sha}),
                     Jsonb({'verified': False, 'findings': [{'target': 'inventory'}]})))
            db.execute('''INSERT INTO climb_requirements(id,version_id,resource_key,kind,input_sha256,
                input,state,work_ids,reason) VALUES(%s,%s,%s,%s,%s,%s,'blocked',%s,'climb_inventory_unverified')''',
                (requirement_id, version, inventory.resource(version, sector), inventory.REQUIREMENT,
                 req_sha, Jsonb(req_input), units))
            db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,climb_id,state,
                generation,queued_generation,completed_generation,blocker)
                VALUES(%s,%s,%s,%s,%s,'blocked',1,1,1,%s)''',
                (work, source, version, subject, uid(), Jsonb(['climb_inventory_unverified'])))
            db.execute('''INSERT INTO climb_dependencies(work_id,generation,requirement_id)
                VALUES(%s,1,%s)''', (work, requirement_id))
            db.execute('''INSERT INTO audit(action,resource_id,details)
                VALUES('climb_inventory.rejected',%s,%s)''',
                (units[-1], Jsonb({'round': 7, 'reason': 'originals unavailable'})))

        def current(db, _version, _structure, _sector):
            rows = db.execute('''SELECT number,image_blob FROM pages WHERE version_id=%s
                AND number IN (9,17) ORDER BY number''', (version,)).fetchall()
            return {**old, 'originalImages': [{'pageNumber': r['number'], 'sha256': r['image_blob']} for r in rows]}

        def call(*, apply=False, expected=None, request='reviewed-originals'):
            with connect() as db:
                return rearm.plan(db, source, version, sector, [9, 17], 'operator', request,
                                  apply=apply, expected=expected)

        with patch.object(inventory, 'inputs', side_effect=current):
            preview = call()
            self.assertFalse(preview['applied'])
            self.assertEqual(preview['fromInputSha256'], old_sha)
            self.assertEqual(preview['originalImages'], ORIGINALS)
            new_key = sector + ':' + preview['toInputSha256'] + ':0'
            already_created = stable_id(version, inventory.READ, new_key)
            with connect() as db:
                db.execute('''INSERT INTO units(id,version_id,kind,input_key,input)
                    VALUES(%s,%s,%s,%s,%s)''',
                    (already_created, version, inventory.READ, new_key,
                     Jsonb({'policy': inventory.POLICY, 'round': 0,
                            'sectorSubjectId': sector, 'inventoryInput': current(db, None, None, None),
                            'inputSha256': preview['toInputSha256']})))
            with self.assertRaisesRegex(ValueError, 'input_already_read'):
                call(apply=True, expected=preview['planHash'])
            with connect() as db:
                db.execute('DELETE FROM units WHERE id=%s', (already_created,))
                db.execute("UPDATE climb_requirements SET state='pending' WHERE id=%s", (requirement_id,))
            with self.assertRaisesRegex(ValueError, 'requires_spent_inventory'):
                call(apply=True, expected=preview['planHash'])
            with connect() as db:
                db.execute("UPDATE climb_requirements SET state='blocked' WHERE id=%s", (requirement_id,))
            with connect() as db:
                db.execute('''UPDATE pages SET image_blob=%s WHERE version_id=%s AND number=17''',
                           ('f' * 64, version))
            with self.assertRaisesRegex(ValueError, 'preview_changed'):
                call(apply=True, expected=preview['planHash'])
            with connect() as db:
                db.execute('''UPDATE pages SET image_blob=%s WHERE version_id=%s AND number=17''',
                           (ORIGINALS[1]['sha256'], version))
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(call, apply=True, expected=preview['planHash']) for _ in range(2)]
                results = [f.result(timeout=10) for f in futures]
            self.assertEqual(sum(r['applied'] for r in results), 1)
            self.assertEqual(sum(bool(r.get('alreadyApplied')) for r in results), 1)
            with self.assertRaisesRegex(ValueError, 'requires_spent_inventory'):
                call(request='another-request')

        with connect() as db:
            unit_rows = db.execute('''SELECT id,input,receipt FROM units WHERE id=ANY(%s::uuid[])''', (units,)).fetchall()
            self.assertEqual(len(unit_rows), 16)
            self.assertTrue(all(u['receipt'] is not None and u['input']['round'] < 8 for u in unit_rows))
            new = db.execute('''SELECT id,input,receipt,workflow_id FROM units WHERE id=%s''',
                             (results[0]['readUnitId'],)).fetchone()
            self.assertEqual(new['input']['round'], 0)
            self.assertIsNone(new['receipt'])
            self.assertIsNone(new['workflow_id'])
            self.assertEqual(new['input']['inventoryInput']['originalImages'], ORIGINALS)
            req = db.execute('SELECT state,reason,work_ids FROM climb_requirements WHERE id=%s',
                             (requirement_id,)).fetchone()
            self.assertEqual((req['state'], req['reason']), ('pending', rearm.REASON))
            self.assertEqual(len(req['work_ids']), 17)
            self.assertTrue(all(str(u) in [str(w) for w in req['work_ids']] for u in units))
            active = db.execute('SELECT generation,blocker FROM climb_work WHERE id=%s', (work,)).fetchone()
            self.assertEqual(active['generation'], 2)
            self.assertEqual(active['blocker'], ['climb_inventory_unverified'])
            history = db.execute('''SELECT action,count(*) n FROM audit WHERE resource_id=ANY(%s::uuid[])
                AND action IN ('climb_inventory.rejected',%s) GROUP BY action''',
                ([units[-1], requirement_id], rearm.ACTION)).fetchall()
            self.assertEqual({r['action']: r['n'] for r in history},
                             {'climb_inventory.rejected': 1, rearm.ACTION: 1})


if __name__ == '__main__':
    unittest.main()
