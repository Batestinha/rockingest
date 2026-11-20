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
import time

from .db import audit
from .place_positions import BATCH, deliver, version_tokens
from .publication_readiness import held_subjects_cte
from .climb_readiness import REQUIRED_FIELDS
from .operation_modes import AUTOMATIC_REASON, approves_doubts, approves_sql

REASON = 'clean fact from a reliable source'
# A source whose facts, decisions, deliveries and units are unchanged since its last check has
# nothing new to publish; it is looked at again only when one of them changes, or after this
# long (2026-11-09: every finished source was re-read every minute whenever any source wrote).
RECHECK_SECONDS = 1800
_checked = {}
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
    """Facts Rockingest approves itself. In automatic mode that is every ready reading whose
    technical work is finished: the doubts below are left to no person there."""
    from .interpretation_publish import PUBLICATION_RECIPE, READINESS_POLICY
    from .current_publications import active_sql
    from .retired_reviewers import lapsed
    return db.execute(f'''WITH RECURSIVE {held_subjects_cte('%(version)s')},
        unreviewed AS MATERIALIZED (
            SELECT f.id FROM facts f WHERE f.version_id=%(version)s
            AND NOT f.superseded AND NOT f.removed AND f.ready
            AND f.delivery_revision_id IS NOT NULL AND f.inherited_decision_id IS NULL
            -- A reviewer's own reading waits for that person's approval of the climb
            -- proposal showing it; it is never approved as a system derivation.
            AND (%(everything)s OR f.recipe<>'reviewer-edit-v1')
            AND (%(subjects)s::uuid[] IS NULL OR EXISTS(SELECT 1 FROM source_entity_bindings b
                WHERE b.entity_key=f.subject_key AND b.source_subject_id=ANY(%(subjects)s::uuid[])))
            -- Only approvals by a reviewer whose authority ended: the source's own review decides again.
            AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND NOT {lapsed('d')})),
        candidates AS MATERIALIZED (
        SELECT f.* FROM unreviewed u JOIN facts f ON f.id=u.id
            JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
        WHERE (%(everything)s OR NOT {doubt('f.')} OR {qualified_whereabouts()})
            AND {active_sql()}
            -- A person edited this observation: an automatic reading never replaces their value.
            AND NOT EXISTS(SELECT 1 FROM source_fact_revisions edited JOIN facts edit ON edit.id=edited.fact_id
                WHERE edited.observation_id=r.observation_id AND edit.recipe='reviewer-edit-v1' AND edit.id<>f.id
                AND NOT edit.superseded)
            -- A later approved revision of the same statement means this one has been overtaken.
            AND NOT EXISTS(SELECT 1 FROM source_fact_revisions later JOIN decisions d ON d.fact_id=later.fact_id AND d.fact_sha256=later.sha256
                AND d.decision='approved' AND NOT {lapsed('d')} WHERE later.observation_id=r.observation_id
                AND later.id IS DISTINCT FROM (r.payload->>'previousRevisionId')::uuid AND later.revision>=r.revision)),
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
        SELECT f.* FROM candidates f LEFT JOIN native_verified n ON n.fact_id=f.id
            LEFT JOIN settled_readings s ON s.subject_key=f.subject_key
        WHERE (%(everything)s OR NOT {doubt('f.')} OR n.fact_id IS NOT NULL)
            -- CASE makes the existing native exception operational: a verified
            -- candidate need not first expand the entire source's legacy holds.
            -- The fallback retains those holds for every unverified/legacy fact.
            AND CASE WHEN n.fact_id IS NOT NULL OR s.subject_key IS NOT NULL THEN true ELSE
                NOT EXISTS(SELECT 1 FROM held_publication_subjects h WHERE h.subject_key=f.subject_key) END
            AND CASE WHEN f.field=ANY(%(structure)s) THEN true
                WHEN f.field=ANY(%(climb_fields)s) AND (n.fact_id IS NOT NULL OR s.subject_key IS NOT NULL) THEN true
                WHEN %(everything)s THEN true
                ELSE f.subject_key NOT IN (SELECT subject_key FROM flagged) END
        ORDER BY f.id LIMIT %(limit)s''', {'version': version_id,
                                            'publication_recipe': PUBLICATION_RECIPE, 'readiness_policy': READINESS_POLICY,
                                            'structure': list(STRUCTURE_FIELDS),
                                            'climb_fields': sorted(NATIVE_CLIMB_FIELDS), 'limit': limit,
                                            'subjects':subjects, 'everything': approves_doubts(db)}).fetchall()


