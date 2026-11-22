"""Bounded source interpretation, with progress credit and reserved verification.

Fresh work budgets use semantic review targets, not source block count. Durable
epochs survive retries, new work IDs and deployments; only actual human feedback
starts a new epoch. Historical completion semantics remain unchanged.
"""
import json
import uuid

from psycopg.types.json import Jsonb
from .db import reopen_version

BASE = 16
PER_TEN_TARGETS = 2
CEILING = 40
POLICY = 'semantic-progress-v1'
EXTENSION = 8
MAX_EXTENSIONS = 2
REVIEW_RESERVE = 4
UNVERIFIED = 'Not independently verified within the automatic processing budget.'


def limit(packet):
    return min(CEILING, BASE + PER_TEN_TARGETS * (len(packet['targets']) // 10))


def used(db, row):
    from .connection_health import AUTH_ERRORS
    # Account availability does not consume semantic recovery allowance.
    # Any reported usage, including a mid-session limit, remains in cost metrics.
    return db.execute('''SELECT count(*) AS n FROM agent_attempts a JOIN units u ON u.id=a.unit_id
        WHERE u.input->>'interpretationId'=%s AND (%s::timestamptz IS NULL OR a.created_at>=%s)
        AND coalesce(a.error_code,'') NOT LIKE %s
        AND coalesce(a.error_code,'')<>ALL(%s) AND a.reused_from_id IS NULL''',
        (str(row['id']), row.get('budget_from'), row.get('budget_from'), '%rate_limit%',
         [*AUTH_ERRORS,'agent_credential_busy'])).fetchone()['n']


def spent_root(row):
    """A source whose allowance is gone at its current reading, so review cannot run.

    A technical recheck keeps the original budget, so reopening this source only
    blocks and republishes it again, changing the inputs of every comparison
    that cites it (Cabo 2026-11-02: one root settled 37 times). A review loop
    settled at its current reading is spent the same way; human feedback reopens it.
    """
    if held_reading(row):
        return True
    return row['technical_blocker'] in SPENT or (
        row['settled_reason'] in SPENT and bool(row['settled_revision_id'])
        and str(row['settled_revision_id'])==str(row['revision_id']))


# Review and repair rounds that never converge (2026-11-20). Per-epoch budgets restart with each epoch, and a round
# counts as progress whenever a repair's changed hashes are accepted again, so a root can repeat the same findings for
# ever: Cabo da Roca's 88515cbe asked for a route-table row outside its slice and a region key the comparison rejects,
# 66 reviews and 67 repairs over 13 epochs; the 13 roots of 10 rounds or more took 24% of a day's interpretation calls.
LOOP_REASON = 'interpretation_review_loop'
# Recovery repairs whose own validation keeps failing the same way, while the reviews between them raise nothing, loop
# unseen by repeated_findings (it reads review findings only), by the recovery-plan digest (strategy and revision change
# each lap) and by the cycle id (each review opens a new one): Cabo da Roca 7ae826d1 took 7 recovery repairs 03:25-03:57
# on 2026-11-22, every one ending with identity_not_in_evidence on entity:farolsul and invalid_identity on
# entity:fendaboi_cliff, every review
# between them with 0 findings, and LIFETIME_ROUNDS would have allowed ~8 more (held by hand, audit 1799303).
REPEATED_VALIDATION = 'repeated_validation_errors'
VALIDATION_WINDOW = 3
RECOVERY_LANE = 'recovery'
VALIDATION_HELD = 'interpretation.validation_loop_held'
SPENT = ('interpretation_budget_exhausted', LOOP_REASON, REPEATED_VALIDATION)
# How a source reading that cannot finish ends (completion_policy.settle_root): an exhausted budget, a review loop, a
# repeated recovery plan. 'settle' hands its unverified records over as uncertain; 'hold' (the user, 2026-11-20:
# "hold until marked") publishes none of them and holds the reading visibly, because an uncertain record imports as a
# plain value: packages/climb-assembly reads neither `uncertain` nor its note. Once the apps mark unverified values,
# switching to 'settle' settles every held reading.
SETTLEMENT_MODE = 'interpretation.settlement_mode'
SETTLEMENT_MODES = ('hold', 'settle')
# Its own audit resource, so reading the switch is an index lookup (as access_omission's switch).
SETTLEMENT_MODE_RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + SETTLEMENT_MODE))
# A held reading's settled_reason: this prefix and the reason it could not finish.
HELD_PREFIX = 'held:'
LOOP_KINDS = ('review_interpretation', 'repair_interpretation', 'diagnose_interpretation')
# The same findings raised again by this many consecutive reviews, with no fewer of them, are stagnation.
LOOP_WINDOW = 3
# Completed rounds a root may take over all its epochs; after it, a fresh epoch (human feedback) still gets a few.
LIFETIME_ROUNDS = 60
REOPEN_ROUNDS = 4
# In a person's epoch (sidecar-e7, 2026-11-21): rounds that are not the person's own work take no part in the epoch's
# REOPEN_ROUNDS. An assembly technical climb recheck (input climbContext), an identity-handoff repair (input handoffFrom)
# and a unit closed without running (a replacedBy* receipt) ate every epoch of tonight's identity-class roots before
# the person's review -> repair cycle finished (5 of 7 capped with their bindings unpublished). They have their own
# bound, OTHER_EPOCH_ROUNDS, so they never run unbounded either.
OTHER_EPOCH_ROUNDS = 8
NOT_PERSON_ROUND = '''(u.input ? 'climbContext' OR u.input ? 'handoffFrom'
    OR u.receipt ?| array['replacedByIdentityHandoff','replacedByClimbRecovery','replacedByPersonRecheck']
    OR NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id))'''
