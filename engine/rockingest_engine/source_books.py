"""Sources that are excerpts of one book (one edition): declared by a person, never inferred.

Serra de Sintra (user, 2026-11-20): the guide was uploaded as thirteen excerpts. An excerpt's pages say "from park P1"
while P1 and P2 are printed only in another excerpt's area page ("10. TAPADA PARKING ACCESS"), so 72 climbs of
"3. Purgatório & Encosta…" waited for a parking their own book prints. Two excerpts sharing an area name and parking
labels are not proof of one book: an earlier edition ("2. Gigante") prints its own, possibly different, parkings. So a
book is what a person declares it to be ("the only one that comes from an earlier edition is the gigante pdf"), and
Rockingest uses a parking printed in another excerpt only within a declared book (sector_access.book_parkings).

The declaration is one audited statement on its own indexed resource; the latest one standing for a source decides.
"""
import json
import uuid

DECLARED = 'sources.same_book'
RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + DECLARED))
POLICY = 'declared-book-v1'


def books(db):
    """[{'bookId', 'sourceIds', 'by', 'requestId'}]: each declared book, by its latest declaration. A source declared
    again in a later book belongs to that one only."""
    rows = db.execute('SELECT details,created_at FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at,id',
                      (RESOURCE, DECLARED)).fetchall()
    found, member = {}, {}
    for row in rows:
        details = row['details'] or {}
        book = details.get('bookId')
        if not book:
            continue
        for source in details.get('sourceIds') or []:
            previous = member.get(source)
            if previous and previous != book:
                found[previous]['sourceIds'].discard(source)
            member[source] = book
        found[book] = {'bookId': book, 'sourceIds': set(details.get('sourceIds') or ()), 'by': details.get('by'),
                       'requestId': details.get('requestId')}
    return [{**b, 'sourceIds': sorted(b['sourceIds'])} for b in found.values() if len(b['sourceIds']) > 1]


def siblings(db, source_id):
    """The other sources declared to be the same book as this one (never itself)."""
    source_id = str(source_id)
    for book in books(db):
        if source_id in book['sourceIds']:
            return [s for s in book['sourceIds'] if s != source_id]
    return []


def resolve(db, prefixes):
    """Full ids of current sources for id prefixes (at least 8 characters each); an unknown or ambiguous one refuses."""
    found = []
    for prefix in prefixes:
        prefix = prefix.strip().lower()
        if len(prefix) < 8:
            raise ValueError(f'source_book_prefix_too_short:{prefix}')
        rows = db.execute("SELECT id::text id FROM sources WHERE retired_at IS NULL AND starts_with(id::text,%s)", (prefix,)).fetchall()
        if len(rows) != 1:
            raise ValueError(f'source_book_prefix_{"unknown" if not rows else "ambiguous"}:{prefix}')
        found.append(rows[0]['id'])
    return sorted(set(found))


def declare(db, book_id, prefixes, by, request_id, *, apply=False):
    """Declare these sources one book: a preview unless apply. Refused for fewer than two sources or without who asked."""
    from .db import audit
    if not book_id or not by or not request_id:
        raise ValueError('source_book_declaration_incomplete')
    sources = resolve(db, prefixes)
    if len(sources) < 2:
        raise ValueError('source_book_needs_two_sources')
    names = {row['id']: row['display_name'] for row in db.execute(
        'SELECT id::text id,display_name FROM sources WHERE id=ANY(%s::uuid[])', (sources,)).fetchall()}
    preview = {'bookId': book_id, 'sources': [{'id': s, 'name': names.get(s)} for s in sources], 'by': by,
               'requestId': request_id, 'applied': apply}
    if apply:
        audit(db, None, DECLARED, RESOURCE, {'bookId': book_id, 'sourceIds': sources, 'by': by, 'requestId': request_id,
                                             'policy': POLICY})
    return preview


def main(argv=None):
    import argparse
    from .db import connect
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--book', help='a stable name for the book, e.g. serra-de-sintra-bouldering')
    parser.add_argument('--source', action='append', default=[], help='a source id or its first 8+ characters; repeat')
    parser.add_argument('--by')
    parser.add_argument('--request')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    with connect() as db:
        if args.source:
            print(json.dumps(declare(db, args.book, args.source, args.by, args.request, apply=args.apply), indent=2,
                             ensure_ascii=False, default=str))
        else:
            print(json.dumps(books(db), indent=2, ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
