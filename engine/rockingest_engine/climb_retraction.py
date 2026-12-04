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
ACCESS = ('APPROACH', 'PATH_SEGMENT', 'PARKING')
CONTAINERS = ('SECTOR', 'AREA', 'REGION')
REFRESHED = (*ACCESS, *CONTAINERS)
_checked = {'at': None}
# Where the next pass starts (climb id of the last candidate judged), wrapping: every candidate is judged within
# ceil(N / READS_PER_PASS) passes. Without it each pass re-read the same first 120 of 293 and never reached the 10
# actionable climbs past them (ingestion speed's live preview, 2026-11-21).
_cursor = {'after': None}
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


def refreshed(base, current):
    """(records by id, None) of the sector's access and containers the newer sibling delivery ``current`` carries, to
    replace this climb's own, or (None, reason). Containers keep their ids (a re-identified place is never swapped in
    here: context_identity_changed); only the walks, their segments and parkings may differ, and they must."""
    if not current:
        return None, None
    climb = next(r for r in base['records'] if r['id'] == base['climbId'])
    sector = sector_of(climb)
    mine = [r for r in base['records'] if r['id'] != climb['id'] and r['fields']['kind'] in REFRESHED]
    theirs = [r for r in current['records'] if r['id'] != current['climbId'] and r['fields']['kind'] in REFRESHED]
    if not sector or not any(r['id'] == sector for r in theirs):
        return None, 'context_other_sector'
    if any('referenceRevision' in r for r in theirs):
        return None, 'context_reference'
    ids = lambda records, kinds: sorted(r['id'] for r in records if r['fields']['kind'] in kinds)
    if ids(mine, CONTAINERS) != ids(theirs, CONTAINERS):
        return None, 'context_identity_changed'
    if ids(mine, ACCESS) == ids(theirs, ACCESS):
        return None, 'context_current'
    return {r['id']: r for r in theirs}, None


def sector_of(climb):
    fields = climb.get('fields') or {}
    return (fields.get('climb') or {}).get('sectorId') or fields.get('sectorId')


ROPED = ('ROUTE', 'PITCH')
# A superseded attempt that the owner never judged (our own seal found something changed) does not make its envelope
# "sent": the next plan may send it. Every other outcome (delivered, pending, an owner refusal) does (send-once).
RESENDABLE = ('climb_evidence_changed', 'climb_owner_changed', 'climb_processing_changed', 'climb_processing_pending')


def already_sent(rows):
    """Whether earlier outbox rows of this envelope make it sent (send-once): any row but one our own seal superseded.
    An owner refusal is also state 'superseded' (bb0906f4, climb_rules_refused): it stays sent, until the identity changes."""
    return any(not (row['state'] == 'superseded' and (row.get('error_code') or '') in RESENDABLE) for row in rows)


def revisions_for(source_id, revisions, owner):
    """next_revision(record_id, hashed) for one envelope: each record from ITS OWN prior revision (climb_record_revisions)
    and the owner's state of it, as assembly does (climb_assembly.assemble). 2026-11-21 13:41-14:45: the climb's were used
    for every record, so the cliff a route's boulder became went at a revision the owner held with other contents:
    "A source revision cannot change its contents" (Gaivota 0907132d; bb0906f4, f3153fdf)."""
    from .climb_assembly import record_revision
    states = {s['record']['id']: s for s in owner.get('records') or []}
    return lambda record_id, hashed: record_revision(revisions.get(record_id), states.get(record_id),
                                                     'rocksuite:' + str(source_id) + ':' + record_id, hashed)


def rock_of(climb):
    """The id of the rock a climb record is on: its climb.rockId, else its parent."""
    fields = climb.get('fields') or {}
    return (fields.get('climb') or {}).get('rockId') or fields.get('parentId')


def as_cliff(record):
    """A rock read as a boulder that a route or pitch climbs, as the assembler delivers it (4cade20): kind CLIFF, only the
    characteristics that apply to a cliff, same id. Its revision is the caller's."""
    from .climbing_core import characteristic_applies
    fields = copy.deepcopy(record['fields'])
    fields['kind'] = 'CLIFF'
    fields['characteristics'] = [c for c in fields.get('characteristics') or []
                                 if characteristic_applies('cliff', c.get('key'))]
    return {**{k: v for k, v in record.items() if k not in ('revision', 'fields')}, 'fields': fields}


