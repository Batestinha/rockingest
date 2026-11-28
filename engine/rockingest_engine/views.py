from collections import OrderedDict
from datetime import datetime, timezone, timedelta
import json
import logging
import threading
import time

from .db import digest
from .locations import locate, review_citation
from .interpretation_locations import publication_contexts, focus_citation
from .semantics import COMPATIBLE_RECIPES
from .work_issues import current_unit_issue,CURRENT_ISSUE_SQL
from .source_lifecycle import PRIMARY_WORK_SQL, follow_up



def issue_kind(code):
    """A unit queued for a model account or host capacity is waiting its turn, not a problem: the UI said "Needs
    attention" for every queued source (2026-11-12). A sign-in that lapsed does need a person."""
    from .connection_health import AUTH_ERRORS
    from .recovery import execution_wait
    if code in AUTH_ERRORS:
        return 'external'
    if execution_wait(code):
        return 'wait'
    # An uploaded archive extracted across runs (16k) continues by itself where it stopped: progress, not a failure.
    if code == 'archive_in_progress':
        return 'wait'
    # A unit an operator held (operator_held:<reason>, audited) waits for its fix; it is not a defect.
    if code.startswith('operator_held:'):
        return 'wait'
    # A worker handed back to arbitration, or an ink-region check parked until its retry, is waiting.
    # worker_recovery_repeated is the stop after too many of those handbacks, so it stays a defect.
    if code in ('worker_recovery', 'topo_ink_region_parked'):
        return 'wait'
    # A website refusing or failing (bot challenge, untrusted certificate, HTTP error) is outside Rockingest.
    from .capture import website_answer
    return 'external' if website_answer(code) or any(x in code for x in ('provider', 'auth', 'rate_limited', 'http_', 'inference_')) else 'defect'

def iso(value):
    return value.isoformat() if value is not None else None


def column_letter(index):
    result = ''
    while index >= 0:
        result = chr(97 + index % 26) + result
        index = index // 26 - 1
    return result


# What a settled capture recorded (16k: sources.capture_blocked, once per unit and answer: the website's or the file's
# answer, the weekly probe, and for an archive its counts and limits), so Sources can say why a website or a file is not
# read and when it is tried again. Only these keys pass, so a strict client never meets an unknown one.
SETTLED_DETAIL_KEYS = ('entries', 'bytes', 'archiveBytes', 'limits', 'upload', 'entry', 'entryBytes', 'entryPacked', 'ratio',
                       'exitCode', 'reason', 'memoryLimitBytes')
SETTLED_LIMIT_KEYS = ('entries', 'bytes', 'entry')


def settled_detail(numbers):
    """The recorded numbers a client may read: known keys only, limits as their three counts."""
    kept = {key: numbers[key] for key in SETTLED_DETAIL_KEYS if key in numbers and numbers[key] is not None}
    if isinstance(kept.get('limits'), dict):
        kept['limits'] = {key: kept['limits'][key] for key in SETTLED_LIMIT_KEYS if key in kept['limits']}
    else:
        kept.pop('limits', None)
    if 'entry' in kept:
        kept['entry'] = str(kept['entry'])[:300]
    if 'reason' in kept:
        kept['reason'] = str(kept['reason'])[:200]
    return kept


def mark_settled_captures(db, source_id, units, issues):
    """Each issue whose unit settled on its current answer gets that settle: when, the probe interval and the numbers."""
    from .capture import CAPTURE_BLOCKED, FILE_ANSWERS, website_answer
    wanted = {str(unit['id']): unit['error_code'] for unit in units
              if unit['error_code'] in FILE_ANSWERS or website_answer(unit['error_code'])}
    if not wanted:
        return
    found = {(row['details'].get('unitId'), row['details'].get('reason')): row for row in db.execute(
        """SELECT DISTINCT ON (details->>'unitId',details->>'reason') details,created_at FROM audit
        WHERE resource_id=%s AND action=%s AND details->>'unitId'=ANY(%s)
        ORDER BY details->>'unitId',details->>'reason',created_at DESC""", (source_id, CAPTURE_BLOCKED, list(wanted))).fetchall()}
    for unit, issue in zip(units, issues):
        row = found.get((str(unit['id']), unit['error_code']))
        if row:
            issue['settled'] = {'at': iso(row['created_at']), 'probeSeconds': int(row['details'].get('probeSeconds') or 0),
                                'details': settled_detail(row['details'].get('details') or {})}


def validation_hold_issue(rows):
    """Readings held for repeating the same validation error, with the entities it names (sidecar-e7, 2026-11-22)."""
    entities=sorted({str(e) for r in rows for e in ((r['details'] or {}).get('entities') or [])})
    named=', '.join(entities[:6])+(f' and {len(entities)-6} more' if len(entities)>6 else '')
    return {'kind':'defect','stage':'verification','code':'repeated_validation_errors',
            'message':'Repeating the same validation error'+(f' on {named}' if named else '')
                +'; held until the code, the evidence or a person changes it',
            'count':len(rows),'retryAt':None,'entities':entities}


RECEIPT_PRESENT = 'CASE WHEN receipt IS NULL THEN NULL ELSE true END AS receipt'


