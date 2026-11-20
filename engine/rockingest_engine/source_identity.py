"""One interpretation entity read as two source subjects: the climb is held, never assembled (2026-11-20).

A re-read of a page can bind one entity of its interpretation to a new source subject. In the verified projection the
claims that changed move to the new subject while the unchanged ones stay active on the old one. Cabo da Roca's image
root 98f02c7d holds entity largo-superior's description, grade and height on pitch subject f6c6f691, and its parent
relation to the route "Não leves tudo a peito" on subject 7f2939e6, whose only facts are that relation. The old subject
assembled as a parentless pitch and failed. The new one would have been delivered without its grade, description and
height: a silent completeness gap. A census found 554 such pairs in 17 sources. In 243 the old subject still has
active facts, and in 149 it holds fields the new one lacks. None was delivered incomplete.

Until the projection keeps one subject per entity, a climb whose own subject is either side of such a pair is held as
``source_identity_split:<old>→<new>``. A pair whose old subject has no active fact left is a finished handoff, and is
never held. Only relation publications (``entity:`` targets) name the entity, so an entity with no relation fact is not
seen here.
"""
import logging

SPLIT = 'source_identity_split'

# The subject's relation publications, by (root, entity target), against the other subjects published there.
PAIRS_SQL = '''WITH mine AS (SELECT cp.interpretation_id root,cp.target,f.created_at,
        (h.active_fact_ids ? cp.fact_id::text) active
    FROM source_entity_bindings b JOIN facts f ON f.subject_key=b.entity_key AND f.version_id=%(version)s
        AND NOT f.superseded AND NOT f.removed
    JOIN interpretation_publications cp ON cp.fact_id=f.id AND cp.target LIKE 'entity:%%'
    JOIN interpretation_projection_heads h ON h.interpretation_id=cp.interpretation_id
    WHERE b.source_subject_id=%(subject)s),
  targets AS (SELECT root,target,bool_or(active) active,max(created_at) latest FROM mine GROUP BY 1,2),
  others AS (SELECT t.root,t.target,b.source_subject_id subject,bool_or(h.active_fact_ids ? cp.fact_id::text) active,
        max(f.created_at) latest
    FROM targets t JOIN interpretation_publications cp ON cp.interpretation_id=t.root AND cp.target=t.target
    JOIN facts f ON f.id=cp.fact_id AND f.version_id=%(version)s AND NOT f.superseded AND NOT f.removed
    JOIN source_entity_bindings b ON b.entity_key=f.subject_key AND b.source_subject_id<>%(subject)s
    JOIN interpretation_projection_heads h ON h.interpretation_id=cp.interpretation_id GROUP BY 1,2,3)
SELECT o.subject::text other,t.active mine_active,o.active other_active,t.latest>o.latest mine_newer,t.target
FROM targets t JOIN others o USING (root,target) WHERE t.active OR o.active ORDER BY t.target,o.subject LIMIT 50'''

# A subject is still read while any of its facts is current (current_publications.active_sql).
LIVE_SQL = '''SELECT EXISTS(SELECT 1 FROM source_entity_bindings b JOIN facts f ON f.subject_key=b.entity_key
    WHERE f.version_id=%s AND b.source_subject_id=%s AND NOT f.superseded AND NOT f.removed AND {active}) AS live'''
# ... and still holds a reading's attributes while a fact of it is active in a verified projection. A fact no reading
# published (a derivation such as grade_system) follows its reading and is derived again for the new subject.
PUBLISHED_SQL = '''SELECT EXISTS(SELECT 1 FROM source_entity_bindings b JOIN facts f ON f.subject_key=b.entity_key
    JOIN interpretation_publications cp ON cp.fact_id=f.id
    JOIN interpretation_projection_heads ch ON ch.interpretation_id=cp.interpretation_id AND ch.active_fact_ids ? f.id::text
    WHERE f.version_id=%s AND b.source_subject_id=%s AND NOT f.superseded AND NOT f.removed) AS live'''


# A reading the interpretation that read it no longer projects: every fact it published there is inactive, and only
# statements derived from that reading are left (roped_grades writes grade_system under the reading's recipe, with no
# publication of its own). Cabo da Roca pitch 27718fd4 (2026-11-20) assembled from its grade_system alone, parentless,
# and waited for a route for good. It is no climb definition: it waits as one (source_definition_pending).
RETIRED_SQL = '''SELECT coalesce(bool_or(published) AND NOT bool_or(active) AND bool_or(NOT published AND recipe=%(recipe)s)
        AND NOT bool_or(NOT published AND recipe<>%(recipe)s), false) AS retired
    FROM (SELECT f.recipe,EXISTS(SELECT 1 FROM interpretation_publications cp WHERE cp.fact_id=f.id) published,
            EXISTS(SELECT 1 FROM interpretation_publications cp LEFT JOIN interpretation_projection_heads ch
                ON ch.interpretation_id=cp.interpretation_id
                WHERE cp.fact_id=f.id AND (ch.interpretation_id IS NULL OR ch.active_fact_ids ? f.id::text)) active
        FROM source_entity_bindings b JOIN facts f ON f.subject_key=b.entity_key
        WHERE f.version_id=%(version)s AND b.source_subject_id=%(subject)s AND NOT f.superseded AND NOT f.removed) mine'''


def retired_reading(db, version_id, subject):
    """Whether only derivations of a reading its interpretation no longer projects keep this subject current."""
    from .knowledge import RECIPE
    return bool(db.execute(RETIRED_SQL, {'version': str(version_id), 'subject': str(subject), 'recipe': RECIPE}).fetchone()['retired'])