def rock_kind_corrected(db, payload, mine, record, wire_digest):
    """At seal: the one kind change a retraction may carry. The climb's own rock, a BOULDER in the head, sent as a CLIFF:
    either exactly the head's rock converted (as_cliff) or the CLIFF revision the owner has already accepted."""
    climb = next((r for r in payload['records'] if r['id'] == payload['climbId']), None)
    if not climb or climb['fields'].get('kind') not in ROPED or rock_of(climb) != record['id']:
        return False
    if mine['fields'].get('kind') != 'BOULDER' or record['fields'].get('kind') != 'CLIFF':
        return False
    if _unhash(record) == as_cliff(mine):
        return True
    row = db.execute('SELECT accepted_revision,content_sha256 FROM climb_record_revisions WHERE source_id=%s AND record_id=%s',
                     (payload['sourceId'], record['id'])).fetchone()
    return bool(row and row['accepted_revision'] == record.get('revision') and row['content_sha256'] == wire_digest(_unhash(record)))


def build(base, head, held, revisions, *, next_revision, newer=None, current=None, now=None, stable_id, wire_digest,
          delivery_key=None):
    """The re-delivery envelope for one climb (retraction, context refresh, or both), or (None, reason).

    base: the delivered outbox payload the owner's head names; head: the owner's head for the climb; held:
    [(fact_id, field, value)] for the climb's subject; revisions: {record_id: climb_record_revisions row} for this
    source; next_revision(record_id, hashed): the record revision to send (climb_assembly.record_revision); newer:
    {(record_id, revision): record} content of context records delivered since (by a sibling); current: a newer
    delivered payload of a sibling climb in the same sector whose walks differ: its access and containers replace this
    climb's, and the ones it no longer carries are released (Ponta Atlântica, 2026-11-21: 4 routes held on unverified
    values kept 7 stale walks pinned, so users saw 11 instead of 4)."""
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
    swap, why = refreshed(base, current)
    if not removed and not swap:
        return None, why if current and why else 'nothing_held'
    if removed and not only_removals(climb['fields'], fields):
        return None, 'not_removal_only'
    if isinstance(fields.get('unverified'), list):
        fields['unverified'] = [u for u in fields['unverified'] if not (
            isinstance(u, dict) and u.get('path') == 'roped.gearNotes' and not (fields.get('roped') or {}).get('gearNotes'))]
    records = []
    rock_id = rock_of(climb) if climb['fields'].get('kind') in ROPED else None
    converted = []
    for record in base['records']:
        if record['id'] == climb['id']:
            changed = {**_unhash(record), 'fields': fields}
            records.append({**changed, 'revision': next_revision(record['id'], wire_digest(changed))})
            continue
        if swap is not None and record['fields']['kind'] in REFRESHED:
            continue  # replaced by the sector's current context below
        if 'referenceRevision' in record:
            return None, 'context_reference'
        row = revisions.get(record['id'])
        if not row or row.get('accepted_revision') is None or row['revision'] != row['accepted_revision']:
            return None, 'context_unsettled'
        if row['revision'] == record['revision'] and row['content_sha256'] == wire_digest(_unhash(record)):
            accepted = record
        else:
            moved = (newer or {}).get((record['id'], row['revision']))
            if moved is None or wire_digest(_unhash(moved)) != row['content_sha256']:
                return None, 'context_moved'
            accepted = {**_unhash(moved), 'revision': row['revision']}
        if record['id'] == rock_id and accepted['fields'].get('kind') == 'BOULDER':
            # The owner refuses a route on a boulder (climb_rock_kind_mismatch, core 2.6.3): the rock goes as the assembler
            # delivers it since 4cade20, a cliff on the same id at its next revision (Gaivota, 2026-11-21 13:41).
            cliff = as_cliff(accepted)
            accepted = {**cliff, 'revision': next_revision(record['id'], wire_digest(cliff))}
            converted.append(record['id'])
        records.append(accepted)
    for record in (swap or {}).values():
        # The sibling's records exactly as the owner accepted them: nothing of them is asserted anew.
        row = revisions.get(record['id'])
        if not row or row.get('accepted_revision') is None or row['revision'] != row['accepted_revision'] \
                or row['revision'] != record.get('revision') or row['content_sha256'] != wire_digest(_unhash(record)):
            return None, 'context_unsettled'
        records.append(record)
    sent = {r['id'] for r in records}
    pinned = head.get('context_ids') or [r['id'] for r in base['records'] if r['id'] != climb['id']]
    released = sorted(str(i) for i in pinned if str(i) not in sent and str(i) != str(climb['id'])) if swap else []
    held_ids = sorted({str(f) for f, field, value in held
                       if any(r['field'] == field and r['value'] == (value or '').strip() for r in removed)})
    used = sorted((str(r['id']), (revisions.get(r['id']) or {}).get('accepted_revision'), (revisions.get(r['id']) or {}).get('content_sha256'))
                  for r in records if r['id'] != climb['id'])
    identifier = stable_id(base['sourceDocumentId'], base['climbId'], 'retraction', str(base['revisionId']),
                           wire_digest([_unhash(r) | {'revision': r['revision']} for r in records]),
                           wire_digest({'rows': used, 'cliffs': sorted(converted)}))
    revision = int(head['revision']) + 1
    key = stable_id(identifier, 'delivery', str(revision), wire_digest(records))
    key = delivery_key(key) if delivery_key else key
    # The owner's delivery schema is strict about optional keys: `withdrawal` is an object or ABSENT (never null, and an UPSERT
    # never carries one), `retireLegacyContext` is a required array (a retraction retires nothing). 2026-11-21 13:03: every
    # envelope carried withdrawal: null from a head without one, and validateGraph refused all 10 at --apply.
    payload = {**{k: v for k, v in copy.deepcopy(base).items() if k != 'withdrawal'}, 'idempotencyKey': key, 'revision': revision,
               'revisionId': stable_id(key, 'revision'), 'previousRevisionId': head['revision_id'], 'operation': 'UPSERT',
               'records': records, 'releaseContextIds': released, 'retireLegacyContext': [],
               'assembly': {**base['assembly'], 'id': identifier,
                            'dependencySha256': wire_digest({'retraction': base['revisionId'], 'held': held_ids,
                                                             **({'context': current['revisionId']} if swap else {})}),
                            'completedAt': (now or datetime.now(timezone.utc)).isoformat()}}
    retraction = {'policy': POLICY, 'baseRevisionId': str(base['revisionId']), 'heldFactIds': held_ids, 'removed': removed,
                  **({'rockAsCliff': converted} if converted else {}),
                  **({'contextFrom': {'revisionId': str(current['revisionId'])}, 'released': released} if swap else {})}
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


