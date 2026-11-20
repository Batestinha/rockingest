"""Read-only page progress and an auditable history of native processing."""
from datetime import datetime, timezone
import json

from . import blobs, timing
from .views import iso


def timestamp(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc) if milliseconds else None


def elapsed(start, end):
    return max(0, int((end-start).total_seconds())) if start and end else None


def measured_time(units, spans, now, complete=False):
    starts = [timestamp(u['started_ms']) for u in units if u.get('started_ms')]
    starts += [s['started_at'] for s in spans]
    ends = [u['completed_at'] for u in units if u.get('completed_at')]
    ends += [timing.interval(s, now)[1] for s in spans]
    start = min(starts, default=None)
    end = max(ends, default=None) if complete else now
    observed = {(str(s['unit_id']), s['attempt']) for s in spans}
    missing = any((u.get('started_ms') or u.get('completed_at')) and
                  (str(u['id']), u['attempt']) not in observed for u in units)
    return {'startedAt': iso(start), 'elapsedSeconds': elapsed(start, end),
            'activeSeconds': timing.active_seconds(spans, now) if spans else None,
            'activeCoverage': 'partial' if spans and missing else 'recorded' if spans else 'unavailable'}


def processed_page_count(db, version_id, stages):
    """Completed processing is a page milestone; later checks do not undo it.

    Count only this version's currently displayed pages. A source-level ready
    timestamp cannot establish completion for a new page or a new version.
    Current completions also count before the transition recorder catches up.
    """
    page_ids = {str(page['id']) for page in stages}
    if not page_ids:
        return 0
    completed = {str(page['id']) for page in stages if page['checked'] and not page['pending']}
    recorded = db.execute('''SELECT DISTINCT page_id FROM review_page_events
        WHERE version_id=%s AND stage='verification' AND complete
          AND page_id=ANY(%s::uuid[])''', (version_id, sorted(page_ids))).fetchall()
    return len((completed | {str(row['page_id']) for row in recorded}) & page_ids)


