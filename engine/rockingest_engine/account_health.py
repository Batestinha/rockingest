"""Account availability from durable failures and provider-reported resets."""
import math
import time
import uuid

from climbing_ingest_worker.agent_catalog import openai_redeem_usage_reset, openai_subscription_rate_limits
from psycopg.types.json import Jsonb

from .db import audit, connect

# A banked reset is scarce: not worth spending when the allowance returns soon anyway.
MINIMUM_RESET_WAIT = 1800
# Claude's subscription client can report a 429 without a reset time. A one-minute
# probe is useful once; repeat probes can take seats from an eligible fallback.
# Pace only while that fallback exists, using the durable account cooldown.
REPEATED_ANTHROPIC_LIMIT_SECONDS = 600
ANTHROPIC_HINTLESS_REASON = 'subscription_rate_limited_no_reset_hint'


def available_accounts(accounts, preferences, states):
    """Use working accounts before probing a connection whose limit expired."""
    limits = {row['key']: row for row in states}
    from .connection_health import AUTH_ERRORS
    eligible = [a for a in accounts if limits.get('provider:' + a['id'], {}).get('seconds', 0) <= 0
                and limits.get('provider:' + a['id'], {}).get('reason') not in AUTH_ERRORS]

    def rank(account):
        prior = limits.get('provider:' + account['id'], {})
        recovering = 'rate_limit' in prior.get('reason', '')
        preference = preferences.index(account['id']) if account['id'] in preferences else len(preferences)
        return recovering, preference

    return sorted(eligible, key=rank)


def exhausted_reset_delay(result, now=None):
    """Only an exhausted default bucket can delay this account's next attempt."""
    if not isinstance(result, dict):
        return 0
    bucket = result.get('rateLimits')
    if not isinstance(bucket, dict):
        buckets = result.get('rateLimitsByLimitId')
        bucket = buckets.get('codex') if isinstance(buckets, dict) else None
    if not isinstance(bucket, dict):
        return 0
    now = time.time() if now is None else now
    delays = []
    for name in ('primary', 'secondary'):
        window = bucket.get(name)
        if not isinstance(window, dict):
            continue
        used, reset = window.get('usedPercent'), window.get('resetsAt')
        if (type(used) not in (int, float) or type(reset) not in (int, float)
                or not math.isfinite(used) or not math.isfinite(reset) or used < 100):
            continue
        delay = reset - now
        if 0 < delay <= 604800:
            delays.append(math.ceil(delay) + 1)
    return max(delays, default=0)


def _exhausted_windows(snapshot):
    """Stable for one exhaustion: a redeemed reset moves these times, so the next one has a new key."""
    bucket = snapshot.get('rateLimits') or (snapshot.get('rateLimitsByLimitId') or {}).get('codex') or {}
    return sorted(int(window['resetsAt']) for window in (bucket.get('primary'), bucket.get('secondary'))
                  if isinstance(window, dict) and type(window.get('usedPercent')) in (int, float) and window['usedPercent'] >= 100
                  and type(window.get('resetsAt')) in (int, float))


def redeem_usage_reset(connection, snapshot):
    """Spend a banked reset when a fresh read shows the allowance is gone. True when usage is back."""
    wait = exhausted_reset_delay(snapshot)
    credits = (snapshot.get('rateLimitResetCredits') or {}) if isinstance(snapshot, dict) else {}
    if wait < MINIMUM_RESET_WAIT or not credits.get('availableCount'):
        return False
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"rockingest:usage-reset:{connection['id']}:{_exhausted_windows(snapshot)}"))
    outcome = openai_redeem_usage_reset(connection['credential_file'], key)
    with connect() as db:
        audit(db, None, 'connection.usage_reset', None, {'connectionId': connection['id'], 'outcome': outcome, 'secondsSaved': wait})
    return outcome in ('reset', 'alreadyRedeemed')