HEADS_SQL = '''SELECT DISTINCT ON (o.source_id, o.climb_id) o.source_id::text source_id, o.climb_id, o.delivered_at,
      o.payload->>'operation' op,
      (SELECT coalesce(x->'fields'->'climb'->>'sectorId', x->'fields'->>'sectorId') FROM jsonb_array_elements(o.payload->'records') x
        WHERE x->>'id'=o.climb_id) sector,
      ARRAY(SELECT x->>'id' FROM jsonb_array_elements(o.payload->'records') x
        WHERE x->'fields'->>'kind' IN ('APPROACH','PATH_SEGMENT','PARKING') ORDER BY 1) access
    FROM climb_outbox o JOIN sources s ON s.id=o.source_id AND s.retired_at IS NULL
    WHERE o.state='delivered' ORDER BY o.source_id, o.climb_id, o.revision DESC'''
WORK_SQL = '''SELECT w.id::text work,w.source_id::text source_id,w.version_id::text version_id,w.climb_id::text climb_id
    FROM climb_work w JOIN versions v ON v.id=w.version_id AND v.current
    WHERE w.source_id=%s AND w.climb_id=ANY(%s) AND w.state NOT IN ('ready','queued','running','withdrawn','superseded')'''


def stale_heads(heads):
    """(source_id, climb_id) of delivered UPSERT heads whose walks differ from a newer delivered head in their sector."""
    newest = {}
    for h in heads:
        if h['op'] != 'UPSERT' or not h['sector']:
            continue
        key = (h['source_id'], h['sector'])
        if key not in newest or h['delivered_at'] > newest[key]['delivered_at']:
            newest[key] = h
    return sorted((h['source_id'], h['climb_id']) for h in heads if h['op'] == 'UPSERT' and h['sector']
                  and (n := newest[(h['source_id'], h['sector'])])['climb_id'] != h['climb_id']
                  and n['delivered_at'] > h['delivered_at'] and sorted(n['access'] or []) != sorted(h['access'] or []))