# A recovery round that advanced is progress, not a loop (sidecar-e7, 2026-11-22): Cabo da Roca's 0c4bbaf1 recovers its
# climbs' omissions one part of the guide at a time, every review resolving or newly verifying findings with no
# regression (Ursa, Biscaia, Tornadinho, Cinzentos, Guincho, Espinhaço), and LIFETIME_ROUNDS refused its 61st round at
# 12:15Z, leaving the climbs that asked for it waiting with nothing scheduled. Such a review, and the repair or diagnosis
# its cycle opened, count toward neither LIFETIME_ROUNDS nor OTHER_EPOCH_ROUNDS; repeated_findings and
# repeated_validation_errors still stop a real loop, and ABSOLUTE_ROUNDS bounds every root whatever it does.
ABSOLUTE_ROUNDS = 300
# Numbers are compared as jsonb or behind a type CASE, so an odd receipt can never make the bound's read fail.
POSITIVE = "CASE WHEN jsonb_typeof({u}.receipt#>'{{progress,{field}}}')='number' THEN ({u}.receipt#>>'{{progress,{field}}}')::numeric>0 ELSE false END"
ADVANCED_REVIEW = '''({u}.kind='review_interpretation' AND {u}.input->>'lane'='recovery'
    AND {u}.receipt#>'{{progress,advanced}}'='true'::jsonb
    AND coalesce({u}.receipt#>'{{progress,regressions}}','0'::jsonb)='0'::jsonb
    AND ({resolved} OR {verified}))'''
UUID_TEXT = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
def _advanced(u):
    return ADVANCED_REVIEW.format(u=u, resolved=POSITIVE.format(u=u, field='resolved'),
                                  verified=POSITIVE.format(u=u, field='newlyVerified'))


ADVANCING_ROUND = ('(' + _advanced('u') + '''
    OR (u.input->>'lane'='recovery' AND u.kind<>'review_interpretation' AND EXISTS(SELECT 1 FROM units r
        WHERE r.id=CASE WHEN u.input->>'cycle' ~ ''' + UUID_TEXT + ''' THEN (u.input->>'cycle')::uuid END
        AND ''' + _advanced('r') + ''')))''')


def person_epoch(db, row):
    """Whether this root's current epoch was opened by a person's recheck (interpretation.request_claim_recheck with
    technical false): its audit at or after the epoch's budget_from."""
    since = row.get('budget_from')
    if since is None:
        return False
    return bool(db.execute('''SELECT 1 FROM audit WHERE resource_id=%s AND action='interpretation.claim_recheck_requested'
        AND details->>'technical'='false' AND created_at>=%s LIMIT 1''', (str(row['id']), since)).fetchone())


def repeated_findings(reviews):
    """The (target, code) findings each of the newest LOOP_WINDOW reviews raised, newest first; empty while improving."""
    window = [{(f['target'], f['code']) for f in (review or ())} for review in reviews[:LOOP_WINDOW]]
    if len(window) < LOOP_WINDOW or not all(window) or len(window[0]) < len(window[-1]):
        return set()
    return set.intersection(*window)