def pair(subject, other, mine_active, other_active, mine_newer):
    """(old, new) for one shared entity target, or None when neither side's relation is current."""
    if mine_active and other_active:
        return (other, subject) if mine_newer else (subject, other)
    if other_active:
        return subject, other
    if mine_active:
        return other, subject
    return None


def live(db, version_id, subject, *, published=False):
    from .current_publications import active_sql
    sql = PUBLISHED_SQL if published else LIVE_SQL.format(active=active_sql())
    return bool(db.execute(sql, (str(version_id), str(subject))).fetchone()['live'])


def split_of(db, version_id, subject):
    """(old, new) when this subject is either side of a split that still matters; else None.

    The old side is held while anything of it is current: it is a duplicate of the new one. The new side is held only
    while the old one still holds a reading's attributes in a verified projection, which once re-keyed
    (current_publications.advance) it no longer does."""
    subject = str(subject)
    for row in db.execute(PAIRS_SQL, {'version': str(version_id), 'subject': subject}).fetchall():
        found = pair(subject, row['other'], row['mine_active'], row['other_active'], row['mine_newer'])
        if not found:
            continue
        old, _new = found
        if live(db, version_id, old, published=old != subject):
            return found
    return None


def code(found):
    old, new = found
    return f'{SPLIT}:{old}→{new}'


# Projections that already split an entity before advance() kept one subject per entity: each such root of a current
# version is projected again once per revision (interpretation_publish.reconcile), a few per pass.
REKEYED = 'interpretation.identity_rekeyed'
# A root that cannot be projected again is recorded once per revision and passed over: it never stalls the versions after
# it, and never rolls back the completion pass it runs in (contract session's review, 2026-11-20).
FAILED = 'interpretation.identity_rekey_failed'
DONE = 'identity-rekey-v1'
ROOTS_PER_PASS = 2
PASS_SECONDS = 60
SPLIT_ROOTS_SQL = '''WITH pub AS MATERIALIZED (SELECT cp.interpretation_id root,cp.target,b.source_subject_id subject,
        (h.active_fact_ids ? cp.fact_id::text) active
    FROM interpretation_units i JOIN interpretation_projection_heads h ON h.interpretation_id=i.id
    JOIN interpretation_publications cp ON cp.interpretation_id=i.id
    JOIN facts f ON f.id=cp.fact_id AND NOT f.superseded AND NOT f.removed
    JOIN source_entity_bindings b ON b.entity_key=f.subject_key
    WHERE i.version_id=%(version)s AND i.state<>'excluded' AND i.revision_id IS NOT NULL),
  rel AS (SELECT root,target,subject,bool_or(active) active FROM pub WHERE target LIKE 'entity:%%' GROUP BY 1,2,3)
SELECT DISTINCT o.root FROM rel o JOIN rel n ON n.root=o.root AND n.target=o.target AND n.subject<>o.subject AND n.active
WHERE EXISTS(SELECT 1 FROM pub p WHERE p.root=o.root AND p.subject=o.subject AND p.active) AND (NOT o.active OR o.subject<n.subject)
AND NOT EXISTS(SELECT 1 FROM interpretation_units i JOIN audit a ON a.resource_id=i.id AND a.action=ANY(%(actions)s)
    AND a.details->>'revisionId'=i.revision_id::text WHERE i.id=o.root)
ORDER BY o.root LIMIT 200'''
_last = {'at': None}


def maintain(db, *, clock=None):
    """Once per current version: project again each root that still splits an entity, then mark the version done."""
    import time
    from .db import audit
    from .interpretation_publish import reconcile
    now = (clock or time.monotonic)()
    if _last['at'] is not None and now - _last['at'] < PASS_SECONDS:
        return 0
    _last['at'] = now
    version = db.execute('''SELECT v.id FROM versions v WHERE v.current AND NOT EXISTS(SELECT 1 FROM climb_work_events e
        WHERE e.version_id=v.id AND e.event_key=%s) ORDER BY v.id LIMIT 1''', (DONE,)).fetchone()
    if not version:
        return 0
    roots = [r['root'] for r in db.execute(SPLIT_ROOTS_SQL, {'version': version['id'], 'actions': [REKEYED, FAILED]}).fetchall()]
    if not roots:
        db.execute('INSERT INTO climb_work_events(version_id,event_key) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                   (version['id'], DONE))
        return 0
    done = 0
    for root in roots[:ROOTS_PER_PASS]:
        row = db.execute('SELECT * FROM interpretation_units WHERE id=%s FOR UPDATE SKIP LOCKED', (root,)).fetchone()
        if not row:
            continue
        try:
            with db.transaction():
                reconcile(db, row, force=True)
                audit(db, None, REKEYED, row['id'], {'revisionId': str(row['revision_id']), 'versionId': str(version['id']),
                      'policy': DONE, 'meaning': 'Project the verified checks again so one entity keeps one subject; no reading or decision changed.'})
            done += 1
        except Exception as error:  # noqa: BLE001 - one root's failure is recorded, never the pass's
            logging.getLogger(__name__).warning('identity re-key of root %s failed: %s', row['id'], type(error).__name__)
            audit(db, None, FAILED, row['id'], {'revisionId': str(row['revision_id']), 'versionId': str(version['id']),
                  'policy': DONE, 'error': f'{type(error).__name__}: {error}'[:500]})
    return done
