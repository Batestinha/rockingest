"""Approve verified Raw Facts internally for RockSuite Climb assembly.

Clean means current independent checks passed for a fact and its required context.
Unrelated optional doubts do not hold independently verified climb requirements.
Other flagged details remain in review. Verified climbs are not withheld for arbitrary manual sampling
when the source authorizes automatic publication. Independently settled names and
parentage can progress while other details are reviewed. A book printing
that something is unknown is a clear reading, not a doubt. Decisions say "Automatic:" and
create no human approval. A guidebook PDF is reliable by default; a website needs turning on.
These decisions do not deliver Raw Facts; only a valid, sealed climb may leave Rockingest.

The operation mode (operation_modes.py) decides whose facts this approves: in review_doubts
those of sources approving automatically, in review_all none, and in automatic mode every
source's ready readings, doubtful ones included, since no person reviews them there.
"""
import collections
import time

from .db import audit
from .place_positions import BATCH, deliver, version_tokens
from .publication_readiness import held_subjects_cte
from .climb_readiness import REQUIRED_FIELDS
from .operation_modes import AUTOMATIC_REASON, approves_doubts, approves_sql, source_automatic_sql
from .operation_modes import current as current_mode
from .operation_modes import automatic as automatic_mode

REASON = 'clean fact from a reliable source'
# A source whose facts, decisions, deliveries and units are unchanged since its last check has
# nothing new to publish; it is looked at again only when one of them changes, or after this
# long (2026-11-09: every finished source was re-read every minute whenever any source wrote).
RECHECK_SECONDS = 1800
_checked = {}
# Automatic mode approves readings no review mode would, and each approval wakes the climbs
# reading those subjects. Those approvals are paced so the woken backlog and the version lock
# keep up (ingestion speed, 2026-11-20: ~4.7k climbs already woken): at most WAKE_BUDGET woken
# climbs per WAKE_WINDOW seconds, the longest-waiting first. Approvals a review mode would make
# anyway are never paced.
WAKE_BUDGET = 300
WAKE_WINDOW = 600
PACE_RETRY_SECONDS = 60
_woken = collections.deque()
# What everything else hangs from. A flag on another field of a place never holds these back.
STRUCTURE_FIELDS = ('name', 'source_name', 'source_label', 'subject_relation', 'map_position', 'spatial_observation')
# Media and whereabouts are prerequisites, not optional details of a doubtful
# grade/date. A current native projection proves their own dependency closure.
# Discipline must also reach the shared record independently of such doubts.
NATIVE_CLIMB_FIELDS = REQUIRED_FIELDS | {'topo_feature', 'climbing_discipline'}
QUALIFIED_WHEREABOUTS_POLICY = 'verified-qualified-whereabouts-v1'


def doubt(fact=''):
    """A fact that needs a person. The book printing that it does not know ("Desc.", "****"),
    with no value and nothing to choose between, is a clear reading rather than a doubt."""
    alternatives = f"coalesce({fact}value->>'type','')='source_alternatives'"
    return f"""(NOT {fact}ready OR coalesce({fact}verification_note,'') LIKE 'Open review finding%%'
        OR (({fact}uncertain OR {alternatives}) AND NOT ({alternatives}
            AND {fact}value->'value'='null'::jsonb AND coalesce({fact}value->'alternatives','[]'::jsonb)='[]'::jsonb)))"""


