"""Audited source-only publishing hold. Run from the deployed engine image."""
import argparse
import json
from uuid import UUID
from .db import connect, audit
from .climb_assembly import request


def change(db, action, source_id, request_id, actor_id, reason):
    for value in (source_id, request_id): UUID(value)
    if actor_id is not None: UUID(actor_id)
    if not 1 <= len(reason) <= 2000: raise ValueError('rebuild_reason_required')
    source = db.execute('SELECT id FROM sources WHERE id=%s FOR NO KEY UPDATE', (source_id,)).fetchone()
    if not source: raise ValueError('source_not_found')
    prior = db.execute('SELECT * FROM climb_source_rebuilds WHERE id=%s', (request_id,)).fetchone()
    if prior and (str(prior['source_id']), str(prior['actor_id']) if prior['actor_id'] else None, prior['reason']) != (source_id, actor_id, reason):
        raise ValueError('rebuild_request_conflict')
    if action == 'hold':
        if prior: return {'held': prior['released_at'] is None, 'replay': True}
        db.execute('INSERT INTO climb_source_rebuilds(id,source_id,actor_id,reason) VALUES(%s,%s,%s,%s)',
                   (request_id, source_id, actor_id, reason))
    elif action == 'release':
        if not prior: raise ValueError('rebuild_hold_missing')
        if prior['released_at']: return {'held': False, 'replay': True}
        db.execute('UPDATE climb_source_rebuilds SET released_at=now() WHERE id=%s', (request_id,))
        # A ticket that ran while held returned at the hold without completing (climb_work._complete), and admission tickets a
        # climb again only past its queued generation: each such climb is woken once (Cabo, 2026-11-21: 57 climbs, 27 of them
        # carrying bolt words at the owner, were never ticketed again after the release).
        db.execute('''UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE source_id=%s
            AND queued_generation>completed_generation AND generation=queued_generation
            AND state NOT IN ('running','superseded','imported','withdrawn')''', (source_id,))
        for version in db.execute('SELECT id FROM versions WHERE source_id=%s AND current', (source_id,)).fetchall(): request(db, version['id'])
    else: raise ValueError('rebuild_action_invalid')
    audit(db, actor_id, 'rocksuite.rebuild.'+action, source_id,
          {'requestId': request_id, 'reason': reason, 'actorKind': 'operator' if actor_id is None else 'platform_user'})
    return {'held': action == 'hold', 'replay': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['hold','release'])
    for name in ('source_id','request_id','actor_id','reason'): parser.add_argument(name)
    args = parser.parse_args()
    # This native operator command has no fact-approval authority. Sources
    # created by a service need no invented Platform user for a rebuild hold.
    if args.actor_id == 'operator': args.actor_id = None
    with connect() as db: result = change(db, **vars(args))
    print(json.dumps(result))
