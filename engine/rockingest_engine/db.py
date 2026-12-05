from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

APP = 'rockingest-engine'
SCHEMA_VERSION = 77
NAMESPACE = UUID('f208c794-6bf2-4cc9-a380-ae41a89c28dd')


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def stable_id(*parts) -> str:
    return str(uuid5(NAMESPACE, canonical([str(part) for part in parts]).decode()))


def uid() -> str:
    return str(uuid4())


def database_url() -> str:
    filename = os.environ.get('ENGINE_DATABASE_URL_FILE')
    return Path(filename).read_text().strip() if filename else os.environ['ENGINE_DATABASE_URL']


def _open(statement_timeout_ms):
    # An explicit options parameter makes libpq ignore PGOPTIONS, so a "read-only" preview run with
    # PGOPTIONS='-c default_transaction_read_only=on' was writable through engine code (2026-11-19).
    # The caller's PGOPTIONS still applies, after the engine's own settings.
    options = f'-c statement_timeout={int(statement_timeout_ms)} -c idle_in_transaction_session_timeout=60000'
    if os.environ.get('PGOPTIONS', '').strip():
        options += ' ' + os.environ['PGOPTIONS'].strip()
    conn = psycopg.connect(database_url(), row_factory=dict_row, options=options)
    # Short-lived sessions almost never reached psycopg's automatic server-side
    # preparation; a reused one would, and `SELECT *` plans then break when a
    # deploy changes a table. Keep statements unprepared, as before.
    conn.prepare_threshold = None
    return conn


# Every unit of engine work used to open its own PostgreSQL session (several a
# second): a backend fork, SCRAM authentication on both ends and a cold catalog
# cache each time, most of the database's CPU on 2026-11-08. Sessions are now
# reused within a process. A returned session is reset to what a new one would
# be for this code: no open transaction, autocommit off and no session locks.
POOL_IDLE_PER_TIMEOUT = 6
POOL_MAX_AGE_SECONDS = 300
_pool = {}
_pool_lock = threading.Lock()


class _Session:
    def __init__(self, statement_timeout_ms):
        self.key = int(statement_timeout_ms)
        self.conn = None
        self.direct = False

    def __enter__(self):
        if self.conn is not None:
            # Already used directly (it may carry session settings): never pooled.
            self.direct = True
            return self.conn
        now = time.monotonic()
        with _pool_lock:
            idle = _pool.setdefault(self.key, [])
            while idle and self.conn is None:
                conn, opened = idle.pop()
                if conn.closed or conn.broken or now - opened > POOL_MAX_AGE_SECONDS:
                    try: conn.close()
                    except Exception: pass
                    continue
                self.conn, self.opened = conn, opened
        if self.conn is None:
            self.conn, self.opened = _open(self.key), now
        return self.conn

    def __exit__(self, kind, value, traceback):
        conn = self.conn
        self.conn = None
        self.returned = True
        if self.direct:
            with conn:
                if kind is not None:
                    conn.rollback()
            return False
        try:
            if not conn.closed:
                if kind is None and not conn.autocommit:
                    conn.commit()
                elif not conn.autocommit:
                    conn.rollback()
        except Exception:
            conn.close()
            if kind is None:
                raise
            return False
        self._release(conn)
        return False

    def __getattr__(self, name):
        # Used directly rather than as `with connect() as db`: an ordinary,
        # unpooled session that the caller closes itself.
        if name.startswith('__') or name in ('key', 'conn', 'opened', 'direct', 'returned'):
            raise AttributeError(name)
        if self.conn is None and getattr(self, 'returned', False):
            # Already given back: closed as far as its user is concerned.
            if name == 'closed':
                return True
            raise psycopg.InterfaceError('the session has been returned')
        if self.conn is None:
            self.conn, self.opened = _open(self.key), time.monotonic()
        return getattr(self.conn, name)

    def _release(self, conn):
        try:
            if conn.closed or conn.broken:
                return
            if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                conn.rollback()
            conn.autocommit = True
            conn.execute('SELECT pg_advisory_unlock_all()')
            conn.autocommit = False
            if time.monotonic() - self.opened > POOL_MAX_AGE_SECONDS:
                conn.close()
                return
            with _pool_lock:
                idle = _pool.setdefault(self.key, [])
                if len(idle) < POOL_IDLE_PER_TIMEOUT:
                    idle.append((conn, self.opened))
                    return
            conn.close()
        except Exception:
            try: conn.close()
            except Exception: pass