def details(db, source, version, progress, *, page_stages):
    now = datetime.now(timezone.utc)
    # Each input/receipt field is read only for the units that use it: the stage of an extract (candidateBlob) or a web
    # plan/outline (issues), the OCR note of a page's own unit, and (below) the page of a running unit. Reading them for
    # every unit detoasted every 15-25 KB input and receipt: 23 s for Cabo's 45,888 units on each source-page load
    # (2026-11-20). The same rows otherwise, by the same rules (timing.stage_for and the uses below). A workflow's start
    # is looked up by its key: joined, the planner scanned all of dbos.workflow_status (859k rows, ~210 MB from disk).
    units = db.execute('''SELECT u.id,u.kind,u.attempt,u.receipt IS NOT NULL AS done,u.completed_at,
        CASE WHEN u.kind='extract' THEN u.input->>'candidateBlob' END AS candidate,
        CASE WHEN u.kind IN ('plan_web','outline_web') THEN u.input->'issues' END AS issues,
        CASE WHEN owner.unit_id IS NOT NULL THEN u.receipt->'textPreparation'->'ocrPerformed' END AS ocr_performed,
        (SELECT w.started_at_epoch_ms FROM dbos.workflow_status w WHERE w.workflow_uuid=u.workflow_id) AS started_ms
        FROM units u LEFT JOIN (SELECT DISTINCT unit_id FROM pages WHERE version_id=%s AND container_page_id IS NULL) owner ON owner.unit_id=u.id
        WHERE u.version_id=%s''', (version['id'], version['id'])).fetchall()
    spans = db.execute('SELECT * FROM execution_spans WHERE version_id=%s ORDER BY started_at', (version['id'],)).fetchall()
    attempts = db.execute('''SELECT a.unit_id,a.attempt,a.task,a.created_at,a.finished_at,a.state,u.kind FROM agent_attempts a
        JOIN units u ON u.id=a.unit_id WHERE u.version_id=%s''', (version['id'],)).fetchall()
    pages = db.execute('''SELECT p.id,p.unit_id,coalesce(rp.ordinal,p.number) AS number,p.title,jsonb_array_length(p.geometry->'layers') AS text_layers,
        p.web_evidence IS NOT NULL AS reconstructed,rp.document_id IS NOT NULL AS guidebook_page,
        exists(SELECT 1 FROM units t WHERE t.input->>'pageId'=p.id::text AND t.kind='transcribe') AS transcribed,
        exists(SELECT 1 FROM units t WHERE t.input->>'pageId'=p.id::text AND t.kind='transcribe' AND t.receipt IS NULL) AS transcription_pending
        FROM pages p LEFT JOIN review_document_pages rp ON rp.page_id=p.id
        WHERE p.version_id=%s AND p.container_page_id IS NULL ORDER BY coalesce(rp.ordinal,p.number)''', (version['id'],)).fetchall()
    by_unit = {str(u['id']): u for u in units}
    groups = {key: [] for key in ('capture','ocr','conversion','extraction','verification','correction','parser_improvement')}
    for unit in units:
        stage = timing.stage_for({'kind': unit['kind'], 'input': {'candidateBlob': unit['candidate'],'issues':unit['issues']}})
        groups[stage].append(unit)
    historical = []
    for attempt in attempts:
        observed=by_unit.get(str(attempt['unit_id']))
        # Work can be admitted between these read-committed queries. Its actual
        # attempt still supplies timing; a newer unit is not a missing source.
        if observed and attempt['attempt'] == observed['attempt']:
            continue
        unit = {'id': attempt['unit_id'], 'attempt': attempt['attempt'],
                'started_ms': attempt['created_at'].timestamp()*1000, 'completed_at': attempt['finished_at']}
        key = timing.stage_for({'kind':attempt['kind'],'input':{'candidateBlob':attempt['task']=='fact_correction'}})
        groups[key].append(unit)
        historical.append(unit)
    stages = []

    def stage(key, completed, total, done, *, unknown=False):
        records = [s for s in spans if s['stage'] == key]
        running = any(s['finished_at'] is None and (now-s['heartbeat_at']).total_seconds() <= timing.STALE_SECONDS for s in records)
        state = 'complete' if done else 'running' if running else 'pending'
        row = {'key': key, 'completed': completed, 'total': total, 'state': state,
               'timing': measured_time(groups[key], records, now, done)}
        if unknown:
            row['state'] = 'unrecorded'
        stages.append(row)
        return row

    total = progress['capture']['totalPages']
    if source['kind'] == 'web':
        count=progress['presentation']
        # Construction advances before an edition is complete and available
        # to review. Its eventual page count is unknown until layout finishes.
        from .web_languages import review_pages
        selected=review_pages(db,version['id']) if version.get('web_recipe') else None
        constructed=sum(p['guidebook_page'] and (selected is None or str(p['id']) in selected) for p in pages) if version.get('web_recipe') else count['completed']
        stage('conversion', constructed, count['total'], count['total'] is not None and constructed==count['total'])
    else:
        required, cleaned, unknown = 0, 0, 0
        for page in pages:
            unit = by_unit.get(str(page['unit_id']), {})
            performed = unit.get('ocr_performed')
            # Historical PDFs retain native text plus the additional OCR layer.
            layers = page['text_layers']
            if performed is None and version['media_type'] == 'application/pdf' and layers:
                performed = layers > 1
            if page['transcribed'] or performed:
                required += 1
                cleaned += int(not page['transcription_pending'])
                groups['ocr'].append(unit) if unit else None
            elif performed is None:
                unknown += 1
        row = stage('ocr', cleaned, required if total is not None and not unknown else None,
                    total is not None and not unknown and cleaned == required,
                    unknown=bool(unknown and not required))
        row['unrecordedPages'] = unknown
        if row['state'] == 'complete' and not required:
            row['state'] = 'not_needed'
    stage('capture', progress['capture']['pages'] or 0, total, progress['capture']['state'] == 'complete')
    for key in ('extraction','verification'):
        count = progress[key]
        stage(key, count['completed'], count['total'], count['total'] is not None and count['completed'] == count['total'])
    active = [s for s in spans if s['finished_at'] is None and (now-s['heartbeat_at']).total_seconds() <= timing.STALE_SECONDS]
    if active:
        for row in db.execute("SELECT id,input->>'pageId' AS page_id FROM units WHERE id=ANY(%s::uuid[])",
                              (sorted({str(s['unit_id']) for s in active}),)).fetchall():
            if str(row['id']) in by_unit:
                by_unit[str(row['id'])]['page_id'] = row['page_id']
    page_map = {str(p['id']): p for p in pages}
    current = []
    for span in active:
        unit = by_unit.get(str(span['unit_id']),{})
        page = page_map.get(unit.get('page_id'))
        current.append({'stage': span['stage'], 'pageId': str(page['id']) if page else None,
                        'pageNumber': page['number'] if page else None, 'attempt': span['attempt']+1,
                        'elapsedSeconds': elapsed(span['started_at'], now)})
    reviewing = groups['verification']+groups['correction']
    review_spans = [s for s in spans if s['stage'] in ('verification','correction')]
    return {'observedAt': iso(now), 'stages': stages, 'current': current,
            'verificationAttempts': sum(a['kind'] in ('verify','verify_web_plan','verify_web_outline','review_interpretation') for a in attempts),
            'correctionAttempts': sum(a['task'] == 'fact_correction' for a in attempts),
            'reviewTiming': measured_time(reviewing, review_spans, now, progress['automatedComplete']),
            'totalTiming': {**measured_time(units+historical, spans, now, progress['automatedComplete']),
                            'startedAt': iso(source['created_at']),
                            'elapsedSeconds': elapsed(source['created_at'], version.get('review_ready_at') or version['complete_at'] or now)},
            'fullyProcessedPages': processed_page_count(db, version['id'], page_stages)}


