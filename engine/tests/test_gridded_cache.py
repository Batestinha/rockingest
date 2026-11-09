import os
import tempfile
import unittest
from unittest.mock import patch

from rockingest_engine import place_positions


class GriddedPages(unittest.TestCase):
    """A page's gridded copy is rendered once per process and reused while its blob exists."""
    def setUp(self):
        place_positions._GRIDDED.clear()

    def test_the_same_page_is_rendered_once(self):
        with tempfile.NamedTemporaryFile() as stored, \
                patch.object(place_positions, '_render_gridded', return_value='grid-sha') as render, \
                patch.object(place_positions.blobs, 'path', return_value=stored.name):
            self.assertEqual(place_positions.gridded('page-sha'), 'grid-sha')
            self.assertEqual(place_positions.gridded('page-sha'), 'grid-sha')
            self.assertEqual(render.call_count, 1)

    def test_a_missing_copy_is_rendered_again(self):
        with patch.object(place_positions, '_render_gridded', return_value='grid-sha') as render, \
                patch.object(place_positions.blobs, 'path', return_value=os.path.join(tempfile.gettempdir(), 'absent-grid-blob')):
            place_positions.gridded('page-sha')
            place_positions.gridded('page-sha')
            self.assertEqual(render.call_count, 2)


if __name__ == '__main__':
    unittest.main()
