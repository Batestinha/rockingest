"""The positions pass reads a fact's decisions through decisions' fact index, never a scan of all decisions (train 18).

2026-11-21: every per-version read of the positions pass (unplaced_subjects, pending_system_facts, deliver's stand-in and
newest decider) hash-joined a version's facts to all ~268k decisions, one seq scan of ~211 MB from disk per call; over
~57 versions a pass read ~12 GB, b9's 84-100 decisions scans/min bursts (trapped at 23:54 and 23:56: +57 in 0.5 s).
Live parity (read-only, 2026-11-22): new SQL 464 queries over 116 versions, 0 seq scans; old vs new identical 16/16."""
import inspect
import unittest

from rockingest_engine import place_positions as pp


class Probes(unittest.TestCase):
    def test_the_approval_probe_keeps_the_per_fact_index_read(self):
        sql = pp.approved_here('other')
        self.assertIn("d.fact_id=other.id AND d.decision='approved' OFFSET 0", sql)
        self.assertTrue(sql.startswith('EXISTS('))

    def test_no_positions_read_joins_a_versions_facts_to_all_decisions(self):
        for fn in (pp.unplaced_subjects, pp.pending_system_facts, pp.deliver):
            source = inspect.getsource(fn)
            self.assertNotIn('JOIN decisions d ON d.fact_id=f.id', source, fn.__name__)
            self.assertNotIn('FROM decisions d JOIN facts f', source, fn.__name__)
            self.assertNotIn('JOIN decisions d ON d.fact_id=other.id', source, fn.__name__)

    def test_the_deciders_are_read_per_fact(self):
        source = inspect.getsource(pp.deliver)
        self.assertEqual(source.count('CROSS JOIN LATERAL (SELECT d.actor_id,d.created_at'), 2)
        self.assertEqual(source.count('OFFSET 0) d'), 2)


if __name__ == '__main__':
    unittest.main()
