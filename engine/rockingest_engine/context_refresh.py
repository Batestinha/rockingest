"""Delivered climbs whose shared context the owner holds an older reading of are re-assembled, one per context.

Cabo da Roca, 2026-11-20 (assembly parity, fidelity check): climb_work.changed wakes a climb for its own subject and
the subjects its current requirements name, but its assembly reads every dependency: rock, sector, area, region. A
fact approved on the region afterwards (automatic mode from 17:43; lapsed approvals reconfirmed) woke none of the 34
delivered climbs, so the owner kept the older region, areas and rocks (4,079 facts). An undelivered climb heals at its
seal, which refuses changed evidence and wakes it; a delivered one is never sealed again.

A context record has one revision per source (climb_record_revisions), so one delivery carrying its new content
refreshes it at the owner for every climb under it. Each pass therefore finds the context subjects of delivered climbs
with a decision newer than the newest assembly that depends on them, and wakes one delivered climb for each, the
oldest-assembled, at most PER_PASS climbs per EVERY_SECONDS, audited. The climb's ordinary completion re-delivers it,
or records a no-op when the owner already holds exactly that content (climb_assembly.owner_holds); a value removed or
a record released goes out by the ordinary delivery rules. Reads dependencies from delivered climbs' assemblies only.
"""
import time
import uuid

EVERY_SECONDS = 600
PER_PASS = 10
WOKEN = 'climbs.context_refresh'
RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + WOKEN))
_checked = {'at': None}

STALE_SQL = '''WITH delivered AS MATERIALIZED (
    -- Touched since: a completion (or a wake still queued) reads current evidence. Not the assembly's own creation
    -- alone: an assembly id met again (evidence back to an earlier state) keeps its first created_at.
    SELECT w.id,w.version_id,w.subject_id::text subject,greatest(a.created_at,w.updated_at) assembled,a.candidate->'dependencies' deps
    FROM climb_work w JOIN versions v ON v.id=w.version_id AND v.current JOIN sources s ON s.id=w.source_id AND s.retired_at IS NULL
    JOIN climb_assemblies a ON a.id=w.assembly_id
    WHERE w.state='imported' AND w.generation<=w.queued_generation
), uses AS MATERIALIZED (
    SELECT d.id,d.version_id,d.assembled,x.subject FROM delivered d CROSS JOIN LATERAL jsonb_array_elements_text(d.deps) x(subject)
    WHERE x.subject<>d.subject
), newest AS MATERIALIZED (
    SELECT version_id,subject,max(assembled) assembled FROM uses GROUP BY 1,2
), stale AS MATERIALIZED (
    SELECT n.version_id,n.subject,max(dc.created_at) decided FROM newest n
    JOIN source_entity_bindings b ON b.source_subject_id::text=n.subject
    JOIN facts f ON f.subject_key=b.entity_key AND f.version_id=n.version_id AND NOT f.superseded
    JOIN decisions dc ON dc.fact_id=f.id AND dc.created_at>n.assembled
    JOIN decision_requests q ON q.id=dc.request_id AND q.state='committed'
    GROUP BY 1,2
)
SELECT DISTINCT ON (s.version_id,s.subject) s.version_id::text version_id,s.subject,s.decided,u.id::text work
FROM stale s JOIN uses u ON u.version_id=s.version_id AND u.subject=s.subject
ORDER BY s.version_id,s.subject,u.assembled,u.id'''


def stale(db):
    """[{version_id, subject, decided, work}]: each delivered context subject with a later decision, and the delivered
    climb (oldest-assembled) that would carry it."""
    return [dict(row) for row in db.execute(STALE_SQL).fetchall()]


def choose(rows, limit=PER_PASS):
    """The climbs to wake, at most limit, each once however many stale subjects it carries; oldest decision first."""
    chosen, subjects = [], {}
    for row in sorted(rows, key=lambda r: (r['decided'], r['subject'])):
        if row['work'] not in subjects:
            if len(chosen) >= limit:
                continue
            chosen.append(row['work'])
            subjects[row['work']] = []
        subjects[row['work']].append(row['subject'])
    return chosen, subjects


def maintain(db, *, clock=None):
    """From climb_work.maintain: one paced pass. Returns the climbs woken."""
    from .db import audit
    now = (clock or time.monotonic)()
    if _checked['at'] is not None and now - _checked['at'] < EVERY_SECONDS:
        return []
    _checked['at'] = now
    chosen, subjects = choose(stale(db))
    if not chosen:
        return []
    db.execute('UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE id=ANY(%s::uuid[])', (chosen,))
    from .climb_work import count_wake
    count_wake(db, 'context_refresh', len(chosen))
    audit(db, None, WOKEN, RESOURCE, {'climbs': chosen, 'subjects': {w: sorted(s) for w, s in subjects.items() if w in chosen},
                                  'policy': 'context-refresh-v1'})
    return chosen
