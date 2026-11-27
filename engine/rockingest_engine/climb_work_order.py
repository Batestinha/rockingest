"""Finish runnable climbs, sharing useful work without waiting for a favourite.

Requirements own scheduling for migrated sources; retained sources use assembly hints.
They confer no verification, approval or delivery authority, and never rewrite
a unit's input. Missing/oversized hints leave ordinary queue arbitration intact.
"""
from collections import defaultdict
from math import cos, radians
from statistics import median

POLICY = 'runnable-climb-dependencies-v1'
RANKING = 'climb-completion-cost-v6'
# Unknown physical rock/whereabouts hide the work inventory. A known rock's
# unresolved ancestry is explicit repair work and competes by completion cost;
# it must not always lose to a much larger, enumerated source branch.
DISCOVERY_ERRORS = {'physical_rock_unresolved', 'climb_location_not_established'}
MAX_CLIMBS = 10000
ACTION = 'rocksuite.climb_work_scheduled'
# The shared sector questions of a version (shared_questions), reused this long: preparation() runs on every dispatch
# attempt of a version's climb lane, and the set cost 683 ms and 5.35 GB of buffer reads per call on Cabo da Roca
# (2026-11-21 15:45: ~30 calls a minute, 159 GB/min on climb_requirements). It only orders the window, so a new shared
# question waits at most this long for its preference.
SHARED_SECONDS = 120
_shared = {}


def shared_sql():
    from .climb_requirements import current_generation_sql
    return '''SELECT x.id::text id,max((cr.kind='omission:approach')::int) access,count(DISTINCT cw.id) climbs
        FROM climb_requirements cr CROSS JOIN LATERAL unnest(cr.work_ids) x(id)
        JOIN climb_dependencies cd ON cd.requirement_id=cr.id JOIN climb_work cw ON cw.id=cd.work_id
        WHERE cr.version_id=%s AND cr.kind IN ('omission:approach','omission:location')
        AND cw.state NOT IN ('imported','withdrawn','superseded') AND cd.generation='''+current_generation_sql('cw')+'''
        GROUP BY x.id HAVING count(DISTINCT cw.id)>=2'''


def shared_questions(db, version_id, *, clock=None):
    """{unit id: (access, climbs)}: a version's shared SECTOR questions (one omission requirement listing the work of two or
    more climbs), read once per SHARED_SECONDS per version."""
    import time
    now = (clock or time.monotonic)()
    key = str(version_id)
    hit = _shared.get(key)
    if hit and now - hit[0] < SHARED_SECONDS:
        return hit[1]
    value = {r['id']: (int(r['access']), int(r['climbs'])) for r in db.execute(shared_sql(), (version_id,)).fetchall()}
    if len(_shared) >= 256:
        _shared.clear()
    _shared[key] = (now, value)
    return value


