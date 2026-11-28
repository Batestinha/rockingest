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