def connect(statement_timeout_ms=30000):
    """A session for one unit of work: `with connect() as db:` commits on success,
    rolls back on error, and returns the session to this process's pool."""
    if os.environ.get('ENGINE_DATABASE_POOL') == 'off':
        return _open(statement_timeout_ms)
    return _Session(statement_timeout_ms)


def migrate():
    # Hold the same schema lock across transactional DDL and concurrent index
    # construction. A retry completes an interrupted index before serving.
    with _open(120000) as lock:
        lock.autocommit = True
        lock.execute("SELECT pg_advisory_lock(hashtext('rockingest-engine-schema'))")
        try:
            _migrate_schema()
            for name, definition in (
                ('model_routing_trial_profile_identity', 'UNIQUE INDEX CONCURRENTLY model_routing_trial_profile_identity ON model_routing_trials(task,task_profile,incumbent,challenger,evidence_sha256)'),
                ('model_routing_one_canary', "UNIQUE INDEX CONCURRENTLY model_routing_one_canary ON model_routing_trials(task,task_profile) WHERE state='canary'"),
                ('model_routing_evidence_profile', 'INDEX CONCURRENTLY model_routing_evidence_profile ON model_routing_evidence(task,task_profile,observed_at)'),
                ('climb_outbox_delivered_version', "INDEX CONCURRENTLY climb_outbox_delivered_version ON climb_outbox(version_id,climb_id,revision DESC) WHERE state='delivered'")):
                existing = lock.execute('SELECT indisvalid FROM pg_index WHERE indexrelid=to_regclass(%s)', (name,)).fetchone()
                if existing and existing['indisvalid']:
                    continue
                if existing:
                    lock.execute('DROP INDEX CONCURRENTLY '+name)
                lock.execute('CREATE '+definition)
        finally:
            lock.execute("SELECT pg_advisory_unlock(hashtext('rockingest-engine-schema'))")


def prepare_read_only_workspace():
    migrate()
    with _open(30000) as db:
        db.execute("""UPDATE settings SET paused=true, revision=revision+1, updated_at=now()
                      WHERE id=1 AND NOT paused""")
    # Bootstrap used dedicated connections. Every connection the API opens starts read-only.
    os.environ['PGOPTIONS'] = (os.environ.get('PGOPTIONS', '') + ' -c default_transaction_read_only=on').strip()


def _migrate_schema():
    with _open(120000) as db:
        installed = 0
        if db.execute("SELECT to_regclass('engine_schema') AS name").fetchone()['name']:
            installed = db.execute('SELECT max(version) AS version FROM engine_schema').fetchone()['version']
            if installed is not None and installed >= SCHEMA_VERSION:
                return
        if not installed or installed < 57:
            db.execute(Path(__file__).with_name('schema.sql').read_text())
        if not installed or installed < 58:
            db.execute(Path(__file__).with_name('migration_058.sql').read_text())
        if not installed or installed < 59:
            db.execute(Path(__file__).with_name('migration_059.sql').read_text())
        if not installed or installed < 60:
            db.execute(Path(__file__).with_name('migration_060.sql').read_text())
        if not installed or installed < 61:
            db.execute(Path(__file__).with_name('migration_061.sql').read_text())
        if not installed or installed < 62:
            db.execute(Path(__file__).with_name('migration_062.sql').read_text())
        if not installed or installed < 63:
            db.execute(Path(__file__).with_name('migration_063.sql').read_text())
        if not installed or installed < 64:
            db.execute(Path(__file__).with_name('migration_064.sql').read_text())
        if not installed or installed < 65:
            db.execute(Path(__file__).with_name('migration_065.sql').read_text())
        if not installed or installed < 66:
            db.execute(Path(__file__).with_name('migration_066.sql').read_text())
        if not installed or installed < 67:
            db.execute(Path(__file__).with_name('migration_067.sql').read_text())
        if not installed or installed < 68:
            db.execute(Path(__file__).with_name('migration_068.sql').read_text())
        if not installed or installed < 69:
            db.execute(Path(__file__).with_name('migration_069.sql').read_text())
        if not installed or installed < 70:
            db.execute(Path(__file__).with_name('migration_070.sql').read_text())
        if not installed or installed < 71:
            db.execute(Path(__file__).with_name('migration_071.sql').read_text())
        if not installed or installed < 72:
            db.execute(Path(__file__).with_name('migration_072.sql').read_text())
        if not installed or installed < 73:
            db.execute(Path(__file__).with_name('migration_073.sql').read_text())
        if not installed or installed < 74:
            db.execute(Path(__file__).with_name('migration_074.sql').read_text())
        if not installed or installed < 75:
            db.execute(Path(__file__).with_name('migration_075.sql').read_text())
        if not installed or installed < 76:
            db.execute(Path(__file__).with_name('migration_076.sql').read_text())
        db.execute(Path(__file__).with_name('migration_077.sql').read_text())


