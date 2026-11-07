"""Withdraw retired automatic guesses through the ordinary revision ledger.

Original facts, approvals and evidence stay immutable. Only identifiable system
derivations are withdrawn; exact human decisions are left for source review.
"""
from . import fact_revisions

REASON = 'Import integrity repair: no source evidence for the guessed position or parent.'
OPERATIONS = ('its own place', 'its place within the sector is not known',
              'the boulders the guide locates beside it',
              'the map the guide links to, which places others in this sector')
# Every retired proximity rule, including the first one, which stated no target in its origin.
PARENT_ORIGINS = ('guide:subject_relation:sector:', 'guide:subject_relation:tree:', 'guide:subject_relation:current:',
                  'guide:subject_relation:nearby-sector')


def unsupported(fact):
    origin = fact['origin_key']
    if fact['recipe'] == 'source-guide-v1' and fact['field'] == 'subject_relation':
        return origin.startswith(PARENT_ORIGINS)
    if fact['recipe'] != 'source-sketch-georeference-v1' or fact['field'] != 'spatial_observation':
        return False
    operation = (fact['value'].get('normalization') or {}).get('operation') or ''
    return any(text in operation for text in OPERATIONS)


SECTOR_REASON = 'A place the guide files boulders under is a sector.'


def places_holding_boulders(db, version):
    """A reading can call a sector a place (a picnic park, a hillside) while filing the guide's boulders under it.

    What has boulders of the guide filed under it is a sector of the guide, whatever the page looks like,
    unless it is itself a boulder with climbs. Its kind is corrected the way label readings correct kinds.
    """
    from .label_nature import _become
    changed = []
    for entity in db.execute("""SELECT e.*,o.id AS subject_id FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        JOIN source_subject_identities o ON o.id=b.source_subject_id
        WHERE e.version_id=%s AND e.kind='place'
        AND EXISTS(SELECT 1 FROM entities child WHERE child.parent_key=e.key AND child.kind='boulder')
        AND NOT EXISTS(SELECT 1 FROM entities climb WHERE climb.parent_key=e.key AND climb.kind IN ('problem','route','pitch'))""",
        (version['id'],)).fetchall():
        changed += _become(db, entity, 'sector', SECTOR_REASON)
    if changed:
        from .label_nature import _deliver_changes
        _deliver_changes(db, version, changed)
    return changed


def repair(db, version):
    places_holding_boulders(db, version)
    rows = db.execute('''SELECT f.*,r.observation_id,r.payload->>'sourceSubjectId' AS source_subject_id,o.origin_key
        FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        JOIN source_observation_identities o ON o.id=r.observation_id
        WHERE f.version_id=%s AND f.recipe IN ('source-guide-v1','source-sketch-georeference-v1')
        AND NOT f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256
            AND coalesce(d.note,'') NOT LIKE 'Automatic:%%') ORDER BY f.id LIMIT 10001''', (version['id'],)).fetchall()
    if len(rows) > 10000:
        raise ValueError('source_integrity_repair_bound')
    changed = []
    for fact in [row for row in rows if unsupported(row)][:100]:
        db.execute('UPDATE facts SET removed=true,verification_note=%s WHERE id=%s', (REASON, fact['id']))
        fact_revisions.materialize(db, {**fact, 'removed': True, 'verification_note': REASON},
            subject_id=fact['source_subject_id'], observation=str(fact['observation_id']),
            visibility='MEMBERS', successor=True, reason=REASON)
        if fact['field'] == 'subject_relation':
            changed.append(fact['subject_key'])
    if changed:
        from .interpretation_publish import refresh_parent_projections
        refresh_parent_projections(db, version['id'], changed)
    pending = db.execute('''SELECT f.* FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
        WHERE f.version_id=%s AND f.removed AND f.verification_note=%s AND r.previous_revision_id IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256)
        ORDER BY f.id LIMIT 100''', (version['id'], REASON)).fetchall()
    if pending:
        from .place_positions import deliver
        deliver(db, version, pending, REASON)

