"""Durable technical continuations. Only native verifiers can settle evidence.

Waiting for a busy reading is not a failed semantic attempt. Every caller uses
the same persisted intent, and maintenance re-enters the native planner after
contention, process loss or a changed dependency without resetting its budget.
"""
from psycopg.types.json import Jsonb

from .db import audit, digest, stable_id
from .climb_requirements import current_generation_sql

POLICY = 'operational-recovery-v1'
WAIT_CODES = ('recheck_work_in_progress', 'recheck_requires_interpretation', 'recheck_requires_existing_claims')
# The assembly planners own these contracts. A new kind must opt into a
# handler; an unrecognized blocker cannot masquerade as running recovery.
ASSEMBLY_KINDS = frozenset(('source-evidence', 'source-discovery', 'native', 'owner-record',
    'photo-preparation', 'media-staging', 'climb-inventory', 'climb-inventory-rocks',
    'inventory-recheck', 'guide-outline', 'omission:name', 'omission:grade',
    'omission:line', 'omission:location', 'omission:photograph', 'omission:protection',
    'omission:approach', 'omission:access', 'omission:description'))


def remember(db, root_id, targets, reason, request_id, *, climb_id=None, escalation=False):
    root = db.execute('SELECT version_id,revision_id FROM interpretation_units WHERE id=%s', (root_id,)).fetchone()
    if not root:
        return None
    db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (root['version_id'],))
    identifier = stable_id(POLICY, root_id, request_id)
    db.execute('''INSERT INTO recovery_intents(id,version_id,root_id,request_id,targets,reason,climb_id,escalation,dependency_revision)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(root_id,request_id) DO NOTHING''',
        (identifier, root['version_id'], root_id, str(request_id), Jsonb(sorted(set(targets))), reason,
         climb_id, escalation, root['revision_id']))
    return identifier


def dispatched(db, identifier, work):
    if identifier and work:
        db.execute('''UPDATE recovery_intents SET state='dispatched',native_work_id=%s,wait_code=NULL,
            next_at=now(),updated_at=now() WHERE id=%s AND state NOT IN ('completed','obsolete')
            AND (state<>'dispatched' OR native_work_id IS DISTINCT FROM %s)''', (work, identifier, work))


def waiting(db, identifier, code):
    if identifier:
        db.execute('''UPDATE recovery_intents SET wait_code=%s,next_at=now()+interval '5 minutes',updated_at=now()
            WHERE id=%s AND state='waiting' AND wait_code IS DISTINCT FROM %s''', (code, identifier, code))


def wake(db, version_id, root_id, climb_id=None):
    # Coalesce with any already outstanding completion. Never invent proof or
    # repeatedly increment generations while a consumer is waiting for a slot.
    ids = db.execute('''UPDATE climb_work w SET generation=greatest(generation,queued_generation+1),updated_at=now()
        WHERE w.version_id=%s AND w.state NOT IN ('withdrawn','superseded') AND generation<=queued_generation
        AND (w.climb_id=%s OR EXISTS(SELECT 1 FROM climb_work_origins o WHERE o.work_id=w.id AND o.root_id=%s)
            OR EXISTS(SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
                WHERE d.work_id=w.id AND d.generation='''+current_generation_sql()+'''
                AND r.input->>'rootId'=%s)) RETURNING w.id''',
        (version_id, climb_id, root_id, str(root_id))).fetchall()
    return [str(row['id']) for row in ids]


