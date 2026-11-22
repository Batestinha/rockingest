"""Which source versions a write touched since a reader last looked (19f, 2026-11-22; migration_069).

Triggers on the tables the positions pass and the source maps digest read append each write statement's keys to
version_token_changes: version ids, source ids, decision request ids, binding entity keys. A reader keeps, per version, the
marker it saw when it computed a token and computes the token again only when the marker moved. The marker counts rows as
well as the last id, so a writer that committed late (after a row with a higher id was seen) still moves it. Rows older than
KEEP_SECONDS are pruned in bounded batches; a version whose rows were pruned moves once (its count drops): one extra
recompute, never a missed change."""
import logging
import time
import uuid

KEEP_SECONDS = 2 * 3600  # older than the readers' 30-minute full rehash, whichever is older
PRUNE_EVERY_SECONDS = 600
PRUNE_BATCH = 20000
_pruned = {'at': None}


MISSING = 'rocksuite.token_change_log_missing'
MISSING_RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + MISSING))
_schema_checked = [False]


def installed(db):
    """Whether migration 069's log exists; anything else (a database before 069, a stand-in) reads as not installed, and
    the readers keep their pre-19f paths. On a database at schema 69 or later that is a fault, not a fallback: 19f would
    look deployed while every reader rehashed everything, so it is logged as an ERROR and audited, once per process."""
    row = db.execute("SELECT to_regclass('version_token_changes') AS name").fetchone()
    try:
        present = bool(row and row['name'])
    except (KeyError, TypeError, IndexError):
        present = False
    if not present and not _schema_checked[0]:
        _schema_checked[0] = True
        _report_missing(db)
    return present


def _report_missing(db):
    try:
        with db.transaction():
            schema = db.execute('SELECT max(version) AS version FROM engine_schema').fetchone()
        version = int(schema['version'])
    except Exception:
        return  # no schema to compare with (a stand-in): nothing to report
    if version < 69:
        return
    logging.getLogger(__name__).error('version_token_changes is missing on engine schema %s: the positions tokens and the '
                                      'source maps digest fall back to rehashing every version', version)
    try:
        from .db import audit
        with db.transaction():
            audit(db, None, MISSING, MISSING_RESOURCE, {'schema': version, 'policy': 'token-changes-v1'})
    except Exception:
        logging.getLogger(__name__).exception('token change log missing audit failed')


def markers(db, version_ids):
    """{version id: marker} for the given versions, from log rows naming the version, its source, a decision request of
    its source or a binding of one of its entities; None when the log is not installed. Index reads only."""
    if not version_ids:
        return {}
    if not installed(db):
        return None
    wanted = [str(v) for v in version_ids]
    sources = {str(r['id']): str(r['source_id']) for r in db.execute(
        'SELECT id, source_id FROM versions WHERE id=ANY(%s::uuid[])', (wanted,)).fetchall()}
    by_version = {str(r['key']): (r['n'], r['last']) for r in db.execute(
        '''SELECT version_id AS key, count(*) AS n, max(id) AS last FROM version_token_changes
           WHERE version_id=ANY(%s::uuid[]) GROUP BY version_id''', (wanted,)).fetchall()}
    by_source = {str(r['key']): (r['n'], r['last']) for r in db.execute(
        '''SELECT source_id AS key, count(*) AS n, max(id) AS last FROM version_token_changes
           WHERE source_id=ANY(%s::uuid[]) GROUP BY source_id''', (sorted(set(sources.values())),)).fetchall()}
    # A decision belongs to its request's source; a binding to its entity's version. Resolved here, never in the trigger.
    by_request = {str(r['key']): (r['n'], r['last']) for r in db.execute(
        '''SELECT q.source_id AS key, count(*) AS n, max(c.id) AS last FROM version_token_changes c
           JOIN decision_requests q ON q.id=c.request_id
           WHERE c.request_id IS NOT NULL AND q.source_id=ANY(%s::uuid[]) GROUP BY q.source_id''', (sorted(set(sources.values())),)).fetchall()}
    by_binding = {str(r['key']): (r['n'], r['last']) for r in db.execute(
        '''SELECT e.version_id AS key, count(*) AS n, max(c.id) AS last FROM version_token_changes c
           JOIN entities e ON e.key=c.entity_key
           WHERE c.entity_key IS NOT NULL AND e.version_id=ANY(%s::uuid[]) GROUP BY e.version_id''', (wanted,)).fetchall()}
    return {key: (by_version.get(key, (0, 0)), by_source.get(sources.get(key), (0, 0)),
                  by_request.get(sources.get(key), (0, 0)), by_binding.get(key, (0, 0))) for key in wanted}


def prune(db, *, clock=time.monotonic):
    """Drop log rows older than KEEP_SECONDS, at most every PRUNE_EVERY_SECONDS and PRUNE_BATCH rows at a time (oldest first,
    by the logged_at index), so a backlog is worked off over passes, never in one long delete."""
    now = clock()
    if _pruned['at'] is not None and now - _pruned['at'] < PRUNE_EVERY_SECONDS:
        return 0
    _pruned['at'] = now
    if not installed(db):
        return 0
    deleted = db.execute('''DELETE FROM version_token_changes WHERE id IN (SELECT id FROM version_token_changes
        WHERE logged_at < now()-make_interval(secs=>%s) ORDER BY logged_at LIMIT %s)''', (KEEP_SECONDS, PRUNE_BATCH))
    return getattr(deleted, 'rowcount', 0) or 0
