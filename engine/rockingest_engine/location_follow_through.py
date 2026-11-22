"""A location question's follow-through (19l; sidecar-e7's ruling, 2026-11-22).

A climb whose point is only its own rock's or sector's sketch position (core 2.4.4 counts a point below APPROXIMATE as
a missing location) asks the location question. When the answer is PRESENT, the source states a position somewhere,
and its recovery re-reads the reading that holds it. Meca (1. Mito & Meca.pdf): the shared sector question 06fc6077
was answered PRESENT at 10:07, it requested recheck 3b563d0e on Boulders A-H's reading a171f6ce, the review checked
119 targets and completed at 10:58, and the climbs kept Boulder X's SKETCH point (page 35 maps A-H only around Meca's
printed coordinate). Nothing then re-judged their requirements, and 62 problems waited for good.

(b) The recovery of a PRESENT location answer is today's recover_missing on the readings that hold the cited pages
    (the question's subjects include the climb's rock), joined to the requirement (19g2). At most one open location
    recheck per root: a second question on that root joins the open one (open_location_recheck).
(a) Once that recovery has COMPLETED on the reading of the climb's OWN rock or OWN sector (never area or region, the
    user's inheritance rule), and the climb's point still derives from that rock / sector (same point and evidence ids)
    below APPROXIMATE, the reading holds the best position its pages state: the requirement finishes verified, as a
    gap, with a receipt naming the rock / sector, the review work, its root revision, the evidence ids and the
    precision held. No model call. The climb keeps 'location' missing (visibly sketch-placed) and is no longer
    blocked. The completed review is the reviewed-best marker the rock's other climbs reuse.
(c) Anything else: today's path, and the stall watchdog marks it.
"""
from .db import audit

POLICY = 'location-follow-through-v1'
SETTLED_AUDIT = 'climbs.location_gap_settled'
PRECISE = ('PRECISE', 'APPROXIMATE')
ROCKS = ('BOULDER', 'CLIFF')
ABOVE = ('AREA', 'REGION')


def owner(candidate):
    """The climb's OWN rock or sector record its point derives from (same point and evidence ids) while that point is
    below APPROXIMATE; None otherwise. An area or region is never an owner."""
    records = {r['id']: r for r in candidate.get('records') or []}
    climb = (candidate.get('records') or [None])[0]
    spatial = ((climb or {}).get('fields') or {}).get('spatial') or {}
    if not spatial.get('point') or spatial.get('precision') in PRECISE:
        return None

    def same(record):
        other = ((record or {}).get('fields') or {}).get('spatial') or {}
        return bool(record and other.get('point') == spatial['point']
                    and sorted(other.get('evidenceIds') or []) == sorted(spatial.get('evidenceIds') or []))
    rock = records.get(climb['fields'].get('parentId'))
    if rock and rock['fields']['kind'] in ROCKS and same(rock):
        return rock
    node = rock if rock and rock['fields']['kind'] in ROCKS else climb
    for _ in range(3):
        node = records.get(node['fields'].get('parentId')) if node else None
        if not node or node['fields']['kind'] in ABOVE:
            return None
        if node['fields']['kind'] == 'SECTOR':
            return node if same(node) else None
    return None


def _root_of(db, unit_id):
    data = (db.execute('SELECT input FROM units WHERE id=%s', (str(unit_id),)).fetchone() or {}).get('input') or {}
    return str(data.get('interpretationId') or data.get('rootId') or '') or None


def quiet(db, roots, reviews, assembled_at):
    """Whether this candidate can speak for the held reading's current state (sidecar-e7's guard, 2026-11-22): it was
    assembled after each root's latest revision and after every counted review completed, and nothing on those roots is
    still open (a repair or an identity correction publishing). Meca: review 10:20, 19 identity corrections, revision
    85615128 at 10:53, requirement 10:58; a candidate assembled in between still carries the old sketch point. The open
    check uses the pending-unit indexes on the root id, never a scan of inputs."""
    for root in roots:
        revised = (db.execute("SELECT max(created_at) AS at FROM audit WHERE resource_id=%s AND action='interpretation.revision'",
                              (root,)).fetchone() or {}).get('at')
        if revised is not None and revised >= assembled_at:
            return False
        if db.execute("""SELECT 1 AS open FROM units WHERE receipt IS NULL AND (input->>'interpretationId'=%s
                OR input->>'rootId'=%s) LIMIT 1""", (root, root)).fetchone():
            return False
    return all(u['completed_at'] is not None and u['completed_at'] < assembled_at for u, _ in reviews)


