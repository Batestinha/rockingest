"""Retraction-only re-delivery: a value the owner holds that Rockingest now holds as wrong is taken back without
waiting for the climb's next complete delivery.

Cabo da Roca, 2026-11-21 (sidecar-e7): the guide's bolt-condition cells ("Good", "No", "Yes (Cosiroc) 2022 LF") had
reached the owner as roped.gearNotes on 46 climbs. Holding them (bolt_cells) let 29 re-deliver clean, but 17 stayed
blocked by unrelated work (unfinished_subject, sector access, media), so the owner kept the wrong text, possibly for
days. A withdrawal would remove whole climbs and their logbook links.

So a climb the owner holds at our last complete UPSERT, whose climb record still carries the value of a held fact
(bolt_cells.held_sql: a bolt cell, or an operator's audited hold), is re-delivered as exactly that revision minus those
values, whatever its new candidate is waiting for:
- gear and protection are whole lines of roped.gearNotes (the assembler joins [gear, protection] with a newline);
- a hazard is the whole paragraph "Hazards: <value>" of description.
A held value found only inside a longer line is not cut out: the climb waits for its ordinary delivery. Nothing new
or unverified goes out: every other field, the other records and their revisions are what the owner already holds
(context a sibling has since re-delivered goes at that newer revision, with that content, or the climb waits). A
doubted value (source_alternatives) is not wrong, and is never retracted here (sidecar-e7: a missing grade is worse
than the catalogue's; it waits for the unverified marking).

The owner (a2, 2026-11-21) replaces a contribution whole per key: gearNotes "" clears it while no other contribution
states it, the publicationDate stays revision n's, and its ledger takes revision head+1 after head. The seal proves
the same subset again (verify) instead of the new-evidence gates, which a blocked climb cannot pass and which guard
nothing here: no new evidence goes out. A delivered retraction leaves the climb's work as it was and wakes nothing.
At most PER_PASS climbs every EVERY_SECONDS, audited.
"""
import copy
import re
import time
import uuid
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from .bolt_cells import held_sql

EVERY_SECONDS = 600
PER_PASS = 20
READS_PER_PASS = 120
QUEUED = 'climbs.retraction_queued'
RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + QUEUED))
POLICY = 'retraction-only-v1'
GEAR_FIELDS = ('gear', 'protection')
FIELDS = (*GEAR_FIELDS, 'hazard')
LINE, PARAGRAPH = '\n', '\n\n'
_checked = {'at': None}
_clean = {}  # climb id -> the delivered outbox row last found carrying no held value


def without(text, part, joiner):
    """text with part removed as one whole joined part, '' if it is all of it; None when it is not one whole part
    (absent, or only inside a longer one)."""
    if not part or not text:
        return None
    if text == part:
        return ''
    if text.startswith(part + joiner):
        return text[len(part) + len(joiner):]
    if text.endswith(joiner + part):
        return text[:-len(part) - len(joiner)]
    middle = joiner + part + joiner
    if middle in text:
        return text.replace(middle, joiner, 1)
    return None


def retract(fields, held):
    """(fields without the held values, [removed]) for a climb record's fields, or None when a held value is still
    there as a word inside a longer line or paragraph after every whole one is out (a merged cell is never cut out).
    A held value not there at all is no change. Longer values go first ("No bolts" before "No"). held: [(field, value)]."""
    out, removed = copy.deepcopy(fields), []
    values = sorted({(f, (v or '').strip()) for f, v in held if f in FIELDS and (v or '').strip()},
                    key=lambda fv: (-len(fv[1]), fv))
    for field, value in values:
        if field in GEAR_FIELDS:
            roped = out.get('roped')
            kept = without((roped or {}).get('gearNotes') or '', value, LINE)
            if kept is None:
                continue
            roped['gearNotes'] = kept
            removed.append({'path': 'roped.gearNotes', 'field': field, 'value': value})
        else:
            kept = without(out.get('description') or '', 'Hazards: ' + value, PARAGRAPH)
            if kept is None:
                continue
            out['description'] = kept
            removed.append({'path': 'description', 'field': field, 'value': value})
    for field, value in values:
        text = ((out.get('roped') or {}).get('gearNotes') or '') if field in GEAR_FIELDS else \
            '\n\n'.join(p for p in _parts(out.get('description') or '', PARAGRAPH) if p.startswith('Hazards: '))
        if re.search(r'(?<!\w)' + re.escape(value) + r'(?!\w)', text):
            return None
    return out, removed