def maintain(db):
    from .interpretation import request_claim_recheck, held_marker
    if not db.execute('SELECT 1 FROM settings WHERE id=1 AND NOT paused').fetchone():
        return 0
    rows = db.execute('''SELECT t.*,v.current,s.retired_at,i.revision_id FROM recovery_intents t
        JOIN versions v ON v.id=t.version_id JOIN sources s ON s.id=v.source_id
        JOIN interpretation_units i ON i.id=t.root_id
        WHERE t.state IN ('waiting','dispatched','held') AND t.next_at<=now()
        ORDER BY t.next_at,t.id LIMIT 32''').fetchall()
    count = 0
    for row in rows:
        # Match the version -> root ordering of native result publication.
        if not db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE SKIP LOCKED', (row['version_id'],)).fetchone():
            continue
        current = db.execute('SELECT * FROM recovery_intents WHERE id=%s FOR UPDATE', (row['id'],)).fetchone()
        if not current or current['state'] not in ('waiting','dispatched','held'):
            continue
        state, code = current['state'], current['wait_code']
        if not row['current'] or row['retired_at']:
            state, code = 'obsolete', 'source_version_retired'
        elif db.execute('''SELECT 1 FROM climb_source_rebuilds h JOIN versions v ON v.source_id=h.source_id
                WHERE v.id=%s AND h.released_at IS NULL''', (row['version_id'],)).fetchone():
            code = 'source_rebuild_held'
        elif held_marker(db, row['root_id']):
            state, code = 'held', 'native_review_held'
        elif db.execute("SELECT 1 FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL LIMIT 1",
                        (str(row['root_id']),)).fetchone():
            code = 'recheck_work_in_progress'
        elif state == 'dispatched':
            unit = db.execute('SELECT receipt FROM units WHERE id=%s', (current['native_work_id'],)).fetchone()
            if unit and unit['receipt'] is not None:
                consumers = wake(db, row['version_id'], row['root_id'], row['climb_id'])
                state, code = 'completed', None
                audit(db, None, 'recovery.continuation_completed', row['id'], {'consumers': consumers, 'semanticProof': False})
        else:
            try:
                work = request_claim_recheck(db, row['root_id'], row['targets'], row['reason'], row['request_id'],
                    technical=True, identity=True, include_evidence=True, climb_id=row['climb_id'], escalation=row['escalation'])
                if work:
                    dispatched(db, row['id'], work)
                    count += 1
                    continue
                state, code = 'held', 'native_recovery_bounded'
            except ValueError as error:
                if str(error) not in WAIT_CODES:
                    raise
                code = str(error)
                if code == 'recheck_requires_existing_claims' and row['revision_id'] != row['dependency_revision']:
                    # The old targets ceased to exist. Let current assembly
                    # derive new targets instead of replaying stale claims.
                    wake(db, row['version_id'], row['root_id'], row['climb_id'])
                    state = 'obsolete'
        db.execute('''UPDATE recovery_intents SET state=%s,wait_code=%s,dependency_revision=%s,
            next_at=now()+interval '5 minutes',updated_at=CASE WHEN ROW(state,wait_code) IS DISTINCT FROM ROW(%s,%s)
                THEN now() ELSE updated_at END WHERE id=%s''',
            (state, code, row['revision_id'], state, code, row['id']))
    return count


def track_requirement(db, requirement):
    db.execute('''INSERT INTO requirement_continuations(requirement_id,fingerprint)
        VALUES(%s,%s) ON CONFLICT DO NOTHING''', (requirement['id'], requirement['input_sha256']))
    db.execute('''UPDATE requirement_continuations SET state='waiting',next_at=now()
        WHERE requirement_id=%s AND next_action='wait_current_consumer' AND state='dormant' ''', (requirement['id'],))


def event(db, version_id, *, unit_id=None, root=None, subjects=(), asset=None):
    """Rearm only a dependency actually changed by this native event."""
    db.execute('''UPDATE requirement_continuations t SET state='waiting',next_at=now()
        FROM climb_requirements r WHERE r.id=t.requirement_id AND r.version_id=%s
        AND (%s::uuid=ANY(r.work_ids) OR r.input->>'rootId'=%s OR r.input->'native' ? %s
            OR r.input->>'subjectId'=ANY(%s::text[]) OR r.input->>'assetId'=%s)
        AND (t.state<>'waiting' OR t.next_at>now())''',
        (version_id,unit_id,str(root) if root else None,str(root) if root else '',list(subjects or ()),asset))
    if root:
        db.execute('''UPDATE recovery_intents SET next_at=now() WHERE root_id=%s
            AND state IN ('waiting','dispatched','held') AND next_at>now()''', (root,))


def backfill(db):
    cursor = db.execute('SELECT * FROM recovery_backfill WHERE id=1').fetchone()
    if not cursor or cursor['complete']:
        return
    rows=db.execute('SELECT id,input_sha256 FROM climb_requirements WHERE id>%s ORDER BY id LIMIT 100',
                    (cursor['cursor_id'],)).fetchall()
    for row in rows:
        track_requirement(db,row)
    db.execute('UPDATE recovery_backfill SET cursor_id=%s,complete=%s WHERE id=1',
        (rows[-1]['id'] if rows else cursor['cursor_id'],len(rows)<100))