# Explicit public fields: provider credentials, selection, prompts and account
# connection data never leave the private engine through this projection.
HISTORY = '''WITH entries AS (
 SELECT coalesce(a.id,u.id)::text AS id,u.id AS unit_id,u.kind,
   CASE WHEN u.kind IN ('parser_repair','parser_observe','parser_verify_observation') THEN 'parser_improvement'
        WHEN u.kind IN ('correct','repair_interpretation','diagnose_interpretation','format_interpretation') OR a.task='fact_correction' THEN 'correction'
        WHEN u.kind IN ('verify','verify_web_plan','verify_web_outline','review_interpretation') THEN 'verification' WHEN u.kind='transcribe' THEN 'ocr'
        WHEN u.kind IN ('render_web','render_document','plan_web','outline_web') THEN 'conversion' WHEN u.kind IN ('extract','understand') THEN 'extraction' ELSE 'capture' END AS stage,
   coalesce(a.attempt,u.attempt) AS attempt,a.model,a.state AS agent_state,a.error_code AS agent_error,
   -- A start is measured (the call's or its workflow's), never borrowed from the completion: that showed a measured
   -- 0-second duration for work whose start was never recorded, or whose workflow row is no longer retained.
   coalesce(a.created_at,to_timestamp(w.started_at_epoch_ms/1000.0)) AS started_at,
   coalesce(a.finished_at,u.completed_at) AS finished_at,
   coalesce(parent.id,p.id,owned.id) AS page_id,coalesce(rp.ordinal,parent.number,p.number,owned.number) AS page_number,
   u.input->'issues' AS issues,CASE WHEN a.attempt IS NULL OR a.attempt=u.attempt THEN u.error_code ELSE NULL END AS error_code,
   CASE WHEN a.attempt IS NULL OR a.attempt=u.attempt THEN u.receipt ELSE NULL END AS receipt,
   coalesce(u.input->>'candidateBlob',u.input->>'planBlob') AS before_blob,
   NULL::jsonb AS patch
 FROM units u LEFT JOIN agent_attempts a ON a.unit_id=u.id
 LEFT JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
 -- Separate the reference and ownership joins so PostgreSQL can hash them.
 -- The combined OR forces a unit-by-page scan on large captured guides.
 LEFT JOIN pages p ON p.id::text=u.input->>'pageId'
 LEFT JOIN pages owned ON owned.unit_id=u.id AND NOT (u.input ? 'pageId')
 LEFT JOIN pages parent ON parent.id=coalesce(p.container_page_id,owned.container_page_id)
 LEFT JOIN review_document_pages rp ON rp.page_id=coalesce(parent.id,p.id,owned.id)
 WHERE u.version_id=%s/*units*/ AND (a.id IS NOT NULL OR u.completed_at IS NOT NULL OR w.started_at_epoch_ms IS NOT NULL)
 UNION ALL
 SELECT 'patch:'||a.id,NULL,'patch','patch',0,NULL,NULL,NULL,a.created_at,a.created_at,NULL,NULL,NULL,NULL,NULL,NULL,a.details
 FROM audit a WHERE a.action='supervision.patch' AND a.resource_id=%s/*audits*/
 UNION ALL
 SELECT 'evidence:'||a.id,NULL,'evidence','correction',0,NULL,NULL,NULL,a.created_at,a.created_at,
   p.id,coalesce(rp.ordinal,p.number),NULL,NULL,NULL,NULL,a.details
 FROM audit a JOIN facts f ON f.id=a.resource_id JOIN pages p ON p.id=f.page_id
 LEFT JOIN review_document_pages rp ON rp.page_id=p.id
 WHERE a.action='fact.evidence_reconciled' AND f.version_id=%s AND a.details->>'sharedFactId' IS NOT NULL/*audits*/
)'''

