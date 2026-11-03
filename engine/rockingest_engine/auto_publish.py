"""Publish clean facts from reliable sources without waiting for a person.

Clean means every automatic check passed for the whole place. Anything flagged keeps the
whole place in review, and a small fixed sample of climbs and boulders also stays there so
a person keeps seeing what automation publishes. Decisions say "Automatic:" and create no
human approval. A guidebook PDF is reliable by default; a website needs turning on.
"""
from .db import audit
from .place_positions import BATCH, deliver

REASON = 'clean fact from a reliable source'
SAMPLE_ONE_IN = 20
# A sample must never withhold the structure everything else hangs from.
SAMPLED_KINDS = ('boulder', 'problem', 'route', 'pitch')


def clean_facts(db, version_id, limit=BATCH):
    return db.execute('''WITH flagged AS (SELECT DISTINCT subject_key FROM facts WHERE version_id=%(version)s AND NOT superseded AND NOT removed
            AND (NOT ready OR uncertain OR verification_note LIKE 'Open review finding%%' OR value->>'type'='source_alternatives'))
        SELECT f.* FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
        WHERE f.version_id=%(version)s AND f.ready AND NOT f.superseded AND NOT f.removed AND NOT f.uncertain
            AND f.delivery_revision_id IS NOT NULL AND f.inherited_decision_id IS NULL
            AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)
            -- A later approved revision of the same statement means this one has been overtaken.
            AND NOT EXISTS(SELECT 1 FROM source_fact_revisions later JOIN decisions d ON d.fact_id=later.fact_id AND d.fact_sha256=later.sha256
                AND d.decision='approved' WHERE later.observation_id=r.observation_id
                AND later.id IS DISTINCT FROM (r.payload->>'previousRevisionId')::uuid AND later.revision>=r.revision)
            AND f.subject_key NOT IN (SELECT subject_key FROM flagged)
            AND NOT (f.subject_kind=ANY(%(kinds)s) AND abs(hashtext(f.subject_key)::bigint)%%%(sample)s=0)
        ORDER BY f.id LIMIT %(limit)s''', {'version': version_id, 'kinds': list(SAMPLED_KINDS), 'sample': SAMPLE_ONE_IN, 'limit': limit}).fetchall()


def maintain(db):
    """One batch per finished source per pass, and only once its last delivery has landed."""
    versions = db.execute('''SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
        JOIN interpretation_runs r ON r.version_id=v.id AND r.state='complete'
        WHERE v.current AND s.retired_at IS NULL AND coalesce(s.auto_publish,s.kind='file') AND v.sha256 IS NOT NULL
          AND NOT EXISTS(SELECT 1 FROM deliveries d WHERE d.version_id=v.id AND d.state NOT IN ('delivered','revoked'))
          AND NOT EXISTS(SELECT 1 FROM decision_requests q WHERE q.source_id=s.id AND q.state='prepared')''').fetchall()
    for version in versions:
        facts = clean_facts(db, version['id'])
        if facts:
            request = deliver(db, version, facts, REASON)
            audit(db, None, 'facts.auto_published', version['source_id'], {'requestId': request, 'count': len(facts)})
        db.commit()
