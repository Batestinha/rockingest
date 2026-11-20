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
_checked = {'at': None, 'since': None}


def held_sql(alias='f'):
    """SQL: this fact is a held bolt cell (an index probe, only for the three fields)."""
    return (f"({alias}.field IN ('protection','gear','hazard') AND EXISTS(SELECT 1 FROM audit held_cell "
            f"WHERE held_cell.resource_id={alias}.id AND held_cell.action='{HELD}'))")


def candidates(db, *, source=None, since=None, seen=None):
    """Current protection/gear/hazard string facts of current versions whose own page prints them as a bolt-condition
    or rebolted cell, not yet held: [{fact, version, source, field, value, filedAs}]. With since, only facts created
    after it; seen['newest'] receives the newest created_at read (the next pass's since)."""
    from .interpretation_publish import catalogue_cell
    rows = db.execute('''SELECT f.id,f.version_id,f.page_id,f.field,f.value#>>'{}' AS value,s.display_name source,f.created_at
        FROM facts f JOIN versions v ON v.id=f.version_id AND v.current JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE f.field IN ('protection','gear','hazard') AND NOT f.superseded AND NOT f.removed AND jsonb_typeof(f.value)='string'
        AND f.recipe<>'reviewer-edit-v1' AND f.page_id IS NOT NULL AND (%s::text IS NULL OR s.display_name=%s)
        AND (%s::timestamptz IS NULL OR f.created_at>%s)
        AND NOT EXISTS(SELECT 1 FROM audit held_cell WHERE held_cell.resource_id=f.id AND held_cell.action=%s)
        ORDER BY f.id''', (source, source, since, since, HELD)).fetchall()
    if seen is not None and rows:
        seen['newest'] = max(r['created_at'] for r in rows)
    texts = {}
    pages = sorted({str(r['page_id']) for r in rows})
    for start in range(0, len(pages), 200):
        for page in db.execute('SELECT id::text id,text FROM pages WHERE id=ANY(%s::uuid[])', (pages[start:start + 200],)).fetchall():
            texts[page['id']] = page['text'] or ''
    found, unmatched = [], []
    for row in rows:
        field, value = catalogue_cell(row['field'], row['value'], [texts.get(str(row['page_id']), '')], fields=FIELDS)
        if field != row['field']:
            found.append(_item(row, field, value))
        else:
            unmatched.append(row)
    # A page rendered as words can run a cell into the next row's name ("Rebolted No (316L) Tweedledee (7a)"): the
    # claim's own anchor in its reading's evidence keeps the row's cells ("… | Rebolted: No (316L)"). One packet per root.
    anchors = anchor_texts(db, [str(r['id']) for r in unmatched]) if unmatched else {}
    for row in unmatched:
        text = anchors.get(str(row['id']))
        if text:
            field, value = catalogue_cell(row['field'], row['value'], [text], fields=FIELDS)
            if field != row['field']:
                found.append(_item(row, field, value))
    return found


def _item(row, field, value):
    return {'fact': str(row['id']), 'version': str(row['version_id']), 'source': row['source'], 'field': row['field'],
            'value': row['value'], 'filedAs': field, 'filedValue': value}


def anchor_texts(db, fact_ids):
    """{fact id: the text of the evidence anchor its citation names}, from each publishing reading's packet."""
    from . import blobs
    by_root = collections.defaultdict(list)
    for row in db.execute('''SELECT p.fact_id::text fact,p.interpretation_id::text root,
            coalesce(f.citation#>>'{locator,anchorId}',f.citation->>'anchorId') anchor
            FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id WHERE p.fact_id=ANY(%s::uuid[])''',
            (fact_ids,)).fetchall():
        if row['anchor']:
            by_root[row['root']].append(row)
    texts = {}
    for root, items in by_root.items():
        unit = db.execute('SELECT evidence_blob FROM interpretation_units WHERE id=%s', (root,)).fetchone()
        if not unit or not unit['evidence_blob']:
            continue
        try:
            packet = json.loads(blobs.read(unit['evidence_blob']))
        except (OSError, ValueError):
            continue
        anchors = {a.get('id'): a.get('text') or '' for a in packet.get('anchors') or []}
        for item in items:
            texts[item['fact']] = anchors.get(item['anchor'], '')
    return texts


def hold(db, *, apply=False, source=None, by=None, request_id=None, since=None, seen=None):
    """Preview (or, with apply, mark) every candidate. Returns the counts and the facts."""
    from .db import audit
    found = candidates(db, source=source, since=since, seen=seen)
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
    """From climb_work.maintain: mark newly found bolt cells, every EVERY_SECONDS, so a later misfiling is held too.
    Incremental (sidecar-e7, 2026-11-20: never a recurring full scan): one full pass after the engine starts, then only
    facts created since the newest one already read."""
    now = (clock or time.monotonic)()
    if _checked['at'] is not None and now - _checked['at'] < EVERY_SECONDS:
        return 0
    _checked['at'] = now
    seen = {}
    held = hold(db, apply=True, by='bolt_cells.maintain', request_id=POLICY, since=_checked['since'], seen=seen)['facts']
    if seen.get('newest'):
        _checked['since'] = seen['newest']
    return held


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
        started = time.monotonic()
        result = hold(db, apply=args.apply, source=args.source, by=args.by, request_id=args.request)
        result['seconds'] = round(time.monotonic() - started, 2)
        if args.apply:
            db.commit()
        else:
            db.rollback()
    if not args.items:
        result.pop('items')
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
