"""Project source hierarchy without turning page order into authority.

RockExplorer resolves a broad ancestor reference as context when the same
retained source also states a more specific parent. Keep this producer index
consistent for identity retrieval; it is not another canonical catalogue.
"""
import re
import unicodedata

HEADING_SPLIT = re.compile(r'\s*[&,;]\s*|\s+\be\b\s+|\s+\band\b\s+', re.I)


def same_name(text):
    plain = unicodedata.normalize('NFD', text or '')
    return ''.join(char for char in plain if char.isalnum()).lower()


def heading_parts(names):
    """Headings that only join other sectors' names, each with the sectors it names.

    A guide prints "ÉDEN, CANAL & ARCA" over the pages of three sectors. Such a heading is
    not a fourth sector but stands over the three, so a reading that files a rock under the
    heading and another that files it under Arca do not disagree: Arca is the closer one.
    ``names`` maps a sector key to its printed name.
    """
    by_name = {}
    for key, name in names.items():
        by_name.setdefault(same_name(name), set()).add(key)
    parts = {}
    for key, name in names.items():
        pieces = [piece for piece in HEADING_SPLIT.split(name or '') if piece]
        if len(pieces) < 2:
            continue
        found = [by_name.get(same_name(piece), set()) - {key} for piece in pieces]
        if all(found):
            parts[key] = set().union(*found)
    return parts


def resolve(rows, headings=None):
    """The one parent each subject's claims support. ``headings`` maps a heading key to the
    sector keys it stands over, which then count as more specific than the heading."""
    edges = {}
    for row in rows:
        if row['parent_key']:
            edges.setdefault(row['subject_key'], set()).add(row['parent_key'])
    above = {}
    for heading, parts in (headings or {}).items():
        for part in parts:
            above.setdefault(part, set()).add(heading)

    def reaches(start, target):
        pending, seen = [start], set()
        while pending:
            at = pending.pop()
            if at == target:
                return True
            if at not in seen:
                seen.add(at)
                pending.extend(edges.get(at, ()))
                pending.extend(above.get(at, ()))
        return False

    result = {}
    for subject, candidates in edges.items():
        winners = [candidate for candidate in candidates if not reaches(candidate, subject) and all(
            other == candidate or reaches(candidate, other) and not reaches(other, candidate)
            for other in candidates)]
        if len(winners) == 1:
            result[subject] = winners[0]
    return result