def source_row(db, source, version, *, review_page_progress=False, processing_details=False, interpretation=False, reviewed_pages=False, human_review=False, lifecycle=False,
               capture_details=False, climb_details=False):
    # Refining a finished source happens in the background: it is not the source being processed, and waiting its turn is no problem.
    # Only whether each unit has a receipt is used here (source_row's `receipt is None`, work_issues.current_unit_issue;
    # mark_settled_captures reads ids and codes), never its content: reading every receipt was the overview's units TOAST
    # (1.65 GB/min while the Sources page was watched, 2026-11-22 13:53). IS NULL reads only the null bitmap. Nor is the unit's
    # input read: its recipe was selected and never used, and inputs average ~9 kB (19g's restart: units TOAST 4.7 GB/min).
    units = db.execute(f"""SELECT id,kind,CASE WHEN receipt IS NULL THEN NULL ELSE true END AS receipt,error_code,retry_at,completed_at,workflow_id FROM units WHERE version_id=%s
        AND {PRIMARY_WORK_SQL}""", (version['id'],)).fetchall()
    counts = db.execute('''SELECT count(*) AS total,
        count(*) FILTER(WHERE d.id IS NULL OR d.decision='corrected' OR (d.decision='approved' AND delivery.state='revoked')) AS pending,
        count(*) FILTER(WHERE NOT f.ready) AS unverified,
        count(DISTINCT coalesce(p.container_page_id,p.id)) FILTER(WHERE f.ready AND
            (d.id IS NULL OR d.decision='corrected' OR (d.decision='approved' AND delivery.state='revoked'))) AS ready_pages,
        count(DISTINCT coalesce(p.container_page_id,p.id)) AS fact_pages,
        count(DISTINCT coalesce(p.container_page_id,p.id)) FILTER(WHERE
            d.id IS NULL OR d.decision='corrected' OR (d.decision='approved' AND delivery.state='revoked')) AS undecided_pages,
        count(*) FILTER(WHERE d.note NOT LIKE 'Automatic:%%') AS person_facts,
        count(DISTINCT coalesce(p.container_page_id,p.id)) FILTER(WHERE d.note NOT LIKE 'Automatic:%%' OR
            d.id IS NULL OR d.decision='corrected' OR (d.decision='approved' AND delivery.state='revoked')) AS person_pages
        FROM facts f JOIN pages p ON p.id=f.page_id
        LEFT JOIN LATERAL(SELECT * FROM decisions WHERE fact_id=f.id OR id=f.inherited_decision_id
            ORDER BY created_at DESC,id DESC LIMIT 1) d ON true
        LEFT JOIN deliveries delivery ON delivery.id=d.request_id
        WHERE f.version_id=%s AND NOT f.superseded''', (version['id'],)).fetchone()
    stages = page_status_rows(db, version['id'])
    pages = len(stages)
    presentation = db.execute('''SELECT count(*) AS total,count(*) FILTER(WHERE
        (u.kind<>'capture' OR p.web_evidence IS NOT NULL) AND (p.image_blob IS NULL OR p.geometry IS NOT NULL)) AS completed
        FROM pages p JOIN units u ON u.id=p.unit_id WHERE p.version_id=%s AND p.container_page_id IS NULL''',
        (version['id'],)).fetchone()
    capture = [unit for unit in units if unit['kind'] in ('page', 'capture')]
    errors = [unit for unit in units if current_unit_issue(unit)]
    pending_deliveries = db.execute("SELECT count(*) AS n FROM climb_outbox WHERE version_id=%s AND state NOT IN ('delivered','superseded')", (version['id'],)).fetchone()['n']
    awaiting_source = counts['pending'] if version['sha256'] is None else counts['unverified']
    counts['pending'] -= awaiting_source
    complete = (version.get('review_ready_at') or version['complete_at']) is not None
    activity = ('Ready for review' if complete else
                'Some pages need further interpretation; automatic retry is scheduled' if any(u['error_code'] == 'interpretation_not_verified' for u in errors) else errors[0]['error_code'].replace('_', ' ') if errors else
                'Sealing captured source' if any(u['kind']=='seal_source' and u['receipt'] is None for u in units) else
                'Capturing source' if not version['capture_closed'] else 'Checking source meaning and relationships')
    progress = {
        'capture': {'state': 'complete' if version['capture_closed'] else 'capturing', 'pages': pages,
                    'totalPages': pages if version['capture_closed'] else len(capture) if source['kind'] == 'file' else None,
                    'discoveredPages': max(pages, len(capture)), 'bytesReceived': None},
        'extraction': {'completed': sum(bool(p['extracted']) and not p['extracting'] for p in stages),
                       'total': pages if version['capture_closed'] else None},
        'verification': {'completed': sum(bool(p['checked']) and not p['pending'] for p in stages),
                         'total': pages if version['capture_closed'] else None},
        'presentation': {'completed': presentation['completed'], 'total': presentation['total'] if version['capture_closed'] else None},
        'facts': {'ready': counts['pending'], 'awaitingVerification': awaiting_source, 'reviewed': counts['total'] - counts['pending'] - awaiting_source},
        'automatedComplete': complete, 'activity': activity, 'lastProgressAt': iso(version['updated_at']),
        'linkedSources': {'total': 0, 'complete': 0},
        'remaining': ([{'stage': 'capture' if not version['capture_closed'] else 'extraction',
                       'count': sum(unit['receipt'] is None for unit in units)}] if any(unit['receipt'] is None for unit in units) else [])
                      + ([{'stage': 'delivery', 'count': pending_deliveries}] if pending_deliveries else []),
        'issues': [{'kind': issue_kind(unit['error_code']),
                    'stage': unit['kind'], 'code': unit['error_code'], 'message': unit['error_code'].replace('_', ' '),
                    'count': 1, 'retryAt': iso(unit['retry_at'])} for unit in errors[:30]],
    }
    if capture_details:
        # Opt in so already-loaded clients with a strict schema keep working.
        mark_settled_captures(db, source['id'], errors[:30], progress['issues'])
    if climb_details:
        # What the source gave and what is on its way, for Sources organised around climbs (user, 2026-11-21).
        from .climb_reporting import row_summary
        progress['climbs'] = row_summary(db, source['id'], version['id'])
    from .climb_proposals import enabled as proposal_review
    from .operation_modes import current as operation_mode
    if proposal_review(db) or operation_mode(db) == 'automatic':
        # People review climb import proposals: these decide the source's review section. In
        # automatic mode none wait, so a finished source is reviewed without anyone's turn.
        progress['proposals'] = {'awaiting': db.execute('''SELECT count(*) n FROM climb_proposals
            WHERE version_id=%s AND state='awaiting_review' ''', (version['id'],)).fetchone()['n']}
    if lifecycle:
        progress['reviewReadyAt'] = iso(version.get('review_ready_at') or version['complete_at'])
        progress['followUp'] = follow_up(db, version)
    if review_page_progress or processing_details:
        # Opt in so already-loaded clients with a strict schema keep working.
        progress['facts']['pagesWithReady'] = counts['ready_pages'] if version['sha256'] is not None else 0
    if reviewed_pages:
        # A page counts once every fact on it has a decision. Pages with no facts have nothing to review.
        progress['facts']['pagesReviewable'] = counts['fact_pages']
        progress['facts']['pagesReviewed'] = counts['fact_pages'] - counts['undecided_pages']
    if human_review:
        # Automatic approvals are nobody's review: a page is only a person's to review if one decided on it or still has to.
        progress['facts']['reviewedByPerson'] = counts['person_facts']
        progress['facts']['pagesReviewable'] = counts['person_pages']
        progress['facts']['pagesReviewed'] = counts['person_pages'] - counts['undecided_pages']
        progress['facts']['pagesAutomatic'] = counts['fact_pages'] - counts['person_pages']
    if version.get('web_recipe'):
        book=guidebook_projection(db,version['id'])
        captured=db.execute('SELECT count(*) AS n FROM captured_documents WHERE version_id=%s',(version['id'],)).fetchone()['n']
        progress['capture'].update(pages=captured,totalPages=captured if version['capture_closed'] else None,discoveredPages=len(capture))
        built=sum(e['pages'] or 0 for e in book['editions'])
        constructed=bool(book['editions']) and all(e['constructed'] for e in book['editions'])
        progress['presentation']={'completed':built,'total':built if constructed else None}
        progress['extraction']['total']=built if constructed else None
        progress['verification']['total']=built if constructed else None
        if version['capture_closed'] and not constructed:
            activity=progress['activity']='Organizing and checking guidebook pages'
        from .web_order import pending as order_pending
        if order_pending(db,version['id']):
            activity=progress['activity']='Checking guidebook page order'
        if processing_details:progress['website']={**book,'document':None}
    if interpretation:
        from .interpretation_views import progress as interpretation_progress
        current=interpretation_progress(db,version['id'],schema_version=3 if interpretation=='v3' else 2,reuse=True)
        if current is not None: progress['interpretation']=current
    blockers=db.execute('''SELECT technical_blocker code,count(*) n FROM interpretation_units
        WHERE version_id=%s AND state='blocked' AND technical_blocker IS NOT NULL GROUP BY technical_blocker''',(version['id'],)).fetchall()
    if blockers and not complete:
        activity=progress['activity']='Some source checks are blocked; other work may continue'
        progress['issues'].extend({'kind':'defect','stage':'verification','code':r['code'],
            'message':'Automatic processing limit reached; verification is incomplete' if r['code']=='interpretation_budget_exhausted'
                else 'Automatic re-check changed nothing; this item will finish unverified and stay visible for review' if r['code']=='repeated_recovery_plan'
                else 'The sources for this comparison have no automatic checks left; it will finish unverified and stay visible for review' if r['code']=='reconciliation_sources_spent'
                else r['code'].replace('_',' '),'count':r['n'],'retryAt':None} for r in blockers)
    from .interpretation_budget import HELD_PREFIX, REPEATED_VALIDATION, VALIDATION_HELD
    repeating=db.execute('''SELECT a.details FROM interpretation_units i CROSS JOIN LATERAL (SELECT details FROM audit a
        WHERE a.resource_id=i.id AND a.action=%s ORDER BY a.created_at DESC LIMIT 1) a
        WHERE i.version_id=%s AND i.state='complete' AND i.settled_reason=%s''',
        (VALIDATION_HELD,version['id'],HELD_PREFIX+REPEATED_VALIDATION)).fetchall()
    if repeating:progress['issues'].append(validation_hold_issue(repeating))
    if processing_details:
        from .processing import details
        progress['details'] = details(db, source, version, progress, page_stages=stages)
    return {'sourceId': str(source['id']), 'documentId': str(version['id']), 'displayName': source['display_name'],
            'sourceKind': source['kind'], 'sourceUrl': source['url'], 'parentSourceId': str(source['parent_id']) if source['parent_id'] else None,
            'addedAt': iso(source['created_at']), 'originPageUrl': source['origin_url'], 'status': 'ready_for_review' if counts['pending'] else 'approved' if complete else 'processing',
            'activity': activity, 'pendingFacts': counts['pending'], 'processing': not complete,
            'nextCheckAt': iso(source['next_check_at']) if source['monitor_minutes'] else None,
            'lastApprovedAt': None, 'progress': progress}


