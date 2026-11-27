"""Arbitrate DBOS admission by measured active work, with durable ownership."""
import logging

from .db import enqueue
from .interpretation import KINDS,admit_fresh
from .inference_admission import reason as admission_reason,AI_KINDS
from .review_batches import preferred_review

QUEUE='inference'
from .inference_capacity import SLOTS as CAPACITY


def root_family(source_key):
    # Website text defines shared catalogue/area context across many review
    # pages. A photograph is a separate interpretation, not an equal-sized
    # document dependency. Other document roots retain their existing share.
    return 'context' if (source_key or '').startswith('text:') else 'evidence'


def served_history(db,candidates, *, exclude_units=()):
    """Queue order outlives the rolling window used to balance resource cost.

    Once a backlog takes more than fifteen minutes to rotate, forgetting a
    completed turn makes an old root jump ahead again at its activation time.
    Read retained execution history only for currently eligible roots. Input
    replacement and worker restarts cannot reset their actual queue position.
    """
    if not candidates:return {}
    versions=sorted({str(c['version_id']) for c in candidates})
    roots=sorted({c['input']['rootId'] for c in candidates})
    rows=db.execute('''SELECT DISTINCT ON(s.version_id,u.input->>'rootId')
        s.version_id,u.input->>'rootId' AS root,u.kind,s.outcome,u.id AS unit_id,
        extract(epoch FROM s.started_at) AS last_started_seconds,
        (SELECT sum(extract(epoch FROM (a.finished_at-a.created_at))) FROM agent_attempts a
         WHERE a.unit_id=u.id AND a.reused_from_id IS NULL AND a.finished_at IS NOT NULL) AS seconds,
        u.receipt#>'{progress,advanced}' AS advanced
        FROM execution_spans s JOIN units u ON u.id=s.unit_id
        WHERE u.kind=ANY(%s) AND s.version_id=ANY(%s::uuid[])
        AND s.outcome<>'waiting'
        AND u.input->>'rootId'=ANY(%s)
        AND NOT(s.unit_id=ANY(%s::uuid[]))
        ORDER BY s.version_id,u.input->>'rootId',s.started_at DESC,s.id DESC''',
        (list(KINDS),versions,roots,list(exclude_units))).fetchall()
    return {(str(r['version_id']),r['root']):{
        'started':float(r['last_started_seconds']),'kind':r['kind'],'outcome':r['outcome'],
        'unit_id':str(r['unit_id']),'seconds':float(r['seconds']) if r['seconds'] is not None else None,
        'advanced':r['advanced']} for r in rows}


def served_turns(db,candidates):
    return {key:history['started'] for key,history in served_history(db,candidates).items()}


def correction_review(kind,previous):
    return (kind=='review_interpretation' and previous.get('kind')=='repair_interpretation'
            and previous.get('outcome')=='completed')


def first_in_queue(candidates):
    """Only the earliest source's work, among sources that can use a slot right now.

    Sources are finished one at a time, oldest first, and linked files follow
    the source that found them. This is a preference and never a wait: callers
    pass only work that could start now, so a source whose work is all running,
    retrying or locked drops out and the slot goes to the next source.
    """
    ranked=[c['queue_position'] for c in candidates if c.get('queue_position') is not None]
    if not ranked:return candidates
    first=min(ranked)
    return [c for c in candidates if c.get('queue_position') in (first,None)]


# A lane with eligible work and no call started for this long gets one turn before the climb preference:
# ready_climb always found a hinted repair first, so an un-hinted lane (new coverage, understand) waited
# for weeks (b9, 2026-11-19: understand units idle since 11-02 on four guides).
LANE_FLOOR_SECONDS = 1800


def starved_lanes(db, candidates):
    """Lanes of these candidates with no interpretation call started in LANE_FLOOR_SECONDS while other lanes had calls.

    Starvation is relative: when no lane was served at all (an idle or just-started engine, a fresh database), the
    normal order runs and no lane is favoured. Otherwise every lane would count as starved and the floor would
    replace the whole order (train 3c QA, 2026-11-19: review hand-off and context admission persistence tests)."""
    lanes = {c['input'].get('lane', 'recovery') for c in candidates}
    if not lanes:
        return set()
    served = {r['lane'] for r in db.execute('''SELECT DISTINCT coalesce(u.input->>'lane','recovery') lane
        FROM agent_attempts a JOIN units u ON u.id=a.unit_id
        WHERE a.created_at>now()-make_interval(secs=>%s) AND u.kind=ANY(%s)''',
        (LANE_FLOOR_SECONDS, list(KINDS))).fetchall()}
    return lanes - served if served else set()