def reason(db):
    """The note on the decisions: automatic mode's approvals are told apart from clean-fact ones."""
    return AUTOMATIC_REASON if approves_doubts(db) else REASON


def review_context(db,version,subjects):
    """Apply existing automatic review authority to one climb's exact context.

    The source-wide upkeep loop can be busy with another source. Independent
    native checks still decide eligibility; this adds no acceptance exception.
    An active human review, source hold or pause retains its existing authority.
    """
    if not subjects:return False
    eligible=db.execute('''SELECT 1 FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND v.current AND s.retired_at IS NULL
        AND s.climb_workflow='requirements-v1' AND '''+approves_sql()+'''
        AND v.sha256 IS NOT NULL AND NOT (SELECT paused FROM settings WHERE id=1)
        AND NOT EXISTS(SELECT 1 FROM decision_requests q WHERE q.source_id=s.id AND q.state='prepared')
        AND NOT EXISTS(SELECT 1 FROM deliveries d WHERE d.version_id=v.id AND d.state NOT IN ('delivered','revoked','reviewed'))
        AND NOT EXISTS(SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=s.id AND h.released_at IS NULL)''',
        (version['id'],)).fetchone()
    if not eligible or not clean_facts(db,version['id'],limit=1,subjects=subjects):return False
    if not db.execute('SELECT id FROM versions WHERE id=%s AND current FOR NO KEY UPDATE SKIP LOCKED',(version['id'],)).fetchone():
        raise ValueError('climb_review_source_busy')
    facts=clean_facts(db,version['id'],subjects=subjects)
    request=deliver(db,version,facts,reason(db))
    if request:
        audit(db,None,'facts.auto_published',version['source_id'],{'requestId':request,'count':len(facts),
            'scope':'climb-context','subjectIds':sorted(subjects)})
    return bool(request)


def maintain(db):
    """One settled batch per source per pass, once its last delivery has landed."""
    versions = db.execute('''SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
        JOIN interpretation_runs r ON r.version_id=v.id
        WHERE v.current AND s.retired_at IS NULL AND ''' + approves_sql() + ''' AND v.sha256 IS NOT NULL
          AND NOT EXISTS(SELECT 1 FROM deliveries d WHERE d.version_id=v.id AND d.state NOT IN ('delivered','revoked','reviewed'))
          AND NOT EXISTS(SELECT 1 FROM decision_requests q WHERE q.source_id=s.id AND q.state='prepared')''').fetchall()
    # Read moments ago by the positions step of this same catalogue pass.
    tokens = version_tokens(db, [version['id'] for version in versions], reuse=True)
    for version in versions:
        key = str(version['id'])
        checked = _checked.get(key)
        if checked and checked[1] == tokens.get(key) and time.monotonic() - checked[0] < RECHECK_SECONDS:
            continue
        facts = clean_facts(db, version['id'])
        if facts:
            request = deliver(db, version, facts, reason(db))
            audit(db, None, 'facts.auto_published', version['source_id'], {'requestId': request, 'count': len(facts)})
            # Its own delivery changes the token: the next pass publishes the next batch.
            _checked.pop(key, None)
        else:
            _checked[key] = (time.monotonic(), tokens.get(key))
        db.commit()
