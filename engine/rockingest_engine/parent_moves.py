"""Parent moves: a person's decision on each parent change the context guard holds (climb_assembly.reparented_existing).

A climb whose candidate would put a record the owner holds under a container the owner does not hold waits on
context_parent_changed:<record>:<from>-><to>. Most such moves are a reading's mistake (a rock label read as a sector, a
landmark read as a container), but some are the guide's own structure the owner never had: Purgatório's group "10.5
Prison, Fortaleza & Terraço" becomes an area beside Tapada under the user's 11-08 four-level rule (pp. 438-439). The
owner cannot judge such a move, as it has no page evidence (sidecar-e7, 2026-11-21). A person decides, here.

Each decision is ONE audit row (climb_assembly.MOVE_DECIDED, resource = the moved record): the owner parent it leaves,
the candidate parent it enters (with its name and kind), the move_digest it was taken on, the evidence pages, who
approved it and why. The guard reads the latest decision for the move and passes it only while the digest is the
candidate's own, so a re-read that renames, re-levels or re-parents the move lapses it. A decision never edits a
candidate. Approving re-requests the climbs that hold exactly that move, so the guard reads it on their next judgement.

  python -m rockingest_engine.parent_moves --preview [--source NAME]           read-only: every held move, per digest
  python -m rockingest_engine.parent_moves --approve RECORD --from OLD --to NEW --digest D --pages 438,439
      --reason TEXT --by ACTOR --request UUID                                  one audited decision, then re-requests
  python -m rockingest_engine.parent_moves --revoke  RECORD --from OLD --to NEW --reason TEXT --by ACTOR --request UUID
"""
import collections
import json
import uuid

from .climb_assembly import MOVE_DECIDED, move_digest

HELD_SQL = """SELECT w.id::text work, w.climb_id::text climb, w.version_id::text version, s.display_name source,
        a.candidate, e hold
    FROM climb_work w JOIN versions v ON v.id=w.version_id AND v.current
    JOIN sources s ON s.id=w.source_id AND s.retired_at IS NULL
    JOIN climb_assemblies a ON a.id=w.assembly_id, jsonb_array_elements_text(w.blocker) e
    WHERE e LIKE 'context_parent_changed:%%' AND w.state NOT IN ('withdrawn','superseded','imported')
      AND (%s::text IS NULL OR s.display_name=%s)"""


def split(hold):
    _, record, change = hold.split(':', 2)
    old, new = change.split('->', 1)
    return record, old, new


def held(db, source=None):
    """Every held move, per (record, from, to, digest), with the climbs that hold it and the names it moves between."""
    moves = collections.OrderedDict()
    for row in db.execute(HELD_SQL, (source, source)):
        record, old, new = split(row['hold'])
        candidate = row['candidate']
        digest = move_digest(candidate, record, new)
        records = {r['id']: r for r in candidate.get('records') or []}
        fields = lambda place: ((records.get(place) or {}).get('fields') or {})
        move = moves.setdefault((record, old, new, digest), {
            'record': record, 'recordName': fields(record).get('name'), 'recordKind': fields(record).get('kind'),
            'from': old, 'to': new, 'toName': fields(new).get('name'), 'toKind': fields(new).get('kind'),
            'toParent': fields(new).get('parentId'), 'digest': digest, 'source': row['source'], 'climbs': []})
        move['climbs'].append({'work': row['work'], 'climb': row['climb'], 'version': row['version']})
    return list(moves.values())


def latest(db, record, old, new):
    row = db.execute('''SELECT id,details FROM audit WHERE resource_id=%s AND action=%s AND details->>'from'=%s
        AND details->>'to'=%s ORDER BY created_at DESC, id DESC LIMIT 1''', (record, MOVE_DECIDED, old, new)).fetchone()
    return row and {'auditId': row['id'], **row['details']}


def decide(db, *, decision, record, old, new, by, request_id, reason, digest=None, pages=()):
    """Record one decision and re-request the climbs that hold exactly this move. Approving needs a digest some held
    climb's candidate states now: a person approves what the preview showed, never a move no climb holds."""
    if decision not in ('approved', 'revoked'):
        raise ValueError('parent_move_decision_invalid')
    if not by or not request_id or not reason:
        raise ValueError('parent_move_decision_needs_by_request_reason')
    record, request_id = str(uuid.UUID(record)), str(uuid.UUID(request_id))
    if db.execute('SELECT 1 FROM audit WHERE action=%s AND details->>\'requestId\'=%s LIMIT 1', (MOVE_DECIDED, request_id)).fetchone():
        raise ValueError('parent_move_request_used')
    moves = [m for m in held(db) if (m['record'], m['from'], m['to']) == (record, old, new)]
    if decision == 'approved':
        if not digest:
            raise ValueError('parent_move_approval_needs_digest')
        moves = [m for m in moves if m['digest'] == digest]
        if not moves:
            raise ValueError('parent_move_not_held_with_this_digest')
        if not pages:
            raise ValueError('parent_move_approval_needs_pages')
    first = moves[0] if moves else {}
    details = {'decision': decision, 'record': record, 'recordName': first.get('recordName'), 'from': old, 'to': new,
               'toName': first.get('toName'), 'toKind': first.get('toKind'), 'toParent': first.get('toParent'),
               'digest': digest, 'evidencePages': [int(p) for p in pages], 'source': first.get('source'),
               'approvedBy' if decision == 'approved' else 'revokedBy': by, 'requestId': request_id, 'reason': reason,
               'climbWorkIds': sorted(c['work'] for m in moves for c in m['climbs'])}
    from .db import audit
    audit(db, None, MOVE_DECIDED, record, details)
    from .climb_assembly import request
    asked = 0
    for move in moves:
        for climb in move['climbs']:
            if climb['climb']:
                request(db, climb['version'], climb_id=climb['climb'])
                asked += 1
    return {'decision': decision, 'record': record, 'from': old, 'to': new, 'digest': digest, 'requested': asked}


def main(argv=None):
    import argparse
    from .db import connect
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--preview', action='store_true')
    parser.add_argument('--source')
    parser.add_argument('--approve', metavar='RECORD')
    parser.add_argument('--revoke', metavar='RECORD')
    parser.add_argument('--from', dest='old')
    parser.add_argument('--to', dest='new')
    parser.add_argument('--digest')
    parser.add_argument('--pages', default='')
    parser.add_argument('--reason')
    parser.add_argument('--by')
    parser.add_argument('--request')
    args = parser.parse_args(argv)
    with connect() as db:
        if args.approve or args.revoke:
            db.execute("SET LOCAL lock_timeout='500ms'")
            result = decide(db, decision='approved' if args.approve else 'revoked', record=args.approve or args.revoke,
                            old=args.old, new=args.new, by=args.by, request_id=args.request, reason=args.reason,
                            digest=args.digest, pages=[p for p in args.pages.split(',') if p.strip()])
            db.commit()
            print(json.dumps(result))
        else:
            db.execute('SET TRANSACTION READ ONLY')
            moves = held(db, args.source)
            for move in moves:
                move['decision'] = latest(db, move['record'], move['from'], move['to'])
                move['climbCount'] = len(move.pop('climbs'))
            print(json.dumps({'moves': len(moves), 'climbs': sum(m['climbCount'] for m in moves), 'held': moves},
                             ensure_ascii=False, indent=1, default=str))
            db.rollback()


if __name__ == '__main__':
    main()