def provider_retry_delay(connection, error_code, reported=0):
    delay = max(0, int(reported or 0))
    if ('rate_limit' not in error_code or connection['provider'] != 'openai'
            or connection['access_type'] != 'subscription'):
        return delay
    try:
        snapshot = openai_subscription_rate_limits(connection['credential_file'])
        if redeem_usage_reset(connection, snapshot):
            return 0
        return delay or exhausted_reset_delay(snapshot)
    except Exception:
        # Preserve the original failure and keep another working account usable.
        return delay


def repeated_subscription_limit_delay(db, connection, error_code, delay, *, native_hint=False, other_route=None):
    """Pace a hintless repeat only while another admitted route can work.

    Serialize the observation with the caller's cooldown upsert. Separate
    workers must count the first nearby refusal before deciding on a second.
    """
    if (error_code != 'subscription_rate_limited' or connection['provider'] != 'anthropic'
            or connection['access_type'] != 'subscription' or native_hint
            or delay >= REPEATED_ANTHROPIC_LIMIT_SECONDS or other_route is None):
        return delay
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
               ('subscription-limit:' + str(connection['id']),))
    # Observed retries of the same work can be several minutes apart while a
    # fallback is occupied, so a one-minute cooldown must still count as recent.
    recent = db.execute('''SELECT until_at >= now()-interval '15 minutes' AS recent
        FROM cooldowns WHERE key=%s AND reason=%s''',
        ('provider:' + connection['id'], ANTHROPIC_HINTLESS_REASON)).fetchone()
    return REPEATED_ANTHROPIC_LIMIT_SECONDS if recent and recent['recent'] and other_route() else delay


def work_retry_delay(connection_ids, states):
    """An account's quota pause must not suspend work another account can do."""
    limits = {row['key']: row['seconds'] for row in states}
    waits = [limits.get('provider:' + identifier, 0) for identifier in connection_ids]
    return max(1, min(waits)) if waits else 60


def unpaid_quota_wait(db, unit, *, initial_refusal=False, quota_check=0):
    """Seconds to recheck an unpaid refusal while all of this task's routes are cooling down."""
    if not initial_refusal and unit['error_code'] != 'provider_rate_limited':
        return 0
    from . import model_learning, provider_admission
    # The dispatched unit is still on the refused attempt. A retry already owns the next one.
    refused_attempt = unit['attempt'] if initial_refusal else unit['attempt'] - 1
    request = db.execute("""SELECT p.*,u.id AS unit_id,u.kind AS unit_kind,u.version_id,s.configuration
        FROM provider_admissions p JOIN units u ON u.id=p.work_id JOIN settings s ON s.id=1 AND NOT s.paused
        WHERE p.work_id=%s AND p.unit_attempt_at_request=%s AND p.state='waiting'
          AND p.wait_code='provider_rate_limited'
          AND NOT EXISTS (SELECT 1 FROM agent_attempts paid WHERE paid.unit_id=p.work_id
            AND (%s OR paid.state='running' OR (paid.state='succeeded' AND paid.output_blob IS NOT NULL)))""",
        (unit['id'], refused_attempt, initial_refusal)).fetchone()
    if not request:
        return 0
    configuration = request.pop('configuration')
    request.update(attempt=request['attempt'] + 1, pinned=None)
    model_learning.decorate(db, configuration, [request])
    # Include API fallbacks in the comparison. A usable fallback must return to
    # normal arbitration when the subscriptions that usually take precedence cool down.
    routes = provider_admission.options(configuration, request, [], subscription_guard=False)
    keys = sorted({'provider:' + account['id'] for account, _ in routes})
    if not keys:
        return 0
    # Repeated observations of the same unpaid attempt should not fill the
    # control queue while the provider has given every route a distant reset.
    probe_seconds = min(600, 60 * 2 ** min(quota_check, 4))
    row = db.execute("""SELECT least(%s,ceil(extract(epoch FROM min(until_at)-now()))::int) AS seconds
        FROM cooldowns WHERE key=ANY(%s::text[]) AND position('rate_limit' in reason)>0 AND until_at>now()
        HAVING count(*)=%s""", (probe_seconds, keys, len(keys))).fetchone()
    return row['seconds'] if row else 0