# The same entries, ids, stages and order as HISTORY, without what only a shown entry needs. Every page join there is
# unique (pages.id, pages.unit_id, review_document_pages.page_id), so only agent attempts multiply rows, here as there.
# It reads no unit input or receipt, and looks a workflow's start up by its key instead of scanning dbos.workflow_status.
HISTORY_KEYS = '''WITH entries AS (
 SELECT coalesce(a.id,u.id)::text AS id,u.id AS unit_id,
   CASE WHEN u.kind IN ('parser_repair','parser_observe','parser_verify_observation') THEN 'parser_improvement'
        WHEN u.kind IN ('correct','repair_interpretation','diagnose_interpretation','format_interpretation') OR a.task='fact_correction' THEN 'correction'
        WHEN u.kind IN ('verify','verify_web_plan','verify_web_outline','review_interpretation') THEN 'verification' WHEN u.kind='transcribe' THEN 'ocr'
        WHEN u.kind IN ('render_web','render_document','plan_web','outline_web') THEN 'conversion' WHEN u.kind IN ('extract','understand') THEN 'extraction' ELSE 'capture' END AS stage,
   coalesce(a.created_at,to_timestamp(w.started_ms/1000.0)) AS started_at,
   coalesce(a.finished_at,u.completed_at) AS finished_at
 FROM units u LEFT JOIN agent_attempts a ON a.unit_id=u.id
 LEFT JOIN LATERAL (SELECT s.started_at_epoch_ms AS started_ms FROM dbos.workflow_status s WHERE s.workflow_uuid=u.workflow_id) w ON true
 WHERE u.version_id=%s AND (a.id IS NOT NULL OR u.completed_at IS NOT NULL OR w.started_ms IS NOT NULL)
 UNION ALL
 SELECT 'patch:'||a.id,NULL,'patch',a.created_at,a.created_at
 FROM audit a WHERE a.action='supervision.patch' AND a.resource_id=%s
 UNION ALL
 SELECT 'evidence:'||a.id,NULL,'correction',a.created_at,a.created_at
 FROM audit a JOIN facts f ON f.id=a.resource_id JOIN pages p ON p.id=f.page_id
 WHERE a.action='fact.evidence_reconciled' AND f.version_id=%s AND a.details->>'sharedFactId' IS NOT NULL
)'''