def choose(candidates, costs, last_served=None, *, finish_reviews=False,
           groups=None,occupied_families=(),history=None,read_awaited=False,starved=(),awaited_first=False,
           ranked=None):
    if not candidates: return None
    # Finish a retained paid response after a technical commit failure before
    # another full root rotation. Only its first replay qualifies; another
    # failure returns to ordinary fairness instead of renewing this priority.
    replays=[c for c in candidates if c.get('retained_result_retry',False)]
    if replays:return min(replays,key=lambda c:c['ordinal'])
    if ranked is not None:
        # One scale (root_value): held climbs released per seat-minute still needed, plus age. It replaces the cascade
        # below (oldest source only, the two allowances, hinted repairs, lane cost), which starved recovery since 11-03.
        # While the long-call guard holds, a long call waits first (one Grok seat: climb-lane AI must not wait behind
        # it), so the floor and the ranking choose among the rest. A starved lane keeps its floor turn.
        from .root_value import best,long_call
        # The guard keeps a seat for short and climb work: it holds a long call back only while another long call already
        # runs, so one long call may always run (17b, 2026-11-21: with the guard on and no long call running, Cabo's two
        # source readings holding 363 climbs and 34 first reads of the day's uploads never started).
        if ranked.get('hold_long') and ranked.get('long_running'):
            candidates=[c for c in candidates if not long_call(c,ranked.get('durations'))]
            if not candidates:return None
        # With one usable seat (a sign-in renewal makes calls exclusive) a long call takes the only seat: a 15-minute
        # understand held it 20:54-21:08 on 2026-11-21 and nothing else started. It waits while short work can use the
        # seat; with nothing else to run it still goes, so the seat never idles.
        if ranked.get('seats',2)<2:
            short=[c for c in candidates if not long_call(c,ranked.get('durations'))]
            if short:candidates=short
        if starved:
            floor=[c for c in candidates if c['input'].get('lane','recovery') in starved]
            if floor:return min(floor,key=lambda c:(c['ordinal'],str(c['id'])))
        from . import line_recovery_schedule
        recovery=line_recovery_schedule.choose(candidates,ranked)
        if recovery:
            recovery['final_omission_floor']=True
            return recovery
        # The first-read, source and aged-unit floors share one budget with the aged lifts (fairness_budget).
        # Readings first, from the shared budget or their own reserve (fairness_budget.reading_room).
        if ranked.get('floor_room',1)>0 or ranked.get('reading_floor_room',0)>0:
            first=first_read_floor(candidates,last_served,ranked)
            if first:return first
            reading=reading_floor(candidates,ranked)
            if reading:return reading
        if ranked.get('floor_room',1)>0:
            floored=source_floor(candidates,last_served,ranked)
            if floored:return floored
        # Climb-holding work waiting AGED_UNIT_SECONDS, from the shared budget or its own reserve (fairness_budget.aged_room).
        if ranked.get('floor_room',1)>0 or ranked.get('aged_floor_room',0)>0:
            aged=aged_unit_floor(candidates,ranked)
            if aged:return aged
        return best(candidates,ranked['held'],last_served,ranked['now'],ranked.get('durations'))
    candidates=first_in_queue(candidates)
    from .climb_work_order import choose as ready_climb
    if starved:
        # A floor holds before both allowances: behind a finishing review that narrowed the candidates
        # to closing reviews, a starved lane found nothing and the advance lane had no call from 05:28 on
        # (2026-11-20, one interpretation slot). It still fires at most once per lane per LANE_FLOOR_SECONDS.
        floor=[c for c in candidates if c['input'].get('lane','recovery') in starved]
        if floor:return min(floor,key=lambda c:(c['ordinal'],str(c['id'])))
    if read_awaited and awaited_first:
        # Its turn before the finishing review (allowance_turns): with one interpretation slot the finishing review, renewed
        # by every finished correction, otherwise took every turn (Cabo, 2026-11-20: Espinhaço's reading eligible from 04:34,
        # no turn by 06:40 while recovery reviews ran).
        awaited=[c for c in candidates if c.get('awaited_reading')]
        if awaited:return min(awaited,key=lambda c:(c.get('awaited_rank') or (True,0.0,c['ordinal']),c['ordinal'],str(c['id'])))
    if finish_reviews:
        closing=[c for c in candidates if c['kind']=='review_interpretation'
                 and (c.get('review_after_correction') or c.get('review_after_partial'))]
        if closing:
            # The bounded finishing allowance must precede the climb heuristic.
            # Otherwise any newly hinted repair can indefinitely overtake the
            # independent review of a correction that just finished. At most
            # one slot receives this allowance; the other stays available.
            candidates=closing
    if read_awaited:
        # The source's own topo that held climbs wait on (climb_work.awaited_readings). It has no climb
        # hint, so the climb preference below always found a cheaper repair and never read it (Cabo,
        # 2026-11-19: 0 of 97 attachment roots in 4 h). Like the finishing review, at most one slot.
        awaited=[c for c in candidates if c.get('awaited_reading')]
        # The document closest to waking a held climb first (climb_work.awaited_readings ranks), then source order.
        if awaited:return min(awaited,key=lambda c:(c.get('awaited_rank') or (True,0.0,c['ordinal']),c['ordinal'],str(c['id'])))
    focused=ready_climb(candidates,history)
    if focused:return focused
    last_served=last_served or {}
    # Equal entitlement for new coverage and recovery; an empty lane lends its
    # allocation. Charge actual active seconds, not queue entries or descendants.
    lanes={c['input'].get('lane','recovery') for c in candidates}
    lane=min(lanes,key=lambda lane:(sum(v for (source,root,l),v in costs.items() if l==lane),lane!='advance'))
    eligible=[c for c in candidates if c['input'].get('lane','recovery')==lane]
    groups=groups or {(str(c['version_id']),c['input']['rootId']):root_family(c.get('root_source_key'))
                     for c in candidates}
    source_times={};family_times={};families={}
    for (source,root,l),seconds in costs.items():
        if l!=lane:continue
        source_times[source]=source_times.get(source,0)+seconds
        key=(source,groups.get((source,root),'evidence'))
        family_times[key]=family_times.get(key,0)+seconds
    for c in eligible:
        source=str(c['version_id']);root=c['input']['rootId']
        families.setdefault(source,set()).add(groups.get((source,root),'evidence'))
    occupied_families=set(occupied_families)
    def score(candidate):
        source=str(candidate['version_id']);root=candidate['input']['rootId']
        # Charge a source inside the selected lane. Otherwise a source with
        # fresh work can permanently lose recovery priority to a source that
        # only has repairs, even while their total shares remain equal.
        source_time=source_times.get(source,0)
        family=groups.get((source,root),'evidence')
        # Keep shared text context and individual images moving together.
        # With two slots, lend the next slot to the unserved family when both
        # have work. If a family is empty, all capacity remains available.
        # Actual active time balances their next admission when neither runs.
        unserved=any((source,g) not in occupied_families for g in families[source])
        already_running=unserved and (source,family) in occupied_families
        # Lifetime root cost is not queue priority: a stream of cheaper new
        # repairs would indefinitely postpone an older, expensive review.
        # Rotate roots by their last actual execution, retaining that position
        # when a queued input is replaced with fresher identity context.
        turn=last_served.get((source,root),float(candidate.get('root_activated_seconds') or 0))
        # Close a successful correction or one partial-review continuation.
        closing=(finish_reviews and lane=='recovery' and candidate['kind']=='review_interpretation'
                 and (candidate.get('review_after_correction',False)
                      or candidate.get('review_after_partial',False)))
        return source_time,already_running,family_times.get((source,family),0),not closing,candidate['kind']=='understand',turn,candidate['ordinal']
    return min(eligible,key=score)