def validation_signature(validation):
    """The (target, code) errors a repair's own validation left (its receipt's 'validation' list)."""
    if not isinstance(validation, list):
        return frozenset()
    return frozenset((str(v.get('target')), str(v.get('code'))) for v in validation if isinstance(v, dict) and v.get('code'))


def repeated_validation(signatures):
    """The errors every one of the newest VALIDATION_WINDOW repairs left, newest first; empty when any of them validated
    clean, or while the newest reaches a new low (fewer errors than any earlier one in the window: it cleared something).
    Errors that come and go beside ones that stay (Cabo's c10 / c152) do not make it progress."""
    window = [set(s) for s in signatures[:VALIDATION_WINDOW]]
    if len(window) < VALIDATION_WINDOW or not all(window):
        return set()
    if len(window[0]) < min(len(s) for s in window[1:]):
        return set()
    return set.intersection(*window)


def recovery_validation_loop(db, row, since, person):
    """The errors the root's newest VALIDATION_WINDOW repairs all left, when every one of them was a recovery repair.

    Per root, whatever their revision, cycle or strategy. In a person's epoch only the epoch's repairs count; otherwise the
    newest must be in the current epoch, so new feedback is always tried once (as for repeated_findings)."""
    repairs = db.execute('''SELECT u.completed_at,u.input->>'lane' AS lane,u.receipt->'validation' AS validation FROM units u
        WHERE u.input->>'interpretationId'=%s AND u.kind='repair_interpretation' AND u.receipt ? 'validation'
        AND (NOT %s OR u.completed_at>=%s) ORDER BY u.completed_at DESC LIMIT %s''',
        (str(row['id']), bool(person and since is not None), since, VALIDATION_WINDOW)).fetchall()
    if len(repairs) < VALIDATION_WINDOW or any(r['lane'] != RECOVERY_LANE for r in repairs):
        return set()
    if since is not None and repairs[0]['completed_at'] < since:
        return set()
    return repeated_validation([validation_signature(r['validation']) for r in repairs])


def review_loop(db, row):
    """Why this root's review and repair rounds stop before another paid call, or None.

    Either its newest reviews repeat the same findings (repeated_findings), at least one of them in the current epoch
    so new human feedback is always tried once, or it has taken LIFETIME_ROUNDS rounds over all its epochs and
    REOPEN_ROUNDS in this one. A root that resolves findings, or raises fewer each review, continues."""
    since = row.get('budget_from')
    counts = db.execute('''SELECT count(*) FILTER (WHERE NOT '''+ADVANCING_ROUND+''') total,count(*) all_total,
        count(*) FILTER (WHERE NOT '''+ADVANCING_ROUND+''' AND (%s::timestamptz IS NULL OR u.completed_at>=%s)) epoch,
        count(*) FILTER (WHERE NOT '''+ADVANCING_ROUND+''' AND (%s::timestamptz IS NULL OR u.completed_at>=%s)
            AND '''+NOT_PERSON_ROUND+''') other
        FROM units u WHERE u.input->>'interpretationId'=%s AND u.kind=ANY(%s) AND u.receipt IS NOT NULL''',
        (since, since, since, since, str(row['id']), list(LOOP_KINDS))).fetchone()
    all_rounds = counts.get('all_total', counts['total'])
    reviews = db.execute('''SELECT u.completed_at,u.receipt->'assessment'->'findings' findings FROM units u
        WHERE u.input->>'interpretationId'=%s AND u.kind='review_interpretation' AND u.receipt ? 'assessment'
        -- A review that checked nothing and found nothing says nothing either way (88515cbe had three such).
        AND (jsonb_array_length(coalesce(u.receipt->'assessment'->'findings','[]'::jsonb))>0
             OR jsonb_array_length(coalesce(u.receipt->'assessment'->'checks','[]'::jsonb))>0)
        ORDER BY u.completed_at DESC LIMIT %s''', (str(row['id']), LOOP_WINDOW)).fetchall()
    found = {'rounds': counts['total'], 'epochRounds': counts['epoch'], 'lifetimeRounds': LIFETIME_ROUNDS,
             'allRounds': all_rounds, 'advancingRounds': all_rounds - counts['total']}
    person = person_epoch(db, row)
    if person:
        # A person's recheck restates what earlier, unapplied reviews raised (Capuchos 60965838, 2026-11-21: the binding
        # "p13 = 4461eb47" repeated two older reviews' finding, so the repair applying it was closed before any call).
        # In their epoch, only the epoch's own reviews can make a repetition.
        reviews = [r for r in reviews if r['completed_at'] >= since]
    repeated = repeated_findings([r['findings'] for r in reviews])
    if repeated and (since is None or reviews[0]['completed_at'] >= since):
        return {**found, 'reason': 'repeated_findings', 'findings': [list(f) for f in sorted(repeated)][:20]}
    errors = recovery_validation_loop(db, row, since, person)
    if errors:
        return {**found, 'reason': REPEATED_VALIDATION, 'findings': [list(e) for e in sorted(errors)][:20],
                'errors': [list(e) for e in sorted(errors)][:200],
                'entities': sorted({t.split(':', 1)[1] for t, _ in errors if t.startswith('entity:')})}
    if all_rounds >= ABSOLUTE_ROUNDS:
        own = counts['epoch'] - (counts.get('other') or 0)
        if not (person and own < REOPEN_ROUNDS):
            # A person's own recheck is still tried; nothing else runs past the ceiling, advancing or not.
            return {**found, 'reason': 'absolute_rounds', 'absoluteRounds': ABSOLUTE_ROUNDS}
    if counts['total'] >= LIFETIME_ROUNDS:
        if person:
            other = counts.get('other') or 0
            own = counts['epoch'] - other
            if own >= REOPEN_ROUNDS or other >= OTHER_EPOCH_ROUNDS:
                return {**found, 'reason': 'lifetime_rounds', 'personEpoch': True, 'personRounds': own, 'otherRounds': other}
        elif counts['epoch'] >= REOPEN_ROUNDS:
            return {**found, 'reason': 'lifetime_rounds'}
    return None