# A source's row takes dozens of queries, and the page asks for all of them every 15 s.
# A finished source reuses its row until something about it changes; one still being
# processed also refreshes its timings in the background, while the page gets the last row.
# Rows are built by one background builder at a time: right after a restart the cache is
# empty while the engine's own maintenance keeps the database busy, and a page that built
# every row itself never answered (2026-11-07: Cabo's counts alone took 10 s cold, and
# the whole list ran past every timeout). A page lists the rows it has and polls again
# soon for the rest; only a few quick rows are built inline so a new source shows at once.
SETTLED_ROW_SECONDS = 600
INLINE_BUILD_SECONDS = 4
BUILD_STATEMENT_TIMEOUT_MS = 180000
MISSING_ROWS_POLL_MS = 2000
WATCH_SECONDS = 45
# The watcher keeps saved rows current only while someone looks at the Sources page: with nobody on it,
# its fingerprint of every source and the row rebuilds it queued were most of a quiet engine's database
# time (2026-11-09). The first page visit after a quiet spell runs a watch pass at once. The web polls
# /sources-overview/v2 every 15 s only while the tab is visible (fdd22e, 2026-11-22), so a closed or hidden
# tab disarms the watcher after 90 s instead of 5 min (each watched minute read ~6-8 GB, b9 13:53).
VIEW_IDLE_SECONDS = 90
_last_viewed = 0.0
CHURN_REBUILD_SECONDS = 180
_rows = {}
_rows_lock = threading.Lock()
_refreshing = set()
_pending = []
_builder_lock = threading.Lock()
_watcher_started = threading.Event()
HOST_WAITS = {'administrative_pause', 'inference_capacity', 'inference_workers_unavailable', 'inference_cpu_capacity', 'inference_memory_capacity'}
log = logging.getLogger(__name__)


def source_fingerprints(db, version_ids):
    """What a source's review state depends on, for all of them in one query."""
    return {key: stable + '|' + churn for key, (stable, churn) in source_fingerprint_parts(db, version_ids).items()}


def source_fingerprint_parts(db, version_ids):
    """(stable, churn) per version. A stable change refreshes a saved row on the next watch round, a churn change at most
    every CHURN_REBUILD_SECONDS.

    19j (2026-11-22): with the token change log (migration_069) the facts, units, decisions and deliveries aggregates, which
    re-read every fact and unit of every current source on every watch round while the Sources page was open (b9's statio
    13:53: facts 2.3 GB/min, decisions 0.7), become the version's change-log marker, in churn: a fact-only change shows within
    CHURN_REBUILD_SECONDS (fdd22e: the rows show no fact counts). The fast path stays stable, so it shows on the next round:
    the version and source fields (status, In progress / Done), whether any of its units is still open (the 'processing'
    state), its open units' error codes and retry times (issues, website and file blocks), its interpretation roots, climb
    deliveries, reconciliation, assemblies and proposals. Before migration_069 the full read stands (_fingerprint_parts_full)."""
    from . import token_changes
    marks = token_changes.markers(db, [str(v) for v in version_ids])
    if marks is None:
        return _fingerprint_parts_full(db, version_ids)
    return {str(row['id']): (row['fingerprint'], json.dumps(marks.get(str(row['id'])), default=str) + '|' + row['churn'])
            for row in db.execute('''SELECT v.id,concat_ws('|',v.updated_at,v.complete_at,v.review_ready_at,v.capture_closed,v.sha256,
          s.display_name,s.next_check_at,s.fact_visibility,
          EXISTS(SELECT 1 FROM units u WHERE u.version_id=v.id AND u.receipt IS NULL),
          (SELECT concat_ws('/',count(*),sum(hashtext(concat_ws(':',u.kind,u.error_code,u.retry_at)))::bigint)
             FROM units u WHERE u.version_id=v.id AND u.receipt IS NULL AND u.error_code IS NOT NULL),
          (SELECT concat_ws('/',count(*),max(delivered_at),sum(attempt)) FROM climb_outbox WHERE version_id=v.id),
          (SELECT checked_at FROM climb_reconciliation WHERE source_id=s.id),
          (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE state<>'ready')) FROM climb_assemblies WHERE version_id=v.id),
          (SELECT concat_ws('/',count(*) FILTER(WHERE state='awaiting_review'),max(updated_at)) FROM climb_proposals WHERE version_id=v.id),
          (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE i.state NOT IN ('complete','excluded')),max(i.completed_at))
             FROM interpretation_units i WHERE i.version_id=v.id)) AS fingerprint,
          -- Climb work moves on every pass; a row shows its counts within the churn interval, not on every change.
          coalesce((SELECT concat_ws('/',count(*) FILTER(WHERE state IN ('pending','running','waiting','blocked')),
             count(*) FILTER(WHERE state='failed'),max(updated_at)) FROM climb_work WHERE version_id=v.id),'') AS churn
        FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.id=ANY(%s::uuid[])''', (list(version_ids),)).fetchall()}


def _fingerprint_parts_full(db, version_ids):
    """(stable, churn) per version from the full aggregates, for a database before migration_069. Churn is retry
    bookkeeping: it flips on every provider wait while the counts a reader sees stay the same."""
    return {str(row['id']): (row['fingerprint'], row['churn']) for row in db.execute('''SELECT v.id,concat_ws('|',v.updated_at,v.complete_at,v.review_ready_at,v.capture_closed,v.sha256,
          s.display_name,s.next_check_at,s.fact_visibility,
          (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE u.receipt IS NULL),max(u.completed_at))
             FROM units u WHERE u.version_id=v.id),
          (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE f.ready),count(*) FILTER(WHERE f.superseded),count(*) FILTER(WHERE f.removed),
                sum(hashtext(f.fact_sha256)::bigint),count(f.inherited_decision_id)) FROM facts f WHERE f.version_id=v.id),
          (SELECT concat_ws('/',count(*),max(d.created_at)) FROM decisions d JOIN decision_requests q ON q.id=d.request_id WHERE q.source_id=v.source_id),
          (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE state NOT IN ('delivered','revoked','reviewed')),count(*) FILTER(WHERE state='revoked'))
             FROM deliveries WHERE version_id=v.id),
          (SELECT concat_ws('/',count(*),max(delivered_at),sum(attempt)) FROM climb_outbox WHERE version_id=v.id),
          (SELECT checked_at FROM climb_reconciliation WHERE source_id=s.id),
          (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE state<>'ready')) FROM climb_assemblies WHERE version_id=v.id),
          (SELECT concat_ws('/',count(*) FILTER(WHERE state='awaiting_review'),max(updated_at)) FROM climb_proposals WHERE version_id=v.id),
          (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE i.state NOT IN ('complete','excluded')),max(i.completed_at))
             FROM interpretation_units i WHERE i.version_id=v.id)) AS fingerprint,
          (SELECT concat_ws('/',sum(u.attempt),count(u.workflow_id),count(u.error_code)) FROM units u WHERE u.version_id=v.id)
          -- Climb work moves on every pass; a row shows its counts within the churn interval, not on every change.
          ||'|'||coalesce((SELECT concat_ws('/',count(*) FILTER(WHERE state IN ('pending','running','waiting','blocked')),
             count(*) FILTER(WHERE state='failed'),max(updated_at)) FROM climb_work WHERE version_id=v.id),'') AS churn
        FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.id=ANY(%s::uuid[])''', (list(version_ids),)).fetchall()}


def _build_row(db, source_id, options):
    """This source's row, saved for the page; False when the source is gone."""
    source = db.execute('SELECT * FROM sources WHERE id=%s', (source_id,)).fetchone()
    version = db.execute('SELECT * FROM versions WHERE source_id=%s AND current', (source_id,)).fetchone()
    if not source or not version:
        return False
    stable, churn = source_fingerprint_parts(db, [version['id']]).get(str(version['id']), (None, None))
    row = source_row(db, source, version, **dict(options))
    with _rows_lock:
        _rows[(source_id, options)] = {'fingerprint': (stable, churn), 'at': time.monotonic(), 'row': row}
    return True


def _queue_rows(source_ids, options):
    """Have the background builder build these rows, skipping any already on their way."""
    with _rows_lock:
        wanted = [source_id for source_id in source_ids if (source_id, options) not in _refreshing]
        _refreshing.update((source_id, options) for source_id in wanted)
        _pending.extend((source_id, options) for source_id in wanted)
    if wanted:
        threading.Thread(target=_build_pending, daemon=True).start()
    return wanted


def _build_pending():
    """One builder at a time, on its own patient connection: building rows must never
    starve the engine's work, and one slow source must never cost the others their row."""
    from .db import connect
    while _pending:
        if not _builder_lock.acquire(blocking=False):
            return
        try:
            while True:
                with _rows_lock:
                    if not _pending:
                        break
                    source_id, options = _pending.pop(0)
                try:
                    with connect(BUILD_STATEMENT_TIMEOUT_MS) as db:
                        started = time.monotonic()
                        built = _build_row(db, source_id, options)
                        db.rollback()
                        if built and time.monotonic() - started > 10:
                            log.info('Overview row for source %s took %.0f s', source_id, time.monotonic() - started)
                except Exception as error:
                    log.warning('Overview row for source %s not built: %s', source_id, error)
                finally:
                    with _rows_lock:
                        _refreshing.discard((source_id, options))
        finally:
            _builder_lock.release()


