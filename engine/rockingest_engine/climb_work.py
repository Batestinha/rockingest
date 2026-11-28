"""Event-driven, durable completion of one climb and its connected context.

The source-wide request is discovery only. A climb owns its assembly transaction,
and shared source/media requirements wake only their current consumers.
"""
import contextvars
import logging
from contextlib import contextmanager

from dbos import DBOS
from psycopg.types.json import Jsonb

from .db import connect, enqueue, stable_id, audit
from .fact_revisions import wire_digest
from . import climb_requirements as requirements

POLICY = 'requirements-v1'
MAX_CONTEXT = 256


def preparation_sql(alias='u', *, version_sql=None):
    """Apply the requirement boundary before LIMIT, so stale jobs cannot starve it.

    Omission questions never carry an asset and hold 15-25 KB of evidence each
    (20,000 on 2026-11-19): their inputs are not opened for the asset probe.
    The boundary is one set per statement, probed once per unit. Joining every
    current requirement per unit re-read both JSON inputs for each pair: Cabo da
    Roca's ~500 queued climb units against ~1,800 requirements (2026-11-16) kept
    the dispatcher past its statement timeout, so nothing was admitted for hours.
    """
    from .climb_inventory_coverage import admission_sql as inventory_admission
    # A one-version caller can constrain all three membership sets before
    # aggregating. The SQL expression is constant for that statement, not
    # correlated with the outer unit.
    scoped = f"AND cw.version_id={version_sql}" if version_sql else ""
    current = f'''FROM climb_requirements cr JOIN climb_dependencies cd ON cd.requirement_id=cr.id
        JOIN climb_work cw ON cw.id=cd.work_id JOIN sources cs ON cs.id=cw.source_id
        WHERE cd.generation={requirements.current_generation_sql('cw')} {scoped}
        AND (cs.climb_rollout_subjects IS NULL OR cw.subject_id=ANY(cs.climb_rollout_subjects))'''
    return f'''(NOT EXISTS(SELECT 1 FROM versions cv JOIN sources cs ON cs.id=cv.source_id
        WHERE cv.id={alias}.version_id AND cs.climb_workflow='requirements-v1')
        OR {inventory_admission(alias, version_sql=version_sql)}
        OR ({alias}.kind IN ('climb_inventory_read','climb_inventory_verify')
            AND left({alias}.input_key,14)='visual-review:')
        OR coalesce(({alias}.version_id,{alias}.id) IN (SELECT cw.version_id,unnest(cr.work_ids) {current}),false)
        OR coalesce(({alias}.version_id,CASE WHEN {alias}.kind NOT IN ('climb_assess','climb_verify_absence')
            THEN {alias}.input->>'assetId' END) IN (
            SELECT cw.version_id,cr.input->>'assetId' {current} AND left(cr.kind,9)<>'omission:'
            AND CASE WHEN left(cr.kind,9)='omission:' THEN false ELSE cr.input ? 'assetId' END
            AND (cr.state NOT IN ('verified','absent') OR cr.receipt IS NULL)),false))'''


_SCHEDULING_SCOPE = contextvars.ContextVar('climb_scheduling_scope', default=None)


@contextmanager
def scheduling_scope():
    """One dispatch pass: its lanes share the same scheduling hints."""
    token = _SCHEDULING_SCOPE.set({})
    try:
        yield
    finally:
        _SCHEDULING_SCOPE.reset(token)


def scheduling_rows(db, versions):
    """Queue preferences come from current requirements, not past failures.

    Within one dispatch pass (scheduling_scope) each of a source's lanes reuses
    these hints instead of re-reading every current requirement. They order
    admission only and grant nothing."""
    memo = _SCHEDULING_SCOPE.get()
    key = tuple(sorted(str(v) for v in versions))
    if memo is not None and key in memo:
        return [dict(row) for row in memo[key]]
    rows = _scheduling_rows(db, versions)
    if memo is not None:
        memo[key] = rows
    return [dict(row) for row in rows]


# Scheduling hints only order admission; a pass never stops for them. Past JOB_BOUND climbs (the least recently
# progressed first) the rest go unhinted for that pass, logged once per process.
JOB_BOUND = 10000
_bounded_logged = set()


def _log_bounded(code, versions, count):
    if code not in _bounded_logged:
        _bounded_logged.add(code)
        logging.getLogger(__name__).warning('%s: %d rows for %d versions; scheduling from the bounded subset', code, count, len(versions))


def _scheduling_rows(db, versions):
    jobs=db.execute('''SELECT w.id,w.version_id,w.climb_id,w.subject_id,w.state,w.blocker,w.neighbourhood
        FROM climb_work w JOIN sources s ON s.id=w.source_id WHERE w.version_id=ANY(%s::uuid[])
        AND s.climb_workflow=%s AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
        AND w.state NOT IN ('imported','withdrawn','superseded') ORDER BY w.last_progress_at NULLS FIRST,w.id LIMIT %s''',
        (versions,POLICY,JOB_BOUND+1)).fetchall()
    if len(jobs)>JOB_BOUND:
        _log_bounded('climb_scheduling_bound',versions,len(jobs));jobs=jobs[:JOB_BOUND]
    # Per climb, only what the hints use: counted and gathered in SQL. One row per current dependency reached 115,711 on
    # 2026-11-20 14:46 and climb_scheduling_requirement_bound then stopped every dispatch pass. Whole inputs had moved
    # ~260 MB per Cabo pass before that.
    sums={str(r['work_id']):r for r in db.execute(f'''SELECT d.work_id,
            count(*) FILTER (WHERE d.blocking AND (NOT (coalesce(r.state,'')=ANY(%s)) OR r.receipt IS NULL)) pending,
            coalesce(jsonb_agg(r.input->'subjectId') FILTER (WHERE left(r.kind,9)<>'omission:'
                AND jsonb_typeof(r.input->'subjectId') IS NOT NULL AND r.input->'subjectId' NOT IN ('null'::jsonb,'""'::jsonb,'false'::jsonb,'0'::jsonb,'[]'::jsonb,'{{}}'::jsonb)),'[]') subjects
        FROM climb_dependencies d JOIN climb_work w ON w.id=d.work_id JOIN climb_requirements r ON r.id=d.requirement_id
        WHERE d.work_id=ANY(%s::uuid[]) AND d.generation={requirements.current_generation_sql()}
        GROUP BY d.work_id''',(sorted(requirements.SATISFIED),[j['id'] for j in jobs])).fetchall()}
    native=db.execute(f'''SELECT d.work_id,r.input->>'rootId' root,coalesce(min(i.revision_id::text),'None') revision,
            jsonb_agg(r.input->'target') targets
        FROM climb_dependencies d JOIN climb_work w ON w.id=d.work_id JOIN climb_requirements r ON r.id=d.requirement_id
        LEFT JOIN interpretation_units i ON i.id::text=r.input->>'rootId'
        WHERE d.work_id=ANY(%s::uuid[]) AND d.generation={requirements.current_generation_sql()}
        AND r.kind='native' AND r.state IS DISTINCT FROM 'verified' GROUP BY 1,2''',([j['id'] for j in jobs],)).fetchall()
    indexed={str(j['id']):{'version_id':j['version_id'],'climb_id':j['climb_id'] or str(j['id']),
        'state':j['state'],'dependencies':[str(j['subject_id'])],'errors':j['blocker'] or ['required_work_pending'],
        'required_work':{},'pending_requirements':0,
        'neighbourhood':j['neighbourhood'],'point':j['neighbourhood'].get('point')} for j in jobs}
    for key,row in sums.items():
        info=indexed[key]
        # An error such as omission_assessment_pending can hide dozens of
        # independent evidence slices. Each current blocking proof still costs
        # work; optional owner references and retained history do not.
        info['pending_requirements']=row['pending']
        info['dependencies'].extend(row['subjects'])
    for row in native:
        indexed[str(row['work_id'])]['required_work'][row['root']]={'revisionId':row['revision'],'targets':row['targets']}
    return list(indexed.values())


# A climb held because its source's own linked document (its topo) is not read yet: original_signals.absence_blockers.
AWAITED_DOCUMENT = '^original_linked_document:[0-9]+$'
MAX_AWAITED_READINGS = 1000
# The pages that list a climb: where its name, label and parent were read (facts_active_subject_field). All of a held
# climb's facts on Cabo da Roca are ~80,000 rows; these are a few hundred, on the same pages.
LISTED_FIELDS = ('name', 'source_label', 'subject_relation')


def awaited_readings(db, versions):
    """{(version, root): rank} of the unread attachment readings that held climbs wait on.

    The parent reads its own attachments through interpretation roots keyed ``attachment:<version>:``
    (source_attachments.extend). Those roots carry no climb hint, so per-climb repairs outranked them on
    every pass: on 2026-11-19 Cabo had read 0 of 97 such roots in 4 h while 43+ climbs waited on them.
    Bounded: only sources with a climb currently held on an unread own document, only the current
    version of a live attachment, only roots not yet complete. A queue preference; it grants nothing.

    A document counts as read only when every one of its roots is, and a climb wakes only when every document its
    slices link is read (original_signals.linked_documents). A held climb is near a document when it, its rock or its
    sector was listed on a page that links it (its slices hold those pages). A document ranks by the fewest roots any
    held climb near it still waits on in all, per held climb that then wakes (reading_rank), then by ordinal. A root of a
    document no held climb is near ranks after every scored one, by ordinal."""
    if not versions:
        return {}
    rows = db.execute('''WITH held AS MATERIALIZED (SELECT w.id work,w.version_id,w.subject_id FROM climb_work w
            WHERE w.version_id=ANY(%(versions)s::uuid[]) AND w.state NOT IN ('imported','withdrawn','superseded')
            AND jsonb_typeof(w.blocker)='array'
            AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) code WHERE code ~ %(code)s)),
        roots AS MATERIALIZED (SELECT i.version_id,i.id,i.ordinal,i.state,split_part(i.source_key,':',2) document
            FROM interpretation_units i
            JOIN versions av ON av.id::text=split_part(i.source_key,':',2) AND av.current
            JOIN sources sa ON sa.id=av.source_id AND sa.retired_at IS NULL AND sa.scope='attachment'
            WHERE i.version_id IN (SELECT version_id FROM held) AND i.source_key LIKE 'attachment:%%'),
        remaining AS (SELECT version_id,document,count(*) FILTER (WHERE state NOT IN ('complete','excluded')) roots
            FROM roots GROUP BY 1,2),
        linked AS MATERIALIZED (SELECT DISTINCT r.version_id,cv.id::text document,p.id page_id FROM pdf_referrers r
            JOIN pages p ON p.version_id=r.version_id AND p.url=r.page_url
            JOIN discovered_pdfs d ON d.id=r.pdf_id AND d.decision<>'ignore'
            JOIN versions cv ON cv.source_id=d.child_id AND cv.current
            WHERE r.version_id IN (SELECT version_id FROM held)),
        parents AS MATERIALIZED (SELECT DISTINCT h.work,h.version_id,(f.value->>'targetSourceSubjectId')::uuid subject
            FROM held h JOIN source_entity_bindings b ON b.source_subject_id=h.subject_id
            JOIN facts f ON f.subject_key=b.entity_key AND f.field='subject_relation' AND f.version_id=h.version_id
                AND f.value->>'relation'='parent' AND f.value ? 'targetSourceSubjectId' AND NOT f.superseded AND NOT f.removed),
        grandparents AS MATERIALIZED (SELECT DISTINCT p.work,p.version_id,(f.value->>'targetSourceSubjectId')::uuid subject
            FROM parents p JOIN source_entity_bindings b ON b.source_subject_id=p.subject
            JOIN facts f ON f.subject_key=b.entity_key AND f.field='subject_relation' AND f.version_id=p.version_id
                AND f.value->>'relation'='parent' AND f.value ? 'targetSourceSubjectId' AND NOT f.superseded AND NOT f.removed),
        chain AS (SELECT work,version_id,subject_id subject FROM held UNION SELECT * FROM parents UNION SELECT * FROM grandparents),
        listed AS MATERIALIZED (SELECT DISTINCT c.work,c.version_id,f.page_id FROM chain c
            JOIN source_entity_bindings b ON b.source_subject_id=c.subject
            JOIN facts f ON f.subject_key=b.entity_key AND f.field=ANY(%(listed)s) AND f.version_id=c.version_id
                AND NOT f.superseded AND NOT f.removed),
        near AS (SELECT DISTINCT s.work,s.version_id,l.document FROM listed s
            JOIN linked l ON l.version_id=s.version_id AND l.page_id=s.page_id),
        need AS (SELECT n.work,sum(m.roots) total FROM near n
            JOIN remaining m ON m.version_id=n.version_id AND m.document=n.document GROUP BY 1),
        score AS (SELECT version_id,document,min(total) closest,count(DISTINCT work) climbs FROM (
            SELECT n.version_id,n.document,n.work,d.total,min(d.total) OVER (PARTITION BY n.version_id,n.document) least
            FROM near n JOIN need d ON d.work=n.work) x WHERE total=least GROUP BY 1,2)
        SELECT r.version_id,r.id,r.ordinal,s.closest,s.climbs FROM roots r
        LEFT JOIN score s ON s.version_id=r.version_id AND s.document=r.document
        WHERE r.state NOT IN ('complete','excluded')
        ORDER BY s.closest NULLS LAST,s.climbs DESC NULLS LAST,r.ordinal LIMIT %(limit)s''',
        {'versions': list(versions), 'code': AWAITED_DOCUMENT, 'limit': MAX_AWAITED_READINGS,
         'listed': list(LISTED_FIELDS)}).fetchall()
    return {(str(r['version_id']), str(r['id'])): reading_rank(r['closest'], r['climbs'], r['ordinal']) for r in rows}


