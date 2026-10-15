"""Keep webpage image interpretation separate from its written-entry work."""
from .db import add_unit, audit, schedule_next

RECIPE = 'web-image-evidence-scope-v1'
EDITABLE = '''NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id)
    AND NOT EXISTS(SELECT 1 FROM decision_requests r WHERE r.state='prepared'
        AND r.input->'body'->>'runId'=f.version_id::text AND EXISTS(
            SELECT 1 FROM jsonb_array_elements(r.input->'body'->'decisions') d
            WHERE d->>'factSha256'=f.fact_sha256))'''
ELIGIBLE = '''u.kind='verify' AND u.receipt->'assessment'->>'accepted'='true'
    AND u.input->>'evidenceScope'='image' AND u.input ? 'webEvidence'
    AND u.input ? 'candidateBlob' AND NOT (u.input ? 'imageScopeCheck')
    AND EXISTS(SELECT 1 FROM facts f WHERE f.unit_id=u.id AND f.ready
        AND NOT f.superseded AND NOT f.removed AND f.field NOT IN ('name','parent','source_label')
        AND f.citation->'locator'->>'region' IS NULL AND ''' + EDITABLE + ''')
    AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.action='evidence.image_scope_check'
        AND a.resource_id=u.id AND a.details->>'recipe'=%s)'''


def validate(raw, data):
    """Reject copied prose; the correcting agent chooses the revised candidate.

    Entity citations remain available for identity and containment. Attribute
    facts in an image unit must instead identify supporting image pixels, even
    when their words also occur in the page's text layer.
    """
    if data.get('evidenceScope') != 'image' or not data.get('webEvidence'):
        return
    copied = [f"{entity['ref']} facts[{index}] ({fact['field']})"
              for entity in raw['entities'] for index, fact in enumerate(entity['facts'])
              if fact.get('region') is None]
    if copied:
        raise ValueError('extraction_image_scope: text-only attributes in image work: ' + ', '.join(copied[:12]) +
                         '. Written page entries have separate extraction and review. Remove these copied attributes; '
                         'do not invent image regions for surrounding prose. Keep necessary cited identity/parent '
                         'entities, and only visible attributes whose evidence-region centres fall inside TARGET VISUAL REGION. '
                         'Keep complete marking boxes even when their edges cross a subdivision boundary. '
                         'An image without meaningful markings may have no attribute facts.')


def pending_count(db, version_id):
    return db.execute('SELECT count(*) AS n FROM units u WHERE u.version_id=%s AND ' + ELIGIBLE,
                      (version_id, RECIPE)).fetchone()['n']


def schedule(db):
    rows = db.execute('''SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL AND ''' + ELIGIBLE + '''
        ORDER BY u.ordinal LIMIT 8 FOR UPDATE OF v,u SKIP LOCKED''', (RECIPE,)).fetchall()
    for unit in rows:
        targets = [str(f['id']) for f in db.execute('''SELECT f.id FROM facts f WHERE f.unit_id=%s
            AND NOT f.superseded AND NOT f.removed AND ''' + EDITABLE, (unit['id'],)).fetchall()]
        child = add_unit(db, unit['version_id'], 'verify', f'{RECIPE}:{unit["id"]}',
                         {**unit['input'], 'imageScopeCheck': RECIPE, 'targetIds': targets,
                          'repairRound': 0, 'repairCandidates': []})
        if targets:
            db.execute('UPDATE facts SET ready=false WHERE id=ANY(%s::uuid[])', (targets,))
        audit(db, None, 'evidence.image_scope_check', unit['id'],
              {'recipe': RECIPE, 'childUnit': child, 'targetIds': targets,
               'summary': 'Rechecking webpage image interpretation that copied written-entry attributes.'})
        schedule_next(db, unit['version_id'])
