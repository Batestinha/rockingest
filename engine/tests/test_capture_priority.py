"""Optional photo cleanup must not starve a new source or mark yielded work done."""
import unittest
from unittest.mock import patch

from rockingest_engine.db import connect, migrate, uid, add_unit
from rockingest_engine.source_lifecycle import initial_processing_waiting
from rockingest_engine import topo_repair


class CapturePriority(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        migrate()

    def test_primary_work_precedes_refinements_but_waits_do_not_block_them_forever(self):
        source, version = uid(), uid()
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','Synthetic capture priority')", (source, source))
            db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)', (version, source))
            self.assertFalse(initial_processing_waiting(db))
            unit = add_unit(db, version, 'file', 'original', {})
            self.assertTrue(initial_processing_waiting(db))
            db.execute("UPDATE units SET error_code='retry',retry_at=now()+interval '1 hour' WHERE id=%s", (unit,))
            self.assertFalse(initial_processing_waiting(db))
            db.execute("UPDATE units SET retry_at=now()-interval '1 second' WHERE id=%s", (unit,))
            self.assertTrue(initial_processing_waiting(db))
            db.execute("UPDATE units SET receipt='{}' WHERE id=%s", (unit,))
            add_unit(db, version, 'topo_repair', 'page', {})
            add_unit(db, version, 'map_calibration', 'map', {})
            self.assertFalse(initial_processing_waiting(db))
            add_unit(db, version, 'understand', 'page', {})
            self.assertTrue(initial_processing_waiting(db))
            db.execute('UPDATE sources SET retired_at=now() WHERE id=%s', (source,))
            self.assertFalse(initial_processing_waiting(db))
            db.execute('UPDATE sources SET retired_at=NULL WHERE id=%s', (source,))
            db.execute('UPDATE versions SET complete_at=now() WHERE id=%s', (version,))
            self.assertFalse(initial_processing_waiting(db))
            db.rollback()

    def test_yielding_leaves_the_photo_pending_without_failure_or_success_receipt(self):
        with patch.dict('os.environ', {'TOPO_REPAIR_MODEL': '/synthetic/model'}), \
             patch.object(topo_repair.os, 'getloadavg', return_value=(0, 0, 0)), \
             patch.object(topo_repair, 'next_page', return_value={'version_id': uid(), 'number': 1}), \
             patch.object(topo_repair, 'plan', side_effect=topo_repair.RepairYielded), \
             patch.object(topo_repair, 'queue') as queue, \
             patch.object(topo_repair, 'connect') as connect_mock:
            topo_repair.work()
            queue.assert_not_called()
            connect_mock.assert_not_called()

    def test_a_new_source_yields_before_the_next_model_window(self):
        with patch('rockingest_engine.source_lifecycle.initial_processing_waiting', return_value=True), \
             patch.object(topo_repair, 'connect') as connect_mock:
            db = connect_mock.return_value.__enter__.return_value
            db.execute.return_value.fetchone.return_value = {'paused': False}
            with self.assertRaises(topo_repair.RepairYielded):
                topo_repair.repair_checkpoint()

    def test_low_priority_repair_does_not_wait_for_new_sources(self):
        # The host runs repair at a low CPU weight instead (user rule 2026-11-09); a pause still stops it.
        with patch.object(topo_repair, 'YIELD_TO_NEW_SOURCES', False), \
             patch('rockingest_engine.source_lifecycle.initial_processing_waiting', return_value=True), \
             patch.object(topo_repair, 'connect') as connect_mock:
            db = connect_mock.return_value.__enter__.return_value
            db.execute.return_value.fetchone.return_value = {'paused': False}
            topo_repair.repair_checkpoint()
            db.execute.return_value.fetchone.return_value = {'paused': True}
            with self.assertRaises(topo_repair.RepairYielded):
                topo_repair.repair_checkpoint()
