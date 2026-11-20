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


def pair(subject, other, mine_active, other_active, mine_newer):
    """(old, new) for one shared entity target, or None when neither side's relation is current."""
    if mine_active and other_active:
        return (other, subject) if mine_newer else (subject, other)
    if other_active:
        return subject, other
    if mine_active:
        return other, subject
    return None


def live(db, version_id, subject):
    from .current_publications import active_sql
    return bool(db.execute(LIVE_SQL.format(active=active_sql()), (str(version_id), str(subject))).fetchone()['live'])


def split_of(db, version_id, subject):
    """(old, new) when this subject is either side of a split whose old side is still read; else None."""
    subject = str(subject)
    for row in db.execute(PAIRS_SQL, {'version': str(version_id), 'subject': subject}).fetchall():
        found = pair(subject, row['other'], row['mine_active'], row['other_active'], row['mine_newer'])
        if not found:
            continue
        old, _new = found
        # The climb being assembled is read, so when it is the old side it is live by construction; still asked,
        # so a subject with nothing current is never held.
        if live(db, version_id, old):
            return found
    return None


def code(found):
    old, new = found
    return f'{SPLIT}:{old}→{new}'