def sent_back(revision='r'):
    """SQL: a person rejected or corrected this revision's statement, at this revision or a later one, or rejected
    the very value this revision states again.

    Their answer stands until the reading they asked for arrives: no automatic approval brings the value back, in any
    mode. Cabo da Roca, 2026-11-20: protection readings a person rejected on revision 2 ("preserve the separate column
    meanings") were approved again on revision 1 once the retired reviewer's approval of revision 1 lapsed, twice on
    11-15 and once in automatic mode; names a person rejected were restated with their place's new kind and delivered
    again (label_nature, 11-13). A later revision with another value, such as the correction, is a new reading. Only a
    person's answer counts; the climb says it waits for the correction."""
    return f"""EXISTS(SELECT 1 FROM source_fact_revisions answered JOIN decisions answer ON answer.fact_id=answered.fact_id
        AND answer.fact_sha256=answered.sha256 AND answer.decision IN ('rejected','corrected')
        JOIN decision_requests asked ON asked.id=answer.request_id AND NOT (asked.input ? 'system')
        WHERE answered.observation_id={revision}.observation_id AND answered.id<>{revision}.id
        AND (answered.revision>={revision}.revision OR answered.payload->'value'={revision}.payload->'value'))"""


def qualified_whereabouts(fact='f.'):
    """A verified textual whereabouts can honestly lack an exact position.

    This predicate alone grants no approval: clean_facts also requires current
    independent native acceptance and its verified dependency closure. Competing
    readings, coordinates and other scalar attributes keep the ordinary gate.
    The immutable value and its complete explanation remain attached.
    """
    return f"""({fact}ready AND coalesce({fact}verification_note,'') NOT LIKE 'Open review finding%%'
        AND {fact}field IN ('location_description','whereabouts','source_whereabouts')
        AND {fact}value->>'type'='source_alternatives'
        AND jsonb_typeof({fact}value->'value')='string' AND btrim({fact}value->>'value')<>''
        AND {fact}value->'alternatives'='[]'::jsonb
        AND jsonb_typeof({fact}value->'explanation')='string' AND btrim({fact}value->>'explanation')<>'')"""


def settled_readings_sql(version):
    """SQL: entity keys of readings a verified outline or sector inventory settled."""
    return f"""SELECT b.entity_key subject_key FROM guide_outlines o
            CROSS JOIN LATERAL (SELECT key FROM jsonb_each_text(o.structure->'legacy') WHERE value IS NOT NULL
                UNION SELECT key FROM jsonb_object_keys(o.structure->'legacyRocks') key) a(subject)
            JOIN source_entity_bindings b ON b.source_subject_id::text=a.subject
            WHERE o.version_id={version}
        UNION SELECT b.entity_key FROM climb_inventories i
            CROSS JOIN LATERAL jsonb_each(i.structure->'readings') r(subject,entry)
            JOIN source_entity_bindings b ON b.source_subject_id::text=r.subject
            WHERE i.version_id={version} AND r.entry->>'disposition'='SAME_CLIMB' AND r.entry->>'facts'='MATCH'"""