# A source never read gets started (sidecar-e7, 2026-11-21): ranked by the climbs a unit leads to, a new upload has none
# yet, so the 18 sources the user uploaded that day waited from 17:35 with no first read while every seat went to sources
# already holding climbs. Once per scheduling pass, a first-read (understand) candidate of a source no root of which has
# been served, eligible FIRST_READ_SECONDS, takes the pick: the longest eligible first.
FIRST_READ_SECONDS=3600


def first_read_floor(candidates,last_served,ranked):
    if ranked.get('first_read_floor_used'):return None
    now=ranked['now'];served=ranked.get('read_versions')
    if served is None:return None
    waiting=[]
    for candidate in candidates:
        if candidate.get('kind')!='understand' or str(candidate['version_id']) in served:continue
        eligible=candidate.get('eligible_at')
        since=eligible.timestamp() if hasattr(eligible,'timestamp') else None
        if since is not None and now-since>=FIRST_READ_SECONDS:waiting.append((since,candidate['ordinal'],str(candidate['id']),candidate))
    if not waiting:return None
    pick=min(waiting,key=lambda item:item[:3])[3]
    pick['first_read_floor']=True
    return pick


# No source waits for days behind another (16k): ranked by held climbs per seat-minute, a source holding little waited
# behind Cabo da Roca's 27-day backlog (2026-11-21: Penoita MAR26's reviews and repairs eligible since 11-18, its reading
# stopped since 11-04). Once per scheduling pass, a source with a candidate eligible SOURCE_FLOOR_SECONDS whose roots have
# had no call in as long gets the pick, least recently served first, its best unit by value.
SOURCE_FLOOR_SECONDS=6*3600