def schedule_quota_refresh(db):
    """Recheck native quota pauses, including capacity restored before reset."""
    row = db.execute('SELECT paused,configuration FROM settings WHERE id=1').fetchone()
    if not row or row['paused']:
        return []
    accounts = {a['id']: a for a in row['configuration'].get('connections', [])
        if a['provider'] == 'openai' and a['access_type'] == 'subscription' and a.get('credential_file') and a['enabled']}
    if not accounts:
        return []
    limits = db.execute("""SELECT key,until_at,xmin::text AS cooldown_revision FROM cooldowns WHERE key=ANY(%s)
        AND position('rate_limit' in reason)>0""",
        (['provider:' + identifier for identifier in accounts],)).fetchall()
    scheduled = []
    for limit in limits[:20]:
        identifier = limit['key'].removeprefix('provider:')
        body = {'cooldownUntil': limit['until_at'].isoformat(),
                'cooldownRevision': limit['cooldown_revision'],
                'credentialFingerprintSuffix': accounts[identifier]['capabilities'].get('credentialFingerprintSuffix')}
        exists = db.execute("""SELECT 1 FROM account_tasks WHERE connection_id=%s AND kind='quota'
            AND input @> %s AND (state IN ('queued','running')
                OR created_at>now()-interval '5 minutes') LIMIT 1""",
            (identifier, Jsonb({'credentialFingerprintSuffix': body['credentialFingerprintSuffix']}))).fetchone()
        if not exists:
            from .accounts import task
            scheduled.append(task(db, identifier, 'quota', body))
    return scheduled


def quota_restored(snapshot):
    """Only explicit native availability plus valid, unexhausted quota can reopen."""
    if not isinstance(snapshot, dict) or snapshot.get('ordinaryUsageAllowed') is not True:
        return False
    buckets = snapshot.get('rateLimitsByLimitId')
    buckets = list(buckets.values()) if isinstance(buckets, dict) else []
    if isinstance(snapshot.get('rateLimits'), dict):
        buckets.append(snapshot['rateLimits'])
    if not buckets:
        return False
    for bucket in buckets:
        if not isinstance(bucket, dict) or bucket.get('spendControlReached') or bucket.get('rateLimitReachedType'):
            return False
        windows = [bucket.get(name) for name in ('primary', 'secondary') if bucket.get(name) is not None]
        if not windows:
            return False
        for window in windows:
            used = window.get('usedPercent') if isinstance(window, dict) else None
            if type(used) not in (int, float) or not math.isfinite(used) or not 0 <= used < 100:
                return False
    return True


def wake_parked_quota_checks(db, tasks=None):
    """Bring forward the current timers on a routing change or an early native reset."""
    # Lock the unit first. DBOS owns the delayed-to-enqueued transition; only
    # its deadline changes. Each awakened timer rechecks the real routes.
    db.execute("""WITH parked AS MATERIALIZED (
        SELECT u.id,u.workflow_id FROM provider_admissions p JOIN units u ON u.id=p.work_id
        JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
        JOIN dbos.workflow_status q ON q.workflow_uuid=u.workflow_id
        WHERE p.state='waiting' AND p.wait_code='provider_rate_limited'
          AND p.unit_attempt_at_request=u.attempt-1 AND u.error_code='provider_rate_limited'
          AND u.receipt IS NULL AND v.current AND s.retired_at IS NULL
          AND NOT (SELECT paused FROM settings WHERE id=1)
          AND (%s::text[] IS NULL OR p.task=ANY(%s::text[]))
          AND q.name='retry' AND q.queue_name='control' AND q.status='DELAYED'
          AND q.workflow_uuid LIKE 'retry:'||u.id::text||':'||u.attempt::text||':quota:%%'
          AND q.delay_until_epoch_ms>(extract(epoch FROM statement_timestamp())*1000)::bigint
        ORDER BY u.id FOR UPDATE OF u SKIP LOCKED
    ), woken AS (
        UPDATE dbos.workflow_status q SET delay_until_epoch_ms=(extract(epoch FROM statement_timestamp())*1000)::bigint,
            updated_at=(extract(epoch FROM statement_timestamp())*1000)::bigint FROM parked
        WHERE q.workflow_uuid=parked.workflow_id AND q.status='DELAYED' RETURNING parked.id)
        UPDATE units u SET retry_at=statement_timestamp() FROM woken WHERE u.id=woken.id""", (tasks, tasks))