def clean_facts(db, version_id, limit=BATCH, *, subjects=None):
    """Facts Rockingest approves itself. In automatic mode that is every verified ready reading of
    every source, whatever holds a person's review would add; an unverified one only once the apps
    can mark it (operation_modes.DOUBTS_MARKED). Technical holds apply in every mode."""
    from .interpretation_publish import PUBLICATION_RECIPE, READINESS_POLICY
    from .current_publications import active_sql
    from .guide_marked_reconciliation import unsettled_literal_sql
    from .retired_reviewers import lapsed
    return db.execute(f'''WITH RECURSIVE {held_subjects_cte('%(version)s')},
        unreviewed AS MATERIALIZED (
            SELECT f.id FROM facts f WHERE f.version_id=%(version)s
            AND NOT f.superseded AND NOT f.removed AND f.ready
            AND f.delivery_revision_id IS NOT NULL AND f.inherited_decision_id IS NULL
            -- A reviewer's own reading waits for that person's approval of the climb
            -- proposal showing it; it is never approved as a system derivation.
            AND (%(automatic)s OR f.recipe<>'reviewer-edit-v1')
            AND (%(subjects)s::uuid[] IS NULL OR EXISTS(SELECT 1 FROM source_entity_bindings b
                WHERE b.entity_key=f.subject_key AND b.source_subject_id=ANY(%(subjects)s::uuid[])))
            -- Only approvals by a reviewer whose authority ended: the source's own review decides again.
            AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND NOT {lapsed('d')})),
        candidates AS MATERIALIZED (
        SELECT f.* FROM unreviewed u JOIN facts f ON f.id=u.id
            JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
        WHERE (%(doubts)s OR NOT {doubt('f.')} OR {qualified_whereabouts()})
            AND {active_sql()}
            -- A person edited this observation: an automatic reading never replaces their value.
            AND NOT EXISTS(SELECT 1 FROM source_fact_revisions edited JOIN facts edit ON edit.id=edited.fact_id
                WHERE edited.observation_id=r.observation_id AND edit.recipe='reviewer-edit-v1' AND edit.id<>f.id
                AND NOT edit.superseded)
            -- A later approved revision of the same statement means this one has been overtaken.
            AND NOT EXISTS(SELECT 1 FROM source_fact_revisions later JOIN decisions d ON d.fact_id=later.fact_id AND d.fact_sha256=later.sha256
                AND d.decision='approved' AND NOT {lapsed('d')} WHERE later.observation_id=r.observation_id
                AND later.id IS DISTINCT FROM (r.payload->>'previousRevisionId')::uuid AND later.revision>=r.revision)
            -- A person sent this statement back: their answer stands until the correction they asked for.
            AND NOT {sent_back('r')}
            AND NOT {unsettled_literal_sql()}),
        current_native_roots AS MATERIALIZED (
            SELECT i.id FROM interpretation_units i WHERE i.version_id=%(version)s
            AND i.revision_id IS NOT NULL AND i.state<>'excluded'
            AND EXISTS(SELECT 1 FROM candidates f JOIN interpretation_publications p ON p.fact_id=f.id
                WHERE p.interpretation_id=i.id)
            AND EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id AND a.action='interpretation.projection_updated'
                AND a.details->>'recipe'=%(publication_recipe)s AND a.details->>'revisionId'=i.revision_id::text
                AND a.details->>'readinessPolicy'=%(readiness_policy)s AND a.details->>'evidenceSha256'=i.evidence_blob)),
        native_verified AS MATERIALIZED (
            SELECT DISTINCT p.fact_id FROM candidates f
            JOIN interpretation_publications p ON p.fact_id=f.id
            JOIN current_native_roots n ON n.id=p.interpretation_id
            JOIN interpretation_checks c ON c.interpretation_id=p.interpretation_id
                AND c.target=p.target AND c.dependency_sha256=p.dependency_sha256 AND c.status='accepted'),
        flagged AS (SELECT DISTINCT subject_key FROM facts flagged_fact WHERE version_id=%(version)s AND NOT superseded AND NOT removed
            AND {doubt()} AND {active_sql('flagged_fact')}),
        -- A reading the verified guide outline assigned to a place or rock, or the
        -- verified sector inventory matched as one climb, has its identity question
        -- answered: pending native re-reviews no longer hold its clear facts.
        settled_readings AS MATERIALIZED ({settled_readings_sql('%(version)s')})
        -- ordinary: what review_doubts would approve too; automatic mode paces only the rest.
        SELECT f.*,(NOT %(automatic)s OR ((SELECT {source_automatic_sql()} FROM versions v JOIN sources s ON s.id=v.source_id
                WHERE v.id=%(version)s) AND f.recipe<>'reviewer-edit-v1' AND NOT {doubt('f.')}
                AND (f.field=ANY(%(structure)s) OR f.subject_key NOT IN (SELECT subject_key FROM flagged)))) ordinary
            FROM candidates f LEFT JOIN native_verified n ON n.fact_id=f.id
            LEFT JOIN settled_readings s ON s.subject_key=f.subject_key
        WHERE (%(doubts)s OR NOT {doubt('f.')} OR n.fact_id IS NOT NULL)
            -- CASE makes the existing native exception operational: a verified
            -- candidate need not first expand the entire source's legacy holds.
            -- The fallback retains those holds for every unverified/legacy fact.
            AND CASE WHEN n.fact_id IS NOT NULL OR s.subject_key IS NOT NULL THEN true ELSE
                NOT EXISTS(SELECT 1 FROM held_publication_subjects h WHERE h.subject_key=f.subject_key) END
            AND CASE WHEN f.field=ANY(%(structure)s) THEN true
                WHEN f.field=ANY(%(climb_fields)s) AND (n.fact_id IS NOT NULL OR s.subject_key IS NOT NULL) THEN true
                WHEN %(automatic)s THEN true
                ELSE f.subject_key NOT IN (SELECT subject_key FROM flagged) END
        ORDER BY ordinary DESC,f.id LIMIT %(limit)s''', {'version': version_id,
                                            'publication_recipe': PUBLICATION_RECIPE, 'readiness_policy': READINESS_POLICY,
                                            'structure': list(STRUCTURE_FIELDS),
                                            'climb_fields': sorted(NATIVE_CLIMB_FIELDS), 'limit': limit,
                                            'subjects':subjects, 'doubts': approves_doubts(db), 'automatic': automatic_mode(db)}).fetchall()


