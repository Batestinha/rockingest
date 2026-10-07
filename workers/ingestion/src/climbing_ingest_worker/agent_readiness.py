"""Account admission and bounded recovery, shared by all native client callers."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from typing import Any

import psycopg

AUTH_ERRORS = frozenset({'agent_auth_unavailable', 'agent_auth_expired',
    'agent_auth_revoked', 'agent_auth_refresh_reused', 'agent_auth_invalid'})
MODEL_ERRORS = frozenset({'agent_model_unavailable', 'agent_reasoning_effort_invalid',
    'agent_schema_mismatch', 'agent_vision_test_failed'})


def unavailable_reason(row: dict[str, Any], now: datetime | None = None) -> str | None:
    now = now or datetime.now(timezone.utc)
    if not row.get('enabled') or row.get('lifecycle_state', 'active') != 'active':
        return 'agent_connection_disabled'
    if row.get('auth_blocked_revision') == row.get('configuration_revision') and row.get('auth_blocked_revision') is not None:
        return row.get('auth_last_error_code') or 'agent_auth_unavailable'
    cooldown = row.get('cooldown_until')
    if isinstance(cooldown, str):
        cooldown = datetime.fromisoformat(cooldown.replace('Z', '+00:00'))
    if cooldown and cooldown > now:
        return 'agent_account_cooldown'
    return None


def retry_seconds(failure_streak: int, provider_delay: int = 0) -> int:
    return max(min(3600, 900 * 2 ** min(2, max(0, failure_streak - 1))), provider_delay)


@contextmanager
def account_lease(database_url: str, connection_id: str):
    # Session lock spans the native client's execution AND refresh persistence.
    # Independent processes (catalog, canary, source worker) use the same key.
    key = int.from_bytes(hashlib.sha256(('rockingest-agent:' + str(connection_id)).encode()).digest()[:8], 'big', signed=True)
    with psycopg.connect(database_url, autocommit=True) as lock:
        acquired = lock.execute('SELECT pg_try_advisory_lock(%s)', [key]).fetchone()[0]
        try:
            yield acquired
        finally:
            if acquired:
                lock.execute('SELECT pg_advisory_unlock(%s)', [key])


def record_failure(conn: Any, connection: dict[str, Any], code: str, provider_delay: int = 0) -> None:
    # Caller owns the account lease. Revision guard prevents an old attempt
    # from poisoning newly commissioned credentials.
    if code in MODEL_ERRORS:
        return
    terminal = code in AUTH_ERRORS
    conn.execute("""UPDATE agent_connections SET health='waiting',last_error_code=%s,
        auth_state=CASE WHEN %s THEN 'error' ELSE auth_state END,
        auth_last_error_code=CASE WHEN %s THEN %s ELSE auth_last_error_code END,
        auth_blocked_revision=CASE WHEN %s THEN configuration_revision ELSE auth_blocked_revision END,
        failure_streak=LEAST(failure_streak+1,100),last_checked_at=now(),updated_at=now(),
        cooldown_until=CASE WHEN %s THEN NULL ELSE now()+
          (GREATEST(LEAST(3600,900*power(2,LEAST(failure_streak,2))),%s)*interval '1 second') END
        WHERE id=%s AND configuration_revision=%s""",
        [code,terminal,terminal,code,terminal,terminal,provider_delay,
         connection['id'],connection['configuration_revision']])


def record_success(conn: Any, connection: dict[str, Any]) -> None:
    conn.execute("""UPDATE agent_connections SET health='ready',last_error_code=NULL,
        auth_state=CASE WHEN credential_file IS NULL THEN 'not_required' ELSE 'ready' END,
        auth_last_error_code=NULL,auth_blocked_revision=NULL,failure_streak=0,
        last_checked_at=now(),cooldown_until=NULL,updated_at=now()
        WHERE id=%s AND configuration_revision=%s""", [connection['id'],connection['configuration_revision']])
