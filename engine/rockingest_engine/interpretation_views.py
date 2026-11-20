"""Public, credential-free projections of candidate convergence and coverage."""
from datetime import datetime,timezone

from . import timing
from .db import digest
from .work_issues import CURRENT_ISSUE_SQL


def page_status(db,version_id,page_ids=None):
    if not db.execute('SELECT 1 FROM interpretation_runs WHERE version_id=%s',(version_id,)).fetchone(): return None
    pages=db.execute('''SELECT p.id,u.kind AS captured_as FROM pages p JOIN units u ON u.id=p.unit_id WHERE p.version_id=%s
        AND (%s::uuid[] IS NULL OR p.id=ANY(%s::uuid[]))
        AND (u.kind='page' OR EXISTS(SELECT 1 FROM review_document_pages r JOIN
            (SELECT DISTINCT ON(language) id FROM review_documents WHERE version_id=%s AND complete ORDER BY language,created_at DESC) d
            ON d.id=r.document_id WHERE r.page_id=p.id))''',(version_id,page_ids,page_ids,version_id)).fetchall()
    from .web_languages import review_pages
    selected=review_pages(db,version_id)
    if selected is not None: pages=[p for p in pages if str(p['id']) in selected]
    from .knowledge import empty_graph
    empty_sha=digest(empty_graph())
    units=db.execute('''SELECT i.*,r.graph_blob AS candidate_graph_blob,count(u.id) FILTER(WHERE '''+CURRENT_ISSUE_SQL+''') AS errors,
        min(u.retry_at) FILTER(WHERE u.receipt IS NULL) AS retry_at FROM interpretation_units i
        LEFT JOIN interpretation_revisions r ON r.id=i.revision_id
        LEFT JOIN units u ON u.input->>'interpretationId'=i.id::text WHERE i.version_id=%s AND i.state<>'excluded'
        AND (%s::text[] IS NULL OR i.page_ids ?| %s::text[]) GROUP BY i.id,r.graph_blob''',(version_id,page_ids,page_ids)).fetchall()
    grouped={str(p['id']):[] for p in pages}
    for unit in units:
        for page in unit['page_ids']:
            if page in grouped: grouped[page].append(unit)
    # A poster behind its own crops is deliberately never read. Any other file
    # page without a unit is unfinished work and still holds the source open.
    if page_ids is None and units and any(p['captured_as']=='page' and not grouped[str(p['id'])] for p in pages):
        from .interpretation_evidence import skipped_poster
        poster=skipped_poster(db,version_id)
        pages=[p for p in pages if str(p['id'])!=poster]
    # A comparison of already extracted readings is checking, not extraction.
    # One with no proposal must not turn a read page back into an unread one.
    def read_units(page):return [u for u in grouped[str(page['id'])] if not u['source_key'].startswith('reconcile:')]
    return [{'id':p['id'],'pending':sum(u['state']!='complete' for u in grouped[str(p['id'])]) or int(not grouped[str(p['id'])]),
        'extracting':sum(not u['candidate_graph_blob'] or u['candidate_graph_blob']==empty_sha for u in read_units(p)) or int(not read_units(p)),
        'extracted':bool(read_units(p)) and all(u['candidate_graph_blob'] and u['candidate_graph_blob']!=empty_sha for u in read_units(p)),
        'repairing':sum(u['state'] in ('repairing','diagnosing') for u in grouped[str(p['id'])]),
        'verifying':sum(u['state']=='verifying' for u in grouped[str(p['id'])]),
        'issues':sum(u['errors'] for u in grouped[str(p['id'])]),
        'retry_at':min((u['retry_at'] for u in grouped[str(p['id'])] if u['retry_at']),default=None),
        'checked':bool(grouped[str(p['id'])]) and all(u['state']=='complete' for u in grouped[str(p['id'])])} for p in pages]


# A source's progress is read by every open source page (polled every 5 s), the exception
# workspace and the Sources overview's rebuilds: ten queries over the source's units, spans
# and parser statistics each time (2026-11-09). One reading serves them all while nothing it
# counts has changed (progress_marker), and at most this long: its active time and throughput
# move with the clock alone.
PROGRESS_REUSE_SECONDS=60
_progress_cache={}