def _wakes(db, version_id, facts):
    """Per subject key: the climbs approving its facts wakes (as climb_work.changed does) and the
    longest any of them has waited."""
    from .climb_requirements import current_generation_sql
    keys = sorted({f['subject_key'] for f in facts})
    return {r['entity_key']: r for r in db.execute(f'''SELECT b.entity_key,count(DISTINCT w.id) climbs,min(w.updated_at) waiting
        FROM source_entity_bindings b JOIN climb_work w ON w.version_id=%s AND (w.subject_id::text=b.source_subject_id::text OR EXISTS(
            SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
            WHERE d.work_id=w.id AND d.generation={current_generation_sql()} AND left(r.kind,9)<>'omission:'
            AND r.input->>'subjectId'=b.source_subject_id::text))
        WHERE b.entity_key=ANY(%s) GROUP BY b.entity_key''', (version_id, keys)).fetchall()}


def paced(db, version_id, facts):
    """The facts to approve now: every ordinary one, and automatic mode's others within the pace.

    A subject waking no climb always goes. The first subject of a window goes even when it
    alone wakes more than the budget, so no subject waits forever."""
    extra = [f for f in facts if not f.get('ordinary', True)]
    if not extra:
        return facts
    chosen = [f for f in facts if f.get('ordinary', True)]
    now = time.monotonic()
    while _woken and now - _woken[0][0] > WAKE_WINDOW:
        _woken.popleft()
    spent = sum(n for _, n in _woken)
    if spent >= WAKE_BUDGET:
        return chosen
    wakes = _wakes(db, version_id, extra)
    by_key = collections.defaultdict(list)
    for fact in extra:
        by_key[fact['subject_key']].append(fact)
    order = sorted(by_key, key=lambda k: (k in wakes, wakes[k]['waiting'].timestamp() if k in wakes and wakes[k]['waiting'] else 0, k))
    woken = 0
    for key in order:
        climbs = wakes[key]['climbs'] if key in wakes else 0
        if climbs and spent + woken + climbs > WAKE_BUDGET and (spent or woken):
            continue
        chosen += by_key[key]
        woken += climbs
    if woken:
        _woken.append((now, woken))
    return chosen


def reason(db):
    """The note on the decisions: automatic mode's approvals are told apart from clean-fact ones."""
    return AUTOMATIC_REASON if automatic_mode(db) else REASON