def _with_current_wait(row, reason):
    """A saved row with today's wait reason. Pauses and host limits change for every source
    at once, and a row built during a deploy would otherwise still say paused long after.
    Reasons specific to a source, such as a sign-in or rate limit, stay as they were."""
    interpretation = row['progress'].get('interpretation') or {}
    throughput = interpretation.get('throughput') or {}
    saved = throughput.get('waitReason')
    if not saved or saved == reason or not (saved in HOST_WAITS or saved.startswith('host_')):
        return row
    return {**row, 'progress': {**row['progress'], 'interpretation': {**interpretation,
            'throughput': {**throughput, 'waitReason': reason}}}}


def overview_rows(db, source_ids, **options):
    """Rows for these sources, in order, leaving out the ones not built yet: the page always
    answers at once and runs none of the counting itself. A source never seen before is
    built inline while that stays quick; the rest, and every source the watcher saw change,
    come from the background builder at a later poll."""
    global _last_viewed
    key = tuple(sorted(options.items()))
    now = time.monotonic()
    if now - _last_viewed > VIEW_IDLE_SECONDS and _watcher_started.is_set():
        threading.Thread(target=_watch_now, daemon=True).start()
    _last_viewed = now
    items, expired, missing = [], [], []
    from .throughput import current_wait
    wait = current_wait(db)
    deadline = time.monotonic() + INLINE_BUILD_SECONDS
    for source_id in source_ids:
        source_id = str(source_id)
        cached = _rows.get((source_id, key))
        if not cached and time.monotonic() < deadline and (source_id, key) not in _refreshing:
            try:
                _build_row(db, source_id, key)
                cached = _rows.get((source_id, key))
            except Exception as error:
                db.rollback()
                log.warning('Overview row for source %s left to the builder: %s', source_id, error)
        if not cached:
            missing.append(source_id)
            continue
        # The watcher queues a row as soon as its source's fingerprint changes; age alone only
        # rebuilds after SETTLED_ROW_SECONDS. A processing row used to be recounted every minute
        # while the page was open, whether or not anything had changed (2026-11-09).
        if now - cached['at'] > SETTLED_ROW_SECONDS:
            expired.append(source_id)
        items.append(_with_current_wait(cached['row'], wait))
    _queue_rows(missing + expired, key)
    return items, missing


def _watch_once(db):
    """Which saved rows no longer match their source, queued for the builder."""
    with _rows_lock:
        cached = list(_rows.items())
    if not cached:
        return []
    source_ids = sorted({source_id for (source_id, _), _ in cached})
    versions = {str(row['source_id']): str(row['id']) for row in
                db.execute('SELECT id,source_id FROM versions WHERE source_id=ANY(%s::uuid[]) AND current', (source_ids,)).fetchall()}
    fingerprints = source_fingerprint_parts(db, list(versions.values()))
    now = time.monotonic()
    changed = {}
    for (source_id, options), entry in cached:
        current = fingerprints.get(versions.get(source_id))
        # Retry bookkeeping alone refreshes a row at most every CHURN_REBUILD_SECONDS: a
        # rebuild recounts every fact, and provider waits flip it on every retry (2026-11-08).
        if current is None or entry['fingerprint'][0] != current[0] or \
                (entry['fingerprint'] != current and now - entry['at'] >= CHURN_REBUILD_SECONDS):
            changed.setdefault(options, []).append(source_id)
    for options, ids in changed.items():
        _queue_rows(ids, options)
    return [source_id for ids in changed.values() for source_id in ids]


def _watch_rows():
    """Every so often, on the patient connection, notice sources whose rows went stale.
    This used to run inside every poll of the page, where it hit the request's own
    statement timeout whenever the database was busy."""
    from .db import connect
    while True:
        time.sleep(WATCH_SECONDS)
        if time.monotonic() - _last_viewed > VIEW_IDLE_SECONDS:
            continue
        _watch_now()


def _watch_now():
    from .db import connect
    try:
        with connect(BUILD_STATEMENT_TIMEOUT_MS) as db:
            _watch_once(db)
            db.rollback()
    except Exception as error:
        log.warning('Overview watch skipped: %s', error)


def warm_overview():
    """So the first visit after a restart does not build every row itself: every current
    source, smallest first so the list fills from the top of the queue while the big
    guidebooks are still counting."""
    from .db import connect
    try:
        with connect() as db:
            rows = db.execute('''SELECT s.id FROM sources s JOIN versions v ON v.source_id=s.id AND v.current WHERE s.retired_at IS NULL
                ORDER BY (SELECT count(*) FROM facts f WHERE f.version_id=v.id), s.created_at DESC''').fetchall()
    except Exception as error:
        log.warning('Overview warm-up skipped: %s', error)
        return
    options = dict(review_page_progress=True, processing_details=True, interpretation='v3', reviewed_pages=True, human_review=True, lifecycle=True,
                   capture_details=True, climb_details=True)
    _queue_rows([str(row['id']) for row in rows], tuple(sorted(options.items())))
    if not _watcher_started.is_set():
        _watcher_started.set()
        threading.Thread(target=_watch_rows, daemon=True).start()


SECTIONS = ('processing', 'ready_for_review', 'reviewed')
PAGE = 30


def queue_section(progress):
    """The web queue's rule (sourceQueue.queueSection): a source is Reviewed only once processing is finished and
    every one of its facts has a decision."""
    if not progress.get('automatedComplete'):
        return 'processing'
    if 'proposals' in progress:
        # With proposal review on, a source waits for a person only while a climb proposal does.
        return 'ready_for_review' if progress['proposals']['awaiting'] else 'reviewed'
    facts = progress.get('facts') or {}
    return 'reviewed' if not facts.get('ready') and not facts.get('awaitingVerification') and facts.get('reviewed') else 'ready_for_review'


def _families(items):
    """Linked files stay with their source; a family sits in the earliest section any of its rows is in."""
    ids = {item['sourceId'] for item in items}
    children = {}
    for item in items:
        children.setdefault(item.get('parentSourceId'), []).append(item)
    roots = [item for item in items if item.get('parentSourceId') not in ids]
    families, seen = [], set()
    for root in [*roots, *items]:
        if root['sourceId'] in seen:
            continue
        rows, pending = [], [root]
        while pending:
            child = pending.pop()
            if child['sourceId'] not in seen:
                seen.add(child['sourceId'])
                rows.append(child)
                pending.extend(reversed(children.get(child['sourceId'], [])))
        families.append((min(SECTIONS.index(queue_section(row['progress'])) for row in rows), rows))
    return families