def preparation(db, first, kinds, held=None):
    """Use the same preference in independent media/access resource lanes.

    Capture and source categorisation retain their existing prerequisite order.
    Read only small routing hints for a bounded ready queue, never photo bytes,
    proofs or geometry. Rank a bounded window even when more work is waiting;
    queue size must not disable the preference for finishing a climb.
    """
    if not first or not first['kind'].startswith('climb_'):
        return first
    from .climb_work import preparation_sql
    # A photo's bounded cleanup/review/localization chain keeps its original
    # queue position. Otherwise every new follow-up falls outside this window
    # again (Cabo, 2026-11-16: a finished cleanup's review behind 1,033 jobs).
    # Kinds take turns filling the window (2026-11-19): ordered by ordinal alone,
    # 248 photo-cleanup parts filled it and 6,860 omission questions never entered
    # it, so none was asked for a day. A lone kind still fills the whole window.
    # The boundary runs once, as before, in a fenced set of ids; ranking over the
    # whole candidate select (a window function there) took ~30 s on Cabo.
    # A shared SECTOR question (its approach or its position) is one question for every climb of its sector, listed by each
    # one's requirement. Asked by ordinal it waited behind thousands of single-climb questions: Adraga's approach question
    # held all 7 of its climbs, blocked on nothing else, behind ~5,000 older ones (Cabo, 2026-11-20). Found from the
    # requirements' ids, never from the 15-25 KB inputs; read per version at most every SHARED_SECONDS (shared_questions).
    shared = shared_questions(db, first['version_id'])
    check_consumers = {}
    if 'climb_photo_check' in kinds:
        from .media_seats import photo_check_consumers
        check_consumers = photo_check_consumers(db, first['version_id'])
        # Include the exact checks before the bounded ranking window. An
        # optional topo verification on the same asset keeps its own rank.
        shared = {**shared, **{unit: (0, len(climbs)) for unit, climbs in check_consumers.items()}}
    ids = sorted(shared)
    version_sql = '%(version)s::uuid'
    rows = db.execute('''WITH shared AS MATERIALIZED (
        SELECT s.id::uuid id,s.access,s.climbs FROM unnest(%(ids)s::text[],%(access)s::int[],%(climbs)s::bigint[]) AS s(id,access,climbs)),
      eligible AS MATERIALIZED (
        SELECT u.id,u.kind,u.ordinal,s.access,s.climbs,
          CASE WHEN u.kind IN ('climb_outline_read','climb_outline_verify') THEN 0
            WHEN u.kind IN ('climb_inventory_read','climb_inventory_verify') THEN 1
            WHEN u.kind='climb_topo_verify' AND u.input#>>'{topoVerification,stage}' IN ('review','ink_join') THEN 2
            WHEN s.id IS NOT NULL THEN 2
            ELSE 3 END stage_rank,
          -- Only photo work has a cleanup root; other inputs (omission evidence,
          -- 15-25 KB each) are not opened to look for one: that join read every
          -- candidate's input and took ~7 s of the window on Cabo.
          coalesce(CASE WHEN u.kind IN ('climb_topo_cleanup','climb_topo_verify') THEN (
            SELECT photo_root.ordinal FROM units photo_root WHERE photo_root.version_id=u.version_id
            AND photo_root.kind='climb_topo_cleanup' AND photo_root.input_key=u.input->>'cleanupRootKey'
            AND photo_root.input->>'assetId'=u.input->>'assetId' AND photo_root.receipt IS NOT NULL LIMIT 1) END,
            u.ordinal) chain_ordinal
        FROM units u LEFT JOIN shared s ON s.id=u.id
        WHERE u.version_id='''+version_sql+''' AND u.kind=ANY(%(kinds)s) AND u.receipt IS NULL
        AND u.workflow_id IS NULL AND (u.retry_at IS NULL OR u.retry_at<=now())
        AND '''+preparation_sql(version_sql=version_sql)+'''),
      picked AS (SELECT * FROM (SELECT e.*,row_number() OVER (PARTITION BY e.kind,e.stage_rank<3
            ORDER BY e.access DESC NULLS LAST,e.climbs DESC NULLS LAST,e.chain_ordinal,e.ordinal) kind_rank FROM eligible e) ranked
        ORDER BY kind_rank,stage_rank,chain_ordinal,ordinal LIMIT 256)
      SELECT u.id,u.version_id,u.kind,u.ordinal,u.attempt,
        jsonb_build_object('subjectIds',coalesce(u.input->'subjectIds','[]'::jsonb),
          'assetId',u.input->'assetId',
          'approachId',coalesce(u.input->'approachId',u.input#>'{approach,id}'),
          'topoVerification',jsonb_build_object('stage',u.input#>'{topoVerification,stage}',
            'planId',u.input#>'{topoVerification,planId}'),
          'climb',jsonb_build_object('id',u.input#>'{climb,id}','kind',u.input#>'{climb,kind}')) input
      FROM picked p JOIN units u ON u.id=p.id ORDER BY p.stage_rank,p.chain_ordinal,p.ordinal''',
        {'ids': ids, 'access': [shared[i][0] for i in ids], 'climbs': [shared[i][1] for i in ids],
         'version': first['version_id'], 'kinds': [kind for kind in kinds if kind.startswith('climb_')]}).fetchall()
    # The fenced candidate set above already applied the requirement boundary
    # (preparation_sql): admitted work ids, unfinished photo assets and sector
    # inventory coverage, exactly what eligible_units() would re-check here from
    # every current requirement (~60k rows on Cabo, 1-2.5 s per pass).
    if not rows:return None
    # One photo requirement can contain many already-enumerated native calls.
    # Its regions cannot finish that photo independently. Count only unfinished
    # siblings named by the exact retained plan, without reading masks/images.
    plans={r['input']['topoVerification']['planId'] for r in rows
           if r['input']['topoVerification']['stage']=='ink_region'
           and r['input']['topoVerification']['planId']}
    if plans:
        pending={str(r['id']):r['pending'] for r in db.execute('''
            SELECT plan.id,count(part.id) pending FROM units plan
            JOIN LATERAL jsonb_array_elements_text(plan.receipt->'parts') member(id) ON true
            JOIN units part ON part.id=member.id::uuid AND part.version_id=plan.version_id
              AND part.kind='climb_topo_verify' AND part.receipt IS NULL
              AND part.input#>>'{topoVerification,planId}'=plan.id::text
            WHERE plan.id=ANY(%s::uuid[]) AND plan.version_id=%s AND plan.kind='climb_topo_verify'
              AND plan.input#>>'{topoVerification,stage}'='ink_regions'
            GROUP BY plan.id''',(sorted(plans),first['version_id'])).fetchall()}
        for row in rows:
            row['preparation_steps']=max(1,pending.get(row['input']['topoVerification']['planId'],1))
    # The verified guide outline is a prerequisite shared by every climb of its
    # source: its reading and independent check run before per-climb work.
    # A sector's verified climb inventory settles many climbs at once. Apply
    # this preference before the bounded window too: old photo descendants
    # must not hide an independent sector check outside that window. Likewise,
    # admit whole-photo reviews and completed localization joins before partial
    # crop work; they can finish a photo while each crop remains only a fragment.
    structure = [r for r in rows if r['kind'] in ('climb_outline_read', 'climb_outline_verify')] or \
        [r for r in rows if r['kind'] in ('climb_inventory_verify', 'climb_inventory_read')]
    if structure:
        selected = structure[0]
    else:
        if held or check_consumers:
            # Photo work (media_seats.prefer): the photo whose preparation holds the most live climbs first.
            from .media_seats import prefer
            rows = prefer(rows, held or {}, check_consumers)
        annotate(db, rows)
        selected = choose(rows) or rows[0]
    # Callers executing cleanup need the exact original input, not the hints.
    full = db.execute('SELECT * FROM units WHERE id=%s', (selected['id'],)).fetchone()
    full.update({key: selected[key] for key in ('climb_work', 'climb_focus', 'climb_anchor', 'preparation_steps') if key in selected})
    return full