def review_context(db,version,subjects,*,retry_busy=False):
    """Apply existing automatic review authority to one climb's exact context.

    The source-wide upkeep loop can be busy with another source. Independent
    native checks still decide eligibility; this adds no acceptance exception.
    An active human review, source hold or pause retains its existing authority.
    """
    if not subjects:return False
    eligible='''SELECT 1 FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND v.current AND s.retired_at IS NULL
        AND s.climb_workflow='requirements-v1' AND '''+approves_sql()+'''
        AND v.sha256 IS NOT NULL AND NOT (SELECT paused FROM settings WHERE id=1)
        AND NOT EXISTS(SELECT 1 FROM decision_requests q WHERE q.source_id=s.id AND q.state='prepared')
        AND NOT EXISTS(SELECT 1 FROM deliveries d WHERE d.version_id=v.id AND d.state NOT IN ('delivered','revoked','reviewed'))
        AND NOT EXISTS(SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=s.id AND h.released_at IS NULL)'''
    version_args=(version['id'],)
    if not db.execute(eligible,version_args).fetchone() or not clean_facts(db,version['id'],limit=1,subjects=subjects):
        return False
    if retry_busy:
        # Repeated SKIP LOCKED misses can starve a climb behind continuous source
        # work. Join the lock queue for the same bounded interval as proof reads.
        from .climb_requirements import lock_source_version, SourceVersionBusy
        try:
            lock_source_version(db,version['id'])
        except SourceVersionBusy as error:
            raise ValueError('climb_review_source_busy') from error
    elif not db.execute('SELECT id FROM versions WHERE id=%s AND current FOR NO KEY UPDATE SKIP LOCKED',version_args).fetchone():
        raise ValueError('climb_review_source_busy')
    # A pause, human review or source hold may have committed during the handoff.
    if not db.execute(eligible,version_args).fetchone():
        raise ValueError('climb_review_source_busy')
    facts=paced(db,version['id'],clean_facts(db,version['id'],subjects=subjects))
    request=deliver(db,version,facts,reason(db))
    if request:
        audit(db,None,'facts.auto_published',version['source_id'],{'requestId':request,'count':len(facts),
            'scope':'climb-context','subjectIds':sorted(subjects)})
    return bool(request)


# A retired reviewer's approval of a value the owner already holds, restored as a system derivation (2026-11-20).
RECONFIRM_REASON = 'reconfirmed: unchanged since an approval by a retired reviewer, already delivered'
RECONFIRMED = 'facts.reconfirmed'
RECONFIRM_POLICY = 'retired-reviewer-reconfirmation-v1'
# Climbs one source's reconfirmations may wake per window (contract session, 2026-11-20): each woken climb is
# judged again, and Cabo da Roca had at least 618 of them waiting.
RECONFIRM_CLIMBS = 300
RECONFIRM_WINDOW_SECONDS = 600
_reconfirm_empty = {}
# The full list is read at most this often per version (ingestion speed, 2026-11-20: 5-9 s and 3.4 GB of buffers a
# call on Cabo da Roca, the engine database's largest reader). Between reads, a batch is taken from it and its facts
# are checked again by id before they are delivered, so a fact decided meanwhile is never reconfirmed.
RECONFIRM_REREAD_SECONDS = 600
_reconfirm_list = {}


