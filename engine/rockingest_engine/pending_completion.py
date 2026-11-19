"""Withhold delivered climbs whose Rockingest work was not finished (rules 5).

Rules 4 delivered 242 of the first 291 v2 climbs while their own source review,
topo cleanup, maps or access were pending, some without an established rock and
none with Valhalla-compared approaches. The user decided on 2026-11-18 that such
climbs leave both applications until they are complete; people's edits and votes
stay with the owner. Each one is withdrawn as `PENDING_COMPLETION` (shared package
2.1.0) and comes back through an ordinary delivery once all of its work is done.

    python -m rockingest_engine.pending_completion --source SOURCE_ID            # preview
    python -m rockingest_engine.pending_completion --source SOURCE_ID --apply SHA # withdraw
"""
import argparse
import json
import sys

from .db import connect, stable_id
from .fact_revisions import wire_digest

POLICY = 'pending-completion-v1'
REASON = 'Withheld until all of its Rockingest work is done (decision of 2026-11-18)'


def incomplete(payload):
    """Why an accepted upsert does not meet rules 5; an empty list when it does."""
    if payload.get('operation') != 'UPSERT':
        return []
    reasons, climb = [], payload['records'][0]['fields'].get('climb') or {}
    if climb.get('processing'):
        reasons.append('processing:' + ','.join(sorted({p['element'] for p in climb['processing']})))
    if climb.get('ownership') == 'SECTOR':
        reasons.append('rock_unestablished')
    # Access belongs to the climb's sector, which records it when delivered. A sector without a placed
    # parking or any approach was not finished (Praia da Ursa, 2026-11-19).
    sector = next((r for r in payload['records'] if r['id'] == climb.get('sectorId') and r.get('referenceRevision') is None), None)
    access = (((sector or {}).get('fields') or {}).get('container') or {}).get('access') or {}
    gaps = sorted(set(access.get('missing') or []) & {'parking', 'approach'})
    if gaps:
        reasons.append('sector_access_incomplete:' + ','.join(gaps))
    for record in payload['records']:
        if record.get('referenceRevision') is None and record['fields'].get('kind') == 'PATH_SEGMENT':
            comparisons = record['fields'].get('traceComparisons') or []
            if not comparisons or any(not c.get('graphSha256') or not c.get('traceSha256') for c in comparisons):
                reasons.append('approach_uncompared:' + record['id'])
    if (payload.get('assembly') or {}).get('rulesVersion') not in (5,):
        reasons.append('rules_%s' % (payload.get('assembly') or {}).get('rulesVersion'))
    return reasons


def authorization(db, source_id, head):
    actor = db.execute('SELECT actor_id FROM sources WHERE id=%s', (source_id,)).fetchone()['actor_id']
    if actor is None:
        # Sources registered before their actor was recorded (Cabo da Roca, Baia do Mexilhoeiro): the
        # person who approved the withheld revision. Deterministic, so the seal check derives the same.
        approvals = (accepted_payload(db, head) or {}).get('approvals') or []
        actor = next((a['actorId'] for a in approvals if a.get('kind') == 'HUMAN'),
                     approvals[0]['actorId'] if approvals else None)
    if actor is None:
        raise ValueError('climb_withdrawal_actor_unknown')
    return {'kind': 'PENDING_COMPLETION', 'requestId': stable_id(POLICY, str(head['revision_id'])),
            'actorId': str(actor), 'reason': REASON}


def accepted_payload(db, head):
    row = db.execute("""SELECT payload FROM climb_outbox WHERE payload->>'revisionId'=%s AND state='delivered'
        ORDER BY created_at DESC LIMIT 1""", (str(head['revision_id']),)).fetchone()
    return row['payload'] if row else None


def plan(db, source_id, owner):
    """The heads to withhold, with their reasons; deterministic for the preview digest."""
    entries = []
    for head in sorted(owner['heads'], key=lambda h: h['climb_id']):
        if head['operation'] != 'UPSERT':
            continue
        payload = accepted_payload(db, head)
        if payload is None:
            entries.append({'climbId': head['climb_id'], 'revisionId': str(head['revision_id']), 'reasons': ['history_unavailable']})
            continue
        reasons = incomplete(payload)
        if reasons:
            entries.append({'climbId': head['climb_id'], 'revisionId': str(head['revision_id']), 'reasons': reasons})
    return entries


def verify(db, source_id, owner, payload):
    """Seal check: the withheld revision is the head and does not meet rules 5."""
    withdrawal = payload['withdrawal']
    head = next((h for h in owner['heads'] if h['climb_id'] == payload['climbId']), None)
    if not head or str(head['revision_id']) != payload['previousRevisionId']:
        raise ValueError('climb_owner_changed')
    if withdrawal != authorization(db, source_id, head):
        raise ValueError('climb_withdrawal_authorization_changed')
    prior = accepted_payload(db, head)
    if prior is None or not incomplete(prior):
        raise ValueError('climb_withdrawal_not_needed')


def main(argv=None):
    from . import climb_assembly
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--source', required=True)
    parser.add_argument('--apply', metavar='PREVIEW_SHA256')
    args = parser.parse_args(argv)
    owner = climb_assembly.snapshot(args.source)
    with connect() as db:
        version = db.execute('SELECT * FROM versions WHERE source_id=%s AND current', (args.source,)).fetchone()
        entries = plan(db, args.source, owner)
        digest = wire_digest({'policy': POLICY, 'source': args.source, 'entries': entries})
        summary = {'source': args.source, 'withhold': len(entries), 'previewSha256': digest,
                   'reasons': sorted({r.split(':', 1)[0] for e in entries for r in e['reasons']})}
        if not args.apply:
            print(json.dumps({**summary, 'entries': entries[:50]}, indent=2))
            return 0
        if args.apply != digest:
            print(json.dumps({**summary, 'error': 'preview_changed'}), file=sys.stderr)
            return 2
        heads = {h['climb_id']: h for h in owner['heads']}
        queued, failed = 0, []
        for entry in entries:
            head = heads[entry['climbId']]
            # One climb that cannot be withdrawn yet stays visible and reported; it never holds back the rest.
            db.execute('SAVEPOINT pending_completion')
            try:
                climb_assembly.withdraw_climb(db, version, owner, head, authorization(db, args.source, head))
            except (ValueError, RuntimeError) as error:
                db.execute('ROLLBACK TO SAVEPOINT pending_completion')
                detail = getattr(error, 'detail', None) or ''
                line = next((l.strip() for l in detail.splitlines() if l.startswith('Error') or '"message"' in l), '')
                failed.append({'climbId': entry['climbId'], 'error': str(error), 'detail': line[:300]})
                continue
            db.execute('RELEASE SAVEPOINT pending_completion')
            queued += 1
        print(json.dumps({**summary, 'queued': queued, 'failed': failed}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