def annotate(db, units):
    """Attach bounded, read-only hints to in-memory candidates, not stored units."""
    if not units:
        return
    versions = sorted({str(u['version_id']) for u in units})
    rows = db.execute('''SELECT version_id,climb_id,state,candidate->'dependencies' dependencies,
        candidate->'errors' errors,candidate->'requiredWork' required_work,
        jsonb_build_object('rockId',candidate#>'{records,0,fields,climb,rockId}',
            'sectorId',candidate#>'{records,0,fields,climb,sectorId}',
            'areaId',candidate#>'{records,0,fields,climb,areaId}',
            'regionId',candidate#>'{records,0,fields,climb,regionId}') neighbourhood,
        (SELECT r#>'{fields,spatial,point,coordinates}'
            FROM jsonb_array_elements(candidate->'records') r
            WHERE r#>'{fields,spatial,point,coordinates}' IS NOT NULL
            ORDER BY CASE r#>>'{fields,kind}' WHEN 'PROBLEM' THEN 0 WHEN 'ROUTE' THEN 0
                WHEN 'PITCH' THEN 0 WHEN 'BOULDER' THEN 1 WHEN 'CLIFF' THEN 1
                WHEN 'SECTOR' THEN 2 WHEN 'AREA' THEN 3 ELSE 4 END LIMIT 1) point
        FROM (
          SELECT DISTINCT ON(version_id,climb_id) version_id,climb_id,state,candidate,created_at,id
          FROM climb_assemblies WHERE version_id=ANY(%s::uuid[]) AND NOT EXISTS(
            SELECT 1 FROM versions v JOIN sources s ON s.id=v.source_id
            WHERE v.id=climb_assemblies.version_id AND s.climb_workflow='requirements-v1')
          ORDER BY version_id,climb_id,created_at DESC,id DESC
        ) latest LIMIT %s''', (versions, MAX_CLIMBS + 1)).fetchall()
    from .climb_work import scheduling_rows
    rows.extend(scheduling_rows(db,versions))
    if not rows or len(rows) > MAX_CLIMBS:
        return
    anchors = {str(row['resource_id']): row['details']['focus'] for row in db.execute('''
        SELECT DISTINCT ON(resource_id) resource_id,details FROM audit
        WHERE resource_id=ANY(%s::uuid[]) AND action=%s AND details->>'policy'=%s
        ORDER BY resource_id,created_at DESC,id DESC''', (versions, ACTION, POLICY)).fetchall()}
    by_subject = defaultdict(dict)
    by_record = defaultdict(dict)
    by_root = defaultdict(list)
    for row in rows:
        if row['state'] == 'ready' or not row['errors']:
            continue
        version = str(row['version_id'])
        info = {'climbId': row['climb_id'],
                'blockers': max(len(set(row['errors'])), len(row['required_work'] or {}),
                                row.get('pending_requirements', 0)),
                'discoveryPending': any(e.split(':', 1)[0] in DISCOVERY_ERRORS for e in row['errors']),
                **row['neighbourhood'], 'point': row['point']}
        for root, work in (row['required_work'] or {}).items():
            by_root[version, root].append((info, work))
        for subject in row['dependencies'] or []:
            by_subject[version, subject][row['climb_id']] = info
        by_record[version, row['climb_id']][row['climb_id']] = info
        for error in row['errors']:
            _, _, record = error.partition(':')
            if record:
                by_record[version, record][row['climb_id']] = info
    if not by_subject and not by_record:
        return
    from .climb_plan_checkpoint import eligible as checkpoint_eligible
    planned=[str(u['id']) for u in units if checkpoint_eligible(u)]
    attempted={str(r['unit_id']) for r in db.execute('''SELECT DISTINCT unit_id
        FROM agent_attempts WHERE unit_id=ANY(%s::uuid[])''',(planned,)).fetchall()} if planned else set()
    for unit in units:
        data = unit['input']
        version = str(unit['version_id'])
        subjects = set(data.get('subjectIds') or [])
        targets = set(data.get('targets') or []) | set(data.get('scope') or [])
        related = {}
        for info, pending in by_root.get((version, data.get('rootId')), []):
            if pending['revisionId'] != data.get('revisionId'):
                continue
            # A partial review containing only optional checks cannot take a
            # required dependency's priority. An unspent native plan can gain
            # it only by checkpointing for that exact dependency at admission.
            checkpoint=False
            if (unit['kind'] == 'review_interpretation' or data.get('scope')) and targets and not targets.intersection(pending['targets']):
                checkpoint=checkpoint_eligible(unit) and str(unit['id']) not in attempted
                if not checkpoint:continue
            related[info['climbId']] = {**info, 'requiredTargets': pending['targets'],
                                      'requiredRevisionId': pending['revisionId'],
                                      **({'nativePlanCheckpoint':True} if checkpoint else {})}
        from .climb_context_work import active as context_active
        context = data.get('climbContext')
        if context_active(context) and context.get('rootId') == data.get('rootId'):
            # A correction changes its graph revision before the next assembly
            # pass can refresh hints. Its immutable selected context still owns
            # the follow-up work. Retain that association only while the climb
            # remains pending; this does not revive completed-climb priority.
            info = by_record.get((version, context['climbId']), {}).get(context['climbId'])
            if info and context['climbId'] not in related:
                related[context['climbId']] = {**info,
                    'requiredTargets': sorted(targets or set(context['targets'])),
                    'requiredRevisionId': data.get('revisionId')}
        # Access calculations carry the exact source records, not a native root.
        for record in [data.get('approach'), data.get('sector'), data.get('parking')]:
            if record:
                subjects.update(s['subjectId'] for s in record.get('fields', {}).get('sources', []))
        for subject in subjects:
            related.update(by_subject.get((version, subject), {}))
        for record in (data.get('approachId'), (data.get('climb') or {}).get('id')):
            if record:
                related.update(by_record.get((version, record), {}))
        target = data.get('climb') or {}
        if target.get('kind') in ('PROBLEM', 'ROUTE', 'PITCH'):
            # These questions concern exactly one climb. Broad evidence slices
            # can mention many neighbours, including ones already completed.
            related = {target['id']: related[target['id']]} if target.get('id') in related else {}
        if related:
            unit['climb_work'] = related
            unit['climb_anchor'] = anchors.get(version)


