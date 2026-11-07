"""Project source hierarchy without turning page order into authority.

RockExplorer resolves a broad ancestor reference as context when the same
retained source also states a more specific parent. Keep this producer index
consistent for identity retrieval; it is not another canonical catalogue.
"""


def resolve(rows):
    edges = {}
    for row in rows:
        if row['parent_key']:
            edges.setdefault(row['subject_key'], set()).add(row['parent_key'])

    def reaches(start, target):
        pending, seen = [start], set()
        while pending:
            at = pending.pop()
            if at == target:
                return True
            if at not in seen:
                seen.add(at)
                pending.extend(edges.get(at, ()))
        return False

    result = {}
    for subject, candidates in edges.items():
        winners = [candidate for candidate in candidates if not reaches(candidate, subject) and all(
            other == candidate or reaches(candidate, other) and not reaches(other, candidate)
            for other in candidates)]
        if len(winners) == 1:
            result[subject] = winners[0]
    return result