def settle_loop(db, row, unit, loop):
    """End a review loop the way an exhausted budget ends: the root settles at its current reading.

    Ingestion never waits for a person (user, 2026-11-01): the unverified readings are handed over as uncertain, each
    with its open finding as the note, and become review questions. What an identity or structural finding rejects is
    never published (guarded_targets), and climbs that need it say identity_unresolved."""
    from . import blobs
    from .completion_policy import enabled, block, hold_root
    reason = REPEATED_VALIDATION if loop.get('reason') == REPEATED_VALIDATION else LOOP_REASON
    if reason == REPEATED_VALIDATION:
        record_validation_hold(db, row, unit, loop)
    if not enabled(db, row['version_id']):
        if settlement_mode(db) == 'hold':
            return hold_root(db, row, reason)
        return settle(db, row, unit, loop)
    from .interpretation import check_status, findings, graph_for
    from .interpretation_publish import publish
    graph = graph_for(db, row); packet = json.loads(blobs.read(row['evidence_blob']))
    deps, checks = check_status(db, row, graph, packet)
    publish(db, row, graph, packet, checks, deps, unit['id'], {f['target'] for f in findings(db, row['id'])})
    # Settled or held in the same maintenance pass (completion_policy.settle_blocked -> settle_root); budget recovery
    # never reopens it.
    block(db, row, unit, reason, loop)


def engine_revision():
    import os
    return os.environ.get('ROCKINGEST_ENGINE_REVISION') or 'development'


def current_validation(db, row):
    """The (target, code) errors validation gives the root's current reading now: the repair's own check
    (interpretation.run_unit: existing keys resolved against the version first)."""
    from . import blobs, knowledge as k
    from .interpretation import graph_for, resolve_existing_references
    graph = graph_for(db, row); packet = json.loads(blobs.read(row['evidence_blob']))
    return validation_signature(k.validate(graph, resolve_existing_references(db, row['version_id'], packet, graph)))


def validation_state(row):
    """What a repeated validation error is judged against: a change in any of them can change the verdict."""
    return {'engineRevision': engine_revision(), 'evidenceBlob': row.get('evidence_blob'),
            'revisionId': str(row['revision_id']) if row.get('revision_id') else None}


def record_validation_hold(db, row, unit, loop):
    """One audit naming the repeated errors, the entities and the state they were judged in, with the errors the
    current reading gives now (the baseline completion_policy.reopen_validation_holds compares against)."""
    import logging
    from .db import audit
    try:
        baseline = [list(e) for e in sorted(current_validation(db, row))]
    except Exception:
        logging.getLogger(__name__).exception('validation baseline unavailable; the hold keeps the repairs\' errors')
        baseline = None
    audit(db, None, VALIDATION_HELD, row['id'], {'workId': str(unit['id']), 'errors': loop.get('errors') or [],
          'entities': loop.get('entities') or [], 'baseline': baseline, **validation_state(row)})


