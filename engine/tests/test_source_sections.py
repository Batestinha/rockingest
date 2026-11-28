"""Each Sources tab is its own workspace: the server sorts sources into sections as the web queue does (2026-11-12)."""
import unittest

from rockingest_engine.views import SECTIONS, _families, queue_section


def progress(complete, ready=0, waiting=0, reviewed=0):
    return {'automatedComplete': complete, 'facts': {'ready': ready, 'awaitingVerification': waiting, 'reviewed': reviewed}}


class SourceSectionTests(unittest.TestCase):
    def test_the_web_queue_rule(self):
        self.assertEqual(queue_section(progress(False, ready=3)), 'processing')
        self.assertEqual(queue_section(progress(True, ready=3)), 'ready_for_review')
        self.assertEqual(queue_section(progress(True, waiting=1, reviewed=5)), 'ready_for_review')
        self.assertEqual(queue_section(progress(True, reviewed=5)), 'reviewed')
        # Finished with nothing decided yet is still for review, never "all decided".
        self.assertEqual(queue_section(progress(True)), 'ready_for_review')

    def test_linked_files_stay_with_their_source_in_its_earliest_section(self):
        items = [{'sourceId': 'web', 'parentSourceId': None, 'progress': progress(True, reviewed=4)},
                 {'sourceId': 'pdf', 'parentSourceId': 'web', 'progress': progress(False)},
                 {'sourceId': 'book', 'parentSourceId': None, 'progress': progress(True, reviewed=2)}]
        families = {rows[0]['sourceId']: (SECTIONS[index], [row['sourceId'] for row in rows]) for index, rows in _families(items)}
        self.assertEqual(families, {'web': ('processing', ['web', 'pdf']), 'book': ('reviewed', ['book'])})

    def test_nested_and_orphaned_rows_remain_visible_once(self):
        items = [{'sourceId': i, 'parentSourceId': parent, 'progress': progress(i != 'leaf', reviewed=1)}
                 for i, parent in [('leaf','guide'),('guide','site'),('site',None),('orphan','absent'),('broken','broken')]]
        families = [(SECTIONS[index], [r['sourceId'] for r in rows]) for index,rows in _families(items)]
        self.assertEqual(families,[('processing',['site','guide','leaf']),('reviewed',['orphan']),('reviewed',['broken'])])


if __name__ == '__main__':
    unittest.main()
