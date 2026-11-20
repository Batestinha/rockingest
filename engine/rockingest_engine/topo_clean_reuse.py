"""Move obsolete pending photo work to existing independently cleaned pixels.

The new line subset still needs a native whole-photo review. Original inputs,
completed receipts, paid replies and the greatest reserved repair round remain.
"""
import copy
import time

from psycopg.types.json import Jsonb

from .operation_modes import unattended_sql
from .db import add_unit, audit
from .fact_revisions import wire_digest

POLICY = 'late-clean-photo-reuse-v1'
MAX_CHAIN_UNITS = 512
SWEEP_SECONDS = 60
_swept = [float('-inf')]
_after_ordinal = [0]


def key(root):
    return wire_digest([root, POLICY])


def recover(db, version_id, root):
    from . import climb_topos, topo_cleanup_recovery as recovery
    if not db.execute('''SELECT v.id FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND v.current AND s.retired_at IS NULL AND '''+unattended_sql()+'''
        FOR NO KEY UPDATE OF v SKIP LOCKED''', (version_id,)).fetchone():
        return None
    base = db.execute('''SELECT * FROM units WHERE version_id=%s
        AND kind='climb_topo_cleanup' AND input_key=%s''', (version_id, root)).fetchone()
    if not base or base['input'].get('reusePreparationId'):
        return False
    data = base['input']
    if root != climb_topos.key(data['assetId'], data['lines']):
        return False
    if db.execute('''SELECT 1 FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'
        AND input_key=%s''', (version_id, key(root))).fetchone():
        return False
    retained = climb_topos.reusable(db, version_id, data['assetId'])
    if not retained or retained['input'].get('originalSha256') != data['originalSha256']:
        return False
    # Do not give the same reviewed pixels another independent verdict when
    # this root already uses them, or when its own lines are already proven.
    if {wire_digest(line) for line in data['lines']} <= {wire_digest(line) for line in retained['input']['lines']}:
        return False
    # The cleanup worker has no per-unit workflow while painting. Its existing
    # advisory lock also protects it from supersession by this transaction.
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('climb-topo-cleanup',0)) held").fetchone()['held']:
        return None
    rows = db.execute('''SELECT id,ordinal,kind,workflow_id,receipt IS NOT NULL completed,
        coalesce((input->>'repairRound')::int,0) repair_round,
        input#>>'{escalation,policy}' escalation_policy
        FROM units WHERE version_id=%s AND kind IN ('climb_topo_cleanup','climb_topo_verify')
        AND input->>'assetId'=%s AND (input_key=%s OR input->>'cleanupRootKey'=%s)
        ORDER BY ordinal LIMIT %s''',
        (version_id, data['assetId'], root, root, MAX_CHAIN_UNITS + 1)).fetchall()
    if not rows or len(rows) > MAX_CHAIN_UNITS:
        return False
    pending = [row for row in rows if not row['completed']]
    if not pending:
        return False
    # Claim pending rows before inspecting attempts. Failed/partial replies
    # remain immutable; a running call or retained success must finish first.
    locked = db.execute('''SELECT id,workflow_id FROM units WHERE id=ANY(%s::uuid[])
        AND receipt IS NULL FOR UPDATE SKIP LOCKED''', ([row['id'] for row in pending],)).fetchall()
    if len(locked) != len(pending) or any(row['workflow_id'] and not row['workflow_id'].startswith('retry:') for row in locked):
        return None
    if db.execute('''SELECT 1 FROM agent_attempts WHERE unit_id=ANY(%s::uuid[])
        AND state IN ('running','succeeded') LIMIT 1''', ([row['id'] for row in pending],)).fetchone():
        return None
    latest = max(rows, key=lambda row: (row['repair_round'], row['escalation_policy'] == recovery.ESCALATION_POLICY, row['ordinal']))
    previous = db.execute('SELECT input FROM units WHERE id=%s', (latest['id'],)).fetchone()['input']
    if (previous.get('originalSha256') != data['originalSha256'] or previous.get('imageBlob') != data['imageBlob']
            or previous.get('lines') != data['lines'] or not 0 <= latest['repair_round'] <= recovery.rounds(previous)):
        return False
    next_data = {name: copy.deepcopy(value) for name, value in previous.items() if name not in
                 ('result', 'cleanupId', 'images', 'topoVerification', 'sourceLineRegistration', 'reusePreparationId')}
    next_data.update(cleanupRootKey=root, cleanupReusePolicy=POLICY,
                     reusePreparationId=str(retained['id']), previousCleanupWorkId=str(latest['id']),
                     repairRound=latest['repair_round'])
    identifier = add_unit(db, version_id, 'climb_topo_cleanup', key(root), next_data)
    db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
        WHERE id=ANY(%s::uuid[]) AND receipt IS NULL''', (Jsonb({
            'replannedCleanPhoto': str(identifier), 'reusedVerificationId': str(retained['id']),
            'policy': POLICY, 'acceptedCoverage': False}), [row['id'] for row in pending]))
    audit(db, None, 'topo.clean_pixels_replanned', base['id'], {
        'policy': POLICY, 'workId': str(identifier), 'reusedVerificationId': str(retained['id']),
        'supersededPendingUnits': [str(row['id']) for row in pending],
        'repairRound': latest['repair_round'], 'acceptedCoverage': False, 'budgetReset': False})
    from .climb_assembly import request
    request(db, version_id, asset_id=data['assetId'])
    return True


def sweep(db, *, clock=time.monotonic):
    if clock() - _swept[0] < SWEEP_SECONDS:
        return 0
    _swept[0] = clock()
    from .climb_work import preparation_sql
    # The requirement ledger supplies a small discovery hint; recover() still
    # binds the actual native proof. Avoid scanning all retained unit receipts
    # for each sweep. plan() also handles proofs arriving before this projection.
    query = '''WITH clean AS MATERIALIZED (
        SELECT DISTINCT r.version_id,r.input->>'assetId' asset_id
        FROM climb_requirements r JOIN versions v ON v.id=r.version_id AND v.current
        JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE r.kind='photo-preparation' AND r.receipt ? 'preparation'), pending AS MATERIALIZED (
        SELECT u.id,u.ordinal FROM units u
        WHERE u.receipt IS NULL AND u.kind IN ('climb_topo_cleanup','climb_topo_verify')
        AND u.ordinal>%s AND u.version_id IN (SELECT version_id FROM clean)
        ORDER BY u.ordinal LIMIT 64)
        SELECT u.version_id,coalesce(u.input->>'cleanupRootKey',u.input_key) root,u.ordinal,
        (NOT u.input ? 'cleanupReusePolicy'
         AND coalesce((u.version_id,u.input->>'assetId') IN (SELECT version_id,asset_id FROM clean),false)
         AND ''' + preparation_sql() + ''') eligible
        FROM pending p JOIN units u ON u.id=p.id ORDER BY p.ordinal'''
    rows = db.execute(query, (_after_ordinal[0],)).fetchall()
    if not rows and _after_ordinal[0]:
        _after_ordinal[0] = 0
        rows = db.execute(query, (0,)).fetchall()
    seen, queued = set(), 0
    for row in rows:
        # Bound JSON reads before matching assets and requirements. Even a full
        # page of unrelated jobs must advance the cursor toward later roots.
        if not row['eligible']:
            _after_ordinal[0] = row['ordinal']
            continue
        root = (str(row['version_id']), row['root'])
        if root not in seen and len(seen) >= 4:
            break
        _after_ordinal[0] = row['ordinal']
        if root not in seen:
            seen.add(root)
            queued += recover(db, *root) is True
    return queued