def reading_rank(closest, climbs, ordinal):
    """Fewest roots per climb it helps wake first (Smith's rule: least total climb waiting), then source order; unscored
    roots last. Cabo da Roca, 2026-11-20 (roots / climbs woken): Cinzentos 2/7, Espinhaço 66/14, Praia da Ursa 13/2,
    history 16/1."""
    if closest is None or not climbs:
        return (True, 0.0, int(ordinal))
    return (False, float(closest) / int(climbs), int(ordinal))


def recovery_context_units(db, units):
    """Keep required native recovery runnable after outline/inventory adoption.

    Those proofs can replace a native requirement while a missing position still
    needs that original reading. The retained context must belong to an unfinished
    climb in the current source/cohort and to a real revision of the same root.
    Repairs may advance the root beyond that origin revision.
    """
    from uuid import UUID
    from .climb_context_work import active
    contexts=[]
    for unit in units:
        data=unit['input']; context=data.get('climbContext')
        if (unit['kind'] not in ('review_interpretation','repair_interpretation','diagnose_interpretation')
                or not active(context) or context.get('rootId') != data.get('rootId')
                or not isinstance(context.get('climbId'),str) or not context['climbId']
                or not isinstance(context.get('targets'),list) or not context['targets']
                or any(not isinstance(t,str) or t.partition(':')[0] not in
                       ('entity','claim','feature','coverage') or not t.partition(':')[2]
                       for t in context['targets'])):
            continue
        try:
            identifiers={key:str(UUID(str(value))) for key,value in {
                'version_id':unit['version_id'],'root_id':data['rootId'],
                'revision_id':context.get('originRevisionId')}.items()}
        except (ValueError,TypeError,AttributeError):
            continue
        contexts.append({**identifiers,'unit_id':str(unit['id']),'climb_id':context['climbId']})
    if not contexts:return set()
    return {r['unit_id'] for r in db.execute('''SELECT DISTINCT c.unit_id
        FROM jsonb_to_recordset(%s) AS c(unit_id text,version_id uuid,root_id uuid,revision_id uuid,climb_id text)
        JOIN interpretation_units i ON i.id=c.root_id AND i.version_id=c.version_id
        JOIN interpretation_revisions r ON r.id=c.revision_id AND r.interpretation_id=i.id
        JOIN climb_work w ON w.version_id=c.version_id
            AND (w.climb_id=c.climb_id OR w.id::text=c.climb_id)
        JOIN versions v ON v.id=w.version_id AND v.source_id=w.source_id
        JOIN sources s ON s.id=w.source_id
        WHERE v.current AND s.retired_at IS NULL AND s.climb_workflow=%s
        AND w.state NOT IN ('imported','withdrawn','superseded')
        AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))''',
        (Jsonb(contexts),POLICY))}


def eligible_units(db, units, readings=frozenset()):
    """Do not spend on obsolete page-wide/preparation work after activation.

    Existing running calls are outside admission and finish normally. A cohort
    is a rollout boundary only; after it is removed, discovery proceeds beside
    completion, with all identified climbs eligible for the shared scheduler.
    ``readings`` (awaited_readings) are the attachment roots held climbs wait on:
    always needed work, cohort or not.
    """
    if not units:return units
    versions=sorted({str(u['version_id']) for u in units})
    modes={str(r['id']):r['climb_rollout_subjects'] for r in db.execute('''SELECT v.id,s.climb_rollout_subjects
        FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.id=ANY(%s::uuid[]) AND s.climb_workflow=%s''',
        (versions,POLICY))}
    if not modes:return units
    # Only these three sets are used, so they are formed in SQL. One row per current dependency reached 115,711 on
    # 2026-11-20 14:46 (Cabo alone 62,368) and every scheduling pass then raised climb_scheduling_requirement_bound: no
    # interpretation was admitted and waiting units ended as errors. The same sets were 409 roots, 265 assets and 5,856
    # work ids. One read of the dependencies (MATERIALIZED), never a bound that stops scheduling.
    rows=db.execute(f'''WITH req AS MATERIALIZED (SELECT w.version_id,r.kind,r.input,r.work_ids,r.state,r.receipt IS NOT NULL proven
        FROM climb_work w JOIN sources s ON s.id=w.source_id
        JOIN climb_dependencies d ON d.work_id=w.id AND d.generation={requirements.current_generation_sql()}
        JOIN climb_requirements r ON r.id=d.requirement_id WHERE w.version_id=ANY(%s::uuid[])
        AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects)))
        SELECT 'root' t,version_id::text v,input->>'rootId' k FROM req
            WHERE left(kind,9)<>'omission:' AND coalesce(input->>'rootId','')<>''
        UNION SELECT 'asset',version_id::text,input->>'assetId' FROM req
            WHERE left(kind,9)<>'omission:' AND coalesce(input->>'assetId','')<>''
            AND (NOT (coalesce(state,'')=ANY(%s)) OR NOT proven)
        UNION SELECT 'work',NULL,id::text FROM req,unnest(work_ids) id''',(list(modes),sorted(requirements.SATISFIED))).fetchall()
    roots=set();assets=set();work=set()
    claimed={str(r['root_id']) for r in db.execute('''SELECT DISTINCT o.root_id FROM climb_work_origins o
        JOIN climb_work w ON w.id=o.work_id WHERE w.version_id=ANY(%s::uuid[])
        AND NOT EXISTS(SELECT 1 FROM interpretation_reconciliations r WHERE r.interpretation_id=o.root_id
            AND r.protocol='native-field-reconciliation-v1')''',(list(modes),))}
    for row in rows:
        # A retained asset reference is not unfinished image work (the asset filter above): otherwise a verified shared
        # photo keeps every old subset review runnable, even after all its current consumers hold the native clean proof.
        # Explicit unit bindings and any unresolved consumer still admit work.
        if row['t']=='root':roots.add((row['v'],row['k']))
        elif row['t']=='asset':assets.add((row['v'],row['k']))
        else:work.add(row['k'])
    recovery=recovery_context_units(db,[u for u in units if str(u['version_id']) in modes])
    from .climb_inventory_coverage import admitted as inventory_admitted
    coverage=inventory_admitted(db,[u for u in units if str(u['version_id']) in modes])
    result=[]
    for unit in units:
        version=str(unit['version_id']);data=unit['input']
        if version not in modes or data.get('feedbackId') or unit.get('retained_result_retry'):
            result.append(unit);continue
        root=data.get('rootId')
        if root and ((version,root) in roots or (version,root) in readings
                     or modes[version] is None and (unit['kind']=='understand' or root not in claimed)):
            result.append(unit)
        elif str(unit['id']) in recovery or str(unit['id']) in coverage or str(unit['id']) in work or (version,data.get('assetId')) in assets:
            result.append(unit)
        elif not root and not unit['kind'].startswith('climb_'):
            result.append(unit) # Capture and deterministic source prerequisites.
    return result


def enabled(db, version_id):
    # An attachment's evidence serves its parent's climbs, and a facility source (gyms, directories, municipal walls)
    # holds no natural-rock climbs: neither has climb work of its own.
    return bool(db.execute('''SELECT 1 FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND s.climb_workflow=%s AND s.scope<>'attachment' AND s.reading_policy IS NULL''',
        (version_id, POLICY)).fetchone())


