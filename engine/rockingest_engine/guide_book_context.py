"""Bounded original-PDF bookmark evidence for untitled guide maps.

Bookmarks are context for the reader, never an owner assignment. Cache only
immutable originals; do not re-open every PDF on each source-planning pass.
"""
from functools import lru_cache
from itertools import islice

from . import blobs

MAX_BOOKMARKS = 512
MAX_TITLE_BYTES = 1026


@lru_cache(maxsize=64)
def bookmarks(original):
    import pypdfium2 as pdfium
    try:
        with pdfium.PdfDocument(str(blobs.path(original))) as document:
            result = []
            for item in islice(document.get_toc(max_depth=8), MAX_BOOKMARKS + 1):
                # Bound the native allocation before decoding an untrusted title.
                if len(result) == MAX_BOOKMARKS or pdfium.raw.FPDFBookmark_GetTitle(item, None, 0) > MAX_TITLE_BYTES:
                    return ()
                destination = item.get_dest()
                index = destination.get_index() if destination else None
                if index is not None and not 0 <= index < len(document):
                    return ()
                result.append((item.level, item.get_title(), index + 1 if index is not None else None))
            positions = [page for _, _, page in result if page is not None]
            # A navigational index can jump backwards. It is not a chapter order.
            return tuple(result) if positions == sorted(positions) else ()
    except (OSError, ValueError, pdfium.PdfiumError):
        return ()  # Optional context must not block retained evidence or capture.


def select(entries, pages):
    """Nearest preceding headings, their ancestors and the following boundary.

Keep equal-destination headings together instead of choosing an arbitrary owner.
Destinations remain PDF indices, distinct from the printed labels read in pixels.
"""
    ancestors, stack = [], []
    for index, (level, _, _) in enumerate(entries):
        while stack and entries[stack[-1]][0] >= level:
            stack.pop()
        ancestors.append(tuple(stack))
        stack.append(index)
    chosen = set()
    for page in pages:
        before = [i for i, (_, _, start) in enumerate(entries) if start is not None and start <= page]
        after = [i for i, (_, _, start) in enumerate(entries) if start is not None and start > page]
        starts = {entries[before[-1]][2]} if before else set()
        if after:
            starts.add(entries[after[0]][2])
        for index, (_, _, start) in enumerate(entries):
            if start is not None and start in starts:
                chosen.update((*ancestors[index], index))
    if len(chosen) > 32:
        return []
    return [{'level': entries[i][0], 'title': entries[i][1], 'pdfPage': entries[i][2]}
            for i in sorted(chosen)]


def context(original, pages):
    selected = select(bookmarks(original), pages)
    return {'source': 'original_pdf_bookmarks', 'originalSha256': original,
            'pageNumbering': 'one-based PDF indices, not printed page labels',
            'bookmarks': selected} if selected else None