def proximity(info, anchor):
    """Existing source hierarchy first; approximate positions only break ties."""
    if not anchor:
        return 5, float('inf')
    group = next((i for i, key in enumerate(('climbId', 'rockId', 'sectorId', 'areaId', 'regionId'))
                  if info.get(key) and info[key] == anchor.get(key)), 5)
    a, b = info.get('point'), anchor.get('point')
    distance = float('inf')
    if a and b and len(a) == len(b) == 2:
        # A local distance proxy is sufficient for queue order, never geometry.
        distance = ((a[0] - b[0]) * cos(radians((a[1] + b[1]) / 2))) ** 2 + (a[1] - b[1]) ** 2
    return group, distance


def record_admission(db, unit):
    """Retain the geographic focus across restarts without mutating paid inputs."""
    if not unit.get('climb_focus'):
        return
    from .db import audit
    audit(db, None, ACTION, unit['version_id'], {
        'policy': POLICY, 'ranking': RANKING, 'workId': str(unit['id']), 'focus': unit['climb_focus'],
        'preparationSteps': unit.get('preparation_steps', 1),
        'affectedClimbs': len(unit['climb_work']), 'acceptedCoverage': False})


def choose(candidates, history=None):
    """Prefer the closest runnable climb, unless another job buys more progress.

    Compare the estimated remaining work to finish one climb, not the sum of
    fractional progress across an arbitrarily large unfinished guidebook. Shared
    work breaks equal completion-cost ties. Actual immutable scopes bound both
    estimates. These are queue hints, never completeness or acceptance claims.
    Callers have already excluded running, locked and future-retry work.
    """
    history = history or {}
    eligible = [c for c in candidates if c.get('climb_work')]
    if not eligible:
        return None
    def previous(c):
        return history.get((str(c['version_id']), c['input'].get('rootId')), {})
    def should_yield(c):
        old = previous(c)
        if old.get('kind') not in (None, c['kind']):
            # A rejected review requires a correction. That next phase is not
            # a retry of the review which found the defect.
            return False
        if old.get('advanced') is not False and old.get('outcome') != 'failed':
            return False
        if old.get('outcome') == 'failed' and 'seconds' in old and old['seconds'] is None:
            # Retained pre-provider database failures spent no native turn.
            # Durable retry eligibility already enforces their technical wait.
            return False
        started = old.get('started')
        yielded = started is not None and any(
            version == str(c['version_id']) and root != c['input'].get('rootId')
            and h.get('outcome') in ('completed', 'failed') and (h.get('seconds') or 0) > 0
            and h.get('started', 0) > started for (version, root), h in history.items())
        return not yielded
    # Yield one real turn after an unproductive retry, never blacklist a
    # required parent indefinitely while other hinted work remains available.
    useful = [c for c in eligible if not should_yield(c)]
    if not useful:
        return None
    eligible = useful
    durations = [h['seconds'] for h in history.values() if (h.get('seconds') or 0) > 0]
    default_seconds = median(durations) if durations else 60
    def seconds(c):
        old = previous(c)
        duration = old.get('seconds') if old.get('kind') in (None, c['kind']) else None
        return max(1, duration or default_seconds)
    anchor = next((c.get('climb_anchor') for c in eligible if c.get('climb_anchor')), None)
    # Context and scope are fixed for this arbitration. Recomputing the minimum
    # inside every shared-climb benefit made a large queue quadratic and held
    # its source lock beyond the 60 s transaction-idle limit. Cache only here;
    # the next admission must read its own current dependencies and anchor.
    contexts = {}
    def context(c):
        key = id(c)
        if key in contexts:
            return contexts[key]
        retained = c['input'].get('climbContext') or {}
        bound = retained.get('climbId') or (c['input'].get('climb') or {}).get('id')
        if bound in c['climb_work']:
            # A scoped job cannot be ranked as though it were a different
            # neighbour's full repair just because both mention the same root.
            selected = c['climb_work'][bound]
        else:
            selected = min(c['climb_work'].values(),
                           key=lambda info: (info.get('discoveryPending', False), proximity(info, anchor),
                                             info['blockers'], info['climbId']))
        contexts[key] = selected
        return selected
    # A missing rock/location hides its ancestry and source obligations. Its
    # short error list is not an estimate of all work needed to finish it.
    # Finish enumerated contexts first; when those cannot run, discovery uses
    # the slot normally. A genuinely assessed omission is not a discovery error.
    established = [c for c in eligible if not context(c).get('discoveryPending', False)]
    if established:
        eligible = established
    target_sets = {}
    def selected_targets(c):
        key = id(c)
        if key not in target_sets:
            info = context(c)
            target_sets[key] = set(info['requiredTargets'] if info.get('nativePlanCheckpoint')
                                   else c['input'].get('scope') or info.get('requiredTargets', []))
        return target_sets[key]
    def fraction(c, info):
        # A question explicitly about one climb cannot finish its neighbours
        # merely because its evidence slice mentions their source subjects.
        # Shared sector questions have a sector id, not a climb in this map.
        bound = (c['input'].get('climb') or {}).get('id')
        if bound in c['climb_work'] and info['climbId'] != bound:
            return 0
        selected = selected_targets(c)
        needed = set(info.get('requiredTargets', []))
        return len(selected & needed) / len(needed) if selected and needed else 1
    def completion_cost(c):
        info = context(c)
        covered = fraction(c, info)
        return seconds(c) * max(1, info['blockers'], c.get('preparation_steps', 1)) / covered if covered else float('inf')
    def benefit(c):
        # The admitted request now covers one climb context, not every target
        # anywhere on a shared page. Count only work that this scope can help.
        return sum(fraction(c, info) / max(1, info['blockers'], c.get('preparation_steps', 1))
                   for info in c['climb_work'].values()) / seconds(c)
    focus = min((context(c) for c in eligible),
                key=lambda info: (proximity(info, anchor), info['blockers'], info['climbId']))['climbId']
    def order(c):
        return (completion_cost(c), -benefit(c), not (c.get('review_after_correction') or c.get('review_after_partial')),
                c.get('ordinal', 0), str(c['id']))
    focused = min((c for c in eligible if context(c)['climbId'] == focus), key=order)
    efficient = min(eligible, key=order)
    selected = efficient if (completion_cost(efficient), -benefit(efficient)) < (completion_cost(focused), -benefit(focused)) else focused
    selected['climb_focus'] = context(selected)
    return selected