# Workflows not yet finished. DBOS's partial indexes cover ENQUEUED/PENDING and DELAYED separately; one IN over all
# three implies neither, so each such read scanned every workflow ever run (dbos.workflow_status: 859k rows, ~218 MB;
# ~10 scans and 1.9 GB a minute on 2026-11-20). Each branch here reads its own index.
LIVE_WORKFLOWS = '''(SELECT workflow_uuid,name FROM dbos.workflow_status WHERE status IN ('ENQUEUED','PENDING')
    UNION ALL SELECT workflow_uuid,name FROM dbos.workflow_status WHERE status='DELAYED')'''


def live_workflow(db, name):
    """Whether a workflow of this name is enqueued, running or delayed."""
    return bool(db.execute(f'SELECT 1 FROM {LIVE_WORKFLOWS} w WHERE w.name=%s LIMIT 1', (name,)).fetchone())


def reopen_version(db, version_id, *, version=True, only_inactive=False):
    """Reopen a version's interpretation run (and, by default, the version's completion), in the engine's one lock order.

    The version row is taken first, as every source pass takes it, then the run, then the version. ~21 sites wrote the
    run and then the version, one wrote them the other way round, and passes holding the version lock reopened too:
    opposite orders, deadlocked at 16:43:24 on 2026-11-20 (interpretation_runs (4,45) against a version row)."""
    db.execute('SELECT 1 FROM versions WHERE id=%s FOR NO KEY UPDATE', (version_id,))
    db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s"
               + (" AND state<>'active'" if only_inactive else ''), (version_id,))
    if version:
        db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s', (version_id,))


class SchedulerRetired(RuntimeError):
    """Processing callers cannot submit work to the retired scheduler."""


def foreground_unit(db, version_id, kind, key, data):
    """Retain an immutable request for a synchronous caller to execute."""
    identifier = stable_id(version_id, kind, key)
    inserted = db.execute("""INSERT INTO units(id,version_id,kind,input_key,input)
        VALUES(%s,%s,%s,%s,%s) ON CONFLICT(version_id,kind,input_key) DO NOTHING RETURNING id""",
        (identifier,version_id,kind,key,Jsonb(data))).fetchone()
    if inserted:
        return str(inserted['id'])
    existing = db.execute('SELECT id FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                          (version_id,kind,key)).fetchone()
    return str(existing['id'])


def enqueue(db, name: str, key: str, args: list, *, queue='control', delay=0, priority=None):
    raise SchedulerRetired('ingestion_scheduler_retired')


def add_unit(db, version_id, kind, key, data):
    raise SchedulerRetired('ingestion_scheduler_retired')


def dispatch_units(db, version_id, *, v2, ordering, climbs_only=False):
    raise SchedulerRetired('ingestion_scheduler_retired')


def schedule_next(db, version_id):
    raise SchedulerRetired('ingestion_scheduler_retired')


def audit(db, actor, action, resource, details):
    db.execute('INSERT INTO audit(actor_id,action,resource_id,details) VALUES(%s,%s,%s,%s)',
               (actor, action, resource, Jsonb(details)))