def reconfirmable(db, version_id, source_id, limit=BATCH, only=None):
    """Facts whose only approval lapsed with a retired reviewer, although nothing about them changed since it reached the owner.

    The user's decision of 2026-11-15 (retired_reviewers) returns such a fact to this source's automatic review, and that
    review waits until the fact's subject is settled. Cabo da Roca, 2026-11-20: 9,472 facts and at least 618 climbs
    waited so behind 735 queued interpretation units, although the owner already held each of those exact values. For a
    value it holds, waiting protects nothing, and its climbs' other changes (an approach withdrawn, a parking moved)
    cannot leave.

    Only the exact current revision the retired reviewer approved qualifies, and only once that approval was delivered.
    The fact must pass the automatic checks (no doubt, a current publication, no person's edit of its statement, not
    overtaken by a later approved revision, a structure field or a place with no doubtful fact), and nothing else decided
    it: a rejection or a correction keeps its effect. A changed or never-delivered value still waits for settlement
    (clean_facts). Facts whose subject's climbs wait on review come first. limit=None counts them all (the preview); only
    re-checks just those fact ids (reconfirm, before delivering from its list)."""
    from .current_publications import active_sql
    from .retired_reviewers import LAPSED_SETS, lapsed_local as lapsed
    from .climb_proposals import OPEN_FACTS
    # Read from the retired reviewers' own approvals (an explicit lapsed('d')): scanning every fact of Cabo da Roca for
    # one took 13 s (2026-11-20).
    return db.execute(f'''WITH {LAPSED_SETS}, lapsed_only AS MATERIALIZED (
            SELECT DISTINCT f.id FROM decisions d JOIN retired_reviewers rr ON rr.user_id=d.actor_id
            JOIN decision_requests q ON q.id=d.request_id AND NOT (q.input ? 'system')
            -- Its exact current revision was approved by a reviewer since retired, and that approval reached the owner.
            JOIN deliveries sent ON sent.id=d.request_id AND sent.state='delivered'
            JOIN facts f ON f.id=d.fact_id AND f.fact_sha256=d.fact_sha256
            WHERE d.decision='approved' AND f.version_id=%(version)s
            AND (%(only)s::uuid[] IS NULL OR f.id=ANY(%(only)s::uuid[]))
            AND NOT f.superseded AND NOT f.removed AND f.ready
            AND f.delivery_revision_id IS NOT NULL AND f.inherited_decision_id IS NULL
            AND f.recipe<>'reviewer-edit-v1'
            -- Nothing else decided it: no current approval, and no rejection or correction.
            AND NOT EXISTS(SELECT 1 FROM decisions other WHERE other.fact_id=f.id AND NOT {lapsed('other')})),
        candidates AS MATERIALIZED (
            SELECT f.id,r.payload->>'sourceSubjectId' reconfirm_subject FROM lapsed_only u JOIN facts f ON f.id=u.id
            JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
            WHERE NOT {doubt('f.')} AND {active_sql()}
            AND NOT EXISTS(SELECT 1 FROM source_fact_revisions edited JOIN facts edit ON edit.id=edited.fact_id
                WHERE edited.observation_id=r.observation_id AND edit.recipe='reviewer-edit-v1' AND edit.id<>f.id
                AND NOT edit.superseded)
            AND NOT EXISTS(SELECT 1 FROM source_fact_revisions later JOIN decisions d ON d.fact_id=later.fact_id AND d.fact_sha256=later.sha256
                AND d.decision='approved' AND NOT {lapsed('d')} WHERE later.observation_id=r.observation_id
                AND later.id IS DISTINCT FROM (r.payload->>'previousRevisionId')::uuid AND later.revision>=r.revision)
            -- A rejection or a correction keeps its effect on the whole statement, not only on the fact it named.
            AND NOT {sent_back('r')}),
        -- A place with a doubtful fact keeps its details in review (clean_facts): only these candidates' places are read.
        flagged AS MATERIALIZED (
            SELECT DISTINCT flagged_fact.subject_key FROM facts flagged_fact
            WHERE flagged_fact.version_id=%(version)s
            AND flagged_fact.subject_key IN (SELECT f.subject_key FROM candidates c JOIN facts f ON f.id=c.id)
            AND NOT flagged_fact.superseded AND NOT flagged_fact.removed AND {doubt('flagged_fact.')}
            AND {active_sql('flagged_fact')})
        SELECT f.*,c.reconfirm_subject FROM candidates c JOIN facts f ON f.id=c.id
        WHERE f.field=ANY(%(structure)s) OR f.subject_key NOT IN (SELECT subject_key FROM flagged)
        ORDER BY EXISTS(SELECT 1 FROM climb_work w WHERE w.source_id=%(source)s
                AND w.subject_id=c.reconfirm_subject::uuid AND w.state='blocked' AND w.blocker ? %(open)s) DESC,
            c.reconfirm_subject,f.id
        LIMIT %(limit)s''', {'version': version_id, 'source': source_id, 'structure': list(STRUCTURE_FIELDS),
                               'open': OPEN_FACTS, 'limit': limit, 'only': sorted(only) if only is not None else None}).fetchall()