def _parts(text, joiner):
    return text.split(joiner) if text else []


def _subtracted(before, after, joiner):
    """after is before, or before with whole parts taken out (in order, at least one)."""
    if after == before or after == '':
        return True
    small, big = _parts(after, joiner), _parts(before, joiner)
    rest = iter(big)
    return len(small) < len(big) and all(any(part == other for other in rest) for part in small)


def only_removals(before, after):
    """Whether after is before with whole lines of roped.gearNotes and whole paragraphs of description taken out,
    and nothing else changed (checked before a retraction is queued, and again at its seal)."""
    def masked(fields):
        out = copy.deepcopy(fields)
        out.pop('description', None)
        out.pop('unverified', None)
        if isinstance(out.get('roped'), dict):
            out['roped'].pop('gearNotes', None)
        return out
    gear = lambda f: (f.get('roped') or {}).get('gearNotes') or ''
    return (masked(before) == masked(after) and _subtracted(gear(before), gear(after), LINE)
            and _subtracted(before.get('description') or '', after.get('description') or '', PARAGRAPH))


def _unhash(record):
    return {k: v for k, v in record.items() if k != 'revision'}


def build(base, head, held, revisions, *, next_revision, newer=None, now=None, stable_id, wire_digest, delivery_key=None):
    """The retraction envelope for one climb, or (None, reason).

    base: the delivered outbox payload the owner's head names; head: the owner's head for the climb; held:
    [(fact_id, field, value)] for the climb's subject; revisions: {record_id: climb_record_revisions row} for this
    source; next_revision(record_id, hashed): the record revision to send (climb_assembly.record_revision); newer:
    {(record_id, revision): record} content of context records delivered since (by a sibling)."""
    if not head or head.get('operation') != 'UPSERT' or str(head.get('revision_id')) != str(base.get('revisionId')):
        return None, 'owner_head_moved'
    if base.get('operation') != 'UPSERT':
        return None, 'not_an_upsert'
    climb = next((r for r in base['records'] if r['id'] == base['climbId']), None)
    if climb is None or 'referenceRevision' in climb:
        return None, 'climb_record_missing'
    result = retract(climb['fields'], [(field, value) for _, field, value in held])
    if result is None:
        return None, 'held_value_inside_text'
    fields, removed = result
    if not removed:
        return None, 'nothing_held'
    if not only_removals(climb['fields'], fields):
        return None, 'not_removal_only'
    if isinstance(fields.get('unverified'), list):
        fields['unverified'] = [u for u in fields['unverified'] if not (
            isinstance(u, dict) and u.get('path') == 'roped.gearNotes' and not (fields.get('roped') or {}).get('gearNotes'))]
    records = []
    for record in base['records']:
        if record['id'] == climb['id']:
            changed = {**_unhash(record), 'fields': fields}
            records.append({**changed, 'revision': next_revision(record['id'], wire_digest(changed))})
            continue
        if 'referenceRevision' in record:
            return None, 'context_reference'
        row = revisions.get(record['id'])
        if not row or row.get('accepted_revision') is None or row['revision'] != row['accepted_revision']:
            return None, 'context_unsettled'
        if row['revision'] == record['revision'] and row['content_sha256'] == wire_digest(_unhash(record)):
            records.append(record)
            continue
        moved = (newer or {}).get((record['id'], row['revision']))
        if moved is None or wire_digest(_unhash(moved)) != row['content_sha256']:
            return None, 'context_moved'
        records.append({**_unhash(moved), 'revision': row['revision']})
    held_ids = sorted({str(f) for f, field, value in held
                       if any(r['field'] == field and r['value'] == (value or '').strip() for r in removed)})
    identifier = stable_id(base['sourceDocumentId'], base['climbId'], 'retraction', str(base['revisionId']),
                           wire_digest([_unhash(r) | {'revision': r['revision']} for r in records]))
    revision = int(head['revision']) + 1
    key = stable_id(identifier, 'delivery', str(revision), wire_digest(records))
    key = delivery_key(key) if delivery_key else key
    payload = {**copy.deepcopy(base), 'idempotencyKey': key, 'revision': revision, 'revisionId': stable_id(key, 'revision'),
               'previousRevisionId': head['revision_id'], 'operation': 'UPSERT', 'records': records,
               'releaseContextIds': [], 'withdrawal': base.get('withdrawal'),
               'retireLegacyContext': [] if isinstance(base.get('retireLegacyContext'), list) else False,
               'assembly': {**base['assembly'], 'id': identifier,
                            'dependencySha256': wire_digest({'retraction': base['revisionId'], 'held': held_ids}),
                            'completedAt': (now or datetime.now(timezone.utc)).isoformat()}}
    retraction = {'policy': POLICY, 'baseRevisionId': str(base['revisionId']), 'heldFactIds': held_ids, 'removed': removed}
    return {'identifier': identifier, 'payload': payload, 'retraction': retraction}, None