def overview(db, q='', offset=0, *, review_page_progress=False, processing_details=False, interpretation=False, reviewed_pages=False, human_review=False, lifecycle=False,
             section=None, categories=False, category=None, capture_details=False, climb_details=False, family_search=False):
    from . import source_categories
    catalog = source_categories.catalog(db) if categories or category else None
    if category and category != 'uncategorised' and category not in {item['id'] for item in catalog}:
        source_categories.reject('category_not_found', 'This category is unavailable. Choose another category.', 404)
    # Searching page text only when there is something to search for.
    matches = '''retired_at IS NULL''' if not q else '''retired_at IS NULL AND (display_name ILIKE %(q)s OR EXISTS(SELECT 1 FROM versions v JOIN pages p ON p.version_id=v.id
          WHERE v.source_id=s.id AND v.current AND p.text ILIKE %(q)s))'''
    options = dict(review_page_progress=review_page_progress, processing_details=processing_details, interpretation=interpretation,
                   reviewed_pages=reviewed_pages, human_review=human_review, lifecycle=lifecycle, capture_details=capture_details,
                   climb_details=climb_details)
    sections = None
    category_counts = None
    if section in SECTIONS or categories or category:
        # One section is its own workspace (user, 2026-11-12): its sources are paged and counted on their own, so
        # every matching source's row is read (from the row cache) to know which section it is in.
        sql = f'SELECT s.id FROM sources s WHERE {matches} ORDER BY created_at DESC,s.id'
        if family_search and q:
            # Include a matching attachment's ancestors and their active descendants, even across editions of a family.
            sql = f"""WITH RECURSIVE ancestors(id,parent_id) AS (SELECT s.id,s.parent_id FROM sources s WHERE {matches}
                UNION SELECT s.id,s.parent_id FROM sources s JOIN ancestors a ON s.id=a.parent_id WHERE s.retired_at IS NULL),
                family(id) AS (SELECT id FROM ancestors UNION SELECT s.id FROM sources s JOIN family f ON s.parent_id=f.id
                WHERE s.retired_at IS NULL)
                SELECT s.id FROM sources s JOIN family f ON s.id=f.id ORDER BY s.created_at DESC,s.id"""
        rows = db.execute(sql, {'q': f'%{q}%'}).fetchall()
        everything, missing = overview_rows(db, [str(row['id']) for row in rows], **options) if rows else ([], [])
        if catalog is not None:
            everything = source_categories.decorate(db, everything)
        families = _families(everything)
        sections = {name: sum(1 for index, _ in families if SECTIONS[index] == name) for name in SECTIONS}
        sections['pending'] = len(missing)
        chosen = [rows for index, rows in families if section not in SECTIONS or SECTIONS[index] == section]
        if catalog is not None:
            category_counts = source_categories.counts(chosen, catalog)
            chosen = [rows for rows in chosen if source_categories.family_matches(rows, category)]
        total = len(chosen)
        items = [row for rows in chosen[offset:offset + PAGE] for row in rows]
    else:
        rows = db.execute(f'SELECT s.id FROM sources s WHERE {matches} ORDER BY created_at DESC LIMIT {PAGE} OFFSET %(offset)s', {'q': f'%{q}%', 'offset': offset}).fetchall()
        items, missing = overview_rows(db, [str(row['id']) for row in rows], **options) if rows else ([], [])
        total = db.execute(f'SELECT count(*) AS n FROM sources s WHERE {matches}', {'q': f'%{q}%'}).fetchone()['n']
    now = iso(datetime.now(timezone.utc))
    paused = (db.execute('SELECT paused FROM settings WHERE id=1').fetchone() or {}).get('paused')
    busy = any(item['progress'].get('details', {}).get('current') for item in items) if processing_details else any(item['processing'] for item in items)
    waiting = processing_details and any(item['processing'] for item in items)
    result = {'schemaVersion': 2, 'observedAt': now, 'host': {'state': 'paused' if paused else 'busy' if busy else 'unknown' if waiting else 'idle',
              'observedAt': now}, 'items': items, 'total': total, 'pollAfterMs': MISSING_ROWS_POLL_MS if missing else 5000}
    if climb_details:
        # Sources words review only where a person reviews (user, 2026-11-21): the list needs the mode, as the source page has.
        from .operation_modes import current as operation_mode
        result['operationMode'] = operation_mode(db)
    if sections is not None:
        result['sections'] = sections
    if catalog is not None:
        result['categories'] = catalog
        result['categoryCounts'] = category_counts
    return result


def citation_sql(column, summary=False):
    """A stored citation without what the workspace never reads, trimmed in SQL so
    it is never decoded: the embedded subject record (2026-10-31: 67 MB of Cabo's
    200 MB of citations) and, for a summary that locates nothing, the original
    citation copy."""
    paths = ['{locator,subject}', '{locator,originalCitation,locator,subject}', *(['{locator,originalCitation}'] if summary else [])]
    return '(' + column + ''.join(f" #- '{path}'" for path in paths) + ')'


_fact_columns = None


def fact_rows(db, version_id, *, summary=False, subject_keys=None):
    global _fact_columns
    if _fact_columns is None:
        # Every column but the citation, which is selected trimmed; read from
        # the catalog so a new column cannot silently go missing.
        _fact_columns = [r['attname'] for r in db.execute("""SELECT attname FROM pg_attribute WHERE attrelid='facts'::regclass
            AND attnum>0 AND NOT attisdropped ORDER BY attnum""").fetchall() if r['attname'] != 'citation']
    columns = ','.join('f.' + name for name in _fact_columns)
    return db.execute(f'''SELECT {columns},{citation_sql('f.citation', summary)} AS citation, e.parent_key,e.source_label,e.name AS entity_name,e.kind AS entity_kind, d.id AS decision_id,
        CASE WHEN d.decision='approved' AND delivery.state='revoked' THEN NULL ELSE d.decision END AS decision,d.actor_id,d.value AS decision_value,d.note AS decision_note,
        coalesce(request.input->>'issuer'='PLATFORM',false) AS service_principal,
        original.version_id AS approval_version_id,d.fact_sha256 AS approved_fact_sha256,d.evidence_sha256 AS approved_evidence_sha256 FROM facts f
        LEFT JOIN entities e ON e.key=f.subject_key
        LEFT JOIN LATERAL(SELECT * FROM decisions WHERE fact_id=f.id OR id=f.inherited_decision_id ORDER BY created_at DESC,id DESC LIMIT 1) d ON true
        LEFT JOIN deliveries delivery ON delivery.id=d.request_id
        LEFT JOIN decision_requests request ON request.id=d.request_id
        LEFT JOIN facts original ON original.id=d.fact_id
        WHERE f.version_id=%s AND NOT f.superseded AND (%s::text[] IS NULL OR f.subject_key=ANY(%s::text[]))
        ORDER BY f.created_at,f.subject_key,f.field,f.id''', (version_id, subject_keys, subject_keys)).fetchall()


def page_status_rows(db, version_id):
    from .interpretation_views import page_status
    current=page_status(db,version_id)
    if current is not None: return current
    # Jobs are attempts and image/text chunks, never document pages. Count each
    # review page once, including any captured components it owns.
    return db.execute('''SELECT p.id,
        count(u.id) FILTER(WHERE u.receipt IS NULL) AS pending,
        count(u.id) FILTER(WHERE u.receipt IS NULL AND u.kind<>'verify') AS extracting,
        bool_or(u.receipt IS NOT NULL AND u.kind IN ('extract','correct')) AS extracted,
        count(u.id) FILTER(WHERE u.receipt IS NULL AND u.kind='correct') AS repairing,
        count(u.id) FILTER(WHERE u.receipt IS NULL AND u.kind='verify') AS verifying,
        count(u.id) FILTER(WHERE '''+CURRENT_ISSUE_SQL+''') AS issues,
        min(u.retry_at) FILTER(WHERE u.receipt IS NULL) AS retry_at,
        bool_or(u.receipt->'assessment'->>'accepted'='true') AS checked
        FROM pages p JOIN pages component ON coalesce(component.container_page_id,component.id)=p.id
        LEFT JOIN units u ON u.version_id=p.version_id AND u.input->>'pageId'=component.id::text
          AND (u.input->>'recipe'=ANY(%s) OR u.kind IN ('transcribe','render_web','image_regions'))
          AND u.kind IN ('extract','correct','verify','transcribe','render_web','image_regions')
          AND NOT coalesce(u.receipt ?| array['replacedByRecipe','replacedByPhotoRecipe','skippedEmptyText','supersededBySourceVersion'],false)
        WHERE p.version_id=%s AND p.container_page_id IS NULL
        AND (NOT EXISTS(SELECT 1 FROM versions v WHERE v.id=p.version_id AND v.web_recipe IS NOT NULL)
             OR EXISTS(SELECT 1 FROM review_document_pages r WHERE r.page_id=p.id))
        GROUP BY p.id''', (COMPATIBLE_RECIPES, version_id)).fetchall()


def review_evidence(field,value,main,extra,shown_pages=()):
    """Supporting citations worth showing, and the citation to highlight as the main one.

    Merged repeats attach every passage near a mention of a subject; Cabo's
    "Cabo da Roca" name carried 83 ("Transporte", "Clique aqui", ...). For a short
    text value (a name, label or grade) only passages stating it support it, and
    when the primary citation does not state it, a supporting one that does is the
    highlight to look at. Stored citations and approval hashes are unchanged."""
    from .semantics import normalize
    if not isinstance(value,str) or field in ('topo_line','map_position','visual_description'):return extra,main
    wanted=normalize(value).casefold()
    if not 0<len(wanted)<=60:return extra,main
    def states(cite):return wanted in normalize(cite.get('sourceText') or '').casefold()
    def visual(cite):
        locator=cite.get('locator') or {}
        return locator.get('evidenceKind')=='visual' or locator.get('region') is not None
    kept=[cite for cite in extra if visual(cite) or states(cite)]
    # Prefer a passage on the fact's own page, then one on a page the reviewer can open.
    stating=sorted((cite for cite in kept if states(cite)),key=lambda cite:(cite['pageId']!=main['pageId'],cite['pageId'] not in shown_pages))
    shown=main if states(main) or visual(main) or not stating else stating[0]
    return kept,shown


