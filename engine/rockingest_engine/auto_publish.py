"""Publish clean facts from reliable sources without waiting for a person.

Clean means every automatic check passed for the whole place. Anything flagged keeps the
place's details in review, and a small fixed sample of climbs and boulders also stays there
so a person keeps seeing what automation publishes. What a place is called and where it
belongs always goes through, so nothing below it is left without a parent. A book printing
that something is unknown is a clear reading, not a doubt. Decisions say "Automatic:" and
create no human approval. A guidebook PDF is reliable by default; a website needs turning on.
"""
import time

from .db import audit
from .place_positions import BATCH, deliver, version_tokens
from .publication_readiness import held_subjects_cte

REASON = 'clean fact from a reliable source'
SAMPLE_ONE_IN = 20
# A source whose facts, decisions, deliveries and units are unchanged since its last check has
# nothing new to publish; it is looked at again only when one of them changes, or after this
# long (2026-11-09: every finished source was re-read every minute whenever any source wrote).
RECHECK_SECONDS = 1800
_checked = {}
# A sample must never withhold the structure everything else hangs from.
SAMPLED_KINDS = ('boulder', 'problem', 'route', 'pitch')
# What everything else hangs from. A flag on another field of a place never holds these back.
STRUCTURE_FIELDS = ('name', 'source_name', 'source_label', 'subject_relation', 'map_position', 'spatial_observation')


def doubt(fact=''):
    """A fact that needs a person. The book printing that it does not know ("Desc.", "****"),
    with no value and nothing to choose between, is a clear reading rather than a doubt."""
    alternatives = f"coalesce({fact}value->>'type','')='source_alternatives'"
    return f"""(NOT {fact}ready OR coalesce({fact}verification_note,'') LIKE 'Open review finding%%'
        OR (({fact}uncertain OR {alternatives}) AND NOT ({alternatives}
            AND {fact}value->'value'='null'::jsonb AND coalesce({fact}value->'alternatives','[]'::jsonb)='[]'::jsonb)))"""


def clean_facts(db, version_id, limit=BATCH):
    return db.execute(f'''WITH RECURSIVE {held_subjects_cte('%(version)s')},
        flagged AS (SELECT DISTINCT subject_key FROM facts WHERE version_id=%(version)s AND NOT superseded AND NOT removed
            AND {doubt()})
        SELECT f.* FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
        WHERE f.version_id=%(version)s AND NOT f.superseded AND NOT f.removed AND NOT {doubt('f.')}
            AND NOT EXISTS(SELECT 1 FROM held_publication_subjects h WHERE h.subject_key=f.subject_key)
            AND f.delivery_revision_id IS NOT NULL AND f.inherited_decision_id IS NULL
            AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)
            -- A later approved revision of the same statement means this one has been overtaken.
            AND NOT EXISTS(SELECT 1 FROM source_fact_revisions later JOIN decisions d ON d.fact_id=later.fact_id AND d.fact_sha256=later.sha256
                AND d.decision='approved' WHERE later.observation_id=r.observation_id
                AND later.id IS DISTINCT FROM (r.payload->>'previousRevisionId')::uuid AND later.revision>=r.revision)
            AND (f.field=ANY(%(structure)s) OR (f.subject_key NOT IN (SELECT subject_key FROM flagged)
                AND NOT (f.subject_kind=ANY(%(kinds)s) AND abs(hashtext(f.subject_key)::bigint)%%%(sample)s=0)))
        ORDER BY f.id LIMIT %(limit)s''', {'version': version_id, 'kinds': list(SAMPLED_KINDS), 'sample': SAMPLE_ONE_IN,
                                            'structure': list(STRUCTURE_FIELDS), 'limit': limit}).fetchall()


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
