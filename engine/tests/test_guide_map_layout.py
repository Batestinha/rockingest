import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from rockingest_engine import guide_map_layout as layout


class OriginalMapLayoutTests(unittest.TestCase):
    def page(self, offset=0, points=(130, 400, 730)):
        image = Image.new('RGB', (600, 900), 'white')
        draw = ImageDraw.Draw(image)
        for y in points:
            draw.line((0, y+offset, 600, y+offset), fill='black', width=3)
        self.addCleanup(image.close)
        return image

    def test_persistent_scan_frames_are_removed_but_crossing_map_ink_is_retained(self):
        original = self.page()
        self.assertEqual(layout.frame_box(original), (0, 0, 600, 900))
        framed = Image.new('RGB', (608, 908), (90, 90, 90))
        self.addCleanup(framed.close)
        framed.paste(original, (4, 4))
        self.assertEqual(layout.frame_box(framed), (4, 4, 604, 904))

    def test_three_distributed_crossings_correct_a_small_scan_offset(self):
        offset, evidence = layout.translation(self.page(), self.page(14))
        self.assertAlmostEqual(offset, -14, delta=1)
        self.assertEqual(evidence['status'], 'translated')
        self.assertGreaterEqual(evidence['matchedStrokes'], 3)
        self.assertLess(evidence['afterRmsPixels'], 2)

    def test_one_road_with_parallel_edges_is_insufficient_to_move_a_page(self):
        offset, evidence = layout.translation(self.page(points=(130, 150, 170)),
                                               self.page(14, points=(130, 150, 170)))
        self.assertEqual(offset, 0)
        self.assertEqual(evidence['status'], 'insufficient_matching_ink')

    def test_inconsistent_geometry_and_large_offsets_do_not_warp_the_original(self):
        for right in (self.page(points=(145, 390, 750)), self.page(100)):
            offset, evidence = layout.translation(self.page(), right)
            self.assertEqual(offset, 0)
            self.assertNotEqual(evidence['status'], 'translated')

    def test_two_plausible_alignments_are_held_as_ambiguous(self):
        left = [(y, 0) for y in (130, 400, 730)]
        right = [(y, 0) for y in (116, 144, 386, 414, 716, 744)]
        with patch.object(layout, 'crossings', side_effect=[left, right]):
            offset, evidence = layout.translation(self.page(), self.page())
        self.assertEqual(offset, 0)
        self.assertEqual(evidence['status'], 'ambiguous_matching_ink')

    def test_canvas_expands_so_alignment_does_not_clip_footers_or_edges(self):
        left, right = self.page(), self.page(14)
        left.putpixel((1, 898), (255, 0, 0))
        right.putpixel((598, 1), (0, 0, 255))
        full, evidence = layout.assemble([left, right], continuous=True)
        self.addCleanup(full.close)
        self.assertEqual(full.width, 1200)
        self.assertAlmostEqual(full.height, 914, delta=1)
        shift = evidence['verticalOffsets'][1]
        self.assertEqual(full.getpixel((1, 898-shift)), (255, 0, 0))
        self.assertEqual(full.getpixel((1198, 1)), (0, 0, 255))

    def test_facing_pages_with_unproven_continuity_never_get_geographic_alignment(self):
        with patch.object(layout, 'translation', side_effect=AssertionError('unaligned book pair moved')):
            full, evidence = layout.assemble([self.page(), self.page(14)], continuous=False)
        self.addCleanup(full.close)
        self.assertEqual(evidence['verticalOffsets'], [0, 0])
        self.assertEqual(evidence['status'], 'facing_originals')


if __name__ == '__main__':
    unittest.main()