def distinct_path(path):
    """A section path without consecutive repeats ("Praia da Adraga / Praia da Adraga")."""
    return [name for index,name in enumerate(path or []) if not index or name!=path[index-1]]


def review_page_title(row,source_title=None):
    """A reviewer-facing name for one constructed guidebook page.

    Section pages are named by their path. Front matter has no path, so its stored
    title is only its role ("general"); name it after the captured website page and
    the page's first short heading instead ("Ethics & Style · Legendas")."""
    page=(source_title or '').split(' | ')[0].strip()
    heading=None
    for block in row.get('heading_blocks') or []:
        candidates=[block.get('text')] if block.get('kind')=='heading' else []
        candidates+=list(reversed(block.get('headings') or []))
        heading=next((c.strip() for c in candidates if isinstance(c,str) and 0<len(c.strip())<=60
                      and c.strip().upper()!='COMENTÁRIOS'),None)
        if heading:break
    path=distinct_path(row['section'].get('path'))
    if path:
        base=' / '.join(path)
        return base if not page or page in path else f'{base} · {page}'
    parts=[part for part in (page,heading) if part]
    if len(parts)==2 and parts[0].casefold()==parts[1].casefold():parts=parts[:1]
    return ' · '.join(parts) or (row['section'].get('role') or row['title'] or '').replace('_',' ').capitalize()


def guidebook_projection(db,version_id,language=None):
    from .web_languages import inventory,review_pages
    captures,excluded=inventory(db,version_id)
    selected_pages=review_pages(db,version_id,captures,excluded)
    documents=db.execute('SELECT * FROM review_documents WHERE version_id=%s ORDER BY language,created_at DESC',(version_id,)).fetchall()
    languages=sorted({c['language'] for c in captures if str(c['id']) not in excluded})
    selected=language if language in languages else 'pt' if 'pt' in languages else languages[0] if languages else None
    states={str(p['id']):p for p in page_status_rows(db,version_id)}
    editions=[]; chosen=None
    for lang in languages:
        document=next((d for d in documents if d['language']==lang),None)
        if not document:
            editions.append({'language':lang,'documentId':None,'revision':None,'constructed':False,'pages':None,'readyPages':0});continue
        rows=db.execute('''SELECT r.*,p.title,p.image_blob,p.width,p.height,p.url,
            (SELECT jsonb_agg(jsonb_build_object('kind',b->'kind','headings',b->'headings','text',left(b->>'text',120)))
               FROM jsonb_array_elements(coalesce(p.web_evidence->'sourceBlocks','[]'::jsonb)) b) AS heading_blocks
            FROM review_document_pages r JOIN pages p ON p.id=r.page_id
            WHERE r.document_id=%s ORDER BY r.ordinal''',(document['id'],)).fetchall()
        if selected_pages is not None: rows=[r for r in rows if str(r['page_id']) in selected_pages]
        ready=sum(bool(states.get(str(r['page_id']),{}).get('checked')) and not states.get(str(r['page_id']),{}).get('pending',1) for r in rows)
        editions.append({'language':lang,'documentId':str(document['id']),'revision':document['revision'],'constructed':document['complete'],
                         'pages':len(rows) if document['complete'] else None,'readyPages':ready})
        if lang==selected:
            # Captured website pages name the constructed pages built from them.
            source_titles={}
            for page in db.execute('''SELECT url,title FROM pages p WHERE version_id=%s AND url IS NOT NULL AND container_page_id IS NULL
                    AND NOT EXISTS(SELECT 1 FROM review_document_pages r WHERE r.page_id=p.id) ORDER BY number''',(version_id,)).fetchall():
                source_titles.setdefault(page['url'],page['title'])
            chosen={'id':str(document['id']),'revision':document['revision'],'constructed':document['complete'],
                    'outline':document['outline'],'coverage':document['coverage'],
                    'pages':[{'id':str(r['page_id']),'ordinal':number,'title':review_page_title(r,source_titles.get(r['url'])),
                              'path':distinct_path(r['section']['path']),
                              'role':r['section']['role'],'sourceBlocks':r['source_blocks'],
                              'imageUrl':f"/api/workspace/v1/pages/{r['page_id']}/image"} for number,r in enumerate(rows,1)] if document['complete'] else []}
    return {'schemaVersion':1,'sourceVersionId':str(version_id),'language':selected,'editions':editions,'document':chosen}


def page_interpretations(db, version_id):
    rows = page_status_rows(db, version_id)
    return {str(row['id']): {
        'state': 'waiting' if row['issues'] else 'repairing' if row['repairing'] else
                 'verifying' if row['verifying'] else 'processing' if row['pending'] else
                 'complete' if row['checked'] else 'pending',
        'pendingUnits': row['pending'], 'issueCount': row['issues'], 'retryAt': iso(row['retry_at'])}
        for row in rows}


def document_subject_order(subjects, entities, pages):
    """Order the hierarchy by its printed entries, not by incidental map facts."""
    from .semantics import normalize
    from itertools import groupby
    import re

    normalized_pages = {}
    positions = {}
    entries = {}

    def page_texts(page):
        if id(page) not in normalized_pages:
            normalized_pages[id(page)] = [normalize(text) for text in
                [page['text'], *[layer['text'] for layer in (page.get('geometry') or {}).get('layers', [])]]]
        return normalized_pages[id(page)]

    def descendants(subject, seen):
        for child in children.get(subject['key'], []):
            if child['key'] not in seen:
                seen.add(child['key'])
                yield child
                yield from descendants(child, seen)

    def entry_pages(subject):
        """Pages printing this place's entries. Marks on a map are visual citations, so
        they only count for a place whose entries have no printed text anywhere."""
        if subject['key'] not in entries:
            cited = [f['citation'] for child in descendants(subject, {subject['key']}) for f in child['facts']]
            printed = {c['pageId'] for c in cited if c.get('locator', {}).get('evidenceKind') != 'visual'}
            entries[subject['key']] = printed or {c['pageId'] for c in cited}
        return entries[subject['key']]

    def position(subject):
        if subject['key'] in positions:
            return positions[subject['key']]
        entity = entities.get(subject['key'], {})
        citations = [entity['citation']] if entity.get('citation') else []
        citations += [f['citation'] for f in subject['facts'] if f['field'] in ('name', 'source_label', 'parent') or
                      f['field']=='subject_relation' and f['value'].get('relation')=='parent']
        # Historical flat candidates may lack an entity/identity claim.
        if not citations:
            citations = [f['citation'] for f in subject['facts']]
        edition_citations=[c for f in subject['facts'] for c in [f['citation'],*f.get('supportingCitations',[])]
                           if c['pageId'] in f.get('reviewPageIds',[])]
        if edition_citations:citations=edition_citations
        # A boulder marked on an earlier overview map is printed where its problems are.
        # Its place on the map says nothing about the order of the book.
        printed = entry_pages(subject)
        citations = [cite for cite in citations if cite['pageId'] in printed] or citations
        text_positions, visual_positions = [], []
        for cite in citations:
            page = pages.get(cite['pageId'])
            if not page:
                continue
            locator = cite.get('locator', {})
            if locator.get('evidenceKind') == 'visual':
                region = locator.get('region')
                if region:
                    visual_positions.append((page.get('reviewOrder',page['number']), region['y'], region['x']))
                continue
            quote = normalize(cite['sourceText'])
            offsets = [text.find(quote) for text in page_texts(page)] if quote else []
            offsets = [offset for offset in offsets if offset >= 0]
            if offsets:
                text_positions.append((page.get('reviewOrder',page['number']), min(offsets), 0))
        # Never sort an unfound quote at -1, or use a UUID as reading order.
        # A quote the text layer cannot find still shows which page the entry is on.
        located = [(page.get('reviewOrder', page['number']), float('inf'), 0) for page in map(pages.get, [c['pageId'] for c in citations]) if page]
        anchor = min(text_positions or visual_positions or located or [(float('inf'), 0, 0)])
        label = subject.get('sourceLabel') or subject['name']
        natural = tuple((0, int(part)) if part.isdigit() else (1, normalize(part))
                        for part in re.split(r'(\d+)', label))
        positions[subject['key']] = (*anchor, natural, subject['key'])
        return positions[subject['key']]

    children = {}
    for subject in subjects.values():
        children.setdefault(subject.get('parentKey'), []).append(subject)
    ordered, visited = [], set()

    def printed_sequence(family):
        """Reading position, except that labelled entries on one page follow their printed
        labels (A, B, C; 1, 2, 2', 3). OCR and layout decide nothing a label already says."""
        result = []
        for _, group in groupby(sorted(family, key=position), key=lambda subject: position(subject)[0]):
            group = list(group)
            if all(re.fullmatch(r"[^\W_]{1,3}'{0,2}", subject.get('sourceLabel') or '') for subject in group):
                group.sort(key=lambda subject: position(subject)[3:])
            result += group
        return result

    def visit(subject):
        if subject['key'] in visited:
            return
        visited.add(subject['key'])
        ordered.append(subject)
        for child in printed_sequence(children.get(subject['key'], [])):
            visit(child)

    for subject in printed_sequence([subject for subject in subjects.values() if subject.get('parentKey') not in subjects]):
        visit(subject)
    for subject in sorted(subjects.values(), key=position):
        visit(subject)  # Preserve malformed historical rows without looping.
    return ordered