def woken(db, version, subjects):
    """{subject: climb work ids} that climb_work.changed wakes for these subjects: its own predicate, read only."""
    from .climb_requirements import current_generation_sql
    found = {}
    if not subjects:
        return found
    for row in db.execute(f'''SELECT w.subject_id::text subject,w.id FROM climb_work w
            WHERE w.source_id=%(source)s AND w.version_id=%(version)s AND w.subject_id=ANY(%(subjects)s::uuid[])
        UNION SELECT r.input->>'subjectId',w.id FROM climb_requirements r JOIN climb_dependencies d ON d.requirement_id=r.id
            JOIN climb_work w ON w.id=d.work_id AND w.version_id=%(version)s
            WHERE r.version_id=%(version)s AND r.input->>'subjectId'=ANY(%(texts)s) AND left(r.kind,9)<>'omission:'
            AND d.generation={current_generation_sql('w')}''',
            {'source': version['source_id'], 'version': version['id'], 'subjects': sorted(subjects),
             'texts': sorted(subjects)}).fetchall():
        found.setdefault(row['subject'], set()).add(str(row['id']))
    return found


_lapsed_versions = {'at': None, 'ids': frozenset()}


def lapsed_versions(db, *, clock=time.monotonic):
    """The versions with any approval by a retired reviewer on a current fact: the only ones reconfirmable() can find
    anything in. Read once per RECONFIRM_REREAD_SECONDS for all sources (b9, 2026-11-20: reading each of ~90 automatic
    versions every window, nearly all with nothing lapsed, unpacked every decision request's input ~9 times a minute
    while the Hub activity panel timed out). A superset: reconfirmable() still decides each fact."""
    now = clock()
    if _lapsed_versions['at'] is None or now - _lapsed_versions['at'] >= RECONFIRM_REREAD_SECONDS:
        _lapsed_versions.update(at=now, ids=frozenset(str(row['version_id']) for row in db.execute('''
            SELECT DISTINCT f.version_id FROM retired_reviewers rr JOIN decisions d ON d.actor_id=rr.user_id
            AND d.decision='approved' JOIN facts f ON f.id=d.fact_id AND f.fact_sha256=d.fact_sha256
            WHERE NOT f.superseded AND NOT f.removed''').fetchall()))
    return _lapsed_versions['ids']