def refresh_candidates(db):
    """Candidate rows (as CANDIDATES_SQL's) for climbs whose delivered head pins walks a newer sibling head replaced."""
    from collections import defaultdict
    by_source = defaultdict(list)
    for source_id, climb_id in stale_heads(db.execute(HEADS_SQL).fetchall()):
        by_source[source_id].append(climb_id)
    rows = []
    for source_id, climbs in sorted(by_source.items()):
        rows += db.execute(WORK_SQL, (source_id, climbs)).fetchall()
    return sorted(rows, key=lambda r: r['climb_id'])


def candidates(db):
    """Climbs to judge: those carrying a held value, then those pinning replaced walks, each once."""
    seen, rows = set(), []
    for row in [*db.execute(CANDIDATES_SQL).fetchall(), *refresh_candidates(db)]:
        if row['climb_id'] not in seen:
            seen.add(row['climb_id'])
            rows.append(row)
    return rows


def plan(db, row, owner):
    """(envelope, None) or (None, reason) for one candidate climb."""
    from .climb_assembly import delivery_key, payload_basis, record_revision, stable_id, wire_digest
    if db.execute("SELECT 1 FROM climb_outbox WHERE source_id=%s AND climb_id=%s AND state IN ('pending','waiting')",
                  (row['source_id'], row['climb_id'])).fetchone():
        return None, 'delivery_in_flight'
    base_row = db.execute('''SELECT id,payload,receipt,delivered_at,version_id,assembly_id FROM climb_outbox WHERE source_id=%s
        AND climb_id=%s AND state='delivered' ORDER BY revision DESC LIMIT 1''', (row['source_id'], row['climb_id'])).fetchone()
    if not base_row:
        return None, 'no_complete_delivery'
    # A held value is retracted from a complete delivery only (as designed); an incomplete head still pins its sector's
    # walks, so its context is refreshed all the same, with nothing retracted.
    complete = bool((base_row['receipt'] or {}).get('complete'))
    if complete and _clean.get(row['climb_id']) == str(base_row['id']):
        return None, 'nothing_held'
    base = base_row['payload']
    climb = next((r for r in base['records'] if r['id'] == base['climbId']), None)
    subjects = {s.get('subjectId') for s in ((climb or {}).get('fields') or {}).get('sources') or [] if s.get('subjectId')}
    held = held_for(db, row['version_id'], subjects) if subjects and complete else []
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
    current = current_context(db, row['source_id'], base, base_row)
    if not complete and not current:
        return None, 'no_complete_delivery'
    if current:
        ids += [r['id'] for r in current['payload']['records'] if r['id'] not in ids]
        revisions.update({str(r['record_id']): dict(r) for r in db.execute(
            'SELECT * FROM climb_record_revisions WHERE source_id=%s AND record_id=ANY(%s)', (row['source_id'], ids)).fetchall()})
    head = payload_basis(owner, base['climbId'])
    envelope, reason = build(
        base, head, held, revisions, newer=newer, current=current['payload'] if current else None,
        stable_id=stable_id, wire_digest=wire_digest, next_revision=revisions_for(row['source_id'], revisions, owner),
        delivery_key=lambda key: delivery_key(db, key))
    if reason == 'nothing_held' and complete and not current:
        _clean[row['climb_id']] = str(base_row['id'])
    if envelope:
        lost = lost_directions(base['records'], envelope['payload']['records'],
                               lambda text: still_read(db, row['version_id'], text))
        if lost:
            # Directions the reading still states and nothing in this delivery carries stay where the owner holds them
            # (sidecar-e7, 2026-11-22: Baía dos Náufragos's five "Approach" records hold guide directions; one of them,
            # L.S.D.'s "Através do caminho de acesso, contornando a parede.", is carried by no current candidate).
            return None, 'directions_not_carried'
        envelope.update(base_row=base_row, **({'context_row': current} if current and 'contextFrom' in envelope['retraction'] else {}))
    return envelope, reason


