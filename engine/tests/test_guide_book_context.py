import unittest
from unittest.mock import Mock, patch

import pypdfium2

from rockingest_engine import guide_book_context as book


class GuideBookContextTests(unittest.TestCase):
    def setUp(self):
        book.bookmarks.cache_clear()
        self.addCleanup(book.bookmarks.cache_clear)

    def test_untitled_page_receives_its_section_ancestors_and_next_boundary(self):
        entries = [(0, 'Forest', 2), (1, 'Access', 4), (1, 'Ridge', 6),
                   (1, 'Valley', 14), (1, 'Quarry', 30)]
        self.assertEqual(book.select(entries, [24, 25]), [
            {'level': 0, 'title': 'Forest', 'pdfPage': 2},
            {'level': 1, 'title': 'Valley', 'pdfPage': 14},
            {'level': 1, 'title': 'Quarry', 'pdfPage': 30}])
        self.assertEqual(book.select(entries, [29, 30])[-1]['title'], 'Quarry')

    def test_equal_destinations_and_untargeted_group_headings_are_not_arbitrarily_discarded(self):
        entries = [(0, 'Forest', None), (1, 'Ridge', 4), (1, 'Valley', 4), (1, 'Quarry', 10)]
        self.assertEqual([r['title'] for r in book.select(entries, [7])],
                         ['Forest', 'Ridge', 'Valley', 'Quarry'])

    def native(self, positions=(1, 13, 29)):
        items = []
        for number, position in enumerate(positions):
            item = Mock(level=0 if number == 0 else 1)
            item.get_title.return_value = f'Heading {number}'
            item.get_dest.return_value.get_index.return_value = position
            items.append(item)
        document = Mock()
        document.get_toc.return_value = iter(items)
        wrapped = Mock()
        wrapped.__enter__ = Mock(return_value=document)
        wrapped.__exit__ = Mock(return_value=False)
        document.__len__ = Mock(return_value=36)
        return items, document, wrapped

    def test_pdf_indices_are_converted_once_and_immutable_outline_is_cached(self):
        _, document, wrapped = self.native()
        with patch.object(pypdfium2, 'PdfDocument', return_value=wrapped) as opened, \
                patch.object(pypdfium2.raw, 'FPDFBookmark_GetTitle', return_value=24):
            value = book.context('a'*64, [24, 25])
            again = book.context('a'*64, [8, 9])
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(value['originalSha256'], 'a'*64)
        self.assertEqual([r['pdfPage'] for r in value['bookmarks']], [2, 14, 30])
        self.assertEqual([r['pdfPage'] for r in again['bookmarks']], [2, 14])
        document.get_toc.assert_called_once_with(max_depth=8)

    def test_backwards_or_invalid_destinations_do_not_become_chapter_context(self):
        for positions in ((13, 2), (36,), (-1,)):
            _, _, wrapped = self.native(positions)
            book.bookmarks.cache_clear()
            with patch.object(pypdfium2, 'PdfDocument', return_value=wrapped), \
                    patch.object(pypdfium2.raw, 'FPDFBookmark_GetTitle', return_value=24):
                self.assertIsNone(book.context('a'*64, [24]), positions)

    def test_large_titles_are_rejected_before_allocating_their_text(self):
        items, _, wrapped = self.native()
        with patch.object(pypdfium2, 'PdfDocument', return_value=wrapped), \
                patch.object(pypdfium2.raw, 'FPDFBookmark_GetTitle', return_value=1000000):
            self.assertIsNone(book.context('a'*64, [24]))
        items[0].get_title.assert_not_called()

    def test_outline_size_and_excerpt_size_are_bounded(self):
        _, _, wrapped = self.native((1,) * (book.MAX_BOOKMARKS + 20))
        with patch.object(pypdfium2, 'PdfDocument', return_value=wrapped), \
                patch.object(pypdfium2.raw, 'FPDFBookmark_GetTitle', return_value=24):
            self.assertIsNone(book.context('a'*64, [24]))
        self.assertEqual(book.select([(0, str(n), 1) for n in range(40)], [2]), [])

    def test_missing_or_unbookmarked_original_adds_no_context(self):
        with patch.object(pypdfium2, 'PdfDocument', side_effect=FileNotFoundError):
            self.assertIsNone(book.context('a'*64, [24]))
        self.assertEqual(book.select([], [24]), [])


if __name__ == '__main__':
    unittest.main()
