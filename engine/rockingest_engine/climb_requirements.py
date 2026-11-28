"""Versioned completion requirements shared by neighbouring climbs.

This ledger records evidence-backed results; it never grants native acceptance
or fact approval. Its immutable inputs do not include scheduler/assembly state.
"""
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from .db import stable_id
from .fact_revisions import wire_digest

POLICY = 'climb-requirements-v1'
SATISFIED = frozenset(('verified', 'absent'))


class SourceVersionBusy(Exception):
    """The completion can try again after the current source transaction commits."""


def lock_source_version(db, version_id):
    """Serialize proof reads with their verifier, yielding a busy completion lane after one second."""
    lock = 'SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE'
    if db.execute(lock + ' SKIP LOCKED', (version_id,)).fetchone():
        return
    try:
        with db.transaction():
            # Preserve a shorter caller timeout and restore the setting before any proof read.
            prior = int(db.execute("SELECT setting FROM pg_settings WHERE name='lock_timeout'").fetchone()['setting'])
            cap = not prior or prior > 1000
            if cap:
                db.execute("SET LOCAL lock_timeout='1s'")
            db.execute(lock, (version_id,))
            if cap:
                db.execute("SELECT set_config('lock_timeout',%s,true)", (str(prior),))
    except LockNotAvailable as error:
        raise SourceVersionBusy() from error


def current_generation_sql(work='w'):
    """Read the newest attached requirements, not an invocation's queue ticket.

    Enqueue advances queued_generation before that generation has any edges.
    Keep the existing requirements actionable until assembly attaches new ones.
    A completed generation is the lower bound: if it has no requirements, older
    history must not become current again. Sealing still uses an exact manifest.
    """
    return f'''(SELECT current_edge.generation FROM climb_dependencies current_edge
        WHERE current_edge.work_id={work}.id
        AND current_edge.generation BETWEEN {work}.completed_generation
            AND greatest({work}.completed_generation,{work}.queued_generation)
        ORDER BY current_edge.generation DESC LIMIT 1)'''


def identity(version_id, resource, kind, inputs):
    fingerprint = wire_digest({'policy': POLICY, 'kind': kind, 'input': inputs})
    identifier = stable_id(POLICY, version_id, resource, kind, fingerprint)
    return identifier, fingerprint


def lookup(db, version_id, resource, kind, inputs):
    """Read the exact requirement without planning or relinking its work."""
    identifier, _ = identity(version_id, resource, kind, inputs)
    return db.execute('SELECT * FROM climb_requirements WHERE id=%s', (identifier,)).fetchone()


def require(db, version_id, resource, kind, inputs, *, work_ids=()):
    identifier, fingerprint = identity(version_id, resource, kind, inputs)
    # A freshly added unit's id is text; one read back from the database is a UUID.
    work_ids = [str(work) for work in work_ids]
    db.execute('''INSERT INTO climb_requirements(id,version_id,resource_key,kind,input_sha256,input,work_ids)
        VALUES(%s,%s,%s,%s,%s,%s,%s::uuid[]) ON CONFLICT(id) DO NOTHING''',
        (identifier, version_id, resource, kind, fingerprint, Jsonb(inputs), list(work_ids)))
    if work_ids:
        db.execute('''UPDATE climb_requirements SET work_ids=(
            SELECT ARRAY(SELECT DISTINCT x FROM unnest(work_ids||%s::uuid[]) x ORDER BY x))
            WHERE id=%s AND NOT work_ids @> %s::uuid[]''', (list(work_ids), identifier, list(work_ids)))
    return db.execute('SELECT * FROM climb_requirements WHERE id=%s', (identifier,)).fetchone()


def finish(db, identifier, state, *, receipt=None, reason=None):
    if state in SATISFIED and receipt is None:
        raise ValueError('requirement_proof_required')
    current = db.execute('SELECT * FROM climb_requirements WHERE id=%s FOR UPDATE', (identifier,)).fetchone()
    if not current:
        raise ValueError('requirement_not_found')
    if current['receipt'] is not None:
        if state != current['state'] or receipt != current['receipt']:
            raise ValueError('requirement_result_immutable')
        return current
    changed = db.execute('''UPDATE climb_requirements SET state=%s,receipt=%s,reason=%s,updated_at=now()
        WHERE id=%s AND ROW(state,receipt,reason) IS DISTINCT FROM ROW(%s,%s::jsonb,%s) RETURNING *''',
        (state, Jsonb(receipt) if receipt is not None else None, reason, identifier,
         state, Jsonb(receipt) if receipt is not None else None, reason)).fetchone()
    if changed:
        db.execute("UPDATE requirement_continuations SET state='waiting',next_at=now() WHERE requirement_id=%s", (identifier,))
        if state in SATISFIED and current['kind'].startswith('omission:'):
            from .yielded_recovery import settled
            settled(db, current)
        from .progress import mark
        mark(db, 'requirement_' + str(current['kind']) + '_' + state, identifier)
        # Only current consumers are woken. Historical dependency edges remain
        # audit evidence, but cannot re-open a completed unrelated revision.
        db.execute(f'''UPDATE climb_work w SET generation=greatest(generation,queued_generation+1),updated_at=now(),
            last_progress_at=CASE WHEN %s THEN now() ELSE last_progress_at END
            WHERE EXISTS(SELECT 1 FROM climb_dependencies d WHERE d.work_id=w.id
                AND d.generation={current_generation_sql()} AND d.requirement_id=%s)''',
            (state in SATISFIED, identifier))
    return changed or current