# A partly read guide's next reading had no floor: the first-read floor starts only sources never read, and the aged-unit
# floor needs a climb its root holds, which an unread page has none of (2026-11-22: Figueirinha 2, Azoia, Outão, AMN,
# Varandas and Sintra x2 waited 2-8 h behind higher-value roots). Once per pass, an understand unit of a version already
# read, eligible READING_FLOOR_SECONDS, takes the pick: the longest waiting first (sidecar-e7 approved).
READING_FLOOR_SECONDS=2*3600


def reading_floor(candidates,ranked):
    if ranked.get('reading_floor_used'):return None
    now=ranked['now'];read=ranked.get('read_versions')
    if read is None:return None
    waiting=[]
    for candidate in candidates:
        if candidate.get('kind')!='understand' or str(candidate['version_id']) not in read:continue
        eligible=candidate.get('eligible_at')
        since=eligible.timestamp() if hasattr(eligible,'timestamp') else None
        if since is not None and now-since>=READING_FLOOR_SECONDS:waiting.append((since,candidate['ordinal'],str(candidate['id']),candidate))
    if not waiting:return None
    pick=min(waiting,key=lambda item:item[:3])[3]
    pick['reading_floor']=True
    return pick


def source_floor(candidates,last_served,ranked):
    if ranked.get('source_floor_used'):return None
    from .root_value import best
    now=ranked['now'];last={}
    for (version,_root),started in (last_served or {}).items():
        last[version]=max(last.get(version,float('-inf')),float(started))
    waiting={}
    for candidate in candidates:
        version=str(candidate['version_id']);eligible=candidate.get('eligible_at')
        since=eligible.timestamp() if hasattr(eligible,'timestamp') else None
        if since is None or now-since<SOURCE_FLOOR_SECONDS:continue
        if now-last.get(version,float('-inf'))<SOURCE_FLOOR_SECONDS:continue
        waiting.setdefault(version,[]).append(candidate)
    if not waiting:return None
    version=min(waiting,key=lambda v:(last.get(v,float('-inf')),v))
    pick=best(waiting[version],ranked['held'],last_served,now,ranked.get('durations'))
    pick['source_floor']=True
    return pick


# A short unit that holds a climb never waits for days behind higher-value roots: Cabo's review 87496f74 (the Forca na
# Verga recheck, value 1.43 against Cabo's top roots at 30-45) was eligible from 11-20 05:39 and never started; FHM's
# review a8f9feaf waited from 15:10 on 11-21 with no call. Once per pass, within the fairness budget, a candidate expected
# to take at most AGED_UNIT_CALL_SECONDS, eligible AGED_UNIT_SECONDS, whose root holds at least one climb, takes the
# pick: the longest eligible first (sidecar-e7, 2026-11-21 21:00; item 8 of train 18).
# 24 h until 2026-11-22: Capuchos, Mexilhoeiro and Dinossauros held climbs behind 38 reviews/repairs eligible 2-14 h, none
# reachable by any floor while Cabo's backlog won every pick (19e). With its own reserve (fairness_budget.AGED_PER_HOUR).
AGED_UNIT_SECONDS=6*3600
AGED_UNIT_CALL_SECONDS=300


def aged_unit_floor(candidates,ranked):
    if ranked.get('aged_unit_floor_used'):return None
    from .root_value import call_seconds
    now=ranked['now'];held=ranked.get('held') or {}
    waiting=[]
    for candidate in candidates:
        eligible=candidate.get('eligible_at')
        since=eligible.timestamp() if hasattr(eligible,'timestamp') else None
        if since is None or now-since<AGED_UNIT_SECONDS:continue
        key=(str(candidate['version_id']),str(candidate['input'].get('rootId')))
        if int((held.get(key) or {}).get('held_any',0))<1:continue
        if call_seconds(candidate.get('kind'),candidate['version_id'],ranked.get('durations'))>AGED_UNIT_CALL_SECONDS:continue
        waiting.append((since,candidate['ordinal'],str(candidate['id']),candidate))
    if not waiting:return None
    pick=min(waiting,key=lambda item:item[:3])[3]
    pick['aged_unit_floor']=True
    return pick


