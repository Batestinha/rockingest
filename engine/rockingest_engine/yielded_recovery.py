"""A recovery that yielded to a root's work in progress is tried again once that root is idle (ingestion quality, 2026-11-22).

A PRESENT or UNRESOLVED omission answer recovers through the roots that read its pages (climb_assessment.recover_missing).
While such a root is busy the recheck yields (climb_recovery.recheck: recheck_work_in_progress, audited once per pending
key as rocksuite.recheck_pending), and it is retried only when the climb itself is judged again. When the root's work then
finishes without touching the climb's facts, nothing judges the climb again: Dinossauros' 5 climbs waited on
pending_work:location from 11-21 21:36, the sector answer PRESENT (printed rock coordinates, pp. 88/89) while its three
roots were busy, and on 2026-11-22 889 such omission requirements stood pending on 29 idle roots, 41 climbs waiting.

Every RETRY_EVERY_SECONDS, the yields among the last WINDOW audit ids whose root has no open unit wake the climbs of
their still-pending omission requirements, once per (root, pending key, the root's newest completed unit): the re-judge
retries the same idempotent recovery, and a root that is busy again yields again without a second wake.
"""
import time
import uuid

YIELDED = 'rocksuite.recheck_pending'
BUSY = 'recheck_work_in_progress'
RETRIED = 'rocksuite.yielded_recovery_retried'
POLICY = 'yielded-recovery-v1'
WINDOW = 60000          # audit ids: about two days of audit at 2026-11-22 rates
RETRY_EVERY_SECONDS = 600
RETRY_BATCH = 10        # roots per pass
# A busy root re-arms a yield each time it completes another unit; when what it completes cannot satisfy the omission, each
# re-arm woke the same climbs to no effect (b9, 19e live 2026-11-22: root 0c4bbaf1 retried the same 17 keys at 12:02 and
# 12:22, waking 4 then 8 climbs, two of them twice). A (root, key) is retried in at most this many idle states.
MOST_RETRIES = 3
_checked = [float('-inf')]


def due(yields, idle, retried):
    """The yields to retry now: their root is idle, this idle state was not tried for them, and they were tried in fewer
    than MOST_RETRIES idle states.

    ``yields`` are {'root', 'key', 'requestId'}; ``idle`` maps an idle root to its newest completed unit id;
    ``retried`` maps (root, key) to the idle states (newest completed unit ids) already woken."""
    out = []
    for item in yields:
        after = idle.get(item['root'])
        tried = retried.get((item['root'], item['key']), set())
        if after is None or after in tried or len(tried) >= MOST_RETRIES:
            continue
        out.append({**item, 'after': after})
    return out


def maintain(db, *, clock=None):
    """Wake, once per idle state, the climbs whose omission recovery yielded to a root that is now idle; the woken work ids."""
    from .db import audit
    now = (clock or time.monotonic)()
    if now - _checked[0] < RETRY_EVERY_SECONDS:
        return []
    _checked[0] = now
    # The id range first, materialized: with the action in the same scan the planner ANDs it with audit_resource_action_time,
    # whose leading column is resource_id, and reads that whole index (cost 180k on live, 2026-11-22); this is a pkey range.
    rows = db.execute("""WITH recent AS MATERIALIZED (SELECT id, action FROM audit WHERE id > (SELECT coalesce(max(id), 0) FROM audit) - %s)
        SELECT DISTINCT ON (a.resource_id, coalesce(a.details->>'key', a.details->>'requestId'))
            a.resource_id::text root, coalesce(a.details->>'key', a.details->>'requestId') key, a.details->>'requestId' "requestId",
            a.details->'sharedOmission' shared_omission
        FROM recent r JOIN audit a ON a.id=r.id WHERE r.action=%s AND a.details->>'code'=%s
        ORDER BY a.resource_id, coalesce(a.details->>'key', a.details->>'requestId'), a.id DESC""", (WINDOW, YIELDED, BUSY)).fetchall()
    by_root = {}
    for item in rows:
        by_root.setdefault(item['root'], []).append(item)
    ready = []
    ready_roots = 0
    for root in sorted(by_root):
        if db.execute("SELECT 1 FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL LIMIT 1", (root,)).fetchone():
            continue
        last = db.execute("""SELECT id::text FROM units WHERE input->>'interpretationId'=%s AND receipt IS NOT NULL
            ORDER BY completed_at DESC NULLS LAST, id DESC LIMIT 1""", (root,)).fetchone()
        retried = {}
        for row in db.execute("SELECT details FROM audit WHERE resource_id=%s::uuid AND action=%s", (root, RETRIED)).fetchall():
            retried.setdefault((root, row['details'].get('key')), set()).add(row['details'].get('after'))
        items = due(by_root[root], {root: last['id'] if last else ''}, retried)
        if items:
            ready.extend(items)
            ready_roots += 1
            if ready_roots >= RETRY_BATCH:
                break
    woken = []
    for item in ready:
        if shared := item['shared_omission']:
            requirements = [r['id'] for r in db.execute("""SELECT id FROM climb_requirements
                WHERE work_ids @> ARRAY[%s::uuid] AND state='pending' AND input->>'climbId'=%s
                AND kind=ANY(%s)""", (shared['assessmentId'], shared['climbId'], shared['kinds'])).fetchall()]
        else:
            try:
                request = str(uuid.UUID(str(item['requestId'])))
            except ValueError:
                request = None  # A request id that is not a unit's has no omission requirement to wake.
            requirements = [r['id'] for r in db.execute("""SELECT id FROM climb_requirements
                WHERE work_ids @> ARRAY[%s::uuid] AND state='pending' AND starts_with(kind, 'omission:')""", (request,)).fetchall()] if request else []
        work = []
        if requirements:
            # A climb already waiting to be judged again is not bumped a second time (book_reading's rule, sidecar-e7 11-21).
            work = [r['id'] for r in db.execute("""UPDATE climb_work w SET generation=w.generation+1, updated_at=now()
                FROM (SELECT DISTINCT d.work_id FROM climb_dependencies d JOIN climb_work c ON c.id=d.work_id AND c.generation=d.generation
                      WHERE d.requirement_id=ANY(%s::uuid[]) AND c.state IN ('blocked','waiting')) x
                WHERE w.id=x.work_id AND w.generation<=w.completed_generation RETURNING w.id::text id""", (requirements,)).fetchall()]
        audit(db, None, RETRIED, item['root'], {'key': item['key'], 'after': item['after'], 'requestId': item['requestId'],
              'requirements': len(requirements), 'woken': work, 'policy': POLICY})
        woken.extend(work)
    if woken:
        from .climb_work import count_wake
        count_wake(db, 'yielded_recovery', len(woken))
    return woken