DIRECTION_KINDS = ('APPROACH', 'PARKING')
DIRECTION_FIELDS = ('access', 'source_access', 'approach', 'description', 'source_description', 'source_notes')
LABEL = re.compile(r'^(?:Access|Approach|Description|Notes|Hazards|History|Restrictions): ')


def _plain(text):
    return re.sub(r'\s+', ' ', text).strip().lower()


def lost_directions(before, after, read):
    """Ids of walk and parking records the owner holds in ``before`` that ``after`` drops while their written directions
    are still read (``read(text)``) and no record of ``after`` carries them. A text the reading no longer states may go."""
    kept = {record['id'] for record in after}
    carried = _plain(' \n '.join(((record.get('fields') or {}).get('description') or '') for record in after))
    lost = []
    for record in before:
        fields = record.get('fields') or {}
        if record['id'] in kept or fields.get('kind') not in DIRECTION_KINDS:
            continue
        paragraphs = [LABEL.sub('', p).strip() for p in (fields.get('description') or '').split('\n\n')]
        if any(p and _plain(p) not in carried and read(p) for p in paragraphs):
            lost.append(record['id'])
    return lost


def still_read(db, version_id, text):
    """The current reading of the version still states this text as a place's written statement."""
    plain = _plain(text)
    probe = plain[:60]
    for row in db.execute('''SELECT f.value#>>'{}' text FROM facts f WHERE f.version_id=%s AND f.field=ANY(%s)
            AND NOT f.superseded AND NOT f.removed AND jsonb_typeof(f.value)='string'
            AND regexp_replace(lower(f.value#>>'{}'),'\\s+',' ','g') LIKE %s LIMIT 20''',
            (version_id, list(DIRECTION_FIELDS), '%' + probe.replace('%', r'\%').replace('_', r'\_') + '%')).fetchall():
        if plain in _plain(row['text']):
            return True
    return False


def current_context(db, source_id, base, base_row):
    """The newest delivered UPSERT of another climb of this source in the same sector, delivered after this climb's
    head ({id, payload}), or None. Its context is what the owner already holds as the sector's current walks."""
    climb = next((r for r in base['records'] if r['id'] == base['climbId']), None)
    sector = sector_of(climb) if climb else None
    if not sector:
        return None
    return db.execute('''SELECT o.id::text id, o.payload FROM climb_outbox o WHERE o.source_id=%s AND o.state='delivered'
        AND o.payload->>'operation'='UPSERT' AND o.climb_id<>%s AND o.delivered_at>%s
        AND o.payload->'records' @> %s::jsonb ORDER BY o.delivered_at DESC LIMIT 1''',
        (source_id, base['climbId'], base_row['delivered_at'], Jsonb([{'id': sector}]))).fetchone()


def enqueue_retraction(db, envelope):
    """Write the retraction's assembly and queue its delivery through the ordinary outbox (owner rules included)."""
    from .climb_assembly import queue, wire_digest
    payload, base_row = envelope['payload'], envelope['base_row']
    # The same retraction is sent once: delivered, waiting or refused by the owner, it is not sent again until what it was
    # built from changes, which gives it another identity. Superseded by our own seal, the next plan may send it (already_sent).
    if already_sent(db.execute('SELECT state,error_code FROM climb_outbox WHERE assembly_id=%s', (envelope['identifier'],)).fetchall()):
        return False
    subject = db.execute('SELECT subject_id FROM climb_assemblies WHERE id=%s', (base_row['assembly_id'],)).fetchone()
    climb = next(r for r in payload['records'] if r['id'] == payload['climbId'])
    candidate = {'records': [{k: v for k, v in r.items() if k != 'revision'} for r in payload['records']], 'dependencies': [],
                 'evidenceRevisionIds': [], 'retraction': {**envelope['retraction'], 'baseOutboxId': str(base_row['id']),
                                                           **({'contextOutboxId': envelope['context_row']['id']} if envelope.get('context_row') else {})}}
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
    from . import pdf_access_correction
    retraction = candidate['retraction']
    if retraction.get('policy')==pdf_access_correction.POLICY:
        pdf_access_correction.verify(db,row,candidate)
        return
    base = db.execute("SELECT payload FROM climb_outbox WHERE id=%s AND state='delivered'", (retraction['baseOutboxId'],)).fetchone()
    if not base or str(base['payload']['revisionId']) != retraction['baseRevisionId']:
        raise EvidenceChanged('retraction_base')
    ids = retraction['heldFactIds']
    still = db.execute(f'''SELECT f.id::text id,f.field,btrim(f.value#>>'{{}}') value FROM facts f
        WHERE f.id=ANY(%s::uuid[]) AND {held_sql('f')}''', (ids,)).fetchall() if ids else []
    if sorted(r['id'] for r in still) != sorted(ids):
        raise EvidenceChanged('retraction_hold_lifted')
    payload = row['payload']
    before = next(r for r in base['payload']['records'] if r['id'] == payload['climbId'])['fields']
    after = next(r for r in payload['records'] if r['id'] == payload['climbId'])['fields']
    expected = retract(before, [(r['field'], r['value']) for r in still])
    if expected is None or (still and not only_removals(before, after)) or \
            {k: v for k, v in expected[0].items() if k != 'unverified'} != {k: v for k, v in after.items() if k != 'unverified'}:
        raise EvidenceChanged('retraction_content')
    verify_context(db, payload, base['payload'], retraction)