def admit_first_in_queue(db):
    """Start the earliest source's next pages as soon as a slot is free.

    Maintenance reaches each source only now and then, so a source that finished
    its admitted pages lost its slots to later sources while its own pages waited.
    A failure here costs this preference and never the scheduling pass.
    """
    row=db.execute("""SELECT i.version_id FROM interpretation_units i
        JOIN interpretation_runs r ON r.version_id=i.version_id AND r.state='active'
        JOIN versions v ON v.id=i.version_id JOIN sources s ON s.id=v.source_id
        LEFT JOIN sources parent ON parent.id=s.parent_id
        WHERE i.state='pending' AND v.current AND s.retired_at IS NULL
        ORDER BY coalesce(parent.created_at,s.created_at),s.created_at,v.id LIMIT 1""").fetchone()
    if not row:return
    try:
        with db.transaction():
            if db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE SKIP LOCKED',(row['version_id'],)).fetchone():
                admit_fresh(db,row['version_id'])
    except Exception:
        logging.getLogger(__name__).exception('admit_first_in_queue failed for %s',row['version_id'])


AWAITED_SECONDS=30
_awaited={'key':None,'at':None,'value':None}


# The two bounded allowances (one awaited reading, one finishing review) alternate when both have work: whichever had its turn
# less recently goes first. Each admission is recorded once on a fixed resource (indexed lookup), so a restart or a root that
# finishes never resets the order.
ALLOWANCE_TURN='interpretation.allowance_turn'
ALLOWANCE_RESOURCE=None


def _allowance_resource():
    global ALLOWANCE_RESOURCE
    if ALLOWANCE_RESOURCE is None:
        import uuid
        ALLOWANCE_RESOURCE=str(uuid.uuid5(uuid.NAMESPACE_URL,'rockingest:'+ALLOWANCE_TURN))
    return ALLOWANCE_RESOURCE


def allowance_turns(db):
    """{'awaited': epoch, 'closing': epoch}: when each allowance last admitted a unit (absent: never)."""
    turns={}
    for allowance in ('awaited','closing'):
        row=db.execute("""SELECT extract(epoch FROM created_at) AS at FROM audit WHERE resource_id=%s AND action=%s
            ORDER BY created_at DESC LIMIT 1""",(_allowance_resource(),ALLOWANCE_TURN+'.'+allowance)).fetchone()
        if row:turns[allowance]=float(row['at'])
    return turns


def awaited_goes_first(turns):
    """The awaited reading precedes the finishing review when it had its turn less recently (or never)."""
    return 'awaited' not in turns or turns['awaited']<=turns.get('closing',float('-inf'))


TURN_RECENT='1 hour'


def record_turn(db,allowance,unit):
    """One turn per unit attempt. A unit waiting for a provider account (inference_account_wait) is admitted again every
    15-45 s at the same attempt: counted each time, three waiting readings recorded a turn a minute and always looked
    like the latest, so the finishing review always went first (Cabo, 2026-11-20 09:05-09:08)."""
    from .db import audit
    action=ALLOWANCE_TURN+'.'+allowance
    if db.execute(f'''SELECT 1 FROM audit WHERE resource_id=%s AND action=%s AND created_at>now()-interval '{TURN_RECENT}'
            AND details->>'unitId'=%s AND details->>'attempt'=%s LIMIT 1''',
            (_allowance_resource(),action,str(unit['id']),str(unit.get('attempt',0)))).fetchone():
        return False
    audit(db,None,action,_allowance_resource(),{'unitId':str(unit['id']),'attempt':int(unit.get('attempt',0) or 0),
          'versionId':str(unit['version_id']),'kind':unit['kind']})
    return True


def awaited_ranks(db,versions,*,clock=None):
    """climb_work.awaited_readings, reused for AWAITED_SECONDS per version set. Its ranks change only as roots finish
    (minutes); the query is ~90 ms on Cabo da Roca (2026-11-20) and this pass runs every dispatch tick. A root that
    finished meanwhile is no candidate, so a cached rank never admits finished work."""
    import time
    from .climb_work import awaited_readings
    now=(clock or time.monotonic)();key=frozenset(versions)
    if _awaited['key']==key and _awaited['at'] is not None and now-_awaited['at']<AWAITED_SECONDS:
        return _awaited['value']
    value=awaited_readings(db,sorted(key))
    _awaited.update(key=key,at=now,value=value)
    return value