# What a source's interpretation progress counts, summarised cheaply (~0.1 s on Cabo, against ~2 s for the reading):
# its interpretation units (activation, states, completion, blocks), their interpretation-kind work units (new,
# pending, completed: every review, repair, finding and topo feature is committed with one), their calls,
# findings and ready topo features. The source's preparation token was the key before; it summarises ALL of a
# version's units, so on a guide with climb work completing every few seconds it never matched and every page
# poll recomputed (2026-11-20). Keyed on age alone, a reading outlived the engine's own writes.
PROGRESS_MARKER_SQL='''SELECT concat_ws('|',
  (SELECT concat_ws('/',count(*),count(activated_at),max(activated_at),max(completed_at),max(blocked_at),max(budget_from),
          count(technical_blocker),count(settled_revision_id)) FROM interpretation_units WHERE version_id=%(v)s),
  (SELECT string_agg(state||':'||n,',' ORDER BY state) FROM (SELECT state,count(*) n FROM interpretation_units
     WHERE version_id=%(v)s GROUP BY state) s),
  (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE receipt IS NULL),max(completed_at)) FROM units
     WHERE version_id=%(v)s AND kind=ANY(%(k)s)),
  (SELECT concat_ws('/',count(*),max(a.created_at),max(a.finished_at)) FROM agent_attempts a JOIN units u ON u.id=a.unit_id
     WHERE u.version_id=%(v)s AND u.kind=ANY(%(k)s)),
  (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE f.state='open')) FROM interpretation_findings f
     JOIN interpretation_units i ON i.id=f.interpretation_id WHERE i.version_id=%(v)s),
  (SELECT count(*) FROM topo_features f JOIN interpretation_units i ON i.id=f.interpretation_id
     WHERE i.version_id=%(v)s AND f.ready AND NOT f.superseded)) AS marker'''


def progress_marker(db,version_id):
    from .interpretation import KINDS
    return db.execute(PROGRESS_MARKER_SQL,{'v':str(version_id),'k':list(KINDS)}).fetchone()['marker']


def progress(db,version_id,*,schema_version=2,reuse=False):
    """With reuse, a reading is returned while nothing it counts has changed and it is at most
    PROGRESS_REUSE_SECONDS old: for the page polls and overview rows."""
    import copy,time
    if not reuse:return _progress(db,version_id,schema_version=schema_version)
    key=(str(version_id),schema_version);now=time.monotonic()
    # Read before the reading: a write landing between the two makes the next poll recompute, never a stale hit.
    marker=progress_marker(db,version_id)
    cached=_progress_cache.get(key)
    if cached and cached[1]==marker and now-cached[0]<PROGRESS_REUSE_SECONDS:return copy.deepcopy(cached[2])
    result=_progress(db,version_id,schema_version=schema_version)
    if len(_progress_cache)>500:_progress_cache.clear()
    _progress_cache[key]=(now,marker,result)
    return copy.deepcopy(result)


from .interpretation import KINDS as INTERPRETATION_KINDS
# Interpretation work is found by its kind, never by probing each unit's input for an 'interpretationId' key: that probe
# detoasted every unit's 15-25 KB input, and with the spans fetched to Python to merge, one Cabo progress read took 6.5-7.4 s
# and ~2.2 GB of buffer traffic per page poll (2026-11-20; ~60% of one DB core while a page was open). The same 11,042 units,
# and the same seconds as timing.active_seconds (union of overlapping intervals, a stale heartbeat ends a span), in ~0.1 s.
ACTIVE_SECONDS_SQL='''SELECT coalesce(extract(epoch FROM sum(upper(r)-lower(r))),0)::bigint seconds FROM unnest((
    SELECT range_agg(tstzrange(s.started_at, greatest(s.started_at, least(
        coalesce(s.finished_at, CASE WHEN clock_timestamp()-s.heartbeat_at<=make_interval(secs=>%s) THEN clock_timestamp() ELSE s.heartbeat_at END),
        clock_timestamp())), '[]'))
    FROM execution_spans s JOIN units u ON u.id=s.unit_id
    WHERE s.version_id=%s AND u.kind=ANY(%s) AND s.outcome IS DISTINCT FROM 'waiting')) r'''