def verify_context(db, payload, base, retraction):
    """At seal: every record but the climb is the base delivery's (its own rock, or context at a sibling's newer
    revision), or, for a context refresh, exactly the sibling delivery's access and containers, still delivered; and only
    records the climb's head held are released."""
    from .climb_assembly import EvidenceChanged, wire_digest
    mine = {r['id']: r for r in base['records']}
    theirs = {}
    if retraction.get('contextOutboxId'):
        source = db.execute("SELECT payload FROM climb_outbox WHERE id=%s AND state='delivered'", (retraction['contextOutboxId'],)).fetchone()
        if not source or str(source['payload']['revisionId']) != retraction['contextFrom']['revisionId']:
            raise EvidenceChanged('refresh_context_source')
        theirs = {r['id']: r for r in source['payload']['records']
                  if r['id'] != source['payload']['climbId'] and r['fields']['kind'] in REFRESHED}
    for record in payload['records']:
        if record['id'] == payload['climbId']:
            continue
        if theirs and record['fields']['kind'] in REFRESHED:
            if theirs.get(record['id']) != record:
                raise EvidenceChanged('refresh_context_content')
        elif record['id'] not in mine or (mine[record['id']]['fields']['kind'] != record['fields']['kind']
                                          and not rock_kind_corrected(db, payload, mine[record['id']], record, wire_digest)):
            raise EvidenceChanged('retraction_context')
    if theirs and sorted(r for r in theirs) != sorted(r['id'] for r in payload['records'] if r['id'] in theirs):
        raise EvidenceChanged('refresh_context_content')
    released = set(payload.get('releaseContextIds') or [])
    if not released <= set(mine) or released & {r['id'] for r in payload['records']}:
        raise EvidenceChanged('refresh_release')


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


def graph_refusal(envelope, owner):
    """The owner's rules on this envelope, as queue() runs them (the real compiler's validateGraph): None when it passes,
    else 'validate_refused:<detail>'. A preview that passes must mean the apply passes (13:03: it did not)."""
    from .climb_assembly import compiler
    try:
        compiler('validateGraph', {'payload': envelope['payload'], 'snapshot': owner})
    except ValueError as error:
        return 'validate_refused:' + str(getattr(error, 'detail', None) or error)[:300]
    return None


def rotated(rows, after):
    """Candidates in climb-id order, starting after ``after`` and wrapping."""
    rows = sorted(rows, key=lambda r: r['climb_id'])
    start = next((i for i, r in enumerate(rows) if after is not None and r['climb_id'] > after), 0)
    return rows[start:] + rows[:start]