def reconfirm(db, version, *, clock=time.monotonic):
    """One paced batch of reconfirmations for an automatic source's version: the request id, or None.

    Recorded through deliver() as a system derivation ("Automatic: reconfirmed: ..."): it never lapses, it is never
    the stand-in for a later system delivery's submitter, and the retired reviewer's own decision stays as history.
    Whole subjects are taken while the climbs they wake fit this window's room; one subject larger than the room goes
    alone into an empty window."""
    key = str(version['id'])
    # Only a source that publishes automatically: one whose every record needs a person keeps those approvals open.
    if not db.execute("""SELECT 1 FROM sources s WHERE s.id=%s AND s.retired_at IS NULL
            AND """+approves_sql(), (version['source_id'],)).fetchone():
        return None
    if key not in lapsed_versions(db, clock=clock):
        return None  # No retired reviewer's approval on any current fact of this version: nothing to reconfirm.
    empty = _reconfirm_empty.get(key)
    if empty is not None and clock() - empty < RECONFIRM_WINDOW_SECONDS:
        return None
    recent = db.execute('''SELECT coalesce(sum((details->>'climbs')::int),0) n FROM audit WHERE resource_id=%s AND action=%s
        AND created_at>now()-make_interval(secs=>%s)''', (version['id'], RECONFIRMED, RECONFIRM_WINDOW_SECONDS)).fetchone()['n']
    room = RECONFIRM_CLIMBS - recent
    if room <= 0:
        return None
    listed = _reconfirm_list.get(key)
    fresh = not listed or clock() - listed['at'] >= RECONFIRM_REREAD_SECONDS
    if fresh:
        listed = _reconfirm_list[key] = {'at': clock(), 'facts': reconfirmable(db, version['id'], version['source_id'])}
    facts = listed['facts']
    if not facts:
        if fresh:
            _reconfirm_empty[key] = clock()
        return None  # Read empty, or this window's list is done: read again after RECONFIRM_REREAD_SECONDS.
    groups = {}
    for fact in facts:
        groups.setdefault(fact['reconfirm_subject'], []).append(fact)
    wakes = woken(db, version, [s for s in groups if s])
    chosen, climbs, subjects = [], set(), []
    for subject, group in groups.items():
        extra = wakes.get(subject, set()) - climbs
        if extra and len(climbs) + len(extra) > room and (chosen or recent):
            continue
        chosen += group
        climbs |= extra
        subjects.append(subject)
    # Taken from the list now: checked again, and whatever no longer qualifies is left for the next read.
    taken = set(subjects)
    listed['facts'] = [fact for fact in facts if fact['reconfirm_subject'] not in taken]
    if chosen:
        current = {str(fact['id']) for fact in reconfirmable(db, version['id'], version['source_id'], limit=None,
                                                             only=[str(fact['id']) for fact in chosen])}
        chosen = [fact for fact in chosen if str(fact['id']) in current]
    request = deliver(db, version, chosen, RECONFIRM_REASON) if chosen else None
    if request:
        audit(db, None, RECONFIRMED, version['id'], {'requestId': request, 'facts': len(chosen), 'climbs': len(climbs),
              'subjects': len(subjects), 'subjectIds': sorted(s for s in subjects if s)[:100], 'policy': RECONFIRM_POLICY})
    return request


def maintain(db):
    """One settled batch per source per pass, once its last delivery has landed."""
    versions = db.execute('''SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
        JOIN interpretation_runs r ON r.version_id=v.id
        WHERE v.current AND s.retired_at IS NULL AND ''' + approves_sql() + ''' AND v.sha256 IS NOT NULL
          AND NOT EXISTS(SELECT 1 FROM deliveries d WHERE d.version_id=v.id AND d.state NOT IN ('delivered','revoked','reviewed'))
          AND NOT EXISTS(SELECT 1 FROM decision_requests q WHERE q.source_id=s.id AND q.state='prepared')''').fetchall()
    # Read moments ago by the positions step of this same catalogue pass. A switch of operation mode changes what may
    # be approved without changing any source: a source checked just before it is looked at again at once, not after
    # RECHECK_SECONDS (2026-11-20, the switch to automatic).
    mode = current_mode(db)
    tokens = {key: (token, mode) for key, token in version_tokens(db, [version['id'] for version in versions], reuse=True).items()}
    for version in versions:
        key = str(version['id'])
        # Approvals that lapsed with a retired reviewer, on values the owner holds, are restored first, at their own pace.
        if reconfirm(db, version):
            _checked.pop(key, None)
            db.commit()
            continue
        checked = _checked.get(key)
        if checked and checked[1] == tokens.get(key) and time.monotonic() - checked[0] < RECHECK_SECONDS:
            continue
        found = clean_facts(db, version['id'])
        facts = paced(db, version['id'], found)
        if found and not facts:
            # Held back by automatic mode's pace: looked at again within a minute, not every pass.
            _checked[key] = (time.monotonic() - RECHECK_SECONDS + PACE_RETRY_SECONDS, tokens.get(key))
            continue
        if facts:
            request = deliver(db, version, facts, reason(db))
            audit(db, None, 'facts.auto_published', version['source_id'], {'requestId': request, 'count': len(facts)})
            # Its own delivery changes the token: the next pass publishes the next batch.
            _checked.pop(key, None)
        else:
            _checked[key] = (time.monotonic(), tokens.get(key))
        db.commit()