# Roots whose next round is queued are checked here too, not only when dispatched: behind a long queue a loop would
# otherwise wait hours to be held, and its climbs to say why (ingestion speed, 2026-11-20).
SWEEP_EVERY_SECONDS = 600
SWEEP_WINDOW = 200
MOST_HELD_PER_SWEEP = 10
_swept = {'at': None, 'after': None}


def maintain_review_loops(db, *, clock=None):
    """From climb_work.maintain, at most every SWEEP_EVERY_SECONDS: a window of open roots whose next review, repair or
    diagnosis is queued and not dispatched, by id after a cursor; each that review_loop bounds is ended exactly as at
    dispatch (settle_loop: its queued round closed, the root blocked, then settled or held), at most MOST_HELD_PER_SWEEP.
    Returns the roots ended."""
    import time
    from .completion_policy import settle_blocked
    now = (clock or time.monotonic)()
    if _swept['at'] is not None and now - _swept['at'] < SWEEP_EVERY_SECONDS:
        return []
    _swept['at'] = now
    rows = db.execute('''SELECT DISTINCT ON (i.id) i.*,u.id AS queued_id,u.kind AS queued_kind FROM interpretation_units i
        JOIN versions v ON v.id=i.version_id AND v.current
        JOIN units u ON u.input->>'interpretationId'=i.id::text AND u.receipt IS NULL AND u.workflow_id IS NULL AND u.kind=ANY(%s)
        WHERE i.state NOT IN ('complete','excluded','blocked') AND i.revision_id IS NOT NULL
        AND (%s::uuid IS NULL OR i.id>%s::uuid) ORDER BY i.id,u.ordinal LIMIT %s''',
        (list(LOOP_KINDS), _swept['after'], _swept['after'], SWEEP_WINDOW)).fetchall()
    _swept['after'] = str(rows[-1]['id']) if len(rows) >= SWEEP_WINDOW else None
    # Held roots a completed-root pass moved off 'complete' without queueing anything are held again first.
    from .interpretation import restore_held
    restore_held(db)
    ended = []
    for row in rows:
        if len(ended) >= MOST_HELD_PER_SWEEP:
            break
        loop = review_loop(db, row)
        if not loop:
            continue
        # Only a round no worker has taken: one dispatched meanwhile is bounded by the same check at dispatch.
        unit = db.execute('SELECT * FROM units WHERE id=%s AND receipt IS NULL AND workflow_id IS NULL FOR UPDATE SKIP LOCKED',
                          (row['queued_id'],)).fetchone()
        root = db.execute('SELECT * FROM interpretation_units WHERE id=%s FOR UPDATE SKIP LOCKED', (row['id'],)).fetchone()
        if not unit or not root:
            continue
        settle_loop(db, root, unit, {**loop, 'sweep': True})
        settle_blocked(db, root['version_id'])
        ended.append(str(row['id']))
    return ended


def settlement_mode(db):
    """The latest switch row's mode; 'hold' until one says otherwise."""
    row = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at DESC LIMIT 1',
                     (SETTLEMENT_MODE_RESOURCE, SETTLEMENT_MODE)).fetchone()
    mode = (row['details'] or {}).get('mode') if row else None
    return mode if mode in SETTLEMENT_MODES else 'hold'


def held_reading(row):
    """A source reading held at its bound (completion_policy.hold_root)."""
    return row.get('state') == 'complete' and str(row.get('settled_reason') or '').startswith(HELD_PREFIX)


def switch_settlement_mode(db, mode, by, request_id):
    """Choose how a reading that cannot finish ends. Switching to 'settle' settles every held reading in the next
    maintenance pass (completion_policy.settle_blocked); switching to 'hold' leaves what was settled as it is.
    The number of held readings released."""
    from .db import audit
    if mode not in SETTLEMENT_MODES or not str(by or '').strip() or not str(request_id or '').strip():
        raise ValueError('settlement_mode_request_incomplete')
    audit(db, None, SETTLEMENT_MODE, SETTLEMENT_MODE_RESOURCE, {'mode': mode, 'by': by, 'requestId': request_id})
    if mode != 'settle':
        return 0
    released = db.execute("""UPDATE interpretation_units SET state='blocked',technical_blocker=substr(settled_reason,%s),
        blocked_at=now(),completed_at=NULL,settled_reason=NULL WHERE state='complete' AND starts_with(settled_reason,%s)
        RETURNING id,version_id""", (len(HELD_PREFIX) + 1, HELD_PREFIX)).fetchall()
    for version in sorted({str(r['version_id']) for r in released}):
        reopen_version(db, version)
    return len(released)