def schedule(db, handover=False):
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtext('rockingest-understanding-admission')) AS acquired").fetchone()['acquired']: return
    if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']: return
    from .inference_admission import dispatch_paused
    if dispatch_paused(): return  # enqueued now, it would only be refused and retried
    if admission_reason():return
    # Let an existing queued/running inference finish before selecting its
    # successor. DBOS owns execution and its global concurrency limit.
    running=db.execute('''SELECT u.id,u.version_id,u.input->>'rootId' AS root,u.kind,u.input,
        i.source_key AS root_source_key FROM units u
        JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
        JOIN interpretation_units i ON i.id::text=u.input->>'rootId'
        JOIN versions v ON v.id=u.version_id WHERE u.receipt IS NULL
        AND (v.current OR w.status='PENDING')
        AND w.queue_name IN ('inference','extract') AND w.status IN ('ENQUEUED','PENDING')
        AND u.kind=ANY(%s)''',(list(AI_KINDS),)).fetchall()
    occupied={root for row in running
              for root in row['input'].get('imageVariantRoots',[row['root']])}
    # Parser learning shares these slots; keep one for it while it waits.
    from .inference_lanes import interpretation_slots
    from .inference_lanes import seat_capacity
    seats,held=seat_capacity(db,CAPACITY)
    slots=interpretation_slots(db,len(running),seats,handover=handover,held=held)
    if slots<=0:return
    ranked=None
    try:
        # Read before the candidate rows are locked: the credits read (cached ROOT_VALUE_SECONDS) holds no unit row.
        from . import root_value
        if root_value.enabled(db):
            held=root_value.credits(db)
            if held is not None:
                import time
                known=root_value.durations(db)
                from .fairness_budget import room, reading_room, aged_room
                ranked={'held':held,'now':time.time(),'durations':known,'hold_long':root_value.hold_long(db,known),
                        'seats':seats,'floor_room':room(db,known),'reading_floor_room':reading_room(db),
                        'aged_floor_room':aged_room(db)}
    except Exception:
        logging.getLogger(__name__).exception('root value unavailable; this pass keeps the cascade order')
    admit_first_in_queue(db)
    candidates=db.execute('''WITH image_comparisons AS MATERIALIZED (
        SELECT id,input->'imageVariantRoots' roots FROM units
        WHERE receipt IS NULL AND kind='review_interpretation' AND input ? 'imageVariantComparison')
        SELECT u.*,extract(epoch FROM i.activated_at) AS root_activated_seconds,
        i.source_key AS root_source_key,
        extract(epoch FROM coalesce(parent.created_at,s.created_at)) AS family_added_seconds,
        extract(epoch FROM s.created_at) AS source_added_seconds,
        (u.error_code='processing_error'
         AND (u.input->>'revisionId') IS NOT DISTINCT FROM i.revision_id::text
         AND EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id
             AND a.attempt=u.attempt-1 AND a.reused_from_id IS NULL
             AND a.state='succeeded' AND a.output_blob IS NOT NULL
             AND a.raw_output_blob IS NOT NULL)) AS retained_result_retry
        FROM units u JOIN interpretation_units i ON i.id::text=u.input->>'rootId'
        JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id LEFT JOIN sources parent ON parent.id=s.parent_id
        WHERE v.current AND s.retired_at IS NULL
        AND u.kind=ANY(%s) AND u.receipt IS NULL AND u.workflow_id IS NULL
        AND NOT EXISTS(SELECT 1 FROM image_comparisons c WHERE c.id<>u.id
            AND c.roots ? (u.input->>'rootId'))
        AND (u.retry_at IS NULL OR u.retry_at<=now()) ORDER BY u.ordinal
        FOR UPDATE OF u SKIP LOCKED''',(list(KINDS),)).fetchall()
    from .climb_work import eligible_units
    readings=awaited_ranks(db,sorted({str(c["version_id"]) for c in candidates}))
    candidates=eligible_units(db,candidates,readings=readings)
    if ranked is not None:
        from . import line_recovery_schedule
        try:
            with db.transaction():
                if line_recovery_schedule.available(db):
                    ranked['omission_waiters']=line_recovery_schedule.waiters(db,candidates)
        except Exception:
            logging.getLogger(__name__).exception('final omission ranking unavailable for this admission')
    for candidate in candidates:
        key=(str(candidate['version_id']),candidate['input'].get('rootId'))
        candidate['awaited_reading']=key in readings
        candidate['awaited_rank']=readings.get(key) if isinstance(readings,dict) else None
    # One awaited reading at a time: a running one holds the allowance.
    reading_occupied=any((str(r['version_id']),r['root']) in readings for r in running)
    starved=starved_lanes(db,candidates)
    for candidate in candidates:
        candidate['queue_position']=(float(candidate['family_added_seconds']),float(candidate['source_added_seconds']),str(candidate['version_id']))
    from .climb_work_order import annotate as climb_dependencies
    climb_dependencies(db,first_in_queue(candidates))
    reviews=[r for r in running if r['kind']=='review_interpretation']
    history_inputs=candidates+[{'version_id':r['version_id'],'input':{'rootId':r['root']}} for r in reviews]
    # Inspect the stage before each in-flight review. Its own current span
    # must not hide the correction that made it a finishing review.
    costs={};history=served_history(db,history_inputs,exclude_units=[r['id'] for r in reviews])
    last_served={key:value['started'] for key,value in history.items()}
    if ranked is not None:
        # Whether a long call already holds a seat: the long-call guard waits only behind one (17b).
        from .root_value import long_call
        ranked['long_running']=any(long_call({'kind':r['kind'],'version_id':r['version_id']},ranked.get('durations')) for r in running)
        # Versions any interpretation unit has already finished: the first-read floor starts only sources never read.
        versions=sorted({str(c['version_id']) for c in candidates if c.get('kind')=='understand'})
        ranked['read_versions']={str(row['version_id']) for row in db.execute('''SELECT DISTINCT version_id FROM units
            WHERE version_id=ANY(%s::uuid[]) AND kind=ANY(%s) AND receipt IS NOT NULL''',(versions,list(KINDS))).fetchall()} if versions else set()
    for candidate in candidates:
        previous=history.get((str(candidate['version_id']),candidate['input']['rootId']),{})
        candidate['review_after_correction']=correction_review(candidate['kind'],previous)
        candidate['review_after_partial']=(candidate['kind']=='review_interpretation'
                                           and preferred_review(candidate['input'],previous))
    # Give a successful correction its independent review without another full
    # root rotation. At most one admission gets this preference. Ordinary
    # first-pass reviews do not consume the finishing-review allowance.
    # One successful partial review may finish its remainder next. Its own
    # continuation cannot renew that preference. Rejected reviews return
    # repairs to ordinary rotation, preserving a bounded finishing allowance.
    review_occupied=any(correction_review(r['kind'],history.get((str(r['version_id']),r['root']),{}))
                        or preferred_review(r['input'],history.get((str(r['version_id']),r['root']),{}))
                        for r in reviews)
    groups={(str(r['version_id']),r['input']['rootId']):root_family(r['root_source_key'])
            for r in [*candidates,*running]}
    for row in db.execute('''SELECT s.version_id,u.input->>'rootId' AS root,u.input->>'lane' AS lane,
        i.source_key AS root_source_key,
        sum(greatest(0,extract(epoch FROM (coalesce(s.finished_at,
            CASE WHEN s.heartbeat_at>now()-interval '15 seconds' THEN now() ELSE s.heartbeat_at END)
            -greatest(s.started_at,now()-interval '15 minutes'))))) AS seconds
        FROM execution_spans s JOIN units u ON u.id=s.unit_id
        LEFT JOIN interpretation_units i ON i.id::text=u.input->>'rootId' WHERE u.kind=ANY(%s)
        AND s.outcome<>'waiting' AND (s.finished_at>now()-interval '15 minutes' OR s.finished_at IS NULL)
        GROUP BY s.version_id,u.input->>'rootId',u.input->>'lane',i.source_key ''',(list(KINDS),)).fetchall():
        costs[(str(row['version_id']),row['root'],row['lane'] or 'recovery')]=float(row['seconds'])
        groups[(str(row['version_id']),row['root'])]=root_family(row['root_source_key'])
    occupied_families={(str(r['version_id']),groups[(str(r['version_id']),r['input']['rootId'])]) for r in running}
    awaited_first=bool(readings) and awaited_goes_first(allowance_turns(db))
    deferred_versions=set();reserved=0
    while reserved<slots:
        eligible=[c for c in candidates if c['input']['rootId'] not in occupied
                  and str(c['version_id']) not in deferred_versions]
        selected=choose(eligible,costs,last_served,finish_reviews=not review_occupied,
                        groups=groups,occupied_families=occupied_families,history=history,
                        read_awaited=not reading_occupied,starved=starved,awaited_first=awaited_first,
                        ranked=ranked)
        if not selected:break
        if ranked is not None and selected.get('source_floor'):
            ranked['source_floor_used']=True  # one source-floor pick per pass
        if ranked is not None and selected.get('first_read_floor'):
            ranked['first_read_floor_used']=True  # one first-read pick per pass
        if ranked is not None and selected.get('aged_unit_floor'):
            ranked['aged_unit_floor_used']=True  # one aged-unit pick per pass
        if ranked is not None and selected.get('reading_floor'):
            ranked['reading_floor_used']=True  # one reading pick per pass
        floor=next((f for f in ('first_read_floor','reading_floor','source_floor','aged_unit_floor') if selected.get(f)),None)
        if ranked is not None and floor:
            from .fairness_budget import record, READING_FLOORS, AGED_FLOORS
            record(db,floor,selected)
            if floor in READING_FLOORS and ranked.get('floor_room',1)<=0:
                ranked['reading_floor_room']=max(0,ranked.get('reading_floor_room',0)-1)  # taken from the readings' reserve
            elif floor in AGED_FLOORS and ranked.get('floor_room',1)<=0:
                ranked['aged_floor_room']=max(0,ranked.get('aged_floor_room',0)-1)  # taken from the aged reserve
            else:
                ranked['floor_room']=max(0,ranked.get('floor_room',1)-1)
        closing_review=selected.get('review_after_correction',False) or selected.get('review_after_partial',False)
        awaited=selected.get('awaited_reading',False)
        # Preparation and human review lock the source before its records.
        # Stand aside while another transaction owns it; never wait here with
        # the selected queue rows locked, and never dispatch stale context.
        if not db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE SKIP LOCKED',
                          (selected['version_id'],)).fetchone():
            deferred_versions.add(str(selected['version_id']));continue
        consumers=None
        if selected.pop('final_omission_floor',False):
            qualified_id=str(selected['id'])
            consumers=line_recovery_schedule.waiters(db,[selected]).get(qualified_id)
            if not consumers:
                ranked['omission_waiters'].pop(qualified_id,None)
                continue
        # Pin fresh identity/source context at the actual handoff. Refreshing
        # every waiting root on every maintenance pass holds the source lock
        # and churns immutable inputs that cannot use an inference slot yet.
        from .interpretation import refresh_pending_handoffs
        replacements=refresh_pending_handoffs(db,selected['version_id'],selected['id'])
        selected_id = str(selected['id'])
        replacement = replacements.get(selected_id, selected_id)
        if replacement is None:
            occupied.add(selected['input']['rootId'])
            continue
        if replacement != selected_id:
            hints={key:selected[key] for key in ('climb_work','climb_focus','climb_anchor') if key in selected}
            selected=db.execute('SELECT * FROM units WHERE id=%s',(replacement,)).fetchone()
            selected.update(hints)
        from .climb_context_work import admit as admit_climb_context
        from .native_review_scope import admit as admit_native_review
        selected=admit_native_review(db,selected)
        selected=admit_climb_context(db,selected)
        closing_review=closing_review and selected['kind']=='review_interpretation'
        key=f"unit:{selected['id']}:{selected['attempt']}"
        db.execute('UPDATE units SET workflow_id=%s WHERE id=%s',(key,selected['id']))
        enqueue(db,'unit',key,[str(selected['id']),selected['attempt']],queue=QUEUE)
        if consumers:
            from .fairness_budget import record
            kinds=sorted(set(consumers.values()))
            floor=line_recovery_schedule.LOCATION_FLOOR if kinds==['omission:location'] else line_recovery_schedule.FLOOR
            record(db,floor,selected,{'rootId':selected['input']['rootId'],'qualifiedUnitId':qualified_id,
                'climbWorkIds':sorted(consumers),'omissionKinds':kinds})
            ranked['omission_waiters']={}
            ranked['floor_room']=max(0,ranked['floor_room']-1)
        if ranked is not None and not ranked.get('long_running'):
            from .root_value import long_call
            ranked['long_running']=long_call(selected,ranked.get('durations'))
        from .climb_work_order import record_admission
        record_admission(db,selected)
        occupied.update(selected['input'].get('imageVariantRoots',[selected['input']['rootId']]))
        if awaited and not reading_occupied:
            record_turn(db,'awaited',selected);awaited_first=False
        elif closing_review and not review_occupied:
            record_turn(db,'closing',selected);awaited_first=True
        review_occupied=review_occupied or closing_review
        reading_occupied=reading_occupied or awaited
        starved=starved-{selected['input'].get('lane','recovery')}  # one floor turn per lane per pass
        reserved+=1
        # A just-reserved slot counts toward fairness before it starts a span.
        source=str(selected['version_id']);root=selected['input']['rootId'];lane=selected['input'].get('lane','recovery')
        occupied_families.add((source,groups.get((source,root),'evidence')))
        costs[source,root,lane]=costs.get((source,root,lane),0)+1
