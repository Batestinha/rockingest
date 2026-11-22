"""A projected citation keeps its region while the drawing that gave it is only re-opened (sidecar-e7, 2026-11-22: Gigante
115bf674 was corrected 6 times in 5 h, its region dropping on each recheck and returning on re-acceptance)."""
import inspect
import unittest

from rockingest_engine import interpretation_publish as publish

REGION = {'x': 0.266, 'y': 0.171, 'width': 0.158, 'height': 0.038}


def citation(region=None, page='p4', anchor='i1'):
    locator = {'anchorId': anchor, **({'region': region} if region else {})}
    return {'pageId': page, 'pageNumber': 4, 'locator': locator}


class TheRegionSurvivesARecheck(unittest.TestCase):
    def test_a_reopened_drawing_keeps_the_stored_region(self):
        kept = publish.keep_pending_region(citation(REGION), citation(), pending=True)
        self.assertEqual(kept['locator']['region'], REGION)
        self.assertEqual(kept['locator']['anchorId'], 'i1')

    def test_a_rejected_or_removed_drawing_drops_it(self):
        self.assertNotIn('region', publish.keep_pending_region(citation(REGION), citation(), pending=False)['locator'])

    def test_another_page_or_anchor_is_a_changed_reading(self):
        self.assertNotIn('region', publish.keep_pending_region(citation(REGION), citation(page='p5'), pending=True)['locator'])
        self.assertNotIn('region', publish.keep_pending_region(citation(REGION), citation(anchor='i2'), pending=True)['locator'])

    def test_a_new_region_or_a_first_projection_is_taken_as_it_is(self):
        moved = {**REGION, 'x': 0.3}
        self.assertEqual(publish.keep_pending_region(citation(REGION), citation(moved), pending=True)['locator']['region'], moved)
        self.assertEqual(publish.keep_pending_region(None, citation(), pending=True), citation())

    def test_the_projection_compares_with_the_kept_region(self):
        source = inspect.getsource(publish)
        guard = source.index("'citation':keep_pending_region(previous['citation'] if previous else None,item['citation'],pending)")
        self.assertLess(guard, source.index("UPDATE entities SET kind=%s,name=%s,source_label=%s"))
        self.assertIn("checks.get('feature:'+f['id'])!='rejected'", source)


if __name__ == '__main__':
    unittest.main()