def main(argv=None):
    import argparse
    from .db import connect
    parser = argparse.ArgumentParser(description='How a source reading that cannot finish ends: hold (default) or settle.')
    parser.add_argument('--settlement-mode', choices=SETTLEMENT_MODES)
    parser.add_argument('--by')
    parser.add_argument('--request')
    args = parser.parse_args(argv)
    with connect() as db:
        if args.settlement_mode:
            print(json.dumps({'released': switch_settlement_mode(db, args.settlement_mode, args.by, args.request)}))
        print(json.dumps({'mode': settlement_mode(db)}))


# Open findings that keep a record out of a settled reading's uncertain publication: what an identity check or the
# structure rejects is not an uncertain value but possibly another place, or no place. Cabo da Roca's 88515cbe would
# otherwise have published its region under the key the identity comparison rejected (2026-11-20).
IDENTITY_CODES = frozenset({'identity', 'unknown_existing_identity', 'invalid_identity', 'identity_not_in_evidence',
                            'duplicate_existing_identity'})


def guarded_targets(issues):
    """Targets of open findings an identity check or the structure raised: never published uncertain.

    An identity finding about a record's parent (parentId) disputes where it belongs, not which place it is: like a
    containment finding, its record is published uncertain with the finding as its note."""
    return {issue['target'] for issue in issues if issue['target'] != 'graph' and (issue.get('origin') == 'structural'
            or issue.get('code') in IDENTITY_CODES and issue.get('property') != 'parentId')}


def epoch(row):
    return row['budget_from'].isoformat() if row.get('budget_from') else 'initial'