# Locator keys the review UI reads; subject ordering also reads 'region'.
REVIEW_LOCATOR_KEYS = ('blockKey', 'sectionKey', 'sectionHeading', 'normalizedHtmlDomPath', 'domPath',
                       'textStartCharacter', 'textEndCharacter', 'featureGeometry', 'evidenceKind',
                       'sourcePageId', 'sourceField', 'pageNumber')


def review_citation_display(citation, keys=REVIEW_LOCATOR_KEYS + ('region',)):
    """A citation without provenance copies (original citation, subject record,
    context passages). Approval hashes come from stored facts, not from this."""
    locator = citation.get('locator') or {}
    return {**citation, 'locator': {k: locator[k] for k in keys if k in locator}}


def workspace(db, source_id, version_id=None, *, language=None, guidebook=False, interpretation=False,
              summary=False, detail=None, compact=False, modes=False):
    """A source's review workspace. With modes, it names the operation mode (operation_modes):
    clients opt in, since already-loaded screens validate the workspace strictly.

    summary: every subject and fact without highlight locations, for paging,
    counts and references. detail: only the evidence (citations and locations)
    of the given subject keys, for the page being reviewed. A source without a
    subject hierarchy pages by its locations, so its summary stays complete.
    """
    source = db.execute('SELECT * FROM sources WHERE id=%s', (source_id,)).fetchone()
    if not source:
        return None
    version = db.execute('SELECT * FROM versions WHERE source_id=%s AND ' + ('id=%s' if version_id else 'current'),
                         (source_id, version_id) if version_id else (source_id,)).fetchone()
    if not version:
        return None
    # Evidence for some subjects needs neither the source header nor page status.
    base = source_row(db, source, version) if detail is None else None
    interpretations = page_interpretations(db, version['id']) if detail is None else {}
    subjects = OrderedDict()
    keys = sorted(detail) if detail is not None else None
    if summary and not db.execute('''SELECT EXISTS(SELECT 1 FROM facts f JOIN entities e ON e.key=f.subject_key
            WHERE f.version_id=%s AND NOT f.superseded) AS hierarchical''', (version['id'],)).fetchone()['hierarchical']:
        summary = False
    compact = compact and summary
    facts = fact_rows(db, version['id'], summary=summary, subject_keys=keys)
    review_revision = digest([(str(row['id']), row['fact_sha256'], str(row['decision_id'])) for row in facts])
    book=guidebook_projection(db,version['id'],language) if guidebook and version.get('web_recipe') else None
    book_pages={p['id']:p for p in ((book or {}).get('document') or {}).get('pages',[])}
    support={}
    for row in db.execute(f'''SELECT e.fact_id,{citation_sql('e.citation', summary)} AS citation FROM fact_evidence e JOIN facts f ON f.id=e.fact_id
            WHERE f.version_id=%s AND NOT f.superseded AND (%s::text[] IS NULL OR f.subject_key=ANY(%s::text[]))
            ORDER BY e.fact_id,e.created_at,e.evidence_sha256''',(version['id'],keys,keys)).fetchall():
        support.setdefault(str(row['fact_id']),[]).append(row['citation'])
    if book:
        facts=[f for f in facts if str(f['page_id']) in book_pages or any(c['pageId'] in book_pages for c in support.get(str(f['id']),[]))]
    location_contexts = {} if summary else publication_contexts(db, facts)
    entities = {row['key']: row for row in db.execute(f'SELECT key,parent_key,kind,name,source_label,{citation_sql("citation", summary)} AS citation FROM entities WHERE version_id=%s', (version['id'],)).fetchall()}
    source_bindings={} if detail is not None else {row['entity_key']:str(row['source_subject_id']) for row in db.execute('''SELECT b.* FROM source_entity_bindings b
        JOIN entities e ON e.key=b.entity_key WHERE e.version_id=%s''',(version['id'],)).fetchall()}
    # Evidence detail never displays delivery metadata. Compact review uses
    # only revision and visibility; avoid repeatedly decoding whole payloads.
    delivery_columns = "'revision',r.revision,'visibility',r.payload->'visibility'" if compact else """
        'revisionId',r.payload->'revisionId','revision',r.payload->'revision','previousRevisionId',r.payload->'previousRevisionId',
        'sourceSubjectId',r.payload->'sourceSubjectId','observationId',r.payload->'observationId','visibility',r.payload->'visibility'"""
    delivery_revisions={} if detail is not None else {str(row['fact_id']):row['payload'] for row in db.execute(f'''SELECT r.fact_id,
        jsonb_build_object({delivery_columns}) AS payload FROM source_fact_revisions r JOIN facts f ON f.delivery_revision_id=r.id
        WHERE f.version_id=%s AND NOT f.superseded''',(version['id'],)).fetchall()}
    cited_ids = {str(fact['page_id']) for fact in facts}
    cited_ids.update(c['pageId'] for fact in facts for c in fact['citation']['locator'].get('contextCitations', []))
    cited_ids.update(c['pageId'] for fact in facts for c in support.get(str(fact['id']),[]))
    needed={f['subject_key'] for f in facts}
    pending=list(needed)
    while pending:
        parent=entities.get(pending.pop(),{}).get('parent_key')
        if parent and parent not in needed:needed.add(parent);pending.append(parent)
    cited_ids.update(entities[key]['citation']['pageId'] for key in needed if key in entities)
    # Summary ordering needs text layers and presentation, not word boxes or
    # whole capture provenance. Keep those large JSON values inside PostgreSQL.
    geometry_sql = """jsonb_build_object('presentation',geometry->'presentation','layers',
        coalesce((SELECT jsonb_agg(jsonb_build_object('text',layer->'text'))
        FROM jsonb_array_elements(coalesce(geometry->'layers','[]'::jsonb)) layer),'[]'::jsonb))""" if summary else 'geometry'
    page_columns = f"id,number,title,text,image_blob,url,width,height,{geometry_sql} AS geometry,container_page_id,{('NULL' if summary else 'web_evidence')} AS web_evidence"
    pages = db.execute(f'''SELECT {page_columns}
        FROM pages WHERE (%s AND version_id=%s) OR id=ANY(%s::uuid[]) ORDER BY number''',
        (not bool(book) and detail is None,version['id'],list(cited_ids|set(book_pages)))).fetchall()
    missing_containers={p['container_page_id'] for p in pages if p['container_page_id']} - {p['id'] for p in pages}
    if missing_containers:
        pages+=db.execute(f'SELECT {page_columns} FROM pages WHERE id=ANY(%s::uuid[])',
                          (list(missing_containers),)).fetchall()
        pages.sort(key=lambda p:p['number'])
    by_id = {str(page['id']): page for page in pages}
    if book:
        pages=[p for p in pages if str(p['id']) in book_pages or str(p['id']) in cited_ids]
        metadata={str(r['page_id']):r for r in db.execute('''SELECT r.page_id,r.ordinal,r.section,d.language
            FROM review_document_pages r JOIN review_documents d ON d.id=r.document_id WHERE d.version_id=%s''',(version['id'],)).fetchall()}
        for p in pages:
            if str(p['id']) in metadata:
                m=metadata[str(p['id'])];p.update(reviewOrder=m['ordinal'],language=m['language'],role=m['section']['role'])
    for fact in facts:
        extra,shown=review_evidence(fact['field'],fact['value'],fact['citation'],support.get(str(fact['id']),[]),book_pages or by_id)
        citations=[fact['citation'],*extra]
        review_ids=[c['pageId'] for c in citations if c['pageId'] in book_pages] if book else []
        key = fact['subject_key']
        subject = subjects.setdefault(key, {'key': key, 'kind': fact['entity_kind'] or fact['subject_kind'], 'name': fact['entity_name'] or fact['subject_name'],
                                           'section': fact['entity_kind'] or fact['subject_kind'], 'facts': [], 'ready': True, 'waitingReason': None})
        if fact['entity_name'] is not None:
            subject.update(parentKey=fact['parent_key'], sourceLabel=fact['source_label'])
        machine = fact.get('service_principal', False)
        approval = None
        if fact['decision'] == 'approved':
            approval = {'id': str(fact['decision_id']), 'documentId': str(fact['approval_version_id']),
                        'factSha256': fact['approved_fact_sha256'], 'evidenceSha256': fact['approved_evidence_sha256'],
                        'kind': 'system_derivation' if machine else 'fact_decision',
                        ('actorPrincipalId' if machine else 'actorUserId'): str(fact['actor_id'])}
        subject['facts'].append({'key': str(fact['id']), 'field': fact['field'], 'value': fact['value'],
                                'factSha256': fact['fact_sha256'], 'citation': fact['citation'], 'decision': fact['decision'] or 'pending',
                                'automatic': bool(fact['decision'] == 'approved' and (fact['decision_note'] or '').startswith('Automatic:')),
                                **({'reviewPageIds':list(dict.fromkeys(review_ids))} if book else {}),
                                'sourceLocations': [] if summary else [{**locate(focus_citation(review_citation(cite, fact['field'], fact['value']),
                                    location_contexts.get(str(fact['id']))), by_id[cite['pageId']], fact['field'],
                                    fact['entity_name'] or fact['subject_name'], fact['value']),
                                    'role':'main' if cite is shown else 'support' if cite in citations else 'context'} for cite in
                                    [*citations, *fact['citation']['locator'].get('contextCitations', [])]
                                    if cite['pageId'] in by_id and (cite in citations or fact['field'] in ('parent','subject_relation'))],
                                'supportingCitations': [*extra,*fact['citation']['locator'].get('contextCitations', [])],
                                'reviewerUserId': str(fact['actor_id']) if fact['actor_id'] and not machine else None, 'approval': approval,
                                'removed': fact['removed'], 'verificationNote': fact['verification_note'], 'uncertain': fact['uncertain'],
                                'ready': fact['ready'] and version['sha256'] is not None})
        # Located; keep only what ordering and the review UI read so each fact's
        # provenance copies are freed now (2026-10-31: Cabo peaked at 2 GB).
        entry = subject['facts'][-1]
        fact['citation'] = entry['citation'] = review_citation_display(fact['citation'])
        entry['supportingCitations'] = [review_citation_display(c) for c in entry['supportingCitations']]
        support.pop(str(fact['id']), None)
    if detail is not None:
        return {'subjects': [{'key': key, 'facts': [
            {k: fact[k] for k in ('key', 'citation', 'supportingCitations', 'sourceLocations')} for fact in subject['facts']]}
            for key, subject in subjects.items()]}
    for key in list(subjects):
        ancestor = subjects[key].get('parentKey')
        while ancestor and ancestor not in subjects:
            entity = entities[ancestor]
            subjects[ancestor] = {'key': ancestor, 'kind': entity['kind'], 'name': entity['name'], 'section': entity['kind'],
                                 'parentKey': entity['parent_key'], 'sourceLabel': entity['source_label'], 'facts': [],
                                 'ready': True, 'waitingReason': None}
            ancestor = entity['parent_key']
    versions = db.execute('SELECT * FROM versions WHERE source_id=%s ORDER BY number DESC', (source_id,)).fetchall()
    feedback = db.execute('SELECT * FROM feedback WHERE version_id=%s ORDER BY created_at DESC', (version['id'],)).fetchall()
    deliveries = db.execute("SELECT * FROM climb_outbox WHERE version_id=%s AND state<>'superseded' ORDER BY created_at DESC LIMIT 500", (version['id'],)).fetchall()
    from .climb_reporting import summary as climb_summary
    climbs=climb_summary(db,source_id,version['id'])
    from .climb_proposals import enabled as proposal_review
    from .operation_modes import current as operation_mode
    ordered_subjects = document_subject_order(subjects, entities, by_id)
    for number, subject in enumerate(ordered_subjects, 1):
        subject['rowNumber'] = number
        if subject['key'] in source_bindings:subject['sourceSubjectId']=source_bindings[subject['key']]
        for fact in subject['facts']:
            revision=delivery_revisions.get(fact['key'])
            if revision:
                if compact:fact['deliverySummary']=revision
                else:fact['delivery']={'schemaVersion':2,**{key:revision[key] for key in (
                    'revisionId','revision','previousRevisionId','sourceSubjectId','observationId','visibility')}}
    fields = sorted({row['field'] for row in facts})
    preferred = ['name', 'source_label', 'parent', 'subject_relation', 'grade', 'description', 'height', 'spatial_observation', 'climbing_discipline', 'latitude', 'longitude', 'access', 'hazard']
    fields = ['$subject', *[field for field in preferred if field in fields], *[field for field in fields if field not in preferred]]
    source_labels = {row['field']: row['citation']['locator']['sourceField'] for row in facts
                     if row['citation']['locator'].get('sourceField')}
    groups = {}
    if source['kind'] == 'web':
        groups = {str(page['id']): {'key': str(page['id']), 'title': page['title'], 'pageIds': [str(page['id'])], 'order': page['number']}
                  for page in pages if page['container_page_id'] is None}
        if book:
            groups={p['id']:{'key':p['id'],'title':f"{p['ordinal']} · {p['title']}",'pageIds':[p['id']],'order':p['ordinal']}
                    for p in book_pages.values()}
        for subject in ordered_subjects:
            locations = sorted(subject['facts'], key=lambda fact: fact['citation']['pageNumber'])
            if not locations:
                continue
            origin=by_id[locations[0]['citation']['pageId']]
            subject['groupKey'] = str(origin['container_page_id'] or origin['id'])
            group = groups.get(subject['groupKey'])
            # A constructed guidebook page is exactly one page: facts reach it through
            # reviewPageIds, so cited pages must not widen it (Cabo's "welcome"
            # once listed 648 subjects while 5 facts cite it).
            if group is None or book:continue
            group['pageIds'] = list(dict.fromkeys([*group['pageIds'], *[fact['citation']['pageId'] for fact in locations]]))
    from .interpretation_views import workspace as interpretation_workspace
    understanding=interpretation_workspace(db,version['id'],schema_version=3 if interpretation=='v3' else 2,reuse=True) if interpretation and not summary else None
    return {**({'interpretation':understanding} if understanding else {}),**({'scope':'summary'} if summary else {}),**{key: base[key] for key in ('sourceId', 'documentId', 'displayName', 'status', 'activity', 'processing', 'pendingFacts', 'nextCheckAt')},
            'runId': str(version['id']), 'factVisibility':source['fact_visibility'], 'autoPublish':source['kind']=='file' if source['auto_publish'] is None else source['auto_publish'], 'proposalReview':proposal_review(db), **({'operationMode':operation_mode(db)} if modes else {}), **({'guidebook':book} if guidebook and book else {}),
            'reviewRevision': review_revision,
            'columns': [{'letter': column_letter(i), 'field': name, **({'label': source_labels[name]} if name in source_labels else {})}
                        for i, name in enumerate(fields)],
            'subjects': ordered_subjects, 'context': [], **({'reviewGroups': list(groups.values())} if groups else {}),
            'pages': [{'id': str(page['id']), 'pageNumber': page['number'], 'title': page['title'], 'text': page['text'],
                       'imageUrl': f"/api/workspace/v1/pages/{page['id']}/image" if page['image_blob'] else None,
                       'sourceUrl': page['url'], 'width': page['width'], 'height': page['height'],
                       'presentation': (page['geometry'] or {}).get('presentation'),
                       **({k:page[k] for k in ('reviewOrder','language','role')} if 'reviewOrder' in page else {}),
                       **({'interpretation': interpretations[str(page['id'])]} if str(page['id']) in interpretations else {})} for page in pages],
            'versions': [{'documentId': str(row['id']), 'capturedAt': iso(row['captured_at']), 'current': row['current'],
                          'approvedFacts': db.execute("SELECT count(*) AS n FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s AND d.decision='approved'", (row['id'],)).fetchone()['n']} for row in versions],
            'feedback': [{'id': str(row['id']), 'prompt': row['prompt'], 'state': row['state'], 'summary': row['summary'],
                          'createdAt': iso(row['created_at']), 'targetKeys': row['targets']} for row in feedback],
            'climbs':climbs,
            'deliveries': [{'id': str(row['id']), 'state': row['state'], 'errorCode': row['error_code'], 'receipt': row['receipt']} for row in deliveries]}
