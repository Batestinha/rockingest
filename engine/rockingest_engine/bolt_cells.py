"""A guide's bolt-condition and rebolted cells read as protection, gear or hazard are held from every climb.

Cabo da Roca, 2026-11-20: its catalogue prints "Style: Traditional | … | Bolt Conditions: Good | Rebolted: No (316L)",
and ~1,086 such cells were current protection facts; 46 delivered climbs carried "Good", "Yes", "No (316L)", "A4 bolts
A2 Hangers" … as roped.gearNotes since 11-19. Publication files new readings right (interpretation_publish.
catalogue_cell), but a fact that carries any decision is never superseded by a re-projection, and these were
approved (people on 11-13, automatic publication on 11-15), so the train-13 re-filing pass changed nothing.

Each current protection/gear/hazard fact whose own page prints it as a bolt cell is marked held (HELD, audited, one row
per fact); climb_assembly.approved_rows leaves marked facts out, so no climb delivers them and delivered climbs go out
again without them (their records change). A person's own reading (reviewer-edit-v1) is never marked. Filing the
cells as equipment_condition / rebolted_by through publication is the next step (train 16); until then the bolts'
state is absent at the owner, never wrong. python -m rockingest_engine.bolt_cells [--apply] [--source NAME]
"""
import collections
import json
import time

HELD = 'facts.bolt_cell_held'
FIELDS = ('protection', 'gear', 'hazard')
POLICY = 'bolt-cells-held-v1'
EVERY_SECONDS = 600
_checked = {'at': None}


def held_sql(alias='f'):
    """SQL: this fact is a held bolt cell (an index probe, only for the three fields)."""
    return (f"({alias}.field IN ('protection','gear','hazard') AND EXISTS(SELECT 1 FROM audit held_cell "
            f"WHERE held_cell.resource_id={alias}.id AND held_cell.action='{HELD}'))")


def candidates(db, *, source=None):
    """Current protection/gear/hazard string facts of current versions whose own page prints them as a bolt-condition
    or rebolted cell, not yet held: [{fact, version, source, field, value, filedAs}]."""
    from .interpretation_publish import catalogue_cell
    rows = db.execute(f'''SELECT f.id,f.version_id,f.page_id,f.field,f.value#>>'{{}}' AS value,s.display_name source
        FROM facts f JOIN versions v ON v.id=f.version_id AND v.current JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE f.field IN ('protection','gear','hazard') AND NOT f.superseded AND NOT f.removed AND jsonb_typeof(f.value)='string'
        AND f.recipe<>'reviewer-edit-v1' AND f.page_id IS NOT NULL AND (%s::text IS NULL OR s.display_name=%s)
        AND NOT EXISTS(SELECT 1 FROM audit held_cell WHERE held_cell.resource_id=f.id AND held_cell.action=%s)
        ORDER BY f.id''', (source, source, HELD)).fetchall()
    texts = {}
    pages = sorted({str(r['page_id']) for r in rows})
    for start in range(0, len(pages), 200):
        for page in db.execute('SELECT id::text id,text FROM pages WHERE id=ANY(%s::uuid[])', (pages[start:start + 200],)).fetchall():
            texts[page['id']] = page['text'] or ''
    found = []
    for row in rows:
        field, value = catalogue_cell(row['field'], row['value'], [texts.get(str(row['page_id']), '')], fields=FIELDS)
        if field != row['field']:
            found.append({'fact': str(row['id']), 'version': str(row['version_id']), 'source': row['source'],
                          'field': row['field'], 'value': row['value'], 'filedAs': field, 'filedValue': value})
    return found


def hold(db, *, apply=False, source=None, by=None, request_id=None):
    """Preview (or, with apply, mark) every candidate. Returns the counts and the facts."""
    from .db import audit
    found = candidates(db, source=source)
    if apply:
        if not by or not request_id:
            raise ValueError('bolt_cells_hold_incomplete')
        for item in found:
            audit(db, None, HELD, item['fact'], {'field': item['field'], 'value': item['value'], 'filedAs': item['filedAs'],
                                                 'filedValue': item['filedValue'], 'by': by, 'requestId': request_id,
                                                 'policy': POLICY})
    counts = collections.Counter((i['source'], i['field'], i['filedAs']) for i in found)
    values = collections.Counter(i['value'] for i in found)
    return {'applied': apply, 'facts': len(found), 'versions': len({i['version'] for i in found}),
            'bySourceField': {' | '.join(k): n for k, n in counts.most_common()}, 'topValues': dict(values.most_common(20)),
            'items': found}


def maintain(db, *, clock=None):
    """From climb_work.maintain: mark newly found bolt cells, every EVERY_SECONDS, so a later misfiling is held too."""
    now = (clock or time.monotonic)()
    if _checked['at'] is not None and now - _checked['at'] < EVERY_SECONDS:
        return 0
    _checked['at'] = now
    return hold(db, apply=True, by='bolt_cells.maintain', request_id=POLICY)['facts']


def main(argv=None):
    import argparse
    from .db import connect
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--source')
    parser.add_argument('--by')
    parser.add_argument('--request')
    parser.add_argument('--items', action='store_true', help='list every fact, not only the counts')
    args = parser.parse_args(argv)
    with connect() as db:
        if not args.apply:
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        result = hold(db, apply=args.apply, source=args.source, by=args.by, request_id=args.request)
        if args.apply:
            db.commit()
        else:
            db.rollback()
    if not args.items:
        result.pop('items')
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