def history(db, source_id, version_id=None, offset=0, category='all'):
    version = db.execute('SELECT * FROM versions WHERE source_id=%s AND '+('id=%s' if version_id else 'current'),
                         (source_id, version_id) if version_id else (source_id,)).fetchone()
    if not version:
        return None
    category = category if category in ('correction','verification','patch') else 'all'
    where = '' if category == 'all' else ' WHERE stage=%s'
    args = (version['id'], version['id'], version['id']) + ((category,) if category != 'all' else ())
    # Counted and paged on HISTORY_KEYS in one read; only the page's own entries are read in full. Both ran on HISTORY
    # before: every unit's input and receipt, twice, to show 25 entries (Cabo: 27.6k entries, ~2.9 GB of buffers and
    # ~21 s a request, 2026-11-20).
    # Entries without a recorded start keep their place by completion, as before. The page carries the total; an empty
    # page (past the end, or no entries) is counted on its own.
    page = db.execute(HISTORY_KEYS+' SELECT id,unit_id,count(*) OVER () AS total FROM entries'+where
                      +' ORDER BY coalesce(started_at,finished_at) DESC,id DESC LIMIT 25 OFFSET %s', args+(max(0,offset),)).fetchall()
    count = page[0]['total'] if page else db.execute(HISTORY_KEYS+' SELECT count(*) AS n FROM entries'+where, args).fetchone()['n']
    rows = []
    if page:
        units = sorted({str(r['unit_id']) for r in page if r['unit_id']})
        audits = sorted({r['id'].split(':',1)[1] for r in page if not r['unit_id']})
        full = (HISTORY.replace('/*units*/',' AND u.id=ANY(%s::uuid[])',1).replace('/*audits*/',' AND a.id::text=ANY(%s::text[])')
                +' SELECT * FROM entries WHERE id=ANY(%s)')
        found = {r['id']: r for r in db.execute(full, (version['id'], units, version['id'], audits, version['id'], audits,
                                                       [r['id'] for r in page])).fetchall()}
        rows = [found[r['id']] for r in page if r['id'] in found]
    return {'documentId': str(version['id']), 'items': [history_row(db, row) for row in rows], 'total': count}


def history_row(db, row):
    receipt, patch = row['receipt'] or {}, row['patch'] or {}
    issues = list(dict.fromkeys([*(row['issues'] or []), *receipt.get('issues', []),
                                *receipt.get('assessment', {}).get('issues', [])]))
    issues.extend(f['reason'] for f in receipt.get('assessment',{}).get('findings',[]))
    issues.extend(f['reason'] for f in receipt.get('validation',[]))
    error = row['agent_error'] or row['error_code']
    if error:
        issues.append(error)
    outcome = ('deployed' if row['stage'] == 'patch' else 'replaced' if any(key in receipt for key in ('replacedByRecipe','replacedByPhotoRecipe','replacedByPlanningEvidence')) else
               'rejected' if receipt.get('assessment', {}).get('accepted') is False else
               'accepted' if receipt.get('assessment', {}).get('accepted') is True else
               'failed' if row['agent_state'] == 'failed' or error else
               'completed' if row['finished_at'] else 'in_progress')
    spans = db.execute('SELECT * FROM execution_spans WHERE unit_id=%s AND attempt=%s', (row['unit_id'],row['attempt'])).fetchall() if row['unit_id'] else []
    now = datetime.now(timezone.utc)
    if outcome == 'in_progress' and not any(s['finished_at'] is None and (now-s['heartbeat_at']).total_seconds() <= timing.STALE_SECONDS for s in spans):
        outcome = 'awaiting_worker'
    return {'id': row['id'], 'stage': row['stage'], 'attempt': row['attempt']+1,
            'pageId': str(row['page_id']) if row['page_id'] else None, 'pageNumber': row['page_number'],
            'startedAt': iso(row['started_at']), 'finishedAt': iso(row['finished_at']),
            'elapsedSeconds': elapsed(row['started_at'], row['finished_at'] or now),
            'activeSeconds': timing.active_seconds(spans, now) if spans else None,
            'outcome': outcome, 'issues': [str(i)[:4000] for i in issues[:40]], 'model': row['model'],
            'hasChanges': bool(receipt.get('patch')) or bool(row['before_blob'] and (receipt.get('candidateBlob') or receipt.get('planBlob'))),
            'summary': str(patch.get('summary',''))[:4000] or ('Verified changes; unaffected checks retained.' if receipt.get('progress',{}).get('advanced') else 'Repair strategy changed after no semantic progress.' if receipt.get('diagnosis') else None),
            'commit': str(patch.get('commit',''))[:40] or None}


