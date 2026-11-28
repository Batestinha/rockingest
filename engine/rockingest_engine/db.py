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
SCHEMA_VERSION = 74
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


def _migrate_schema():
    with connect() as db:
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
        db.execute(Path(__file__).with_name('migration_074.sql').read_text())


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


def enqueue(db, name: str, key: str, args: list, *, queue='control', delay=0, priority=None):
    """Publish input and DBOS execution in the caller's PostgreSQL transaction.

    priority: DBOS dequeues by ascending priority (default 0), then age."""
    db.execute('''SELECT dbos.enqueue_workflow(workflow_name => %s, queue_name => %s,
        workflow_id => %s, positional_args => %s::json[], application_name => %s,
        delay_until_epoch_ms => CASE WHEN %s > 0 THEN
          (extract(epoch FROM clock_timestamp()) * 1000)::bigint + %s::bigint * 1000 ELSE NULL END,
        priority => %s)''',
        (name, queue, key, [json.dumps(arg) for arg in args], APP, delay, delay, priority))


def add_unit(db, version_id, kind, key, data):
    unit_id = stable_id(version_id, kind, key)
    db.execute('''INSERT INTO units(id,version_id,kind,input_key,input)
                  VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
               (unit_id, version_id, kind, key, Jsonb(data)))
    return unit_id


def fresh_extraction_due(db, version_id):
    """Give fresh evidence a turn after two completed recovery turns.

    Use durable completions, not repairRound: subdivision resets that counter
    and otherwise lets one difficult page monopolize the source indefinitely.
    Verification does not consume or reset a turn; it still runs immediately.
    """
    return db.execute('''SELECT count(*)=2 AND bool_and(recovering) AS due FROM (
        SELECT kind='correct' OR input ?| ARRAY['candidateBlob','splitReason','textScope'] AS recovering
        FROM units WHERE version_id=%s AND kind IN ('extract','correct','transcribe')
            AND receipt IS NOT NULL AND completed_at IS NOT NULL
        ORDER BY completed_at DESC,ordinal DESC LIMIT 2) recent''', (version_id,)).fetchone()['due']


PREPARE_RECHECK_SECONDS = 600  # As workflows.ACTIVE_RECHECK_SECONDS: changes are caught by the token.
_prepared = {}


def preparation_token(db, version_id):
    """What a source's interpretation preparation reads, summarised cheaply.

    Retry bookkeeping (attempt, workflow_id, retry_at, a capacity wait's
    error_code) is left out: waiting for a provider changes no work. Real
    execution failures are recorded in last_execution_error and count."""
    return db.execute("""SELECT concat_ws('|',v.updated_at,v.complete_at,v.review_ready_at,v.capture_closed,v.web_recipe,v.current,
          (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE u.receipt IS NULL),max(u.completed_at),
                count(u.last_execution_error))
             FROM units u WHERE u.version_id=v.id),
          (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE i.state NOT IN ('complete','excluded')),max(i.completed_at),
                count(i.revision_id),count(i.settled_reason),count(i.technical_blocker),count(i.settled_revision_id),max(i.budget_from))
             FROM interpretation_units i WHERE i.version_id=v.id),
          (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE q.state='prepared'),max(q.created_at))
             FROM decision_requests q WHERE q.source_id=v.source_id),
          (SELECT max(updated_at) FROM settings),
          -- An attachment that settles is read by the preparation of its parent (source_attachments.extend).
          (SELECT concat_ws('/',count(*),count(c.complete_at),max(c.complete_at)) FROM sources a
             JOIN versions c ON c.source_id=a.id AND c.current WHERE a.parent_id=v.source_id AND a.scope='attachment')) AS token
        FROM versions v WHERE v.id=%s""", (version_id,)).fetchone()['token']


def dispatch_units(db,version_id,*,v2,ordering,climbs_only=False):
    """Dispatch existing prepared units; no capture, interpretation or refresh."""
    if climbs_only and db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']:return
    from .climb_work import scheduling_scope
    with scheduling_scope():
        return _dispatch_units(db,version_id,v2=v2,ordering=ordering,climbs_only=climbs_only)


def _dispatch_units(db,version_id,*,v2,ordering,climbs_only=False):
    capture_kinds = ['capture', 'file', 'download', 'page', 'asset', 'render_web', 'discover_web']
    # Approach routing calls RockDB's approach-evidence endpoint. Only the resident
    # engine holds that origin and token; the heavy capture worker has neither, so
    # routing dispatched there fails every attempt (KeyError on the origin). Its own
    # queue keeps it out of the single-slot delivery queue's assembly backlog.
    from .climb_execution import ROUTING
    for queue, kinds in [('capture', [*capture_kinds, 'seal_source', 'locate', 'image_regions', 'render_document']),
                         (ROUTING, ['climb_approach_route']),
                         ('extract', ['climb_outline_read', 'climb_outline_verify', 'climb_inventory_read', 'climb_inventory_verify', 'climb_assess', 'climb_verify_absence', 'climb_photo_check', 'climb_access_assess', 'climb_access_verify', 'climb_topo_verify', 'categorize_source', 'facility_read', 'facility_verify', 'extract', 'correct', 'verify', 'transcribe','plan_web','verify_web_plan','outline_web','verify_web_outline'])]:
        if climbs_only:kinds=[k for k in kinds if k.startswith('climb_')]
        if v2 and queue=='extract': kinds=[k for k in kinds if k not in ('extract','correct','verify')]
        if ordering:kinds=[kind for kind in kinds if kind not in ('extract','correct','verify','transcribe')]
        if queue=='extract':
            # Ordinary source preparation also uses this lane. Its media and reading
            # tickets must wait for the same operator resume as climb-only preparation.
            if db.execute('SELECT 1 FROM settings WHERE id=1 AND paused').fetchone():
                continue
            # Photo checks and topo verifications have their own slot beside the extract lane (inference_lanes.MEDIA_KINDS).
            from .inference_lanes import MEDIA_KINDS
            media=[kind for kind in kinds if kind in MEDIA_KINDS]
            kinds=[kind for kind in kinds if kind not in MEDIA_KINDS]
            if media:
                _dispatch_media(db,version_id,media)
        busy = db.execute('''SELECT count(*) FILTER (WHERE left(u.kind,6)='climb_') AS climbs,
                                    count(*) FILTER (WHERE left(u.kind,6)<>'climb_') AS others
                         FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
                         WHERE version_id=%s AND kind=ANY(%s) AND receipt IS NULL
                         AND w.status IN ('ENQUEUED','PENDING')''',
                      (version_id, kinds)).fetchone()
        extra_seat = 0
        if busy['others'] or busy['climbs']:
            # One unit of a version in flight per lane, except climb work of a large climb backlog (climb_lane).
            from .climb_lane import room
            if busy['others'] or queue != 'extract' or not room(db, version_id, busy['climbs']):
                continue
            kinds = [k for k in kinds if k.startswith('climb_')]
            extra_seat = busy['climbs'] + 1
        fresh_due = queue == 'extract' and fresh_extraction_due(db, version_id)
        # Climb work never carries the routing keys ranked below (its rank is always 5),
        # and preparation() picks climb work again from its own window. Ranking every
        # eligible climb input here read ~20k toasted omission inputs (15 KB each) and
        # took ~15 s of each pass under the version lock on Cabo (2026-11-19). The
        # rest keep their order; climb work wins on ordinal exactly as before.
        climb_kinds = [k for k in kinds if k.startswith('climb_')]
        other_kinds = [k for k in kinds if not k.startswith('climb_')]
        row = db.execute('''SELECT id,attempt,kind,version_id,ordinal,CASE WHEN kind IN ('categorize_source','locate','image_regions','verify','verify_web_plan','verify_web_outline','facility_verify') THEN 0
                                WHEN %s AND kind IN ('extract','transcribe')
                                    AND NOT (input ?| ARRAY['candidateBlob','splitReason','textScope']) THEN 1
                                WHEN kind='correct' AND (input_key LIKE 'recovery:%%'
                                    OR (jsonb_typeof(input->'targetIds')='array' AND input->'targetIds'<>'[]'::jsonb)) THEN 2
                                WHEN kind IN ('plan_web','outline_web') AND input ? 'issues'
                                    AND coalesce((input->>'round')::int,0)<3 THEN 3
                                WHEN kind='correct' OR input ? 'overviewPolicy' OR input ? 'textScope'
                                    OR input ? 'splitReason' THEN 3
                                WHEN input->>'evidenceScope'='photo' THEN 4 ELSE 5 END AS dispatch_rank FROM units
                            WHERE version_id=%s AND kind=ANY(%s)
                            AND receipt IS NULL AND workflow_id IS NULL
                            AND (retry_at IS NULL OR retry_at<=now())
                            AND (kind<>'categorize_source' OR input ? 'catalog')
                            AND (input->>'evidenceScope' IS DISTINCT FROM 'image' OR NOT (input ? 'webEvidence') OR NOT EXISTS(
                                SELECT 1 FROM units written WHERE written.version_id=units.version_id
                                AND written.input->>'pageId'=units.input->>'pageId'
                                AND written.input->>'evidenceScope'='text' AND written.receipt IS NULL))
                            AND (kind<>'render_web' OR NOT EXISTS(
                                SELECT 1 FROM jsonb_array_elements(input->'assets') asset
                                JOIN units component ON component.id=(asset->>'unitId')::uuid WHERE component.receipt IS NULL))
                            ORDER BY dispatch_rank,ordinal LIMIT 1''',
                         (fresh_due, version_id, other_kinds)).fetchone() if other_kinds else None
        if climb_kinds and (row is None or row['dispatch_rank'] == 5):
            # A unit whose answer releases a climb on its own goes first (climb_release, train 18), then ordinal.
            from .climb_release import units as releasing
            climb = db.execute('''SELECT id,attempt,kind,version_id,ordinal FROM units WHERE version_id=%s AND kind=ANY(%s)
                AND receipt IS NULL AND workflow_id IS NULL AND (retry_at IS NULL OR retry_at<=now())
                ORDER BY id=ANY(%s::uuid[]) DESC,ordinal LIMIT 1''', (version_id, climb_kinds, list(releasing(db)))).fetchone()
            if climb and (row is None or climb['ordinal'] < row['ordinal']):
                row = climb
        aged = None
        if queue == 'extract' and climb_kinds and (row is None or row.get('dispatch_rank', 5) == 5):
            # An old climb-holding question takes the turn now and then (climb_aged, 19g): never ahead of a source prerequisite.
            from . import climb_aged
            aged = climb_aged.pick(db, version_id, climb_kinds)
            if aged:
                row = aged
        if row:
            from .climb_work_order import preparation,record_admission
            row=row if aged else preparation(db,row,kinds)
            if not row:continue
            if queue=='extract':
                from .inference_admission import dispatch_paused
                if dispatch_paused():continue
                from .source_inference_order import blocked
                if blocked(db,row):continue
            workflow_id = f"unit:{row['id']}:{row['attempt']}"
            db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (workflow_id, row['id']))
            from .inference_lanes import extract_priority
            enqueue(db, 'unit', workflow_id, [str(row['id']), row['attempt']], queue='inference' if queue=='extract' else queue,
                    priority=extract_priority(db, row) if queue=='extract' else None)
            record_admission(db,row)
            if aged:
                climb_aged.record(db, row)
            if extra_seat:
                from .climb_lane import record as record_seat
                record_seat(db, row, extra_seat)


def _dispatch_media(db,version_id,kinds):
    """One photo check or topo verification of a source in flight, beside its extract lane, at the tier of the climbs it
    releases. Ranking, the requirement boundary, the pause and source order apply exactly as in the extract lane; a unit
    that releases no climb waits only while fewer than MEDIA_TIER_FREE such units are queued in all."""
    # One in flight per source, up to media_seats.SEATS while more than media_seats.BACKLOG of its open media units are on
    # photos holding a live climb (19g): an extra seat takes only climb-holding work, at its own tier.
    from . import media_seats
    busy=db.execute('''SELECT count(*) AS n FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
                     WHERE version_id=%s AND kind=ANY(%s) AND receipt IS NULL AND u.workflow_id IS NOT NULL
                     AND w.status IN ('ENQUEUED','PENDING')''',(version_id,kinds)).fetchone()['n']
    held=media_seats.photos(db,version_id)
    if busy and busy>=media_seats.seats(media_seats.holding_units(held),media_seats.limits(db)):
        return None
    from .climb_release import units as releasing
    first=db.execute('''SELECT id,attempt,kind,version_id,ordinal FROM units WHERE version_id=%s AND kind=ANY(%s)
        AND receipt IS NULL AND workflow_id IS NULL AND (retry_at IS NULL OR retry_at<=now())
        ORDER BY id=ANY(%s::uuid[]) DESC,ordinal LIMIT 1''',(version_id,kinds,list(releasing(db)))).fetchone()
    if not first:
        return None
    from .climb_work_order import preparation,record_admission
    row=preparation(db,first,kinds,held=held)
    if not row:
        return None
    from .inference_admission import dispatch_paused
    from .source_inference_order import blocked
    if dispatch_paused() or blocked(db,row):
        return None
    from .inference_lanes import MEDIA_KINDS,MEDIA_TIER_FREE,LAST_WAKING_TIER,media_priority,tier_free
    priority=media_priority(db,row)
    if busy and tier_free(priority):
        return None  # An extra seat is for work that releases a climb.
    seat=busy+1 if busy else 0
    # Only tier-free units queued less than AGED_LIFT_SECONDS count: older ones wait for their aged lift
    # (inference_lanes.lift_aged), and counted they closed this lane for days (2026-11-21: ~1,200 photo checks and topo
    # verifications never queued since 11-14).
    from .inference_lanes import AGED_LIFT_SECONDS
    if tier_free(priority) and db.execute('''SELECT count(*) AS n FROM units u JOIN dbos.workflow_status w
            ON w.workflow_uuid=u.workflow_id WHERE u.kind=ANY(%s) AND u.receipt IS NULL AND w.status='ENQUEUED'
            AND w.priority>%s AND w.created_at>(extract(epoch FROM clock_timestamp())*1000)::bigint-%s::bigint*1000''',
            (list(MEDIA_KINDS),LAST_WAKING_TIER,AGED_LIFT_SECONDS)).fetchone()['n']>=MEDIA_TIER_FREE:
        return None
    workflow_id=f"unit:{row['id']}:{row['attempt']}"
    db.execute('UPDATE units SET workflow_id=%s WHERE id=%s',(workflow_id,row['id']))
    enqueue(db,'unit',workflow_id,[str(row['id']),row['attempt']],queue='inference',priority=priority)
    record_admission(db,row)
    if seat:
        asset=(row.get('input') or {}).get('assetId')
        audit(db,None,media_seats.SEAT,str(version_id),{'seat':seat,'unitId':str(row['id']),'kind':row['kind'],'assetId':asset,
              'climbs':held.get(str(asset),(0,0))[0] if asset else 0,'priority':priority,'policy':'media-seats-v1'})
    return workflow_id


def schedule_next(db, version_id):
    from .preparation_timings import observe
    with observe(version_id) as call:
        return _schedule_next(db,version_id,call)


def _schedule_next(db, version_id, call):
    # A source contributes at most one eligible unit to each resource queue.
    # The next unit joins its tail after the previous receipt has committed.
    # Child inserts already hold FK key-share locks. NO KEY UPDATE still
    # serializes source arbitration, without making concurrent insertions
    # deadlock while both try to upgrade those locks to FOR UPDATE.
    call(db.execute,'SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (version_id,))
    from .source_categorization import prepare as prepare_categories
    call(prepare_categories,db, version_id)
    capture_kinds = ['capture', 'file', 'download', 'page', 'asset', 'render_web', 'discover_web']
    # Packaging a large website is filesystem work, not a database commit.
    # Persist the final capture before scheduling a separately recoverable seal.
    if db.execute('''SELECT 1 FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND s.kind='web' AND v.sha256 IS NULL
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=v.id
            AND u.kind=ANY(%s) AND u.receipt IS NULL)''', (version_id, capture_kinds)).fetchone():
        add_unit(db, version_id, 'seal_source', 'original-v1', {})
    # A gym, directory or municipal-wall source is read for its climbing facilities, never as natural rock.
    from . import facility_reading
    if facility_reading.enabled(db, version_id):
        call(facility_reading.schedule, db, version_id)
        return
    from .web_documents import prepare
    document_complete=call(prepare,db,version_id)
    if document_complete is False and not db.execute('SELECT current FROM versions WHERE id=%s',(version_id,)).fetchone()['current']:
        return  # A forward reconstruction has already scheduled its successor.
    from .web_order import pending as order_pending
    ordering=call(order_pending,db,version_id)
    from .interpretation import enabled as v2_enabled
    v2=v2_enabled(db)
    call(dispatch_units,db,version_id,v2=v2,ordering=ordering)
    remaining = db.execute('SELECT count(*) AS n FROM units WHERE version_id=%s AND receipt IS NULL', (version_id,)).fetchone()['n']
    if v2:
        capture_remaining=db.execute('''SELECT count(*) n FROM units WHERE version_id=%s AND kind=ANY(%s)
            AND receipt IS NULL''',(version_id,[*capture_kinds,'seal_source'])).fetchone()['n']
        # Written only when it changes: an unchanged rewrite still makes a new row version.
        db.execute('''UPDATE versions SET capture_closed=%s,updated_at=greatest(captured_at,
            coalesce((SELECT max(completed_at) FROM units WHERE version_id=versions.id),captured_at)) WHERE id=%s
            AND (capture_closed IS DISTINCT FROM %s OR updated_at IS DISTINCT FROM greatest(captured_at,
            coalesce((SELECT max(completed_at) FROM units WHERE version_id=versions.id),captured_at)))''',
                   (capture_remaining==0,version_id,capture_remaining==0))
        from .interpretation import prepare as prepare_interpretations,completion
        version=db.execute('SELECT * FROM versions WHERE id=%s',(version_id,)).fetchone()
        # Preparation and completion re-derive this source's interpretation
        # state (~25 refresh modules). Every capacity-wait retry and every
        # maintenance pass used to repeat them with nothing changed: a database
        # core spent finding nothing (2026-11-08). Repeat them only when what
        # they read changed, or at the latest after PREPARE_RECHECK_SECONDS.
        token=call(preparation_token,db,version_id)
        checked=_prepared.get(str(version_id))
        if checked and checked[1]==token and time.monotonic()-checked[0]<PREPARE_RECHECK_SECONDS:
            from .interpretation_schedule import schedule
            call(schedule,db)
            return
        if not ordering and document_complete is not False:
            call(prepare_interpretations,db,version)
        from .interpretation_schedule import schedule
        call(schedule,db)
        if call(completion,db,version_id):
            db.execute('UPDATE versions SET complete_at=coalesce(complete_at,now()) WHERE id=%s',(version_id,))
        else:
            db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s',(version_id,))
        # Taken after this preparation's own writes; concurrent changes alter it.
        _prepared[str(version_id)]=(time.monotonic(),call(preparation_token,db,version_id))
        return
    from .source_context import pending_refresh
    remaining += pending_refresh(db, version_id)
    from .identity_quality import pending_count as pending_identity_checks
    remaining += pending_identity_checks(db, version_id)
    from .image_scope import pending_count as pending_image_checks
    remaining += pending_image_checks(db, version_id)
    from .visual_coverage import pending_count as pending_visual_coverage_checks
    remaining += pending_visual_coverage_checks(db, version_id)
    from .semantics import COMPATIBLE_RECIPES
    remaining += int(document_complete is False)
    remaining += db.execute("""SELECT count(*) AS n FROM pages WHERE version_id=%s
        AND (text<>'' OR image_blob IS NOT NULL)
        AND container_page_id IS NULL
        AND (%s OR EXISTS(SELECT 1 FROM review_document_pages d WHERE d.page_id=pages.id))
        AND (interpretation_recipe IS NULL OR NOT (interpretation_recipe=ANY(%s)))""",
                            (version_id, document_complete is None, COMPATIBLE_RECIPES)).fetchone()['n']
    capture_remaining = db.execute("SELECT count(*) AS n FROM units WHERE version_id=%s AND kind=ANY(%s) AND receipt IS NULL",
                                   (version_id, [*capture_kinds, 'seal_source'])).fetchone()['n']
    db.execute('''UPDATE versions SET capture_closed=%s,
                 complete_at=CASE WHEN %s=0 THEN COALESCE(complete_at,now()) ELSE NULL END,
                 updated_at=now() WHERE id=%s''', (capture_remaining == 0, remaining, version_id))


def audit(db, actor, action, resource, details):
    db.execute('INSERT INTO audit(actor_id,action,resource_id,details) VALUES(%s,%s,%s,%s)',
               (actor, action, resource, Jsonb(details)))