def relink_replaced(db, version_id, old_unit, new_unit):
    """A unit closed as replaced (an identity handoff) leaves its requirements to its replacement: they list it too, and
    their current consumers are judged again. Without this the requirement listed only the closed unit, nothing was open
    and nothing woke its climb (Vivendas, Pedra Amarela inventory rechecks, 2026-11-22: their requirements carry no
    rootId, so not even the replacement's completion reached them). Returns the requirement ids relinked."""
    relinked = [str(r['id']) for r in db.execute('''UPDATE climb_requirements
        SET work_ids=ARRAY(SELECT DISTINCT x FROM unnest(work_ids||ARRAY[%s::uuid]) x ORDER BY x)
        WHERE version_id=%s AND %s::uuid=ANY(work_ids) AND NOT %s::uuid=ANY(work_ids) RETURNING id''',
        (str(new_unit), version_id, str(old_unit), str(new_unit))).fetchall()]
    if relinked:
        db.execute(f'''UPDATE climb_work w SET generation=generation+1,updated_at=now()
            WHERE w.state NOT IN ('superseded','withdrawn') AND EXISTS(SELECT 1 FROM climb_dependencies d WHERE d.work_id=w.id
                AND d.generation={current_generation_sql()} AND d.requirement_id=ANY(%s::uuid[]))''', (relinked,))
    return relinked


def attach(db, work_id, generation, requirements, *, blocking=True):
    for requirement in requirements:
        from .recovery_intents import track_requirement
        track_requirement(db, requirement)
        db.execute('''INSERT INTO climb_dependencies(work_id,generation,requirement_id,blocking)
            VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
            (work_id, generation, requirement['id'], blocking))
        # A requirement that used to hold the climb can be released without
        # waiting for a new generation: the existing edge stays on conflict.
        if not blocking:
            db.execute('''UPDATE climb_dependencies SET blocking=false
                WHERE work_id=%s AND generation=%s AND requirement_id=%s AND blocking''',
                (work_id, generation, requirement['id']))


def proofs(db, identifiers):
    ids = sorted(set(str(i) for i in identifiers))
    rows = db.execute('SELECT * FROM climb_requirements WHERE id=ANY(%s::uuid[]) ORDER BY id', (ids,)).fetchall()
    if len(rows) != len(ids) or any(r['state'] not in SATISFIED or r['receipt'] is None for r in rows):
        raise ValueError('climb_requirements_pending')
    return [{'id': str(r['id']), 'inputSha256': r['input_sha256'], 'state': r['state'],
             'receiptSha256': wire_digest(r['receipt'])} for r in rows]


def unit(db, version_id, candidate, resource, kind, inputs, work_ids, receipt=None, *, blocking=True):
    """Join existing durable work; native unit receipts retain truth authority."""
    if not candidate.get('_workId'):
        return None
    requirement = require(db, version_id, resource, kind, inputs, work_ids=work_ids)
    if receipt is not None and requirement['receipt'] is None:
        finish(db, requirement['id'], 'verified', receipt=receipt)
    if candidate.get('_workId'):
        attach(db, candidate['_workId'], candidate['_generation'], [requirement], blocking=blocking)
    return requirement


def manifest(db, work_id, generation):
    ids = [str(r['requirement_id']) for r in db.execute('''SELECT requirement_id FROM climb_dependencies
        WHERE work_id=%s AND generation=%s AND blocking ORDER BY requirement_id''', (work_id,generation))]
    return proofs(db, ids)


def native_status(db, requirement, verified, proof):
    """Reflect current native authority, retaining any former proof as history.

    A new challenge can revoke acceptance without changing the original bytes.
    Only the live native checks can restore it; scheduler state cannot do so.
    """
    if verified and proof and requirement['receipt'] is None:
        finish(db,requirement['id'],'verified',receipt=proof)
    elif requirement['receipt'] is not None:
        db.execute('''UPDATE climb_requirements SET state=%s,reason=%s,updated_at=now()
            WHERE id=%s AND state<>%s''',
            ('verified' if verified else 'blocked',None if verified else 'native_proof_revoked',
             requirement['id'],'verified' if verified else 'blocked'))
