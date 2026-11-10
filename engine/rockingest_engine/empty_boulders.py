"""Boulders with nothing on them are kept back from Rockexplorer until they have something.

User decision 2026-11-10 ("Hide until it has a problem"): 263 unnamed boulders without a single problem stood in the
owner (238 from guides: Penoita 148, pdurso 55, ...). Rockingest keeps such a boulder as a subject of its own, so a
later reading can still home a problem on it, but its statements are not delivered: a retract revision marked as
withheld goes to the owner while the facts stay live here. The moment a problem is homed on it or its printed name
is read, its current statements are delivered again.

Only a boulder nothing depends on is kept back: no climb or other subject under it, no other subject's parent
relation or topo naming it. A delivered problem, approach or topo can never lose its boulder this way.
"""
from . import fact_revisions

WITHHELD = 'Withheld until a problem is homed on it or its printed name is read (user decision 2026-11-10).'
REINSTATED = 'reinstated: it now has a problem or its printed name'
PLACEHOLDER = r'^\s*(?:unnamed|untitled|boulder|bloco|rock|pedra)?\s*(?:boulder|bloco)?\s*[#nº]*\s*[0-9a-z]{0,3}\s*$'


def _empty(db, version_id):
    """Boulder keys of this version that have no printed name and that nothing depends on."""
    return {row['key'] for row in db.execute(f"""SELECT e.key FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        WHERE e.version_id=%(version)s AND e.kind='boulder'
        AND NOT EXISTS(SELECT 1 FROM facts n WHERE n.subject_key=e.key AND n.field='name' AND NOT n.superseded AND NOT n.removed
            AND jsonb_typeof(n.value)='string' AND NOT (n.value#>>'{{}}') ~* %(placeholder)s)
        AND NOT EXISTS(SELECT 1 FROM entities c WHERE c.parent_key=e.key)
        AND NOT EXISTS(SELECT 1 FROM facts r WHERE r.version_id=e.version_id AND r.subject_key<>e.key AND NOT r.superseded AND NOT r.removed
            AND r.field='subject_relation' AND r.value->>'targetSourceSubjectId'=b.source_subject_id::text)
        AND NOT EXISTS(SELECT 1 FROM facts t WHERE t.version_id=e.version_id AND t.subject_key<>e.key AND NOT t.superseded AND NOT t.removed
            AND t.field='topo_feature' AND t.value->'subjectKeys' ? e.key)""",
        {'version': version_id, 'placeholder': PLACEHOLDER}).fetchall()}


def _facts(db, version_id, keys):
    return db.execute("""SELECT f.*,r.observation_id,r.payload->>'operation' AS delivered_operation,
            r.payload->>'retractionReason' AS delivered_reason,b.source_subject_id,s.fact_visibility,
            EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved') AS delivered
        FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        JOIN versions v ON v.id=f.version_id JOIN sources s ON s.id=v.source_id
        WHERE f.version_id=%s AND f.subject_key=ANY(%s) AND NOT f.superseded AND NOT f.removed ORDER BY f.id""",
                      (version_id, sorted(keys))).fetchall() if keys else []


def plan(db, version):
    """(facts to withhold, facts to deliver again). Read-only."""
    empty = _empty(db, version['id'])
    # Only what Rockexplorer actually holds is withdrawn: a statement whose current revision was approved for delivery.
    withhold = [fact for fact in _facts(db, version['id'], empty) if fact['delivered_operation'] == 'upsert' and fact['delivered']]
    withheld = {row['subject_key'] for row in db.execute("""SELECT DISTINCT f.subject_key FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        WHERE f.version_id=%s AND f.subject_kind='boulder' AND NOT f.superseded AND NOT f.removed
        AND r.payload->>'operation'='retract' AND r.payload->>'retractionReason'=%s""", (version['id'], WITHHELD)).fetchall()}
    reinstate = [fact for fact in _facts(db, version['id'], withheld - empty)
                 if fact['delivered_operation'] == 'retract' and fact['delivered_reason'] == WITHHELD]
    return withhold, reinstate


def apply(db, version):
    """Withhold what has nothing on it, deliver again what now has; returns the changed fact ids."""
    withhold, reinstate = plan(db, version)
    changed = []
    for fact in withhold:
        fact_revisions.materialize(db, {**fact, 'removed': True, 'verification_note': WITHHELD}, subject_id=str(fact['source_subject_id']),
                                   observation=str(fact['observation_id']), visibility=fact['fact_visibility'] or 'MEMBERS',
                                   successor=True, reason='withheld')
        changed.append(str(fact['id']))
    for fact in reinstate:
        fact_revisions.materialize(db, fact, subject_id=str(fact['source_subject_id']), observation=str(fact['observation_id']),
                                   visibility=fact['fact_visibility'] or 'MEMBERS', successor=True, reason=REINSTATED)
        changed.append(str(fact['id']))
    if changed:
        from .source_integrity import _deliver_batches
        _deliver_batches(db, version, changed)
    return changed