def preview(db, *, snapshot=None, limit=None, climbs=()):
    """What a pass would queue, written nowhere: [{climbId, outcome, revision?, removed?, contextMoved?}]. climbs: id
    prefixes to look at only those. Every candidate is judged unless limit says otherwise."""
    if snapshot is None:
        from .climb_assembly import snapshot
    owners, out = {}, []
    rows = [r for r in candidates(db) if not climbs or any(r['climb_id'].startswith(c) for c in climbs)]
    for row in rows[:limit] if limit is not None else rows:
        if row['source_id'] not in owners:
            owners[row['source_id']] = snapshot(row['source_id'])
        envelope, reason = plan(db, row, owners[row['source_id']])
        if envelope is None:
            out.append({'climbId': row['climb_id'], 'work': row['work'], 'outcome': reason})
            continue
        refused = graph_refusal(envelope, owners[row['source_id']])
        if refused:
            out.append({'climbId': row['climb_id'], 'work': row['work'], 'outcome': refused})
            continue
        climb = next(r for r in envelope['payload']['records'] if r['id'] == envelope['payload']['climbId'])
        base = envelope['base_row']['payload']
        moved = [r['id'] for r, b in zip(envelope['payload']['records'], base['records']) if r['id'] != climb['id'] and r != b]
        out.append({'climbId': row['climb_id'], 'work': row['work'], 'outcome': 'would_queue',
                    'revision': envelope['payload']['revision'], 'climbRecordRevision': climb['revision'],
                    'removed': envelope['retraction']['removed'], 'gearNotes': (climb['fields'].get('roped') or {}).get('gearNotes'),
                    'contextMoved': moved, 'released': envelope['payload']['releaseContextIds'],
                    'contextFrom': envelope['retraction'].get('contextFrom')})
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
    rows = rotated(candidates(db), _cursor['after'])
    for row in rows:
        if len(queued) >= PER_PASS or reads >= READS_PER_PASS:
            break
        if row['source_id'] not in owners:
            owners[row['source_id']] = snapshot(row['source_id'])
        reads += 1
        _cursor['after'] = row['climb_id'] if reads < len(rows) else None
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


def apply_climbs(db, prefixes, by, request_id, *, snapshot=None):
    """Plan and queue the named climbs now, an urgent case not waiting for the rotation: switched on, audited, only those
    climbs. Returns [(climb_id, outcome)]."""
    from .db import audit
    if not enabled(db):
        raise ValueError('retraction_switch_off')
    if not by or not request_id or not prefixes:
        raise ValueError('retraction_apply_incomplete')
    if snapshot is None:
        from .climb_assembly import snapshot
    owners, judged, queued = {}, [], []
    for row in candidates(db):
        if not any(row['climb_id'].startswith(prefix) for prefix in prefixes):
            continue
        if row['source_id'] not in owners:
            owners[row['source_id']] = snapshot(row['source_id'])
        envelope, reason = plan(db, row, owners[row['source_id']])
        if envelope is None:
            judged.append((row['climb_id'], reason))
            continue
        try:
            with db.transaction():
                done = enqueue_retraction(db, envelope)
        except ValueError as error:
            # As maintain() does: one climb the owner's rules refuse is that climb's outcome, never the whole apply's.
            judged.append((row['climb_id'], 'refused:' + str(error) + (':' + str(error.detail)[:300] if getattr(error, 'detail', None) else '')))
            continue
        judged.append((row['climb_id'], 'queued' if done else 'already_queued'))
        if done:
            queued.append({'climbId': row['climb_id'], 'work': row['work'], 'revision': envelope['payload']['revision'],
                           **envelope['retraction']})
    audit(db, None, QUEUED, RESOURCE, {'climbs': queued, 'policy': POLICY, 'by': by, 'requestId': request_id,
                                       'named': list(prefixes), 'judged': [list(j) for j in judged]})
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
    parser.add_argument('--climb', action='append', default=[], help='with --preview or --apply: a climb id prefix; repeat')
    parser.add_argument('--apply', action='store_true', help='queue the named --climb climbs now (switched on, audited)')
    args = parser.parse_args(argv)
    with connect() as db:
        if args.switch:
            switch(db, args.switch == 'on', args.by, args.request)
            print(json.dumps({'retraction': enabled(db)}))
        elif args.apply:
            print(json.dumps(apply_climbs(db, tuple(args.climb), args.by, args.request), indent=2, default=str))
        elif args.preview:
            db.execute('SET TRANSACTION READ ONLY')
            total = sum(1 for r in candidates(db) if not args.climb or any(r['climb_id'].startswith(c) for c in args.climb))
            out = preview(db, climbs=tuple(args.climb))
            print(json.dumps({'judged': len(out), 'of': total, 'wouldQueue': sum(1 for o in out if o['outcome'] == 'would_queue'),
                              'climbs': out}, indent=2, ensure_ascii=False, default=str))
            db.rollback()
        else:
            print(json.dumps({'retraction': enabled(db)}))


if __name__ == '__main__':
    main()