def _progress(db,version_id,*,schema_version=2):
    if not db.execute('SELECT 1 FROM interpretation_runs WHERE version_id=%s',(version_id,)).fetchone(): return None
    units=db.execute('''SELECT count(*) AS total,count(*) FILTER(WHERE activated_at IS NOT NULL) AS started,
        count(*) FILTER(WHERE state='complete') AS complete FROM interpretation_units WHERE version_id=%s AND state<>'excluded' ''',(version_id,)).fetchone()
    findings=db.execute('''SELECT count(*) FILTER(WHERE f.state='open') AS open,count(*) FILTER(WHERE f.state<>'open') AS resolved
        FROM interpretation_findings f JOIN interpretation_units i ON i.id=f.interpretation_id WHERE i.version_id=%s AND i.state<>'excluded' ''',(version_id,)).fetchone()
    calls=db.execute('''SELECT count(*) FILTER(WHERE a.reused_from_id IS NULL) AS paid,
        count(*) FILTER(WHERE a.reused_from_id IS NOT NULL) AS reused,
        count(*) FILTER(WHERE a.error_code='provider_output_invalid_json') AS invalid_format,
        count(*) FILTER(WHERE u.kind='review_interpretation') AS reviews,
        count(*) FILTER(WHERE u.kind IN ('repair_interpretation','diagnose_interpretation','format_interpretation')) AS corrections
        FROM agent_attempts a JOIN units u ON u.id=a.unit_id
        WHERE u.version_id=%s AND u.kind=ANY(%s)''',(version_id,list(INTERPRETATION_KINDS))).fetchone()
    first=db.execute('''SELECT count(*) AS total,count(*) FILTER(WHERE details->>'complete'='true') AS accepted
        FROM (SELECT DISTINCT ON(a.resource_id) a.details FROM audit a JOIN interpretation_units i ON i.id=a.resource_id
              WHERE a.action='interpretation.review' AND i.version_id=%s AND i.state<>'excluded' ORDER BY a.resource_id,a.id) reviews''',(version_id,)).fetchone()
    active=db.execute(ACTIVE_SECONDS_SQL,(timing.STALE_SECONDS,version_id,list(INTERPRETATION_KINDS))).fetchone()['seconds']
    features=db.execute('''SELECT count(*) FILTER(WHERE f.kind<>'topo_reference') n,
        count(DISTINCT f.image_sha256) FILTER(WHERE f.kind='topo_reference') references
        FROM topo_features f JOIN interpretation_units i ON i.id=f.interpretation_id
        WHERE i.version_id=%s AND i.state<>'excluded' AND f.ready AND NOT f.superseded''',(version_id,)).fetchone()
    from .throughput import metrics
    result={'schemaVersion':schema_version,'units':units,'findings':findings,'independentReviews':calls['reviews'],'throughput':metrics(db,version_id),
        'corrections':calls['corrections'],'providerCalls':{'paid':calls['paid'],'reused':calls['reused'],'invalidFormat':calls['invalid_format']},
        'firstPass':first,'activeSeconds':max(0,int(active)),
        'readyFeatures':features['n'],'referenceImages':features['references']}
    if schema_version==3:
        from .interpretation_progress import snapshot
        result.update(snapshot(db,version_id))
        if result['waitReason']:result['throughput']['waitReason']=result['waitReason']
    return result


def workspace(db,version_id,*,schema_version=2,reuse=False):
    status=progress(db,version_id,schema_version=schema_version,reuse=reuse)
    if status is None: return None
    features=db.execute('''SELECT f.* FROM topo_features f JOIN interpretation_units i ON i.id=f.interpretation_id
        WHERE i.version_id=%s AND i.state<>'excluded' AND f.ready AND NOT f.superseded ORDER BY f.id''',(version_id,)).fetchall()
    return {'progress':status,'features':[{'id':str(f['id']),'key':f['feature_key'],'kind':f['kind'],'label':f['label'],
        'imageSha256':f['image_sha256'],'geometry':f['geometry'],'subjectKeys':f['relationships']['subjectKeys'],
        'featureKeys':f['relationships']['featureKeys'],'citation':f['citation']} for f in features]}