def held_for(db, version_id, subject_ids):
    """[(fact_id, field, value)] of held protection, gear and hazard facts on these subjects (any revision: a held
    value is wrong whichever revision of its fact the owner received)."""
    return [(str(r['id']), r['field'], r['value']) for r in db.execute(f'''SELECT f.id,f.field,btrim(f.value#>>'{{}}') value
        FROM source_entity_bindings b JOIN facts f ON f.subject_key=b.entity_key AND f.version_id=%s
        WHERE b.source_subject_id=ANY(%s::uuid[]) AND jsonb_typeof(f.value)='string' AND {held_sql('f')}''',
        (version_id, sorted(subject_ids))).fetchall()]


CANDIDATES_SQL = f'''SELECT DISTINCT w.id::text work,w.source_id::text source_id,w.version_id::text version_id,w.climb_id::text climb_id
    FROM facts f JOIN versions v ON v.id=f.version_id AND v.current
    JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
    JOIN source_entity_bindings b ON b.entity_key=f.subject_key
    JOIN climb_work w ON w.source_id=v.source_id AND w.subject_id=b.source_subject_id AND w.version_id=f.version_id
    WHERE f.field IN ('protection','gear','hazard') AND jsonb_typeof(f.value)='string' AND {held_sql('f')}
      AND w.climb_id IS NOT NULL AND w.state NOT IN ('ready','queued','running','withdrawn','superseded')
      AND EXISTS(SELECT 1 FROM climb_record_revisions crr WHERE crr.source_id=w.source_id AND crr.record_id=w.climb_id
                 AND crr.accepted_revision IS NOT NULL)
    ORDER BY 4'''


def plan(db, row, owner):
    """(envelope, None) or (None, reason) for one candidate climb."""
    from .climb_assembly import delivery_key, payload_basis, record_revision, stable_id, wire_digest
    if db.execute("SELECT 1 FROM climb_outbox WHERE source_id=%s AND climb_id=%s AND state IN ('pending','waiting')",
                  (row['source_id'], row['climb_id'])).fetchone():
        return None, 'delivery_in_flight'
    base_row = db.execute('''SELECT id,payload,receipt,delivered_at,version_id,assembly_id FROM climb_outbox WHERE source_id=%s
        AND climb_id=%s AND state='delivered' ORDER BY revision DESC LIMIT 1''', (row['source_id'], row['climb_id'])).fetchone()
    if not base_row or not (base_row['receipt'] or {}).get('complete'):
        return None, 'no_complete_delivery'
    if _clean.get(row['climb_id']) == str(base_row['id']):
        return None, 'nothing_held'
    base = base_row['payload']
    climb = next((r for r in base['records'] if r['id'] == base['climbId']), None)
    subjects = {s.get('subjectId') for s in ((climb or {}).get('fields') or {}).get('sources') or [] if s.get('subjectId')}
    held = held_for(db, row['version_id'], subjects) if subjects else []
    ids = [r['id'] for r in base['records']]
    revisions = {str(r['record_id']): dict(r) for r in db.execute(
        'SELECT * FROM climb_record_revisions WHERE source_id=%s AND record_id=ANY(%s)', (row['source_id'], ids)).fetchall()}
    moved = sorted({(i, revisions[i]['revision']) for i in ids if i in revisions and i != base['climbId']
                    and revisions[i]['revision'] != next(r for r in base['records'] if r['id'] == i).get('revision')})
    newer = {}
    if moved:
        for found in db.execute('''SELECT x record FROM climb_outbox o CROSS JOIN LATERAL jsonb_array_elements(o.payload->'records') x
                WHERE o.source_id=%s AND o.state='delivered' AND o.delivered_at>=%s AND x->>'id'=ANY(%s)
                ORDER BY o.delivered_at DESC LIMIT 200''', (row['source_id'], base_row['delivered_at'], [i for i, _ in moved])).fetchall():
            record = found['record']
            newer.setdefault((record['id'], record.get('revision')), record)
    accepted = next((s for s in owner['records'] if s['record']['id'] == base['climbId']), None)
    prior = revisions.get(base['climbId'])
    head = payload_basis(owner, base['climbId'])
    envelope, reason = build(
        base, head, held, revisions, newer=newer, stable_id=stable_id, wire_digest=wire_digest,
        next_revision=lambda record_id, hashed: record_revision(prior, accepted, 'rocksuite:' + row['source_id'] + ':' + record_id, hashed),
        delivery_key=lambda key: delivery_key(db, key))
    if reason == 'nothing_held':
        _clean[row['climb_id']] = str(base_row['id'])
    if envelope:
        envelope.update(base_row=base_row)
    return envelope, reason


