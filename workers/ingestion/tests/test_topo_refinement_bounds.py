import gc
import unittest
import weakref
from unittest.mock import patch

import numpy as np
from PIL import Image

from climbing_ingest_worker.topo_extraction import detect_topo, uniform_paint_components


class TopoRefinementBoundsTest(unittest.TestCase):
    def source(self):
        return Image.new("RGB", (320, 320), "#a36633")

    def mask(self):
        mask = np.zeros((320, 320), np.uint8)
        mask[50:270, 50:270] = 255
        return mask

    def test_refinement_crops_are_consumed_without_accumulating_dense_arrays(self):
        live = set()
        produced = []

        def refinements(*args, **kwargs):
            for index in range(6):
                selected = np.ones((150, 150), np.uint8)
                live.add(index)
                weakref.finalize(selected, live.remove, index)
                produced.append(index)
                gc.collect()
                # One previous crop may remain in the consuming frame during
                # next(); a page worth of unconsumed crops must never queue.
                self.assertLessEqual(len(live), 2)
                yield 60, 60, 150, 150, 22500, selected

        with patch("climbing_ingest_worker.topo_extraction.photographic_texture", return_value=True), \
                patch("climbing_ingest_worker.topo_extraction._line_masks", return_value=iter([("paint", self.mask())])), \
                patch("climbing_ingest_worker.topo_extraction.uniform_paint_components", side_effect=refinements):
            result = detect_topo(self.source(), asset_sha256="a" * 64, include_broken=False)
        self.assertEqual(produced, list(range(6)))
        self.assertEqual(result["features"], [])

    def test_refinement_page_budget_includes_rejected_crops_across_hues(self):
        produced = []

        def refinements(*args, **kwargs):
            for index in range(126):
                produced.append(index)
                yield 60, 60, 150, 150, 22500, np.ones((150, 150), np.uint8)

        with patch("climbing_ingest_worker.topo_extraction.photographic_texture", return_value=True), \
                patch("climbing_ingest_worker.topo_extraction._line_masks", return_value=iter([("first", self.mask()), ("second", self.mask())])), \
                patch("climbing_ingest_worker.topo_extraction.uniform_paint_components", side_effect=refinements):
            with self.assertRaisesRegex(ValueError, "page feature budget"):
                detect_topo(self.source(), asset_sha256="a" * 64, include_broken=False)
        self.assertEqual(len(produced), 251)

    def test_real_refinement_generator_honors_remaining_page_allowance(self):
        image=Image.new("RGB",(80,80),"#d92d2d")
        crop=np.zeros((80,80),np.uint8)
        crop[10:70,10:13]=255
        for budget in (0,-1,251):
            with self.subTest(budget=budget), self.assertRaisesRegex(ValueError,"page feature budget"):
                list(uniform_paint_components(image,crop,x=0,y=0,min_length=24,component_budget=budget))
        self.assertEqual(len(list(uniform_paint_components(image,crop,x=0,y=0,min_length=24,component_budget=1))),1)


if __name__ == "__main__":
    unittest.main()
