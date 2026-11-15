"""Approve verified Raw Facts internally for RockSuite Climb assembly.

Clean means current independent checks passed for a fact and its required context.
Unrelated optional doubts do not hold independently verified climb requirements.
Other flagged details remain in review. Verified climbs are not withheld for arbitrary manual sampling
when the source authorizes automatic publication. Independently settled names and
parentage can progress while other details are reviewed. A book printing
that something is unknown is a clear reading, not a doubt. Decisions say "Automatic:" and
create no human approval. A guidebook PDF is reliable by default; a website needs turning on.
These decisions do not deliver Raw Facts; only a valid, sealed climb may leave Rockingest.
"""
import time

from .db import audit
from .place_positions import BATCH, deliver, version_tokens
from .publication_readiness import held_subjects_cte
from .climb_readiness import REQUIRED_FIELDS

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


def clean_facts(db, version_id, limit=BATCH):
    from .interpretation_publish import PUBLICATION_RECIPE, READINESS_POLICY
    from .current_publications import active_sql
    native_verified = '''EXISTS(SELECT 1 FROM interpretation_publications p
        JOIN current_native_roots n ON n.id=p.interpretation_id
        JOIN interpretation_checks c ON c.interpretation_id=p.interpretation_id
            AND c.target=p.target AND c.dependency_sha256=p.dependency_sha256 AND c.status='accepted'
        WHERE p.fact_id=f.id)'''
    return db.execute(f'''WITH RECURSIVE {held_subjects_cte('%(version)s')},
        current_native_roots AS MATERIALIZED (
            SELECT i.id FROM interpretation_units i WHERE i.version_id=%(version)s
            AND i.revision_id IS NOT NULL AND i.state<>'excluded' AND EXISTS(
                SELECT 1 FROM audit a WHERE a.resource_id=i.id AND a.action='interpretation.projection_updated'
                AND a.details->>'recipe'=%(publication_recipe)s AND a.details->>'revisionId'=i.revision_id::text
                AND a.details->>'readinessPolicy'=%(readiness_policy)s AND a.details->>'evidenceSha256'=i.evidence_blob)),
        flagged AS (SELECT DISTINCT subject_key FROM facts flagged_fact WHERE version_id=%(version)s AND NOT superseded AND NOT removed
            AND {doubt()} AND {active_sql('flagged_fact')})
        SELECT f.* FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
        WHERE f.version_id=%(version)s AND NOT f.superseded AND NOT f.removed
            AND (NOT {doubt('f.')} OR ({qualified_whereabouts()} AND {native_verified}))
            AND {active_sql()}
            -- Native publication already validates each target's current parent
            -- and feature closure. A different climb still being repaired in
            -- the same reading must not withhold this verified shared context.
            -- Legacy facts retain the whole-branch hold; stale projections and
            -- reopened checks cannot use the native exception.
            AND (NOT EXISTS(SELECT 1 FROM held_publication_subjects h WHERE h.subject_key=f.subject_key)
                OR {native_verified})
            AND f.delivery_revision_id IS NOT NULL AND f.inherited_decision_id IS NULL
            AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)
            -- A later approved revision of the same statement means this one has been overtaken.
            AND NOT EXISTS(SELECT 1 FROM source_fact_revisions later JOIN decisions d ON d.fact_id=later.fact_id AND d.fact_sha256=later.sha256
                AND d.decision='approved' WHERE later.observation_id=r.observation_id
                AND later.id IS DISTINCT FROM (r.payload->>'previousRevisionId')::uuid AND later.revision>=r.revision)
            AND (f.field=ANY(%(structure)s) OR f.subject_key NOT IN (SELECT subject_key FROM flagged)
                OR (f.field=ANY(%(climb_fields)s) AND {native_verified}))
        ORDER BY f.id LIMIT %(limit)s''', {'version': version_id,
                                            'publication_recipe': PUBLICATION_RECIPE, 'readiness_policy': READINESS_POLICY,
                                            'structure': list(STRUCTURE_FIELDS),
                                            'climb_fields': sorted(NATIVE_CLIMB_FIELDS), 'limit': limit}).fetchall()


def maintain(db):
    """One settled batch per source per pass, once its last delivery has landed."""
    versions = db.execute('''SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
        JOIN interpretation_runs r ON r.version_id=v.id
        WHERE v.current AND s.retired_at IS NULL AND coalesce(s.auto_publish,s.kind='file') AND v.sha256 IS NOT NULL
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
            request = deliver(db, version, facts, REASON)
            audit(db, None, 'facts.auto_published', version['source_id'], {'requestId': request, 'count': len(facts)})
            # Its own delivery changes the token: the next pass publishes the next batch.
            _checked.pop(key, None)
        else:
            _checked[key] = (time.monotonic(), tokens.get(key))
        db.commit()