def discover(db, version_id):
    """Register identified entries before approval, without accepting any fact."""
    rows = db.execute('''SELECT DISTINCT v.source_id,b.source_subject_id,known.version_id known_version_id
        FROM versions v JOIN entities e ON e.version_id=v.id
        JOIN source_entity_bindings b ON b.entity_key=e.key
        LEFT JOIN climb_work known ON known.source_id=v.source_id AND known.subject_id=b.source_subject_id
        WHERE v.id=%s AND e.kind IN ('problem','route','pitch') LIMIT 50001''', (version_id,)).fetchall()
    if len(rows)>50000:
        raise ValueError('climb_inventory_bound')
    for row in rows:
        # ON CONFLICT ... WHERE still locks an unchanged row. Repeated discovery
        # must not contend with completions and requirement wakeups already due.
        if str(row['known_version_id'])==str(version_id):
            continue
        identifier = stable_id('climb-work-v1', row['source_id'], row['source_subject_id'])
        db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id)
            VALUES(%s,%s,%s,%s) ON CONFLICT(source_id,subject_id) DO UPDATE
            SET version_id=excluded.version_id,generation=climb_work.generation+1,state='pending',updated_at=now()
            WHERE climb_work.version_id<>excluded.version_id''',
            (identifier, row['source_id'], version_id, row['source_subject_id']))


# A stale omission question is superseded unasked when no current requirement lists it ("a climb asking it again reopens
# it"): no evidence, so nothing any climb reads changed. Each such completion still woke its climbs: 22,868 on Cabo da Roca
# in 24 h (2026-11-21), every question flipping ~7 times a day, and 807 of its 1,422 climbs past generation 50.
STALE_SUPERSEDE_POLICY = 'stale-omission-questions-v1'
# Wakes per path, kept in each process and written as one audit row an hour: which wakes drive the re-judging.
WAKE_COUNT_SECONDS = 3600
WAKE_COUNT_ACTION = 'rocksuite.climb_work.wakes'
_wakes = {'since': None, 'counts': {}}


def no_evidence_supersede(receipt):
    return isinstance(receipt, dict) and receipt.get('superseded') is True and receipt.get('policy') == STALE_SUPERSEDE_POLICY


def count_wake(db, path, climbs, *, clock=None):
    """Add `climbs` woken through `path` (unit:<kind>, subjects, asset, climb, region, context_refresh, sector_access,
    supersede_skipped); once WAKE_COUNT_SECONDS have passed, audit the counts and start again. Never raises."""
    import time
    try:
        now = (clock or time.monotonic)()
        if _wakes['since'] is None:
            _wakes['since'] = now
        counts = _wakes['counts']
        counts[path] = counts.get(path, 0) + int(climbs or 0)
        counts['events:' + path] = counts.get('events:' + path, 0) + 1
        if now - _wakes['since'] >= WAKE_COUNT_SECONDS:
            import os
            from .db import audit
            details = {'seconds': round(now - _wakes['since']), 'counts': dict(sorted(counts.items())),
                       'process': os.environ.get('HOSTNAME') or str(os.getpid())}
            _wakes.update(since=now, counts={})
            # Its own savepoint: a database error in this insert must not abort the caller's transaction (the wake and all
            # that follows it), which catching the Python exception alone would not prevent (sidecar-e7).
            with db.transaction():
                audit(db, None, WAKE_COUNT_ACTION, None, details)
    except Exception:
        import logging
        logging.getLogger(__name__).exception('wake count failed')


def changed(db, version_id, *, unit_id=None, subjects=None, asset_id=None, climb_id=None):
    """Events identify their dependency; a source tick is not invalidation."""
    data = {}
    path = 'subjects' if subjects else 'asset' if asset_id else 'climb' if climb_id else 'other'
    if unit_id:
        unit = db.execute('SELECT input,receipt,kind FROM units WHERE id=%s', (unit_id,)).fetchone()
        data = unit['input'] if unit else {}
        if unit and no_evidence_supersede(unit['receipt']):
            count_wake(db, 'supersede_skipped', 0)
            return
        path = 'unit:' + str((unit or {}).get('kind') or 'unknown')
        if unit and not db.execute('''INSERT INTO climb_work_events(version_id,event_key) VALUES(%s,%s)
            ON CONFLICT DO NOTHING RETURNING event_key''',
            (version_id,str(unit_id)+':'+wire_digest(unit['receipt']))).fetchone():
            return
    related = set(str(s) for s in (subjects or [])) | set(data.get('subjectIds') or [])
    root = data.get('rootId') or data.get('interpretationId')
    climb = climb_id or (data.get('climb') or {}).get('id') or (data.get('climbContext') or {}).get('climbId')
    asset = str(asset_id) if asset_id else data.get('assetId')
    from .recovery_intents import event as continuation_event
    continuation_event(db,version_id,unit_id=unit_id,root=root,subjects=related,asset=asset)
    if not (related or root or climb or asset or unit_id):
        return
    # A superseded or withdrawn climb is never judged again by a dependency event: the 02:34 outline follow-up on
    # 2026-11-22 woke 441 superseded Cabo climbs among its 2,416 (an imported climb is still judged: a change can
    # re-deliver it).
    woken = db.execute(f'''UPDATE climb_work w SET generation=generation+1,updated_at=now()
        WHERE (w.version_id=%s OR %s::text IS NOT NULL AND EXISTS(SELECT 1 FROM versions v WHERE v.id=w.version_id AND v.current))
        AND w.state NOT IN ('superseded','withdrawn')
        AND (w.subject_id::text=ANY(%s::text[]) OR w.climb_id=%s OR EXISTS(
            SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
            WHERE d.work_id=w.id AND d.generation={requirements.current_generation_sql()}
            AND (%s::uuid=ANY(r.work_ids) OR CASE WHEN left(r.kind,9)='omission:' THEN false ELSE
                 r.input->>'subjectId'=ANY(%s::text[]) OR r.input->>'rootId'=%s OR r.input->>'assetId'=%s END)))''',
        (version_id, asset, sorted(related), climb, unit_id, sorted(related), root, asset))
    count_wake(db, path, getattr(woken, 'rowcount', 0))


def book_region_parent(db, version_id):
    """The subject of the source's governing book region (climb_preparation.book_region_subject), or None."""
    from .climb_preparation import book_region_subject
    version = db.execute('SELECT id,source_id FROM versions WHERE id=%s', (version_id,)).fetchone()
    return book_region_subject(db, version) if version else None


def context(db, version_id, subject_id, structure=None, chain_parents=None, reader=None):
    """Retrieve asserted ancestors, including competing/unpublished parents.

    This is retrieval, not parent selection: the producer must still settle the
    relationships and the assembler rejects unresolved competing branches.
    With a verified guide outline, container readings are replaced by their
    outline places and the outline's own ancestry is followed instead; readings
    the outline rejected are not retrieved. ``chain_parents`` receives each
    retrieved subject's asserted parents for the outline's parent overrides.
    ``reader`` replaces the approved rows, so an import proposal follows the
    parents its open readings assert (climb_proposals.review_rows).
    """
    from .climb_assembly import approved_rows
    reader = reader or approved_rows
    seen = set()
    pending = {str(subject_id)}
    collected = {}
    legacy = (structure or {}).get('legacy', {})
    rocks = (structure or {}).get('legacyRocks', {})
    # At the REGION level the book reading governs (sidecar-e7's ruling, 2026-11-21): the source's book region stays a
    # parent even where the verified outline left that reading UNRESOLVED (pdurso: "Serra da Estrela is not printed").
    # Dropped, the moved area had no parent: source_parent_unresolved and a generated "Pedra do Urso · region".
    governed = book_region_parent(db, version_id) if structure else None

    def mapped(subject, parents):
        if chain_parents is not None:
            chain_parents.setdefault(subject, set()).update(parents)
        if structure is None:
            return parents
        if subject in rocks:
            return {rocks[subject]}
        result = set()
        for parent in parents:
            if parent in legacy and parent != governed:
                if legacy[parent]:
                    result.add(legacy[parent])
            else:
                result.add(parent)
        return result
    while pending:
        batch = sorted(pending-seen)
        if not batch:
            break
        seen.update(batch)
        if len(seen)>MAX_CONTEXT:
            raise ValueError('climb_context_bound')
        rows = reader(db, version_id, batch)
        for row in rows:
            collected[str(row['revision_id'])] = row
        asserted = {}
        for row in rows:
            fact = row['payload']; value = fact['value']
            if fact['operation']!='upsert' or not isinstance(value, dict):
                continue
            if fact['field']=='subject_relation' and value.get('relation')=='parent':
                parent = value.get('targetSourceSubjectId')
            elif fact['field']=='spatial_observation':
                parent = (value.get('subject') or {}).get('parentSourceSubjectId')
            else:
                parent = None
            if parent:
                asserted.setdefault(fact['sourceSubjectId'], set()).add(parent)
        for row in db.execute('''SELECT b.source_subject_id child,parent.source_subject_id FROM source_entity_bindings b
            JOIN entities e ON e.key=b.entity_key JOIN source_entity_bindings parent ON parent.entity_key=e.parent_key
            WHERE e.version_id=%s AND b.source_subject_id=ANY(%s::uuid[])''', (version_id, batch)):
            asserted.setdefault(str(row['child']), set()).add(str(row['source_subject_id']))
        parents = set()
        for child, values in asserted.items():
            parents |= mapped(child, values)
        pending = parents-seen
    return sorted(seen), sorted(collected.values(), key=lambda r:(r['created_at'],str(r['revision_id'])))


ACCESS_FIELDS = ('served_by_parking', 'approach_route')
# The verified outline alone states its places' names and parents.
OUTLINE_STRUCTURE = ('name', 'source_name', 'subject_relation')


def outline_rows(db, version_id, readings, evidence, access):
    """Reviewed facts of outline-assigned readings, as assembly uses them.

    A reading the outline identified as one of the climb's places contributes
    every reviewed fact except its name and parent; a reading that only states
    access for one of the climb's sectors contributes only that access.
    Completion, its race check and the seal all use this same selection.
    """
    from .climb_assembly import approved_rows
    readings = sorted(set(readings) & (set(evidence) | set(access)))
    rows = []
    for row in approved_rows(db, version_id, readings) if readings else []:
        fact = row['payload']
        if fact['sourceSubjectId'] in evidence:
            if fact['field'] in OUTLINE_STRUCTURE:
                continue
        elif fact['field'] not in ACCESS_FIELDS:
            continue
        rows.append(row)
    return rows


def outline_evidence(db, version_id, structure, subjects):
    """Evidence the verified outline assigns to the places of one climb.

    Every earlier reading the outline identified as one of these places
    contributes its reviewed evidence to that place, so every climb of a place
    delivers the same place evidence. Access stated about a rock belongs to the
    outline sector holding that rock. Returns the extra rows, reading -> place
    and reading -> sector maps for the assembler.
    """
    if not structure:
        return [], {}, {}
    nodes, legacy, rocks = structure['nodes'], structure['legacy'], structure.get('legacyRocks', {})
    reached = {s for s in subjects if s in nodes}
    evidence = {reading: place for reading, place in legacy.items() if place in reached}
    sectors = {s for s in reached if nodes[s]['kind'] == 'SECTOR'}
    access = {}
    for reading, place in legacy.items():
        node = nodes.get(place) if place else None
        if place in sectors:
            access[reading] = place
        elif node and node['kind'] in ('CLIFF', 'BOULDER') and node['parentSubjectId'] in sectors:
            access[reading] = node['parentSubjectId']
    for rock, sector in rocks.items():
        if sector in sectors:
            access[rock] = sector
    extra = (set(evidence) | set(access)) - set(subjects)
    return outline_rows(db, version_id, extra, evidence, access), evidence, access


def media(db, version, subjects, structure=None, *, plan=False, evidence=()):
    """One climb's media, including original guide maps of its outline places.

    Completion, its race check and the seal all use this same computation. The
    outline states its places' guide maps: an outline-assigned reading's earlier
    map assignments are not repeated.
    """
    from . import climb_assets as assets
    result, pending = assets.photos(db, version['id'], subjects=subjects)
    if evidence:
        result = [m for m in result if not (m['subjectId'] in evidence and m['media']['kind'] == 'SOURCE_MAP')]
    if structure:
        from .guide_outline import map_media
        maps, waiting = map_media(db, version, structure, subjects, plan=plan)
        assigned = set(structure['nodes']).intersection(subjects)
        result = [m for m in result if not (m['media']['kind']=='SOURCE_MAP' and m['subjectId'] in assigned)]
        result = [*result, *maps]; pending = sorted(set(pending) | set(waiting))
    return result, pending


def inventory_decision(db, version, structure, climb, chain, candidate, *, settled):
    """What the verified sector inventory decides for one climb reading.

    None when the source has no inventory or it does not decide; a blocker code for a
    reading the inventory found is not a climb of its own (a duplicate, a non-climb, one
    outside the sector or one whose reviewed facts disagree with the guide); otherwise the
    inventory proof for a matching reading, which then needs no native re-review. A climb
    already settled natively keeps that settlement and neither waits for nor is held by
    its sector's inventory; a held reading still settles natively later."""
    if not structure or settled:
        return None
    from . import climb_inventory
    if not climb_inventory.enabled(db, version['id']):
        return None
    sector = climb_inventory.climb_sector(structure, chain.get(climb, ()))
    if not sector:
        return None
    adopted = climb_inventory.ensure(db, version, structure, sector, candidate)
    decided = climb_inventory.decision(adopted, climb) if adopted else None
    if decided in climb_inventory.REASSESSED:
        # A held matched reading is judged again on what it says now (sidecar-e7, 2026-11-19).
        decided = climb_inventory.reassess(db, version, structure, climb_inventory.adopted(db, version['id'], sector),
                                           climb, candidate) or decided
    if decided is None or isinstance(decided, str):
        return decided
    return {'sector': sector, 'verificationId': decided[1]}


def rock_placement(db, version, structure, climb, chain, candidate):
    """The verified sector inventory's rock for a climb whose own reading places it on none."""
    if not structure:
        return None
    from . import climb_inventory
    return climb_inventory.placement(db, version, structure, climb, chain, candidate)


def outline_structure(db, version):
    """The verified outline used by assembly, when the source opted in."""
    from . import guide_outline
    if not guide_outline.enabled(db, version['id']):
        return None
    row = guide_outline.adopted(db, version['id'])
    return row['structure'] if row else None


def maintain(db):
    settings = db.execute('SELECT paused FROM settings WHERE id=1').fetchone()
    if not settings or settings['paused']:
        return
    from .recovery_intents import maintain as continue_recovery, requirements as reconcile_requirements
    guarded(db, 'recovery_continuations', continue_recovery)
    guarded(db, 'requirement_continuations', reconcile_requirements)
    from .climb_discovery import maintain as discover_entries
    discover_entries(db)
    resume_details(db)
    from .climb_proposals import expire_prepared
    expire_prepared(db)
    # A release's change to delivered content reaches live climbs by itself, a few versions per tick (climb_refresh).
    from .climb_refresh import maintain as refresh_content, rejudge_revoked_holds
    guarded(db, 'climb_refresh', refresh_content)
    guarded(db, 'revoked_review_holds', rejudge_revoked_holds, timeout_seconds=2)
    # Projections that split one entity across two subjects are projected again, a few roots a minute (source_identity).
    from .source_identity import maintain as rekey_identities
    guarded(db, 'source_identity', rekey_identities)
    # Approach-classification units rules 6 left behind are closed as obsolete, once (climb_preparation).
    from .climb_preparation import maintain_obsolete_access, maintain_stale_questions
    guarded(db, 'obsolete_access', maintain_obsolete_access)
    guarded(db, 'stale_questions', maintain_stale_questions)
    # Review loops whose next round is still queued are ended now, so their climbs say why (interpretation_budget).
    from .interpretation_budget import maintain_review_loops
    guarded(db, 'review_loops', maintain_review_loops)
    # Queued direct and extract units take their live tier, aged, so none waits behind work that releases fewer climbs.
    from .inference_lanes import retier_queued, clear_stale_wait_codes
    guarded(db, 'inference_retier', retier_queued)
    # Wait codes whose pause or busy account has passed say so no longer (inference_lanes.clear_stale_wait_codes).
    guarded(db, 'stale_wait_codes', clear_stale_wait_codes)
    # Climbs of a held outline judged before it was held say so (guide_outline.held).
    from .guide_outline import maintain_held as maintain_held_outlines
    guarded(db, 'outline_held', maintain_held_outlines)
    # Sector readings settled before a question was asked of their words get it now, verified, never re-read.
    from .sector_access import maintain_late_questions
    guarded(db, 'late_access_questions', maintain_late_questions)
    # Climbs held on a drawn topo, no longer owed (climb_assets.photos), are judged again once.
    from .climb_assets import maintain_drawn_wake, maintain_original_topos
    guarded(db, 'drawn_topos', maintain_drawn_wake)
    # Photographs held for ink removal go out on the original, a window at a time.
    guarded(db, 'original_topos', maintain_original_topos)
    # Delivered climbs whose shared context the owner holds an older reading of: one per context, paced (context_refresh).
    from .context_refresh import maintain as refresh_contexts
    guarded(db, 'context_refresh', refresh_contexts)
    # Catalogue bolt cells once read as protection are filed again where they belong, a few roots a pass.
    from .interpretation_publish import maintain_catalogue_cells
    guarded(db, 'catalogue_cells', maintain_catalogue_cells)
    # Bolt-condition and rebolted cells read as protection, gear or hazard are held from climbs (bolt_cells).
    from .bolt_cells import maintain as hold_bolt_cells
    guarded(db, 'bolt_cells', hold_bolt_cells)
    # A delivered climb still carrying a held value is re-delivered without it, whatever else it waits for (climb_retraction).
    from .climb_retraction import maintain as retract_held_values
    # Its candidate read is the heaviest climb maintenance read on a restart wave: 120 s, not the connection's 30 s.
    guarded(db, 'retraction', retract_held_values, timeout_seconds=RETRACTION_TIMEOUT_SECONDS)
    # An unanswered topo verification reopens once when another provider is available (topo_unanswered).
    from .topo_unanswered import maintain as reopen_unanswered_topos
    guarded(db, 'topo_unanswered', reopen_unanswered_topos)
    # An omission recovery that yielded to a busy root is tried again once that root is idle (yielded_recovery).
    from . import omission_reassessment
    guarded(db, 'reading_backfill', omission_reassessment.backfill, timeout_seconds=5)
    from .yielded_recovery import maintain as retry_yielded_recoveries
    guarded(db, 'yielded_recovery', retry_yielded_recoveries)
    # An omission recovery with nothing live behind it ends visibly, and is released or planned again (recovery_stalls).
    from .recovery_stalls import maintain as mark_recovery_stalls
    guarded(db, 'recovery_stalls', mark_recovery_stalls)
    # A deploy that changes how climbs are judged asks its guard-held climbs again, once and paced (deploy_rejudge).
    from .deploy_rejudge import maintain as rejudge_after_deploy
    guarded(db, 'deploy_rejudge', rejudge_after_deploy)
    # One outstanding invocation per climb. Dependency events coalesce in its
    # generation until that invocation starts; they must not fill the serialized
    # queue with repeated assemblies of the same current evidence.
    from .db import LIVE_WORKFLOWS
    eligible = '''WITH active AS MATERIALIZED (
        SELECT DISTINCT split_part(workflow_uuid,':',2) work_id FROM '''+LIVE_WORKFLOWS+''' live
        WHERE name='complete_climb' AND workflow_uuid LIKE 'complete-climb:%%')
        SELECT w.id,w.generation FROM climb_work w JOIN versions v ON v.id=w.version_id
        JOIN sources s ON s.id=w.source_id WHERE v.current AND s.retired_at IS NULL AND s.climb_workflow=%s
        AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
        AND w.generation>w.queued_generation AND w.state NOT IN ('running','superseded')
        AND NOT {dead} AND NOT '''+HELD_SOURCE+'''
        AND NOT EXISTS(SELECT 1 FROM active a WHERE a.work_id=w.id::text)
        AND (w.retry_at IS NULL OR w.retry_at<=now()) {aged}
        ORDER BY {order} LIMIT %s FOR UPDATE OF w SKIP LOCKED'''
    ranked = '''CASE WHEN w.assembly_id IS {preference} NULL THEN 0 ELSE 1 END,
            jsonb_array_length(w.blocker),w.last_progress_at,w.id'''
    # Reserve one admission for a climb whose requirements have never been
    # discovered. Keep the other three for finishing known work. Neither lane
    # can monopolize admission while shared evidence keeps changing.
    # The lanes rank by blocker count, so a woken climb with a blocker lost every turn to new
    # climbs with none: 15 Cabo climbs held as climb_inventory_mismatch stayed unticketed for 2 h
    # behind a 1,800-climb first-time wave (2026-11-19). The eligible climb judged longest ago (LAST_JUDGED) also
    # gets one admission per pass.
    def admit(order, condition, limit, params=(), priority=None):
        rows = db.execute(eligible.format(order=order, aged=condition, dead=DEAD_READING),
                          (POLICY, *params, limit)).fetchall()
        for row in rows:
            key = f"complete-climb:{row['id']}:{row['generation']}"
            enqueue(db, 'complete_climb', key, [str(row['id']), row['generation']], queue='climbs', priority=priority)
            db.execute('UPDATE climb_work SET queued_generation=%s,retry_at=NULL WHERE id=%s', (row['generation'], row['id']))
        return len(rows)

    # A technical wait replaces the climb's last evidence blockers. Once its
    # receipts settle, it can miss both admission by blocker count and the
    # evidence priority that applies only to an already-issued ticket.
    retried = admit('w.retry_at,w.id', EVIDENCED_RETRY, 1,
                    (AGED_ADMISSION_SECONDS, Jsonb([SOURCE_BUSY]), Jsonb([OWNER_UNAVAILABLE]), PREEMPT_PRIORITY,
                     list(WORK_BLOCKERS) + ['awaiting_unverified_marking']), priority=PREEMPT_PRIORITY)
    admit(ranked.format(preference=''), '', 1)
    admit(ranked.format(preference='NOT'), '', 3 - retried)
    admit(LAST_JUDGED+',w.id', "AND "+LAST_JUDGED+"<now()-interval '%d seconds'" % AGED_ADMISSION_SECONDS, 1)
    prioritize_pending(db)
    guarded(db, 'verified_omission_reassessment', omission_reassessment.reassess, timeout_seconds=3)


# A step that fails FAILING_AFTER passes in a row says so once (an error log and an audit b9 can alert on): the
# retraction candidates timed out at 17:54 and 21:04 on 2026-11-21, both restart waves, and nothing counted it.
FAILING_AFTER = 3
RETRACTION_TIMEOUT_SECONDS = 120
FAILING = 'rocksuite.climb_maintenance_step_failing'
_failures = {}


def guarded(db, name, step, timeout_seconds=None):
    """One maintenance step in its own savepoint. Its failure is logged and rolled back alone: never the admission that
    follows in the same completion pass, which runs in one transaction. ``timeout_seconds`` gives this step its own
    statement timeout (the connection's is 30 s), restored for the rest of the pass."""
    import logging
    prior = None
    try:
        with db.transaction():
            if timeout_seconds:
                row = db.execute("SELECT current_setting('statement_timeout') AS t").fetchone()
                prior = row['t'] if row else None
                db.execute("SELECT set_config('statement_timeout',%s,true)", ('%ds' % int(timeout_seconds),))
            step(db)
        _failures.pop(name, None)
    except Exception:  # noqa: BLE001 - a failing step must not take climb admission with it
        count = _failures[name] = _failures.get(name, 0) + 1
        logging.getLogger(__name__).warning('climb maintenance step %s failed (%d in a row)', name, count, exc_info=True)
        if count == FAILING_AFTER:
            logging.getLogger(__name__).error('climb maintenance step %s failed %d passes in a row', name, count)
            try:
                from .db import audit
                with db.transaction():
                    audit(db, None, FAILING, None, {'step': name, 'consecutiveFailures': count})
            except Exception:  # noqa: BLE001 - the alert must not take the pass with it either
                logging.getLogger(__name__).warning('could not record %s for %s', FAILING, name)
    finally:
        if prior is not None:
            try:
                db.execute("SELECT set_config('statement_timeout',%s,true)", (prior,))
            except Exception:  # noqa: BLE001
                pass


# A reading with no current fact at all, waiting for a definition it can never get
# (618 of Cabo's 789 such climbs, 2026-11-19), is not re-completed until a fact of
# it is current again; its generation keeps counting, so it is then due at once.
# Facts are found by subject alone (a handful each): compared through its index, the
# version also ANDed a bitmap of every fact of the version, ~1 s per check on Cabo.
# Keep both existence checks correlated to their indexed keys. Flattening the
# joins lets PostgreSQL build a whole-table facts hash for each admission lane.
DEAD_READING = """(w.state='waiting' AND w.blocker='["source_definition_pending"]'::jsonb AND NOT EXISTS(
    SELECT 1 FROM source_entity_bindings rb WHERE rb.source_subject_id=w.subject_id
    AND EXISTS (SELECT 1 FROM facts rf WHERE rf.subject_key=rb.entity_key
        AND NOT rf.superseded AND NOT rf.removed AND rf.version_id=w.version_id OFFSET 0) OFFSET 0))"""
# A source an operator holds (source_rebuild) completes no climb until its release, which requests every current
# version again. Ticketed anyway, each woken climb ran once per change while held only to return at the hold: Cabo da
# Roca, read on while held on 2026-11-20, took 363 completions in an hour at ~9 s each, ~60% of the serial lane.
HELD_SOURCE = """EXISTS(SELECT 1 FROM climb_source_rebuilds hold WHERE hold.source_id=w.source_id AND hold.released_at IS NULL)"""
# A woken climb not judged for this long is also admitted, one per pass, whatever its blockers.
AGED_ADMISSION_SECONDS = 1800
# When a climb was last judged (its latest completion audit; never judged: when it was found). Not updated_at: every
# wake sets it, so a climb woken on each pass never looked untouched and never got the aged turn (Cabo da Roca,
# 2026-11-21: 417 woken climbs, ~18 wakes each since their last judgement, 0 admitted while fewer-blocker climbs took
# every turn). One indexed lookup per eligible climb (audit_resource_action_time): 106 ms for 1,789 on live, cold.
LAST_JUDGED = """coalesce((SELECT max(judged.created_at) FROM audit judged WHERE judged.resource_id=w.id
    AND judged.action='rocksuite.climb_work.completed'),w.created_at)"""
# A retained completion ticket older than this also joins the next batch (AGED_SLOTS per batch).
AGED_SECONDS = 7200
# One completion runs at a time (the climbs queue is serial, ~3-5 s each); a batch is admitted per maintenance pass and
# refilled only once its members have started. At 3 known + 1 discovery + 2 aged, a pass's batch ran out in ~30 s while
# passes came every 45 s (p50; 92 s p90; 2-3 min after a deploy), so the executor idled: 8 completions a minute against
# ~12, and 1,474 tickets waited 3.8 h on average (2026-11-20). The same ratios, larger, outlast a pass.
KNOWN_SLOTS = 9
DISCOVERY_SLOTS = 3
AGED_SLOTS = 4
# Receipt-complete climbs preempt a priority-1 batch. DBOS default priority is 0,
# which this pass normalizes to 100, so preemption is not 0.
PREEMPT_PRIORITY = -1
# The owner's graph check refused a finished climb just before delivery. It follows owner
# state Rockingest does not observe, so it retries with backoff like an assembler failure:
# as a plain blocker, 128 Cabo climbs whose own work was done waited from 11-18 17:49 on.
OWNER_REFUSALS = frozenset(('climb_assembly_failed',))
# Blockers a change to a climb's sector or source can clear without the climb's own work:
# a woken climb held only by these is re-judged before one that waits on its own unfinished
# work and would come back blocked (2026-11-19: 127 Cabo climbs waited on sector access
# 80 min after their sector's access facts landed, behind 1,890 tickets). Order only.
# A climb that lost the bounded fresh-check race (inputs_changed_during_completion) had
# finished its work and most likely completes when re-judged, so it goes here too, not
# with owed work: one such Cabo climb waited 2 h for aging behind 2,511 tickets
# (sidecar-f2, 2026-11-19).
# approach_classification_pending is retired by rules 6 (train 4, 2026-11-20): the owner rates approaches and
# preparation no longer raises it, so a climb still showing it clears when re-judged (36 held only by it).
CONTEXT_BLOCKERS = ('sector_access_incomplete%', 'original_links_pending%', 'inputs_changed_during_completion',
                    'approach_classification_pending:%')
# A woken climb held only by its own owed work (WORK_BLOCKERS) mostly comes back blocked
# when re-judged, so it goes after context-clearable and first-time climbs. Once its
# requirements settle it is a fast-lane ticket (ranked first, above all of this), and
# aging still lifts every old ticket (sidecar-e7, 2026-11-19). Order only.
# Blockers that only name owed, requirement-backed work (LIKE patterns).
# guide_outline_pending names the guide's shared outline requirement (guide_outline.ensure attaches it). Outside both
# classes, a climb held only by it never reached the fast lane once that outline was verified, and waited for aging:
# 1,171 such climbs, ticketed since 09:04, behind 1,879 tickets with their outlines verified at 08:26-13:15 (2026-11-20).
WORK_BLOCKERS = ('pending_work:%', 'unfinished_media:%', 'unfinished_subject:%',
                 'approach_routing_pending:%', 'container_map_assessment_pending:%',
                 'required_processing_pending', 'climb_requirements_pending', 'guide_outline_pending')

# One existing known-work seat may retry an overdue, interrupted assembly.
# Check the last actual judgement and the latest attached generation. A settled
# subset from an interrupted run is a reason to assemble again; the assembler
# still checks every requirement, source hold and review before delivery.
EVIDENCED_RETRY = f"""AND w.assembly_id IS NOT NULL AND w.retry_at<=now()-make_interval(secs=>%s)
    AND ((w.state='pending' AND w.blocker IN (%s,%s))
        OR (w.state='failed' AND w.blocker='["QueryCanceled"]'::jsonb))
    AND NOT EXISTS(SELECT 1 FROM dbos.workflow_status q WHERE q.queue_name='climbs' AND q.name='complete_climb'
        AND q.status='ENQUEUED' AND q.priority=%s)
    AND EXISTS(SELECT 1 FROM (
        SELECT j.details->'errors' errors,coalesce((j.details->>'receiptCheckStartedAt')::timestamptz,j.created_at) checked_at
        FROM audit j WHERE j.resource_id=w.id AND j.action='rocksuite.climb_work.completed'
        ORDER BY j.created_at DESC,j.id DESC LIMIT 1) judged
        WHERE jsonb_typeof(judged.errors)='array' AND NOT EXISTS(
            SELECT 1 FROM jsonb_array_elements_text(judged.errors) e(code) WHERE NOT (e.code LIKE ANY(%s)))
        AND (SELECT bool_and(r.state IN ('verified','absent') AND r.receipt IS NOT NULL)
                    AND max(r.updated_at)>judged.checked_at
            FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
            WHERE d.work_id=w.id AND d.generation={requirements.current_generation_sql()} AND d.blocking))"""
# A non-empty blocker identical to the last judgement does not get another fast-lane seat.
# Those tickets otherwise refill priority 1 and hold the one completion worker.
UNCHANGED_BLOCKER = """(jsonb_array_length(w.blocker)>0 AND w.blocker IS NOT DISTINCT FROM (
    SELECT judged.details->'errors' FROM audit judged
    WHERE judged.resource_id=w.id AND judged.action='rocksuite.climb_work.completed'
    ORDER BY judged.created_at DESC LIMIT 1))"""

# A shared reading can have a receipt that says a drawn line exists, while recovery
# still owes that line. Give the same judgement precedence again only after evidence
# on a current blocking requirement changed. Older judgements get one pass to link
# recoveries from retained receipts. Ordinary and aged queue admission still apply.
FRESH_COMPLETION_EVIDENCE = f"""NOT EXISTS (
    SELECT 1 FROM (SELECT a.details->'errors' errors,
        (a.details->>'receiptCheckStartedAt')::timestamptz checked_at FROM audit a
        WHERE a.resource_id=w.id AND a.action='rocksuite.climb_work.completed'
        ORDER BY a.created_at DESC LIMIT 1) judged
    WHERE judged.errors=w.blocker AND judged.checked_at IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
        WHERE d.work_id=w.id AND d.generation={requirements.current_generation_sql()} AND d.blocking
        AND (r.updated_at>judged.checked_at OR EXISTS (
            SELECT 1 FROM unnest(r.work_ids) AS work(id) JOIN units u ON u.id=work.id
            WHERE u.receipt IS NOT NULL AND u.completed_at>judged.checked_at)
        OR (r.kind='native' AND EXISTS (SELECT 1 FROM interpretation_units root
            WHERE root.id=CASE WHEN r.input->>'rootId' ~ '^[0-9a-f-]{{36}}$' THEN (r.input->>'rootId')::uuid END
            AND root.version_id=r.version_id AND root.completed_at>judged.checked_at)))))"""

# A location review may finish while another turn still owns its page. Its own receipt
# then predates the climb's last judgement, although the page only became quiet afterwards.
# Revisit the current binding once the same revision closes. Assembly verifies the rock,
# source pages and inherited point through location_follow_through.settle.
FRESH_LOCATION_CLOSURE = f"""EXISTS (
    SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
    CROSS JOIN LATERAL unnest(r.work_ids) linked(id)
    JOIN units review ON review.id=linked.id AND review.version_id=r.version_id
    CROSS JOIN LATERAL (VALUES (coalesce(review.input->>'rootId',review.input->>'interpretationId'))) src(id)
    JOIN interpretation_units root ON root.id=CASE WHEN src.id ~ '^[0-9a-f]{{8}}(-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}}$'
        THEN src.id::uuid END AND root.version_id=w.version_id
    WHERE d.work_id=w.id AND d.generation={requirements.current_generation_sql()} AND d.blocking
    AND r.version_id=w.version_id AND r.resource_key=w.climb_id AND r.kind='omission:location'
    AND r.state='pending' AND r.receipt IS NULL AND review.kind='review_interpretation'
    AND review.error_code IS NULL AND review.receipt IS NOT NULL AND review.completed_at IS NOT NULL
    AND root.state='complete' AND root.revision_id::text=review.input->>'revisionId'
    AND root.completed_at>(SELECT coalesce((j.details->>'receiptCheckStartedAt')::timestamptz,j.created_at)
        FROM audit j WHERE j.resource_id=w.id AND j.action='rocksuite.climb_work.completed'
        ORDER BY j.created_at DESC,j.id DESC LIMIT 1)
    AND NOT EXISTS (SELECT 1 FROM units busy WHERE busy.receipt IS NULL
        AND (busy.input->>'rootId'=src.id OR busy.input->>'interpretationId'=src.id)))"""


def held_root_sql(requirement='r'):
    """SQL: a native requirement whose source reading is held (completion_policy.hold_root).

    The root is complete and gets no more automatic work: its climbs need only a cheap judgement that relabels them
    source_review_held:<root>. Woken by the hold, they waited behind the retained backlog (generation 112 against
    98 completed, 2026-11-20), so none showed as held. For admission order only: assembly judges the hold itself."""
    from .interpretation_budget import HELD_PREFIX
    return f"""({requirement}.kind='native' AND EXISTS(SELECT 1 FROM interpretation_units held_root
        WHERE held_root.id=CASE WHEN {requirement}.input->>'rootId' ~ '^[0-9a-f-]{{36}}$'
            THEN ({requirement}.input->>'rootId')::uuid END
        AND held_root.version_id={requirement}.version_id AND held_root.state='complete'
        AND left(held_root.settled_reason,{len(HELD_PREFIX)})='{HELD_PREFIX}'))"""


def prioritize_pending(db):
    """Keep a small, fair completion batch ahead of the retained FIFO backlog.

    Dependency events already coalesce, but enqueue order cannot reflect a
    later verified photo or source correction. Use DBOS's native priority on
    unclaimed tickets only. Known climbs and undiscovered climbs
    share each batch in that ratio (KNOWN_SLOTS / DISCOVERY_SLOTS, plus AGED_SLOTS of the oldest); do not refill it
    until its queued members have started.
    Inputs, generations, delays, running work and proof gates stay unchanged.
    """
    from .climb_execution import QUEUE
    # Each ticket finds its climb by primary key. Joined on the text of w.id, every
    # ticket re-scanned its source's whole climb_work (the queue's statistics say one
    # ticket; ~1,100 waited): the ranked batch then took over 90 s on Cabo (2026-11-19).
    scope = '''FROM dbos.workflow_status q JOIN climb_work w
        ON w.id=CASE WHEN q.workflow_uuid ~ '^complete-climb:[0-9a-f-]{36}:'
            THEN split_part(q.workflow_uuid,':',2)::uuid END
        JOIN versions v ON v.id=w.version_id JOIN sources s ON s.id=w.source_id
        WHERE q.queue_name=%s AND q.name='complete_climb' AND q.status='ENQUEUED'
        AND q.workflow_uuid LIKE 'complete-climb:%%' AND v.current AND s.retired_at IS NULL
        AND s.climb_workflow=%s
        AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
        AND NOT '''+HELD_SOURCE
    # Normalize retained default-priority tickets once. A repeated idle tick
    # writes nothing, and an admitted batch keeps its priority until consumed.
    db.execute('''UPDATE dbos.workflow_status q SET priority=100 WHERE q.workflow_uuid IN (
        SELECT q.workflow_uuid '''+scope+''') AND q.status='ENQUEUED'
        AND (q.priority IS NULL OR q.priority NOT IN (%s,1,100))''', (QUEUE, POLICY, PREEMPT_PRIORITY))
    # A priority-1 batch used to return here, before a climb whose requirements are now
    # answered could be seen. Those climbs waited out the blocked batch (p50 280s).
    lane_seated=db.execute('SELECT 1 '+scope+' AND q.priority=1 LIMIT 1', (QUEUE, POLICY)).fetchone()
    # A retained queue ticket predates new native media proof. Its old assembly
    # blocker stays pending until this invocation runs, so FIFO age alone can
    # leave a now-finishable climb behind dozens of unchanged blocked climbs.
    # This is only an admission hint; assembly still binds exact photo/line proof.
    fresh_media=db.execute(f'''WITH waiting AS MATERIALIZED (
        SELECT q.workflow_uuid,q.created_at,w.version_id,
            ARRAY(SELECT r.input->>'assetId' FROM climb_dependencies d
                JOIN climb_requirements r ON r.id=d.requirement_id
                WHERE d.work_id=w.id AND d.generation={requirements.current_generation_sql()}
                  AND d.blocking AND r.kind='photo-preparation'
                  AND NOT(r.state IN ('verified','absent') AND r.receipt IS NOT NULL)
                  AND r.input ? 'assetId') assets
        '''+scope+''' AND q.workflow_uuid='complete-climb:'||w.id||':'||w.queued_generation
        AND w.assembly_id IS NOT NULL AND w.state NOT IN ('running','superseded')
        AND (w.retry_at IS NULL OR w.retry_at<=now())),
        accepted AS MATERIALIZED (
            SELECT u.version_id,u.input->>'assetId' asset_id,u.completed_at
            FROM units u JOIN climb_media_assets a ON a.asset_id::text=u.input->>'assetId'
            WHERE u.version_id IN (SELECT version_id FROM waiting) AND u.kind='climb_topo_verify'
              AND u.completed_at>to_timestamp((SELECT min(created_at) FROM waiting)/1000.0)
              AND u.receipt->>'outcome' IN ('CLEANED','ALREADY_CLEAN')
              AND u.receipt->>'outcome'=u.receipt#>>'{preparation,outcome}'
              AND u.receipt#>>'{preparation,originalSha256}'=a.sha256)
        SELECT DISTINCT w.workflow_uuid FROM waiting w JOIN accepted a ON a.version_id=w.version_id
            AND a.asset_id=ANY(w.assets) AND a.completed_at>to_timestamp(w.created_at/1000.0)''',
        (QUEUE,POLICY)).fetchall()
    fresh_ids=[r['workflow_uuid'] for r in fresh_media]
    # A climb that last waited only on owed work, all of whose requirements are
    # now satisfied (or name a source reading that is held: no more work comes for it,
    # the climb only needs judging again to say source_review_held), may now be complete. Behind the retained FIFO backlog (600
    # tickets, ~6 h on 2026-11-19) nothing noticed that for hours. Admission
    # hint only: assembly still checks every proof and error itself.
    unblocked=db.execute(f'''SELECT q.workflow_uuid '''+scope+f''' AND q.workflow_uuid='complete-climb:'||w.id||':'||w.queued_generation
        AND w.state NOT IN ('running','superseded') AND (w.retry_at IS NULL OR w.retry_at<=now())
        AND EXISTS(SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
            WHERE d.work_id=w.id AND d.generation={requirements.current_generation_sql()} AND d.blocking)
        AND NOT EXISTS(SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
            WHERE d.work_id=w.id AND d.generation={requirements.current_generation_sql()} AND d.blocking
            AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL) AND NOT {held_root_sql('r')})
        AND jsonb_array_length(w.blocker)>0 AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) e(code)
            WHERE NOT (e.code LIKE ANY(%s)))
        AND {FRESH_COMPLETION_EVIDENCE}
        LIMIT 64''',(QUEUE,POLICY,list(WORK_BLOCKERS))).fetchall()
    fresh_ids+=[r['workflow_uuid'] for r in unblocked if r['workflow_uuid'] not in fresh_ids]
    # A climb whose owed work is all ANSWERED (every unit its current blocking requirements list has a receipt) whose
    # requirements only its own next judgement finishes: the closing unit woke it, but its retained ticket kept its place
    # in the priority-100 FIFO (2026-11-22 10:10-10:20: such climbs 245 -> 312 behind ~890 tickets, ~10 h). Same
    # admission hint as above; an unfinished requirement listing no unit (a question not asked yet) does not count.
    answered=db.execute(f'''SELECT q.workflow_uuid '''+scope+f''' AND q.workflow_uuid='complete-climb:'||w.id||':'||w.queued_generation
        AND w.state NOT IN ('running','superseded') AND (w.retry_at IS NULL OR w.retry_at<=now())
        AND EXISTS(SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
            WHERE d.work_id=w.id AND d.generation={requirements.current_generation_sql()} AND d.blocking
            AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL))
        AND NOT EXISTS(SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
            WHERE d.work_id=w.id AND d.generation={requirements.current_generation_sql()} AND d.blocking
            AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL)
            AND (cardinality(r.work_ids)=0 OR EXISTS(SELECT 1 FROM unnest(r.work_ids) x(id) JOIN units u ON u.id=x.id
                WHERE u.receipt IS NULL)))
        AND ((jsonb_array_length(w.blocker)>0 AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) e(code)
            WHERE NOT (e.code LIKE ANY(%s))) AND {FRESH_COMPLETION_EVIDENCE})
            OR (w.queued_generation>w.completed_generation AND w.blocker='["recovery_stalled:location"]'::jsonb
                AND {FRESH_LOCATION_CLOSURE}))
        LIMIT 64''',(QUEUE,POLICY,list(WORK_BLOCKERS))).fetchall()
    fresh_ids+=[r['workflow_uuid'] for r in answered if r['workflow_uuid'] not in fresh_ids]
    # A sector's verified walk is shared context, outside the climb's requirement
    # receipts. Its old parking_connection blocker still matches the last judgement
    # after the new approach lands. Recheck only that sector's current publication
    # once it is newer than the climb's check, including tickets queued before it.
    from .sector_access import RECIPE as sector_access_recipe
    connected = db.execute('''SELECT q.workflow_uuid '''+scope+'''
        AND w.state='blocked' AND w.queued_generation>w.completed_generation
        AND q.workflow_uuid='complete-climb:'||w.id||':'||w.queued_generation
        AND (w.retry_at IS NULL OR w.retry_at<=now())
        AND w.neighbourhood->>'sectorId' IS NOT NULL
        AND w.blocker=jsonb_build_array('sector_access_incomplete:parking_connection:'||(w.neighbourhood->>'sectorId'))
        AND EXISTS (SELECT 1 FROM climb_assemblies a
            CROSS JOIN LATERAL jsonb_array_elements(a.candidate->'records') sector
            CROSS JOIN LATERAL jsonb_array_elements(sector#>'{fields,sources}') origin
            JOIN source_entity_bindings b ON b.source_subject_id=CASE WHEN origin->>'subjectId' ~
                '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' THEN (origin->>'subjectId')::uuid END
            JOIN facts f ON f.subject_key=b.entity_key AND f.field='approach_route'
            JOIN source_fact_revisions rev ON rev.id=f.delivery_revision_id AND rev.fact_id=f.id
            WHERE a.id=w.assembly_id AND a.version_id=w.version_id AND sector->>'id'=w.neighbourhood->>'sectorId'
              AND sector#>>'{fields,kind}'='SECTOR' AND origin->>'sourceId'=w.source_id::text
              AND f.version_id=w.version_id AND f.recipe=%s AND f.ready AND NOT f.uncertain AND NOT f.removed AND NOT f.superseded
              AND jsonb_typeof(f.value#>'{parking,point,0}')='number' AND jsonb_typeof(f.value#>'{parking,point,1}')='number'
              AND rev.created_at>coalesce((SELECT coalesce((j.details->>'receiptCheckStartedAt')::timestamptz,j.created_at)
                  FROM audit j WHERE j.resource_id=w.id AND j.action='rocksuite.climb_work.completed'
                  ORDER BY j.created_at DESC,j.id DESC LIMIT 1),a.created_at)
              AND (SELECT d.decision FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256
                   AND d.evidence_sha256=f.evidence_sha256 ORDER BY d.created_at DESC,d.id DESC LIMIT 1) IN ('approved','corrected'))
        LIMIT 8''', (QUEUE, POLICY, sector_access_recipe)).fetchall()
    ready=[]
    for row in (*unblocked, *answered, *connected):
        if row['workflow_uuid'] not in ready:
            ready.append(row['workflow_uuid'])
    if ready:
        db.execute('''UPDATE dbos.workflow_status SET priority=%s
            WHERE workflow_uuid=ANY(%s) AND status='ENQUEUED' AND priority IS DISTINCT FROM %s''',
            (PREEMPT_PRIORITY, ready, PREEMPT_PRIORITY))
    else:
        from .line_recovery_schedule import reassess
        guarded(db, 'final_line_reassessment', reassess, timeout_seconds=2)
    if lane_seated:
        return
    # A climb held only for a person's review, whose proposal that person approved after
    # its last judgement, may now deliver. The approval wakes it, but its old review
    # blocker ranks it like owed work, behind the retained backlog (1,890 tickets on
    # 2026-11-19), while the reviewer waits for the import. Admission hint only: the gate
    # still requires the records the person reviewed.
    from .climb_proposals import BLOCKER as REVIEW_BLOCKER
    reviewed=db.execute('''SELECT q.workflow_uuid '''+scope+''' AND q.workflow_uuid='complete-climb:'||w.id||':'||w.queued_generation
        AND w.state NOT IN ('running','superseded') AND (w.retry_at IS NULL OR w.retry_at<=now())
        AND jsonb_array_length(w.blocker)>0 AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) e(code)
            WHERE e.code NOT LIKE %s)
        AND EXISTS(SELECT 1 FROM climb_proposals p WHERE p.work_id=w.id AND p.state='approved' AND p.updated_at>w.updated_at)
        LIMIT 64''', (QUEUE, POLICY, REVIEW_BLOCKER + '%')).fetchall()
    fresh_ids+=[r['workflow_uuid'] for r in reviewed if r['workflow_uuid'] not in fresh_ids]
    # A technical failure can leave a ready assembly behind or prevent the
    # first assembly altogether. Its due retry uses that partition's existing
    # slot; an empty blocker list on unseen work is not a reason to postpone
    # recovery until the entire source has been discovered. Backoff, the
    # three-known/one-discovery split and proof checks still apply.
    # A fresh (fast-lane) ticket takes a known slot even if its climb was never assembled: a climb that waited only
    # on its guide's verified outline has no assembly yet, and ranked among first-time climbs it got the
    # DISCOVERY_SLOTS alone (430 such climbs at 3 a pass, ~6 h, their media and access work not even planned,
    # 2026-11-20). First-time climbs keep their own slots.
    selected=db.execute('''WITH candidates AS (
        SELECT q.workflow_uuid,q.created_at,w.id,w.assembly_id,
            (w.assembly_id IS NULL AND NOT q.workflow_uuid=ANY(%s::text[])) discovery,
            row_number() OVER (PARTITION BY w.assembly_id IS NULL AND NOT q.workflow_uuid=ANY(%s::text[]) ORDER BY
                CASE WHEN q.workflow_uuid=ANY(%s::text[]) THEN 0 ELSE 1 END,
                CASE WHEN w.state IN ('imported','ready','queued') OR (w.state='failed' AND (w.assembly_id IS NULL OR EXISTS(
                    SELECT 1 FROM climb_assemblies a WHERE a.id=w.assembly_id AND a.state='ready'))) THEN 0 ELSE 1 END,
                CASE WHEN jsonb_array_length(w.blocker)>0 AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) e(code)
                    WHERE NOT (e.code LIKE ANY(%s))) THEN 0 ELSE 1 END,
                CASE WHEN jsonb_array_length(w.blocker)>0 AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) e(code)
                    WHERE NOT (e.code LIKE ANY(%s))) THEN 1 ELSE 0 END,
                jsonb_array_length(w.blocker),w.last_progress_at,q.created_at,w.id) position
        '''+scope+'''
        AND q.workflow_uuid='complete-climb:'||w.id||':'||w.queued_generation
        AND q.priority=100
        AND w.state NOT IN ('running','superseded') AND NOT '''+DEAD_READING+'''
        AND NOT '''+UNCHANGED_BLOCKER+'''
        AND (w.retry_at IS NULL OR w.retry_at<=now()))
        SELECT q.workflow_uuid FROM candidates c JOIN dbos.workflow_status q USING(workflow_uuid)
        WHERE q.status='ENQUEUED' AND q.queue_name=%s AND q.priority=100
        ORDER BY CASE WHEN c.discovery THEN c.position>%s ELSE c.position>%s END,
            c.position,c.created_at,c.id LIMIT %s FOR UPDATE OF q SKIP LOCKED''',
        (fresh_ids, fresh_ids, fresh_ids, list(CONTEXT_BLOCKERS), list(WORK_BLOCKERS), QUEUE, POLICY, QUEUE,
         DISCOVERY_SLOTS, KNOWN_SLOTS, KNOWN_SLOTS + DISCOVERY_SLOTS)).fetchall()
    # Aging: the ranked batch refills as soon as it starts, so it took every slot
    # and retained tickets waited up to 59 h (2026-11-19) for changes nobody
    # re-read. The oldest tickets past AGED_SECONDS also join every batch.
    aged=db.execute('''SELECT q.workflow_uuid '''+scope+'''
        AND q.workflow_uuid='complete-climb:'||w.id||':'||w.queued_generation
        AND w.state NOT IN ('running','superseded') AND (w.retry_at IS NULL OR w.retry_at<=now())
        AND q.priority=100 AND q.created_at<(extract(epoch FROM now())*1000)::bigint-%s*1000 AND NOT '''+DEAD_READING+'''
        AND NOT (q.workflow_uuid=ANY(%s::text[]))
        ORDER BY q.created_at,q.workflow_uuid LIMIT %s FOR UPDATE OF q SKIP LOCKED''',
        (QUEUE,POLICY,AGED_SECONDS,[r['workflow_uuid'] for r in selected],AGED_SLOTS)).fetchall()
    if selected or aged:
        ids=[r['workflow_uuid'] for r in [*selected,*aged]]
        db.execute("UPDATE dbos.workflow_status SET priority=1 WHERE workflow_uuid=ANY(%s) AND status='ENQUEUED' AND priority=100", (ids,))
        audit(db,None,'rocksuite.climb_completion_batch',None,
            {'workflowIds':ids,'knownSlots':KNOWN_SLOTS,'discoverySlots':DISCOVERY_SLOTS,'agedSlots':len(aged),'acceptedCoverage':False})


def source_requirements(db, job, subjects, rows, settled, pending, obligations, inventory=None):
    inventory = inventory or {}
    result = []
    for subject in subjects:
        evidence = sorted(str(r['revision_id']) for r in rows if r['payload']['sourceSubjectId']==subject)
        # A reading the verified sector inventory settled owes no native re-review.
        inputs = {'subjectId':subject, 'evidenceRevisionIds':evidence,
                  'native':{} if subject in inventory else {root:{target:item['sha256'] for target,item in targets.items()}
                      for root,targets in obligations.get(subject,{}).items()},
                  **({'climbInventory':inventory[subject]} if subject in inventory else {})}
        requirement = requirements.require(db, job['version_id'], 'subject:'+subject, 'source-evidence', inputs)
        if subject in settled and evidence:
            requirements.finish(db, requirement['id'], 'verified', receipt={'evidenceRevisionIds':evidence,
                **({'climbInventory':inventory[subject]} if subject in inventory else {'nativeRequirementsSettled':True})})
        result.append(requirement)
        if subject in inventory:
            continue
        for root, targets in obligations.get(subject, {}).items():
            for target, item in targets.items():
                requirement = requirements.require(db, job['version_id'], 'native:'+root+':'+target, 'native',
                    {'rootId':root,'target':target,'dependencySha256':item['sha256']})
                requirements.native_status(db,requirement,item['verified'],item['proof'])
                result.append(requirement)
        for root, work in pending.get(subject,{}).items():
            if not work['revisionId']:
                result.append(requirements.require(db,job['version_id'],'discovery:'+root,'source-discovery',{'rootId':root}))
    requirements.attach(db, job['id'], job['generation'], result)
    return result


def ensure_native(db, version_id, candidate):
    """Admit missing exact target checks without reopening accepted siblings."""
    import json
    from . import interpretation as native, blobs
    from .climb_context_work import POLICY as CONTEXT, evidence, targets
    from .interpretation_budget import spent_root
    from .interpretation_publish import verification_closure
    if candidate.get('requiredWork'):
        # Native interpretation consistently takes version then root. Do not
        # hold a climb row lock while joining that short planning transaction.
        db.execute("SET LOCAL statement_timeout='150s'")
        requirements.lock_source_version(db, version_id)
    for root, pending in candidate.get('requiredWork',{}).items():
        # Existing work keeps its paid request and budget. Queue arbitration
        # scopes unspent work against these same durable dependency edges.
        row=db.execute('SELECT * FROM interpretation_units WHERE id=%s FOR UPDATE',(root,)).fetchone()
        if not row or not row['revision_id'] or not pending['targets'] or spent_root(row):
            continue
        graph=native.graph_for(db,row); packet=json.loads(blobs.read(row['evidence_blob']))
        from .support_scope import adopt
        if adopt(db,row,graph,packet,packet,targets=pending['targets']):
            from .interpretation_publish import reconcile
            from .climb_assembly import request
            reconcile(db,row,force=True)
            request(db,version_id,climb_id=candidate['id'])
        if db.execute("SELECT 1 FROM units WHERE input->>'rootId'=%s AND receipt IS NULL LIMIT 1",(root,)).fetchone():
            continue
        hashes,checks=native.check_status(db,row,graph,packet)
        verified=verification_closure(graph,packet,lambda target:checks.get(target)=='accepted')
        needed=[t for t in pending['targets'] if t in hashes and (checks.get(t)!='accepted'
            or t.startswith(('entity:','feature:')) and t not in verified)]
        if not needed:continue
        context={'policy':CONTEXT,'climbId':candidate['id'],'rootId':root,
                 'originRevisionId':str(row['revision_id']),'targets':needed}
        context['evidence']=evidence(graph,context)
        scope=targets(graph,packet,context)
        issues=[f for f in native.findings(db,root) if f['target'] in scope or f['target']=='graph']
        if issues:
            native.queue_repair(db,row,packet,graph,climbContext=context,cycle=POLICY)
        else:
            native.next_review(db,row,packet,graph,climbContext=context,cycle=POLICY)


def resume_details(db):
    """Keep source enrichment moving once this root's required checks are done.

    The rollout cohort deliberately limits admission. Outside that gate, a
    saved native plan or remaining grades/descriptions retain their original
    budget and ordinary scheduler priority; they cannot strand at a checkpoint.
    """
    import json
    from . import interpretation as native, blobs
    from .interpretation_budget import spent_root
    from .climb_plan_checkpoint import resume
    rows=db.execute(f'''SELECT i.id,i.version_id FROM interpretation_units i
        JOIN versions v ON v.id=i.version_id JOIN sources s ON s.id=v.source_id
        WHERE v.current AND s.retired_at IS NULL AND s.climb_workflow=%s
        AND s.climb_rollout_subjects IS NULL AND i.state='waiting_requirements'
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'rootId'=i.id::text AND u.receipt IS NULL)
        AND NOT EXISTS(SELECT 1 FROM climb_work_origins o JOIN climb_work w ON w.id=o.work_id
            WHERE o.root_id=i.id AND w.state<>'superseded' AND w.generation>w.completed_generation)
        AND NOT EXISTS(SELECT 1 FROM climb_requirements r JOIN climb_dependencies d ON d.requirement_id=r.id
            JOIN climb_work w ON w.id=d.work_id WHERE r.input->>'rootId'=i.id::text
            AND r.kind='native' AND r.state<>'verified'
            AND d.generation={requirements.current_generation_sql()})
        ORDER BY i.ordinal LIMIT 1''',(POLICY,)).fetchall()
    for item in rows:
        if not db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE SKIP LOCKED',(item['version_id'],)).fetchone():continue
        row=db.execute('SELECT * FROM interpretation_units WHERE id=%s FOR UPDATE',(item['id'],)).fetchone()
        if row['state']!='waiting_requirements' or spent_root(row):continue
        graph=native.graph_for(db,row);packet=json.loads(blobs.read(row['evidence_blob']))
        deps,checks=native.check_status(db,row,graph,packet);issues=native.findings(db,row['id'])
        if deps and not issues and all(checks.get(t)=='accepted' for t in deps):
            native.finish_verified(db,row);continue
        last=db.execute('''SELECT * FROM units WHERE input->>'rootId'=%s AND input ? 'climbContext'
            AND receipt IS NOT NULL ORDER BY ordinal DESC LIMIT 1''',(str(row['id']),)).fetchone()
        if last and resume(db,row,graph,packet,last,checks,issues):continue
        extra={'cycle':'details:'+str(last['id'] if last else row['revision_id'])}
        if issues:native.queue_repair(db,row,packet,graph,**extra)
        else:native.next_review(db,row,packet,graph,**extra)
        audit(db,None,'rocksuite.source_details_resumed',row['id'],{'revisionId':str(row['revision_id']),
            'budgetPreserved':True,'acceptedChecksAuthored':False})


def owner_references(db,job,rows,owner):
    """Watch accepted main problems and pitches without importing them twice.

    The assembler enforces variant/route existence. A route's stated pitches
    may arrive later, so these edges wake consumers but do not hold its import.
    """
    references=set()
    for row in rows:
        fact=row['payload'];value=fact['value']
        if fact['sourceSubjectId']!=str(job['subject_id']) or fact['operation']!='upsert' or not isinstance(value,dict):continue
        if fact['field']=='source_variant_of' and value.get('mainSourceSubjectId'):
            references.add(value['mainSourceSubjectId'])
        if fact['field']=='pitch_sequence':references.update(value.get('pitchSourceSubjectIds') or [])
    # Older sources may express pitch order through child entities instead of
    # a sequence claim. The owner receipt of each pitch still refreshes its route.
    references.update(str(r['source_subject_id']) for r in db.execute('''SELECT b.source_subject_id
        FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        JOIN source_entity_bindings p ON p.entity_key=e.parent_key
        WHERE e.version_id=%s AND e.kind='pitch' AND p.source_subject_id=%s''',
        (job['version_id'],job['subject_id'])))
    aliases=dict(owner['aliases']);records={r['record']['id']:r['record'] for r in owner['records']}
    for subject in sorted(references):
        canonical=aliases.get('climbing_ingest:'+str(job['source_id'])+':'+subject)
        record=records.get(canonical)
        requirement=requirements.require(db,job['version_id'],'owner:'+subject,'owner-record',
            {'subjectId':subject,'canonicalId':canonical,'available':bool(record and record['stage']!='ARCHIVED')})
        requirements.attach(db,job['id'],job['generation'],[requirement],blocking=False)


_PHASES = contextvars.ContextVar('climb_completion_phases', default=None)
# Completions slower than this log where their time went (one line each).
# Phases are logged from 5 s: at 30 s nothing was logged while Cabo's completions took ~10-12 s each (2026-11-20).
SLOW_COMPLETION_SECONDS = 5


def phase(name):
    """Mark the end of one completion phase (no-op outside complete())."""
    import time
    held = _PHASES.get()
    if held is not None:
        now = time.monotonic()
        held['phases'].append([name, round((now - held['last']) * 1000)])
        held['last'] = now


# auto_publish.review_context found the source's version held by its own automatic review (SKIP LOCKED).
SOURCE_BUSY = 'climb_review_source_busy'
SOURCE_BUSY_RETRY_SECONDS = 30


def complete(work_id, generation):
    """Complete one climb; a slow completion logs its phases, to find what holds the lane."""
    import json, logging, time
    started = time.monotonic()
    token = _PHASES.set({'last': started, 'phases': []})
    try:
        return _complete(work_id, generation)
    finally:
        held = _PHASES.get()
        _PHASES.reset(token)
        total = time.monotonic() - started
        if total >= SLOW_COMPLETION_SECONDS:
            logging.getLogger(__name__).info('slow climb completion %s', json.dumps(
                {'workId': str(work_id), 'milliseconds': round(total * 1000), 'phases': held['phases']}))


def _complete(work_id, generation):
    from . import climb_assembly as assembly, climb_assets as assets
    from .climb_reporting import sync_rock_label_findings
    from .climb_readiness import settled_subjects, pending_climb_work
    with connect() as db:
        # A held source's climb returns before taking its row lock, which a wake of the source can hold for seconds; a
        # ticket admitted before the hold still runs once (admission tickets none while held: HELD_SOURCE).
        held = db.execute('SELECT source_id FROM climb_work WHERE id=%s', (work_id,)).fetchone()
        if held and assembly.source_rebuild_held(db, held['source_id']):
            db.execute("""UPDATE climb_work SET state='waiting' WHERE id IN (SELECT id FROM climb_work WHERE id=%s
                AND state<>'waiting' FOR UPDATE SKIP LOCKED)""", (work_id,))
            return
        job = db.execute('SELECT *,clock_timestamp() receipt_check_started_at FROM climb_work WHERE id=%s FOR UPDATE',
                         (work_id,)).fetchone()
        if not job or job['completed_generation']>=generation or not enabled(db, job['version_id']):
            return
        version = db.execute('SELECT * FROM versions WHERE id=%s AND current', (job['version_id'],)).fetchone()
        if not version:
            return
        if assembly.source_rebuild_held(db,job['source_id']):
            db.execute("UPDATE climb_work SET state='waiting',queued_generation=completed_generation WHERE id=%s", (work_id,))
            return
        # Assembly reads current inputs, never the historical inputs of its
        # queued generation. Consume changes that arrived while waiting too.
        # Older retained invocations then return at the completed-generation
        # check, without another compiler call or paid recovery request.
        generation = max(generation, job['generation'])
        db.execute("UPDATE climb_work SET state='running',queued_generation=greatest(queued_generation,%s),updated_at=now() WHERE id=%s", (generation,work_id))
        db.commit()
        job = {**job,'generation':generation}
        # With proposal review on, the climb is assembled from approved and open
        # readings: a person reviews that proposal, never a bag of Raw Facts.
        from . import climb_proposals as proposals
        review_mode = proposals.mode(db, version['id'])
        reader = proposals.review_rows if review_mode else assembly.approved_rows
        from . import guide_outline
        structure = None
        if guide_outline.enabled(db, version['id']):
            structure = guide_outline.ensure(db, version, {'_workId': work_id, '_generation': generation})
            if structure is None:
                # The shared outline requirement wakes this climb when it is verified. An outline whose reading spent its
                # rounds unverified is held, and says so: nothing is being read for it.
                outline_held = guide_outline.held(db, version['id'])
                db.execute('''UPDATE climb_work SET state=%s,blocker=%s,
                    completed_generation=greatest(completed_generation,%s),updated_at=now() WHERE id=%s''',
                    ('blocked' if outline_held else 'waiting', Jsonb([outline_held or 'guide_outline_pending']), generation, work_id))
                return
            db.commit()
        chain = {}
        phase('outline')
        subjects, rows = context(db, version['id'], job['subject_id'], structure, chain, reader)
        phase('context')
        from .auto_publish import review_context
        try:
            reviewed = review_context(db,version,subjects,retry_busy=job['blocker']==[SOURCE_BUSY])
        except ValueError as error:
            if str(error) != SOURCE_BUSY:
                raise
            # The source's automatic review holds its version this moment: a wait, never a failure (sidecar-e7,
            # 2026-11-20: shown as failed for ~30 s, b9's alarm fired). Tried again shortly; nothing is counted.
            db.rollback()
            db.execute('''UPDATE climb_work SET state='pending',blocker=%s,generation=greatest(generation,%s+1),
                completed_generation=greatest(completed_generation,%s),retry_at=now()+make_interval(secs=>%s),
                updated_at=now() WHERE id=%s''', (Jsonb([SOURCE_BUSY]),generation,generation,SOURCE_BUSY_RETRY_SECONDS,work_id))
            return
        if reviewed:
            db.commit()
            chain = {}
            subjects,rows=context(db,version['id'],job['subject_id'],structure,chain,reader)
        # One interpretation entity read as two source subjects (source_identity). The OLD side is a duplicate: held
        # before anything is planned for it. The NEW side keeps its own work moving, but carries the split as an error,
        # so it is never delivered without the attributes left on the old one.
        from .source_identity import split_of, code as split_code, retired_reading
        if retired_reading(db, version['id'], job['subject_id']):
            # Its interpretation no longer reads it; derivations of that reading define no climb (source_identity).
            sync_rock_label_findings(db,work_id,version['id'],job['climb_id'] or str(job['id']),[])
            db.execute('''UPDATE climb_work SET state='waiting',blocker='["source_definition_pending"]',
                completed_generation=greatest(completed_generation,%s),updated_at=now() WHERE id=%s''',(generation,work_id))
            return
        split = split_of(db, version['id'], job['subject_id'])
        if split and split[0] == str(job['subject_id']):
            db.execute('''UPDATE climb_work SET state='waiting',blocker=%s,
                completed_generation=greatest(completed_generation,%s),updated_at=now() WHERE id=%s''',
                (Jsonb([split_code(split)]), generation, work_id))
            return
        # A climb read only in its sector is on the rock the verified sector inventory places it on.
        placed = rock_placement(db, version, structure, str(job['subject_id']), chain,
                                {'_workId': work_id, '_generation': generation})
        if placed:
            structure = placed['structure']
            more, more_rows = context(db, version['id'], placed['rockId'], structure, chain, reader)
            known = {str(r['revision_id']) for r in rows}
            rows = sorted([*rows, *(r for r in more_rows if str(r['revision_id']) not in known)],
                          key=lambda r: (r['created_at'], str(r['revision_id'])))
            subjects = sorted(set(subjects) | set(more))
        overrides = {}
        evidence_rows, evidence, access = outline_evidence(db, version['id'], structure, subjects)
        if structure:
            from .guide_outline import parent_overrides
            overrides = {k:v for k,v in parent_overrides(structure, chain).items() if k in subjects}
        if placed:
            overrides[str(job['subject_id'])] = placed['rockId']
        pending = {}; obligations = {}
        native_settled = sorted(settled_subjects(db, version['id'], subjects, pending_work=pending,obligations=obligations,
                                                 approval_optional=bool(review_mode)))
        settled, inventory = native_settled, {}
        decided = inventory_decision(db, version, structure, str(job['subject_id']), chain,
                                     {'_workId': work_id, '_generation': generation}, settled=str(job['subject_id']) in settled)
        if isinstance(decided, str):
            # The verified sector inventory says this reading is not a climb of its own.
            sync_rock_label_findings(db,work_id,version['id'],job['climb_id'] or str(job['id']),[])
            db.execute('''UPDATE climb_work SET state='blocked',blocker=%s,
                completed_generation=greatest(completed_generation,%s),updated_at=now() WHERE id=%s''',
                (Jsonb([decided]), generation, work_id))
            return
        if decided:
            inventory = {str(job['subject_id']): decided}
        if placed and placed['new']:
            # The new rock is the inventory's own verified statement; no native review covers it.
            inventory[placed['rockId']] = {'sector': placed['sector'], 'verificationId': placed['verificationId'], 'rock': True}
        settled = sorted(set(settled) | set(inventory))
        from .climb_discovery import obligations as original_obligations
        original_obligations(db,job,pending,obligations)
        phase('settled_inventory')
        source_requirements(db, job, subjects, rows, settled, pending, obligations, inventory=inventory)
        phase('requirements')
        # Resolving a shared requirement can wake another climb. Release those
        # row locks before native recovery takes its version -> root locks.
        db.commit()
        ensure_native(db,version['id'],{'id':job['climb_id'] or str(job['id']),
            'requiredWork':pending_climb_work([s for s in subjects if s not in inventory],pending,{})})
        if not any(r['payload']['sourceSubjectId']==str(job['subject_id']) and r['payload']['operation']=='upsert' for r in rows):
            sync_rock_label_findings(db,work_id,version['id'],job['climb_id'] or str(job['id']),[])
            review=assembly.retracted_climbs(rows).get(str(job['subject_id']))
            if review and assembly.processing_gate(db,version['id'],[str(job['subject_id'])]):
                db.commit()
                owner=assembly.snapshot(str(version['source_id']))
                canonical=job['climb_id'] or dict(owner['aliases']).get('climbing_ingest:'+str(version['source_id'])+':'+str(job['subject_id']))
                head=next((h for h in owner['heads'] if h['climb_id']==canonical),None)
                if head and head['operation']=='UPSERT':
                    assembly.withdraw_climb(db,version,owner,head,{'kind':'CLIMB_RETRACTED',
                        'requestId':str(review['request_id']),'actorId':str(review['actor_id']),
                        'reason':review['payload']['retractionReason']},review)
                db.execute('''UPDATE climb_work SET state=%s,blocker='[]',completed_generation=greatest(completed_generation,%s),
                    updated_at=now() WHERE id=%s''',('queued' if head and head['operation']=='UPSERT' else 'withdrawn',generation,work_id))
                assembly.reconcile_inventory(db,version,owner)
                return
            db.execute('''UPDATE climb_work SET state='waiting',blocker='["source_definition_pending"]',
                completed_generation=greatest(completed_generation,%s),updated_at=now() WHERE id=%s''',(generation,work_id))
            return
        rows = sorted([*rows, *evidence_rows], key=lambda r: (r['created_at'], str(r['revision_id'])))
        media_subjects = sorted(set(subjects) | set(evidence))
        phase('native')
        asset_values = assets.plan(db, version['id'], subjects=media_subjects)
        # Planning can touch assets and units. Release those locks before
        # binding the photo proofs in the verifier's version-first order.
        db.commit()
        assets.bind_requirements(db, version['id'], job, asset_values)
        db.commit()
        climb_media, pending_media = media(db, version, media_subjects, structure, plan=True, evidence=evidence)
        from .source_labels import labels
        label = next((s for s in labels(db) if s['sourceId']==str(version['source_id'])), None)
        # Where written directions to a sector with neither border nor point arrive: its real rock positions (train 20, E′).
        from .sector_rocks import for_subjects as sector_rock_targets
        rocks = sector_rock_targets(db, version['id'], structure, {*subjects, *evidence.values(), *overrides.values()})
    phase('media')
    owner, owner_raw = assembly.completion_snapshot(str(version['source_id']))
    book = assembly.book_records(str(version['source_id']))
    phase('owner_snapshot')
    from .review_learning import maybe_pull
    maybe_pull()
    from .mito_archived_context import EDITION, archived_context
    historical = None
    if str(version['id']) == EDITION:
        with connect() as history_db:
            historical = archived_context(history_db, version, job['subject_id'], owner)
    raw = [{'sequence':i+1,'receivedAt':r['created_at'].isoformat(), 'fact':{**r['payload'],
        'approval':{'kind':'system_derivation' if r['automatic'] else 'fact_decision'}}} for i,r in enumerate(rows)]
    candidate = assembly.compiler('assembleClimb', {'climbSubjectId':str(job['subject_id']),
        'sourceId':str(version['source_id']),'rows':raw,'settledSubjectIds':settled,
        'photos':climb_media,'pendingMediaSubjects':pending_media,
        **({'parentOverrides':overrides} if overrides else {}),
        **({'outlineEvidence':evidence} if evidence else {}),
        **({'archivedContext': historical} if historical else {}),
        **({'outlineAccess':access} if access else {}),
        **({'sectorRocks':rocks} if rocks else {}),
        **({'bookRecords':book} if book else {}),
        **({'sourceLabel':{k:v for k,v in label.items() if k!='sourceId'}} if label else {})},
        raw={'snapshot':owner_raw})
    candidate.update(_workId=work_id,_generation=generation,
        evidenceRevisionIds=sorted(str(r['revision_id']) for r in rows if r['payload']['sourceSubjectId'] in candidate['dependencies']),
        mediaSha256=wire_digest([m for m in climb_media if m['subjectId'] in candidate['dependencies']]),
        requiredWork=pending_climb_work([d for d in candidate['dependencies'] if d not in inventory], pending, {}),
        **({'outlineEvidence':evidence,'outlineAccess':access} if evidence or access else {}),
        **({'climbInventory':inventory,'inventorySubjects':sorted(inventory)} if inventory else {}),
        **({'rockPlacement':{'climb':str(job['subject_id']),'rockId':placed['rockId'],'sector':placed['sector'],
                             'verificationId':placed['verificationId']}} if placed else {}))
    if split:
        candidate['errors'] = sorted({*candidate.get('errors', []), split_code(split)})
    with connect() as db:
        # DBOS serializes the durable invocation. Native planning above and
        # recovery below take the native version lock before any requirement
        # completion can wake and lock another climb. This transaction only
        # prepares one climb; the owner HTTP request already finished above.
        # A long source preparation yields this lane. The fresh reads below still hold the version lock.
        db.execute("SET LOCAL statement_timeout='150s'")
        phase('compile')
        requirements.lock_source_version(db, version['id'])
        phase('version_lock_wait')
        # Under the lock only the revision ids are compared: reading every payload here held
        # Cabo's version lock 20-40 s for wide climbs (2026-11-19).
        fresh_rows=[*reader(db,version['id'],subjects,revision_ids=True),
                    *outline_evidence(db,version['id'],structure,subjects)[0]]
        fresh_settled=sorted(settled_subjects(db,version['id'],subjects,approval_optional=bool(review_mode)))
        fresh_media,fresh_pending=media(db,version,media_subjects,structure,evidence=evidence)
        if (sorted(str(r['revision_id']) for r in fresh_rows)!=sorted(str(r['revision_id']) for r in rows)
                or fresh_settled!=native_settled or wire_digest([fresh_media,fresh_pending])!=wire_digest([climb_media,pending_media])):
            # The completion event may have committed just before these new
            # dependency edges became visible. Reconcile that bounded race;
            # waiting for another source event could strand this climb forever.
            db.execute('''UPDATE climb_work SET state='pending',generation=greatest(generation,%s+1),
                completed_generation=greatest(completed_generation,%s),climb_id=%s,
                blocker='["inputs_changed_during_completion"]',updated_at=now() WHERE id=%s''',
                (generation,generation,candidate['id'],work_id))
            return
        phase('fresh_check')
        owner_references(db,job,rows,owner)
        if review_mode:
            candidate['proposalMode'] = review_mode
            proposals.mark(candidate, rows, db, version['id'])
        assembly.persist_candidate(db, version, candidate, rows, owner)
        sync_rock_label_findings(db,work_id,version['id'],candidate['id'],candidate.get('findings') or [])
        phase('persist')
        identifier = stable_id(version['id'], candidate['id'], candidate['dependencySha256'], assembly.RECIPE)
        outbox = db.execute("SELECT state,receipt FROM climb_outbox WHERE assembly_id=%s AND state<>'superseded' ORDER BY revision DESC LIMIT 1", (identifier,)).fetchone()
        state = ('imported' if outbox['state']=='delivered' and (outbox.get('receipt') or {}).get('complete') else 'pending' if outbox['state']=='delivered' else 'queued') if outbox else (
            'failed' if any(e.startswith('assembly_failed:') or e in OWNER_REFUSALS for e in candidate['errors'])
            else 'blocked' if candidate['errors'] else 'imported' if candidate.get('deliveryUnchanged') else 'ready')
        changed_input = job['input_sha256']!=candidate['dependencySha256']
        neighbourhood={k:candidate['records'][0]['fields']['climb'].get(k)
            for k in ('rockId','sectorId','areaId','regionId')} if candidate['records'] else {}
        # An assembler failure can follow owner state Rockingest does not observe: a context record archived out of
        # order failed 74 climbs on 2026-11-19 that then waited for an input change that never came. Retry it with
        # backoff (5 min doubling, at most 6 h) through the ordinary scheduler instead.
        retry = state == 'failed'
        db.execute('''UPDATE climb_work SET climb_id=%s,state=%s,assembly_id=%s,blocker=%s,input_sha256=%s,
            completed_generation=greatest(completed_generation,%s),updated_at=now(),
            attempts=CASE WHEN %s THEN attempts+1 ELSE 0 END,
            retry_at=CASE WHEN %s THEN now()+least(21600,300*power(2,least(attempts,6)))*interval '1 second' END,
            generation=CASE WHEN %s THEN greatest(generation,%s+1) ELSE generation END,neighbourhood=%s,
            last_progress_at=CASE WHEN %s THEN now() ELSE last_progress_at END WHERE id=%s''',
            (candidate['id'],state,identifier,Jsonb(candidate['errors']),candidate['dependencySha256'],generation,
             retry,retry,retry,generation,Jsonb(neighbourhood),changed_input,work_id))
        if review_mode:
            proposals.refresh(db, version, job, candidate, identifier, rows, owner)
        assembly.reconcile_inventory(db, version, owner)
        from .climb_owner_watch import observe
        observe(db,version,owner)
        audit(db,None,'rocksuite.climb_work.completed',work_id,{'generation':generation,'state':state,
            'climbId':candidate['id'],'requirements':len(subjects),'errors':candidate['errors'],
            'receiptCheckStartedAt':job['receipt_check_started_at'].isoformat()})


# The owner unreachable for a moment (its API restarting) is a wait, never a failure: the climb waits OWNER_RETRY_SECONDS
# and is judged again, its workflow ends normally, nothing is counted (sidecar-e7, 2026-11-22).
OWNER_UNAVAILABLE = 'owner_snapshot_unavailable'
OWNER_RETRY_SECONDS = 60


def record_failure(db, work_id, generation, error):
    """Record a completion that raised; True when the error must propagate (a failure), False for a passing wait."""
    from .climb_assembly import OwnerUnavailable
    if isinstance(error, (OwnerUnavailable, requirements.SourceVersionBusy)):
        reason, delay = (OWNER_UNAVAILABLE, OWNER_RETRY_SECONDS) if isinstance(error, OwnerUnavailable) else (
            SOURCE_BUSY, SOURCE_BUSY_RETRY_SECONDS)
        # A retained ticket can have consumed hundreds of newer input generations. Admission requires
        # generation > queued_generation even when only the version lock or the owner was busy.
        db.execute('''UPDATE climb_work SET state='pending',blocker=%s,generation=greatest(generation,queued_generation+1,%s+1),
            completed_generation=greatest(completed_generation,%s),retry_at=now()+make_interval(secs=>%s),
            updated_at=now() WHERE id=%s''', (Jsonb([reason]), generation, generation, delay, work_id))
        return False
    code = str(error)[:200] if isinstance(error,ValueError) else type(error).__name__
    db.execute('''UPDATE climb_work SET state='failed',blocker=%s,updated_at=now(),
        completed_generation=greatest(completed_generation,%s),generation=generation+1,
        attempts=attempts+1,retry_at=now()+least(3600,30*power(2,least(attempts,7)))*interval '1 second'
        WHERE id=%s''',
        (Jsonb([code]), generation, work_id))
    audit(db,None,'rocksuite.climb_work.failed',work_id,{'generation':generation,'reason':code,
          **({'detail':error.detail} if getattr(error,'detail',None) else {})})
    return True


@DBOS.step(name='complete_climb_once')
def complete_once(work_id, generation):
    try:
        complete(work_id, generation)
    except Exception as error:
        with connect() as db:
            failure = record_failure(db, work_id, generation, error)
        if failure:
            raise


@DBOS.workflow(name='complete_climb',max_recovery_attempts=None)
def complete_workflow(work_id: str, generation: int):
    complete_once(work_id, generation)