def enqueue_retraction(db, envelope):
    """Write the retraction's assembly and queue its delivery through the ordinary outbox (owner rules included)."""
    from .climb_assembly import queue, wire_digest
    payload, base_row = envelope['payload'], envelope['base_row']
    # The same retraction is sent once: refused (seal or owner), it is not sent again until the owner's head or the
    # held values change, which gives it another identity.
    if db.execute('SELECT 1 FROM climb_outbox WHERE assembly_id=%s', (envelope['identifier'],)).fetchone():
        return False
    subject = db.execute('SELECT subject_id FROM climb_assemblies WHERE id=%s', (base_row['assembly_id'],)).fetchone()
    climb = next(r for r in payload['records'] if r['id'] == payload['climbId'])
    candidate = {'records': [{k: v for k, v in r.items() if k != 'revision'} for r in payload['records']], 'dependencies': [],
                 'evidenceRevisionIds': [], 'retraction': {**envelope['retraction'], 'baseOutboxId': str(base_row['id'])}}
    db.execute('''INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state)
        VALUES(%s,%s,%s,%s,%s,%s,'ready') ON CONFLICT(id) DO NOTHING''',
        (envelope['identifier'], base_row['version_id'], payload['climbId'],
         subject['subject_id'] if subject else (climb['fields'].get('sources') or [{}])[0].get('subjectId'),
         payload['assembly']['dependencySha256'], Jsonb(candidate)))
    db.execute('''INSERT INTO climb_record_revisions(source_id,record_id,revision,content_sha256) VALUES(%s,%s,%s,%s)
        ON CONFLICT(source_id,record_id) DO UPDATE SET revision=excluded.revision,content_sha256=excluded.content_sha256''',
        (payload['sourceId'], climb['id'], climb['revision'], wire_digest({k: v for k, v in climb.items() if k != 'revision'})))
    version = db.execute('SELECT * FROM versions WHERE id=%s', (base_row['version_id'],)).fetchone()
    queue(db, version, payload)
    return True


def is_retraction(db, assembly_id):
    row = db.execute("SELECT candidate ? 'retraction' retraction FROM climb_assemblies WHERE id=%s", (assembly_id,)).fetchone()
    return bool(row and row['retraction'])


def verify(db, row, candidate):
    """At seal: the queued payload is still exactly its base delivery minus values that are still held."""
    from .climb_assembly import EvidenceChanged
    retraction = candidate['retraction']
    base = db.execute("SELECT payload FROM climb_outbox WHERE id=%s AND state='delivered'", (retraction['baseOutboxId'],)).fetchone()
    if not base or str(base['payload']['revisionId']) != retraction['baseRevisionId']:
        raise EvidenceChanged('retraction_base')
    ids = retraction['heldFactIds']
    still = db.execute(f'''SELECT f.id::text id,f.field,btrim(f.value#>>'{{}}') value FROM facts f
        WHERE f.id=ANY(%s::uuid[]) AND {held_sql('f')}''', (ids,)).fetchall()
    if sorted(r['id'] for r in still) != sorted(ids):
        raise EvidenceChanged('retraction_hold_lifted')
    payload = row['payload']
    before = next(r for r in base['payload']['records'] if r['id'] == payload['climbId'])['fields']
    after = next(r for r in payload['records'] if r['id'] == payload['climbId'])['fields']
    expected = retract(before, [(r['field'], r['value']) for r in still])
    if expected is None or not only_removals(before, after) or \
            {k: v for k, v in expected[0].items() if k != 'unverified'} != {k: v for k, v in after.items() if k != 'unverified'}:
        raise EvidenceChanged('retraction_content')


# Off until switched on (sidecar-e7 decides when retractions start, after a preview):
# python -m rockingest_engine.climb_retraction --switch on --by NAME --request ID
SWITCH = 'climbs.retraction_switch'