def requirements(db):
    """All native requirement kinds share ownership/reassessment, not proofs.

    A verifier finishing before attachment is handled just like finishing after
    attachment. Closed native work schedules assembly once; a repeated no-change
    judgment is bounded and remains a visible unresolved requirement.
    """
    if not db.execute('SELECT 1 FROM settings WHERE id=1 AND NOT paused').fetchone():
        return 0
    backfill(db)
    rows = db.execute('''SELECT t.*,r.kind,r.input,r.version_id,r.state AS requirement_state,r.input_sha256,r.work_ids,r.receipt
        FROM requirement_continuations t JOIN climb_requirements r ON r.id=t.requirement_id
        WHERE t.state='waiting' AND t.next_at<=now() ORDER BY t.next_at,t.requirement_id LIMIT 100''').fetchall()
    count = 0
    for row in rows:
        consumers = db.execute('''SELECT w.id FROM climb_dependencies d JOIN climb_work w ON w.id=d.work_id
            JOIN versions v ON v.id=w.version_id AND v.current JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
            WHERE d.requirement_id=%s AND d.blocking AND d.generation='''+current_generation_sql()+'''
            AND w.state NOT IN ('withdrawn','superseded')
            AND NOT EXISTS(SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=s.id AND h.released_at IS NULL)''',
            (row['requirement_id'],)).fetchall()
        roots=sorted(set([row['input']['rootId']] if row['input'].get('rootId') else []) | set(row['input'].get('native',{})))
        # Native requirements predate explicit job links. Follow their exact
        # roots, including a review that queued a repair before it completed.
        linked=db.execute('''SELECT id FROM units WHERE version_id=%s AND receipt IS NULL
            AND input->>'interpretationId'=ANY(%s::text[]) ORDER BY id''', (row['version_id'],roots)).fetchall() if roots else []
        ids=sorted(set(str(i) for i in row['work_ids']) | {str(u['id']) for u in linked})
        if ids != sorted(str(i) for i in row['work_ids']):
            db.execute('UPDATE climb_requirements SET work_ids=%s::uuid[] WHERE id=%s', (ids,row['requirement_id']))
        native = db.execute('SELECT id,receipt,error_code FROM units WHERE id=ANY(%s::uuid[]) ORDER BY id', (ids,)).fetchall()
        revisions=db.execute('SELECT id,revision_id,state,technical_blocker FROM interpretation_units WHERE id=ANY(%s::uuid[]) ORDER BY id', (roots,)).fetchall() if roots else []
        fingerprint = digest([row['input_sha256'],row['requirement_state'],row['receipt'],
            [(str(u['id']),u['receipt']) for u in native],[(str(r['id']),str(r['revision_id']),r['state']) for r in revisions]])
        attempts = row['reassessments'] if fingerprint == row['fingerprint'] else 0
        state, action, detail = 'waiting', 'wait_native_work', None
        proof = row['requirement_state'] in ('verified','absent') and row['receipt'] is not None
        if not consumers:
            state, action = 'dormant', 'wait_current_consumer'
        elif row['kind'] not in ASSEMBLY_KINDS:
            state, action, detail = 'dormant', 'handler_required', 'recovery_handler_missing:'+row['kind']
        elif any(str(u['error_code'] or '').startswith('operator_held:') for u in native):
            action = 'wait_human_hold'
        elif proof or not native or all(u['receipt'] is not None for u in native):
            if proof or attempts < 3:
                db.execute('''UPDATE climb_work SET generation=greatest(generation,queued_generation+1),updated_at=now()
                    WHERE id=ANY(%s::uuid[]) AND generation<=queued_generation''', ([str(w['id']) for w in consumers],))
                attempts += 1
                state, action = ('completed' if proof else 'waiting'), 'reassess_current_evidence'
                count += 1
            else:
                state, action, detail = 'dormant', 'await_changed_evidence', 'recovery_no_independent_progress'
        db.execute('''UPDATE requirement_continuations SET fingerprint=%s,state=%s,next_action=%s,detail=%s,
            reassessments=%s,next_at=now()+interval '5 minutes',updated_at=CASE
                WHEN ROW(fingerprint,state,next_action,detail) IS DISTINCT FROM ROW(%s,%s,%s,%s) THEN now() ELSE updated_at END
            WHERE requirement_id=%s''', (fingerprint,state,action,detail,attempts,fingerprint,state,action,detail,row['requirement_id']))
    return count
