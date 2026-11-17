"""Keep independent source readings out of one competing revision chain."""
from . import fact_revisions
from .db import audit

POLICY='reading-scoped-identity-observations-v1'


def origin(source_key,target,field):
    # The physical subject is bound separately. Its name/label/parent can be
    # stated independently in a photograph, catalogue and another edition.
    return str(source_key)+':'+target+':'+field


def eligible_sql():
    from .interpretation_publish import protected_sql
    # Retained delivery history grows with every source reading. Most current
    # facts already use reading-scoped observations. Find the remaining legacy
    # observations before testing per-fact approval payloads or resolving their
    # publications; neither lookup should run for already migrated facts.
    return '''WITH current_observations AS MATERIALIZED (
        SELECT f.id,f.field,r.observation_id FROM facts f
        JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        WHERE f.version_id=%s AND f.ready AND NOT f.superseded AND NOT f.removed
        ), legacy AS MATERIALIZED (
        SELECT current.id FROM current_observations current
        JOIN source_observation_identities o ON o.id=current.observation_id
        WHERE o.origin_key='identity:'||current.field
        )
        SELECT f.*,o.source_id,o.source_subject_id,r.id previous_delivery_revision,
          reading.source_key,reading.target,reading.interpretation_id,s.fact_visibility
        FROM legacy candidate JOIN facts f ON f.id=candidate.id
        JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        JOIN source_observation_identities o ON o.id=r.observation_id
        JOIN sources s ON s.id=o.source_id
        JOIN LATERAL (
          SELECT i.source_key,p.target,i.id interpretation_id
          FROM interpretation_publications p JOIN interpretation_units i ON i.id=p.interpretation_id
          WHERE p.fact_id=f.id AND p.target LIKE 'entity:%%'
          ORDER BY i.ordinal,p.target LIMIT 1
        ) reading ON true
        WHERE NOT ('''+protected_sql()+')'


def has_legacy(db,version_id):
    # Most sources have no legacy identities at all. Check the source-scoped
    # identity index before scanning retained fact revisions or taking a lock.
    # This is only a necessary condition: the migration still applies its exact
    # current-fact and review protections, and every pass checks again.
    return bool(db.execute('''SELECT 1 FROM source_observation_identities o
        JOIN versions v ON v.source_id=o.source_id
        WHERE v.id=%s AND o.origin_key LIKE 'identity:%%' LIMIT 1''',(version_id,)).fetchone())


def pending(db,version_id):
    if not has_legacy(db,version_id):
        return False
    return bool(db.execute('SELECT 1 FROM ('+eligible_sql()+') candidate LIMIT 1',(version_id,)).fetchone())


def refresh(db,version_id):
    if not has_legacy(db,version_id):
        return 0
    # Same lock order as review preparation and source advancement. Prepared
    # requests and all actual decisions retain their exact immutable hashes.
    db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE',(version_id,))
    rows=db.execute(eligible_sql()+' ORDER BY f.id LIMIT 128 FOR UPDATE OF f SKIP LOCKED',
                    (version_id,)).fetchall()
    for fact in rows:
        observation=fact_revisions.observation_id(db,str(fact['source_id']),str(fact['source_subject_id']),
            origin(fact['source_key'],fact['target'],fact['field']))
        updated=fact_revisions.materialize(db,fact,subject_id=str(fact['source_subject_id']),
            observation=observation,visibility=fact['fact_visibility'])
        if updated:
            audit(db,None,'interpretation.observation_scope_updated',fact['id'],
                {'policy':POLICY,'previousRevisionId':str(fact['previous_delivery_revision']),
                 'revisionId':updated['revisionId'],'observationId':observation,
                 'interpretationId':str(fact['interpretation_id']),
                 'sourceValuesChanged':False,'humanApprovalCreated':False})
    if rows:
        db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s',(version_id,))
        db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s",(version_id,))
    return len(rows)