def candidate_fields(candidate):
    result = {}
    for index,group in enumerate(candidate.get('groups',[])):
        key=group.get('key') or str(index)
        result[(key,'guidebook section')]={'subject':' / '.join(group.get('path',[])) or group.get('role','Section'),
                                         'field':'guidebook section','value':group}
    for entity in candidate.get('entities', []):
        ref = entity.get('ref', '')
        name = entity.get('name') or entity.get('label') or ref
        result[(ref,'identity')] = {'subject': name, 'field': 'identity',
                                   'value': {k:entity.get(k) for k in ('kind','name','label','parentRef')}}
        for index, fact in enumerate(entity.get('facts', [])):
            # Keep repetitions and qualifications; never collapse values by field.
            result[(ref, f"{fact.get('field','fact')}:{index}")] = {'subject':name,'field':fact.get('field','fact'),
                'value':{k:fact.get(k) for k in ('value','pageNumber','quote','uncertain','note','region') if k in fact}}
    for index, reference in enumerate(candidate.get('references', [])):
        result[('reference',str(index))] = {'subject':reference.get('name','Source reference'),'field':'reference','value':reference}
    return result


def changes(db, source_id, entry_id):
    current=db.execute('''SELECT u.receipt FROM units u JOIN versions v ON v.id=u.version_id LEFT JOIN agent_attempts a ON a.unit_id=u.id
        WHERE v.source_id=%s AND (a.id=%s OR u.id=%s) AND u.input ? 'interpretationId' ''',(source_id,entry_id,entry_id)).fetchone()
    if current:
        receipt=current['receipt'] or {}
        return {'items':[], 'amendment':receipt.get('patch') or receipt.get('diagnosis'), 'available':bool(receipt.get('patch') or receipt.get('diagnosis'))}
    row = db.execute('''SELECT coalesce(u.input->>'candidateBlob',u.input->>'planBlob') AS before_blob,
        coalesce(u.receipt->>'candidateBlob',u.receipt->>'planBlob') AS after_blob,
        u.receipt->>'amendmentBlob' AS amendment_blob,u.attempt,a.attempt AS agent_attempt
        FROM units u JOIN versions v ON v.id=u.version_id LEFT JOIN agent_attempts a ON a.unit_id=u.id
        WHERE v.source_id=%s AND (a.id=%s OR (u.id=%s AND a.id IS NULL))''', (source_id, entry_id, entry_id)).fetchone()
    if not row:
        return None
    if row['agent_attempt'] is not None and row['agent_attempt'] != row['attempt']:
        return {'items': [], 'amendment': None, 'available': False}
    def read(key):
        return json.loads(blobs.read(row[key])) if row[key] else {}
    before, after = candidate_fields(read('before_blob')), candidate_fields(read('after_blob'))
    items = []
    for key in dict.fromkeys([*before, *after]):
        old, new = before.get(key), after.get(key)
        if old != new:
            item = new or old
            items.append({'subject': item['subject'], 'field': item['field'],
                          'before': old['value'] if old else None, 'after': new['value'] if new else None})
    return {'items': items, 'amendment': read('amendment_blob') or None,
            'available': bool(row['before_blob'] and row['after_blob'])}