def release_quota_waits(db, account):
    """Restore normal arbitration; old delayed retries become harmless no-ops."""
    from .provider import configured_accounts
    row = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
    routes = row['configuration']['routing']['tasks']
    tasks = {'understand': 'topo_extraction', 'review_interpretation': 'topo_verification',
             'repair_interpretation': 'fact_correction', 'diagnose_interpretation': 'fact_correction',
             'format_interpretation': 'fact_correction'}
    from climbing_ingest_worker.task_routing import configurations
    compatible = [task for task, policy in routes.items() if any(
        a['id'] == account['id'] for choice in configurations(policy)
        for a in configured_accounts(row['configuration'], choice))]
    if not compatible:
        return []
    kinds = [kind for kind, task in tasks.items() if task in compatible]
    released = db.execute("""WITH waiting AS (
        SELECT u.id FROM units u JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
        AND u.kind=ANY(%s) AND u.receipt IS NULL
        AND u.error_code IN ('provider_rate_limited','subscription_rate_limited',
                            'agent_auth_revoked','agent_auth_refresh_reused','agent_auth_expired',
                            'agent_auth_invalid','agent_auth_unavailable','agent_auth_required','provider_authentication_required')
        AND (u.workflow_id='retry:'||u.id::text||':'||u.attempt::text
             OR u.workflow_id LIKE 'retry:'||u.id::text||':'||u.attempt::text||':quota:%%')
        ORDER BY u.ordinal FOR UPDATE OF u SKIP LOCKED)
        UPDATE units u SET workflow_id=NULL,retry_at=NULL FROM waiting w
        WHERE u.id=w.id RETURNING u.id""", (kinds,)).fetchall()
    wake_parked_quota_checks(db, compatible)
    return released


def apply_quota_snapshot(db, account, body, snapshot):
    if account['capabilities'].get('credentialFingerprintSuffix') != body.get('credentialFingerprintSuffix'):
        return
    delay = exhausted_reset_delay(snapshot)
    if delay:
        # Extend only the observed native-failure row, preserving later events.
        db.execute("""UPDATE cooldowns SET until_at=greatest(until_at,now()+make_interval(secs=>%s))
            WHERE key=%s AND until_at=%s::timestamptz AND position('rate_limit' in reason)>0""",
            (delay, 'provider:' + account['id'], body['cooldownUntil']))
    elif body.get('cooldownRevision') and quota_restored(snapshot):
        cleared = db.execute("""DELETE FROM cooldowns WHERE key=%s AND until_at=%s::timestamptz
            AND xmin::text=%s AND position('rate_limit' in reason)>0 RETURNING key""",
            ('provider:' + account['id'], body['cooldownUntil'], body['cooldownRevision'])).fetchone()
        if cleared:
            release_quota_waits(db, account)


def record_success(db, connection_id):
    # A later concurrent failure may already have set a future cooldown. It
    # remains authoritative even if another in-flight request now completes.
    db.execute("""DELETE FROM cooldowns WHERE key=%s AND until_at<=now()
        AND position('rate_limit' in reason)>0""", ('provider:' + connection_id,))
