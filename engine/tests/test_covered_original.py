"""One recovery recheck per (root, coverage original) per root revision, re-allowed once a day (19l; ingestion speed /
sidecar-e7, 2026-11-22): Penoita MAR26's 23 sibling climbs each asked a rock recheck of the same original on root
1dd5ecb3, and every review woke them all."""
import datetime
import unittest

from rockingest_engine import climb_recovery

NOW = datetime.datetime(2026, 11, 22, 17, 0, tzinfo=datetime.timezone.utc)
HOURS = lambda h: NOW - datetime.timedelta(hours=h)
PAGE = 'coverage:icbbd35127eb0cf0'


class Db:
    def __init__(self, rechecks, units, revised=None):
        self.rechecks, self.units, self.revised = rechecks, units, revised

    def execute(self, sql, params=None):
        if "'interpretation.revision'" in sql:
            rows = [{'at': self.revised}]
        elif 'FROM audit' in sql:
            rows = self.rechecks
        else:
            rows = [self.units[params[0]]] if params[0] in self.units else []
        return type('R', (), {'fetchone': lambda s: rows[0] if rows else None, 'fetchall': lambda s: rows})()


def recheck(work, at, targets=(PAGE, 'entity:a', 'entity:p16')):
    return {'details': {'workId': work, 'targets': list(targets)}, 'created_at': at}


def covered(db, targets=(PAGE, 'entity:a', 'entity:p18')):
    return climb_recovery.covered_original(db, {'id': 'root'}, list(targets), now=NOW)


class OneRecheckPerOriginal(unittest.TestCase):
    def test_a_sibling_asks_nothing_while_the_originals_recheck_is_open(self):
        self.assertTrue(covered(Db([recheck('w', HOURS(0.1))], {'w': {'open': True, 'completed_at': None}})))

    def test_nor_after_it_completed_at_this_revision(self):
        self.assertTrue(covered(Db([recheck('w', HOURS(1))], {'w': {'open': False, 'completed_at': HOURS(0.5)}},
                                   revised=HOURS(3))))

    def test_a_revision_since_allows_one_more(self):
        self.assertFalse(covered(Db([recheck('w', HOURS(1))], {'w': {'open': False, 'completed_at': HOURS(0.5)}},
                                    revised=HOURS(0.2))))

    def test_once_a_day_the_original_is_asked_again(self):
        self.assertTrue(covered(Db([recheck('w', HOURS(23))], {'w': {'open': False, 'completed_at': HOURS(22)}})))
        self.assertFalse(covered(Db([recheck('w', HOURS(25))], {'w': {'open': False, 'completed_at': HOURS(24.5)}})))

    def test_another_original_or_no_coverage_target_is_not_covered(self):
        db = Db([recheck('w', HOURS(0.1), ('coverage:other', 'entity:a'))], {'w': {'open': True, 'completed_at': None}})
        self.assertFalse(covered(db))
        self.assertFalse(covered(Db([recheck('w', HOURS(0.1))], {'w': {'open': True, 'completed_at': None}}),
                                 targets=('entity:a', 'entity:p18')))


if __name__ == '__main__':
    unittest.main()