def settle(db, version, candidate, requirement, answer, memo=None, assembled_at=None):
    """The receipt that finishes a PRESENT location answer as a verified gap ((a) above), or None. ``assembled_at`` is
    when the candidate's facts were read: this completion's transaction start unless given."""
    from .interpretation_budget import LOOP_KINDS
    from .recovery_stalls import _answer_rechecks, _roots, _units
    held = owner(candidate)
    if not held:
        return None
    subjects = sorted({s['subjectId'] for s in held['fields'].get('sources') or []
                       if s.get('sourceId') == str(version['source_id']) and s.get('subjectId')})
    pages = sorted({p for a in (answer.get('receipt') or {}).get('assessments', []) for p in a.get('pageIds', [])})
    roots = {str(r) for r in _roots(db, version['id'], subjects, pages)}
    if not roots:
        return None
    joined = [u for u in _units(db, requirement.get('work_ids') or []) if u['kind'] in LOOP_KINDS]
    asked = _units(db, _answer_rechecks(db, version['id'], [answer['id']], {} if memo is None else memo))
    reviews = [(u, root) for u in {str(u['id']): u for u in joined + asked}.values()
               if (root := _root_of(db, u['id'])) in roots]
    if not reviews or any(u['receipt'] is None for u, _ in reviews):
        return None
    assembled_at = assembled_at or db.execute('SELECT transaction_timestamp() AS t').fetchone()['t']
    if not quiet(db, sorted({root for _, root in reviews}), reviews, assembled_at):
        return None  # the next completion judges again, on a candidate that saw the published revision
    spatial = candidate['records'][0]['fields']['spatial']
    revisions = {r: (db.execute('SELECT revision_id FROM interpretation_units WHERE id=%s', (r,)).fetchone() or {}).get('revision_id')
                 for r in {root for _, root in reviews}}
    return {'policy': POLICY, 'answerId': str(answer['id']),
            'held': {'id': held['id'], 'kind': held['fields']['kind'], 'name': held['fields'].get('name') or '',
                     'subjectIds': subjects},
            'reviews': [{'workId': str(u['id']), 'rootId': root, 'revisionId': str(revisions[root] or ''),
                         'completedAt': str(u['completed_at'])} for u, root in sorted(reviews, key=lambda x: x[0]['ordinal'])],
            'precision': spatial.get('precision'), 'evidenceIds': sorted(spatial.get('evidenceIds') or [])}


def reason(receipt):
    held = receipt['held']
    return ('The source places this climb only through its %s %s at the position its pages state (%s); its reading was '
            'reviewed again for this question (%s) and holds no better position, so a printed position for this '
            'climb itself is not stated.' % (held['kind'].lower(), held['name'] or held['id'], receipt['precision'],
                                             ', '.join(r['workId'] for r in receipt['reviews'])))[:1900]


def entry(receipt):
    """The verified-check shape climb_assessment.ask builds an omission from."""
    return {'id': receipt['reviews'][-1]['workId'],
            'receipt': {'assessments': [{'element': 'location', 'status': 'ABSENT', 'reason': reason(receipt)}],
                        'followThrough': receipt}}


def record(db, requirement, receipt, climb_id):
    audit(db, None, SETTLED_AUDIT, str(requirement['id']), {**receipt, 'climbId': str(climb_id)})


def open_location_recheck(db, root_id):
    """An open recheck on this root that a location question requested ((b): at most one per root), or None. The audit
    is read by its resource; requests and works by primary key."""
    from .recovery_stalls import RECHECK_AUDIT
    for row in db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY id DESC LIMIT 20''',
                          (str(root_id), RECHECK_AUDIT)).fetchall():
        details = (row.get('details') if isinstance(row, dict) else None) or {}
        work, request = details.get('workId'), details.get('requestId')
        if not work or not request or len(str(request)) != 36:
            continue
        unit = db.execute('SELECT receipt IS NULL AS open FROM units WHERE id=%s', (work,)).fetchone() or {}
        asked = db.execute("SELECT kind, input->'elements' AS elements FROM units WHERE id=%s", (request,)).fetchone() or {}
        if unit.get('open') and asked.get('kind') == 'climb_assess' and asked.get('elements') == ['location']:
            return str(work)
    return None
