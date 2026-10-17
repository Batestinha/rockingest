"""Account availability from durable failures and provider-reported resets."""
import math
import time

from climbing_ingest_worker.agent_catalog import openai_subscription_rate_limits
from psycopg.types.json import Jsonb


def available_accounts(accounts, preferences, states):
    """Use working accounts before probing a connection whose limit expired."""
    limits = {row['key']: row for row in states}
    eligible = [a for a in accounts if limits.get('provider:' + a['id'], {}).get('seconds', 0) <= 0]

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


def provider_retry_delay(connection, error_code, reported=0):
    delay = max(0, int(reported or 0))
    if (delay or 'rate_limit' not in error_code or connection['provider'] != 'openai'
            or connection['access_type'] != 'subscription'):
        return delay
    try:
        return exhausted_reset_delay(openai_subscription_rate_limits(connection['credential_file']))
    except Exception:
        # Preserve the original failure and keep another working account usable.
        return 0


def work_retry_delay(connection_ids, states):
    """An account's quota pause must not suspend work another account can do."""
    limits = {row['key']: row['seconds'] for row in states}
    waits = [limits.get('provider:' + identifier, 0) for identifier in connection_ids]
    return max(1, min(waits)) if waits else 60


def schedule_quota_refresh(db):
    """Upgrade legacy short cooldowns using one durable metadata read per event."""
    row = db.execute('SELECT paused,configuration FROM settings WHERE id=1').fetchone()
    if not row or row['paused']:
        return []
    accounts = {a['id']: a for a in row['configuration'].get('connections', [])
        if a['provider'] == 'openai' and a['access_type'] == 'subscription' and a.get('credential_file') and a['enabled']}
    if not accounts:
        return []
    limits = db.execute("""SELECT key,until_at FROM cooldowns WHERE key=ANY(%s)
        AND until_at<=now()+interval '60 seconds' AND position('rate_limit' in reason)>0""",
        (['provider:' + identifier for identifier in accounts],)).fetchall()
    scheduled = []
    for limit in limits[:20]:
        identifier = limit['key'].removeprefix('provider:')
        body = {'cooldownUntil': limit['until_at'].isoformat(),
                'credentialFingerprintSuffix': accounts[identifier]['capabilities'].get('credentialFingerprintSuffix')}
        exists = db.execute("""SELECT 1 FROM account_tasks WHERE connection_id=%s AND kind='quota'
            AND input @> %s LIMIT 1""", (identifier, Jsonb(body))).fetchone()
        if not exists:
            from .accounts import task
            scheduled.append(task(db, identifier, 'quota', body))
    return scheduled


def apply_quota_snapshot(db, account, body, snapshot):
    if account['capabilities'].get('credentialFingerprintSuffix') != body.get('credentialFingerprintSuffix'):
        return
    delay = exhausted_reset_delay(snapshot)
    if delay:
        # Extend only the observed native-failure row, preserving later events.
        db.execute("""UPDATE cooldowns SET until_at=greatest(until_at,now()+make_interval(secs=>%s))
            WHERE key=%s AND until_at=%s::timestamptz AND position('rate_limit' in reason)>0""",
            (delay, 'provider:' + account['id'], body['cooldownUntil']))


def record_success(db, connection_id):
    # A later concurrent failure may already have set a future cooldown. It
    # remains authoritative even if another in-flight request now completes.
    db.execute("""DELETE FROM cooldowns WHERE key=%s AND until_at<=now()
        AND position('rate_limit' in reason)>0""", ('provider:' + connection_id,))