def semantic_limit(targets):
    return min(CEILING, BASE + PER_TEN_TARGETS * (targets // 10))


def checkpoint(db, row, deps, checks):
    return {'accepted': {target: deps[target] for target, state in checks.items()
                         if state == 'accepted' and target in deps},
            'findings': [str(r['id']) for r in db.execute(
                "SELECT id FROM interpretation_findings WHERE interpretation_id=%s AND state='open' ORDER BY id",
                (row['id'],)).fetchall()],
            'reviewId': db.execute("SELECT coalesce(max(id),0) n FROM audit WHERE resource_id=%s AND action='interpretation.review'",
                                   (row['id'],)).fetchone()['n']}


def allowance(db, row, packet, graph):
    """Caller holds the interpretation lock; only this root's budget is written."""
    from .db import audit
    from .interpretation import check_status
    deps, checks = check_status(db, row, graph, packet)
    current = checkpoint(db, row, deps, checks)
    initial = semantic_limit(len(deps))
    db.execute('''INSERT INTO interpretation_budgets(interpretation_id,epoch,policy,target_count,
        initial_limit,call_limit,progress) VALUES(%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(interpretation_id,epoch) DO NOTHING''',
        (row['id'], epoch(row), POLICY, len(deps), initial, initial, Jsonb(current)))
    budget = db.execute('SELECT * FROM interpretation_budgets WHERE interpretation_id=%s AND epoch=%s FOR UPDATE',
                        (row['id'], epoch(row))).fetchone()
    # A first extraction can reveal hundreds of checks behind a single image.
    # Added scope raises the original allowance only up to the fixed ceiling.
    if initial > budget['initial_limit']:
        budget = db.execute('''UPDATE interpretation_budgets SET target_count=%s,initial_limit=%s,
            call_limit=call_limit+%s,updated_at=now() WHERE interpretation_id=%s AND epoch=%s RETURNING *''',
            (len(deps), initial, initial-budget['initial_limit'], row['id'], epoch(row))).fetchone()
        audit(db, None, 'interpretation.budget_scope_expanded', row['id'],
              {'policy': POLICY, 'epoch': epoch(row), 'targets': len(deps), 'budget': budget['call_limit']})
    return budget, current


def advancing(db, row, previous, current):
    before, after = previous['accepted'], current['accepted']
    gained = {key for key, value in after.items() if before.get(key) != value}
    resolved = set(previous['findings']) - set(current['findings'])
    if len(after) < len(before) or not (gained or resolved):
        return False
    # Old successful work cannot keep financing a currently stagnant loop.
    from .connection_health import AUTH_ERRORS
    since = db.execute('''SELECT min(created_at) since FROM (SELECT a.created_at FROM agent_attempts a
        JOIN units u ON u.id=a.unit_id WHERE u.input->>'interpretationId'=%s
        AND (%s::timestamptz IS NULL OR a.created_at>=%s) AND a.reused_from_id IS NULL
        AND coalesce(a.error_code,'') NOT LIKE %s AND coalesce(a.error_code,'')<>ALL(%s)
        ORDER BY a.created_at DESC,a.id DESC LIMIT %s) recent''',
        (str(row['id']), row.get('budget_from'), row.get('budget_from'), '%rate_limit%',
         [*AUTH_ERRORS,'agent_credential_busy'], EXTENSION)).fetchone()['since']
    recent = db.execute("""SELECT details->'progress' progress FROM audit WHERE resource_id=%s
        AND action='interpretation.review' AND id>%s AND created_at>=coalesce(%s,created_at)
        ORDER BY id DESC LIMIT 2""", (row['id'], previous['reviewId'], since)).fetchall()
    return any(r['progress'] and r['progress'].get('advanced')
               and (r['progress'].get('newlyVerified', 0) > 0 or r['progress'].get('resolved', 0) > 0)
               and not r['progress'].get('regressions', 0) for r in recent)


def exhausted(db, row, packet, *, unit=None, graph=None):
    from .completion_policy import enabled
    if not enabled(db, row['version_id']):
        calls, budget = used(db, row), limit(packet)
        return {'calls': calls, 'budget': budget} if calls >= budget else None
    from .db import audit
    from .interpretation import graph_for
    from .inference_admission import Deferred
    # The budget belongs to this interpretation, not the guidebook. Source
    # maintenance and another climb's handoff may keep the version mutex busy
    # continuously. They cannot block this root's already selected native work.
    # Take no version lock after this root lock: allowance only writes its own
    # budget and audit. Provider admission rechecks source/settings eligibility,
    # and result publication retains the version-before-root locking order.
    current = db.execute('SELECT * FROM interpretation_units WHERE id=%s FOR UPDATE SKIP LOCKED', (row['id'],)).fetchone()
    if current is None:
        raise Deferred('inference_source_busy')
    if current['revision_id'] != row['revision_id'] or current['budget_from'] != row.get('budget_from'):
        raise ValueError('interpretation_budget_context_changed')
    budget, progress = allowance(db, current, packet, graph if graph is not None else graph_for(db, current))
    calls = used(db, current)
    # Reserve is accessible only to independent review; repairs and diagnosis
    # cannot consume the final opportunity to check their output.
    review = bool(unit and unit['kind'] == 'review_interpretation')
    if calls >= budget['call_limit'] and budget['extensions'] < MAX_EXTENSIONS and advancing(db, current, budget['progress'], progress):
        budget = db.execute('''UPDATE interpretation_budgets SET call_limit=call_limit+%s,
            extensions=extensions+1,progress=%s,updated_at=now()
            WHERE interpretation_id=%s AND epoch=%s RETURNING *''',
            (EXTENSION, Jsonb(progress), row['id'], epoch(row))).fetchone()
        audit(db, None, 'interpretation.budget_extended', row['id'],
              {'policy': POLICY, 'epoch': epoch(row), 'calls': calls, 'budget': budget['call_limit'],
               'extension': budget['extensions'], 'maximumExtensions': MAX_EXTENSIONS,
               'reason': 'independent_review_progress'})
    ceiling = budget['call_limit'] + (REVIEW_RESERVE if review else 0)
    return {'calls': calls, 'budget': ceiling, 'workBudget': budget['call_limit'],
            'reviewReserve': REVIEW_RESERVE, 'extensions': budget['extensions'], 'policy': POLICY} if calls >= ceiling else None


def recover(db, version_id):
    """Reconsider retained budget blocks once, without refunding spent calls."""
    from . import blobs
    from .db import audit
    from .interpretation import graph_for, next_review
    from .completion_policy import enabled
    import json
    if not enabled(db, version_id):
        return []
    db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (version_id,))
    rows = db.execute("""SELECT i.* FROM interpretation_units i JOIN versions v ON v.id=i.version_id
        JOIN sources s ON s.id=v.source_id WHERE i.version_id=%s AND v.current AND s.retired_at IS NULL
        AND i.state='blocked' AND i.technical_blocker='interpretation_budget_exhausted' AND i.revision_id IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'interpretationId'=i.id::text AND u.receipt IS NULL)
        ORDER BY i.id FOR UPDATE OF i SKIP LOCKED""", (version_id,)).fetchall()
    recovered = []
    for row in rows:
        packet = json.loads(blobs.read(row['evidence_blob'])); graph = graph_for(db, row)
        if not graph.get('entities') and not graph.get('claims') and not graph.get('features'):
            continue
        budget, _ = allowance(db, row, packet, graph)
        if budget['recovered'] or used(db, row) >= budget['call_limit'] + REVIEW_RESERVE:
            continue
        db.execute('UPDATE interpretation_budgets SET recovered=true,updated_at=now() WHERE interpretation_id=%s AND epoch=%s',
                   (row['id'], epoch(row)))
        work = next_review(db, row, packet, graph, cycle=POLICY+':'+epoch(row), lane='recovery')
        db.execute('UPDATE interpretation_units SET technical_blocker=NULL,blocked_at=NULL WHERE id=%s', (row['id'],))
        audit(db, None, 'interpretation.budget_recovered', row['id'],
              {'policy': POLICY, 'epoch': epoch(row), 'workId': str(work), 'spentCalls': used(db, row),
               'workBudget': budget['call_limit'], 'reviewReserve': REVIEW_RESERVE, 'acceptedChecksPreserved': True})
        recovered.append(str(row['id']))
    return recovered


def disputed(graph, deps, checks, open_issues):
    """Target -> verification note for every publishable record lacking an accepted check."""
    entities = {e['id']: e for e in graph['entities']}
    notes = {t: [UNVERIFIED] for t in deps
             if t.partition(':')[0] in ('entity', 'claim', 'feature') and checks.get(t) != 'accepted'}
    for issue in open_issues:
        text = f"Open review finding ({issue['code']}, {issue['property']}): {issue['reason']}"
        kind, _, ref = issue['target'].partition(':')
        if kind == 'coverage':
            # Completeness of an anchor concerns every subject defined there.
            targets = ['entity:' + e['id'] for e in graph['entities'] if ref in e['evidence']]
        elif issue['target'] == 'graph':
            targets = ['entity:' + e['id'] for e in graph['entities'] if e['parentId'] not in entities]
        else:
            targets = [issue['target']] if issue['target'] in deps else []
        for target in targets:
            notes.setdefault(target, [])
            if text not in notes[target]: notes[target].append(text)
    return {target: ' '.join(texts) for target, texts in notes.items()}


def settled_notes(db, row, graph, deps, checks):
    """Notes for a root settled at its current revision, else None (normal publication)."""
    if not row.get('settled_revision_id') or str(row['settled_revision_id']) != str(row['revision_id']):
        return None
    from .interpretation import findings
    return disputed(graph, deps, checks, findings(db, row['id']))


def settle(db, row, unit, spent):
    import json
    from . import blobs
    from .db import audit
    from .interpretation import check_status, finish_verified, graph_for
    from .interpretation_publish import publish
    from .completion_policy import enabled, block
    if enabled(db,row['version_id']):
        # A budget is an execution limit, not evidence of factual uncertainty.
        graph=graph_for(db,row);packet=json.loads(blobs.read(row['evidence_blob']))
        deps,checks=check_status(db,row,graph,packet)
        from .interpretation import findings
        publish(db,row,graph,packet,checks,deps,unit['id'],{f['target'] for f in findings(db,row['id'])})
        block(db,row,unit,'interpretation_budget_exhausted',spent)
        return
    if settlement_mode(db) == 'hold':
        from .completion_policy import hold_root
        hold_root(db, row, 'interpretation_budget_exhausted', spent)
        return
    db.execute('UPDATE interpretation_units SET settled_revision_id=revision_id WHERE id=%s', (row['id'],))
    row = {**row, 'settled_revision_id': row['revision_id']}
    graph = graph_for(db, row); packet = json.loads(blobs.read(row['evidence_blob']))
    deps, checks = check_status(db, row, graph, packet)
    notes = settled_notes(db, row, graph, deps, checks)
    published = publish(db, row, graph, packet, checks, deps, unit['id'], set())
    finish_verified(db, row, verified=False)
    audit(db, None, 'interpretation.budget_settled', row['id'],
          {'workId': str(unit['id']), 'revisionId': str(row['revision_id']), **spent,
           'disputedTargets': len(notes), 'published': published, 'acceptedCoverage': False})


if __name__ == '__main__':
    main()