def enabled(db):
    row = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at DESC LIMIT 1',
                     (RESOURCE, SWITCH)).fetchone()
    return bool(row and (row['details'] or {}).get('enabled') is True)


def switch(db, on, by, request_id):
    from .db import audit
    if not by or not request_id:
        raise ValueError('retraction_switch_incomplete')
    audit(db, None, SWITCH, RESOURCE, {'enabled': bool(on), 'by': by, 'requestId': request_id})


def preview(db, *, snapshot=None, limit=READS_PER_PASS, climbs=()):
    """What a pass would queue, written nowhere: [{climbId, outcome, revision?, removed?, contextMoved?}]. climbs: id
    prefixes to look at only those."""
    if snapshot is None:
        from .climb_assembly import snapshot
    owners, out = {}, []
    rows = [r for r in db.execute(CANDIDATES_SQL).fetchall() if not climbs or any(r['climb_id'].startswith(c) for c in climbs)]
    for row in rows[:limit]:
        if row['source_id'] not in owners:
            owners[row['source_id']] = snapshot(row['source_id'])
        envelope, reason = plan(db, row, owners[row['source_id']])
        if envelope is None:
            out.append({'climbId': row['climb_id'], 'work': row['work'], 'outcome': reason})
            continue
        climb = next(r for r in envelope['payload']['records'] if r['id'] == envelope['payload']['climbId'])
        base = envelope['base_row']['payload']
        moved = [r['id'] for r, b in zip(envelope['payload']['records'], base['records']) if r['id'] != climb['id'] and r != b]
        out.append({'climbId': row['climb_id'], 'work': row['work'], 'outcome': 'would_queue',
                    'revision': envelope['payload']['revision'], 'climbRecordRevision': climb['revision'],
                    'removed': envelope['retraction']['removed'], 'gearNotes': (climb['fields'].get('roped') or {}).get('gearNotes'),
                    'contextMoved': moved})
    return out


def maintain(db, *, clock=None, snapshot=None):
    """From climb_work.maintain: one paced pass, once switched on. Returns [(climb_id, outcome)] for the climbs it judged."""
    from .db import audit
    if not enabled(db):
        return []
    now = (clock or time.monotonic)()
    if _checked['at'] is not None and now - _checked['at'] < EVERY_SECONDS:
        return []
    _checked['at'] = now
    if snapshot is None:
        from .climb_assembly import cached_snapshot
        snapshot = lambda source_id: cached_snapshot(source_id, db=db)
    owners, judged, queued, reads = {}, [], [], 0
    for row in db.execute(CANDIDATES_SQL).fetchall():
        if len(queued) >= PER_PASS or reads >= READS_PER_PASS:
            break
        if row['source_id'] not in owners:
            owners[row['source_id']] = snapshot(row['source_id'])
        reads += 1
        envelope, reason = plan(db, row, owners[row['source_id']])
        if envelope is None:
            judged.append((row['climb_id'], reason))
            continue
        try:
            with db.transaction():
                done = enqueue_retraction(db, envelope)
        except ValueError as error:
            judged.append((row['climb_id'], 'refused:' + str(error)))
            continue
        judged.append((row['climb_id'], 'queued' if done else 'already_queued'))
        if done:
            queued.append({'climbId': row['climb_id'], 'work': row['work'], 'revision': envelope['payload']['revision'],
                           **envelope['retraction']})
    if queued:
        audit(db, None, QUEUED, RESOURCE, {'climbs': queued, 'policy': POLICY})
    return judged


def main(argv=None):
    import argparse
    import json
    from .db import connect
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--switch', choices=('on', 'off'))
    parser.add_argument('--by')
    parser.add_argument('--request')
    parser.add_argument('--preview', action='store_true', help='read-only: what a pass would queue')
    parser.add_argument('--climb', action='append', default=[], help='with --preview: a climb id prefix; repeat')
    args = parser.parse_args(argv)
    with connect() as db:
        if args.switch:
            switch(db, args.switch == 'on', args.by, args.request)
            print(json.dumps({'retraction': enabled(db)}))
        elif args.preview:
            db.execute('SET TRANSACTION READ ONLY')
            print(json.dumps(preview(db, climbs=tuple(args.climb)), indent=2, ensure_ascii=False, default=str))
            db.rollback()
        else:
            print(json.dumps({'retraction': enabled(db)}))


if __name__ == '__main__':
    main()
