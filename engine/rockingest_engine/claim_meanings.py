"""Version specific field meanings without rechecking unrelated source work."""
from .db import audit,digest

LEGACY_POLICY='climbing-protection-meaning-v1'
POLICY='climbing-field-meanings-v2'
FIELD_POLICIES={'protection':LEGACY_POLICY,'hazard':'climbing-hazard-meaning-v1'}
DEFINITIONS={'protection':
    'Climbing protection: fixed anchors, bolts, natural/traditional gear, crashpads, '
    'their condition or required climbing safety equipment. This field does not '
    'mean environmental conservation, protected-site status, brushing ethics or '
    'other site-care restrictions. Preserve those meanings as source_attribute '
    'with their actual source heading, rather than changing or discarding them.',
    'hazard':
    'A source-supported danger, exposure or safety warning. Preserve its exact '
    'qualifiers; do not invent danger, severity or an injury mechanism. A climbing '
    'characteristic, difficulty qualifier or body-size/reach dependency (for '
    'example MORPHO!) is not by itself a safety warning. Retain that information '
    'as source_attribute under its actual source heading or literal qualifier, '
    'and preserve any separately supported hazard. Punctuation or an exclamation '
    'mark alone does not establish a danger.'}
GUIDANCE='''Judge field meaning as well as literal support. A matching quotation
does not establish that the chosen category is correct. Preserve geology and
physical rock characteristics in their appropriate source attributes. A rock
characteristic can also warrant a separate faithful hazard note; retain qualifiers
such as sometimes and never invent injury mechanisms or severity. Conditions,
site-care rules and protected-site status must keep their own meaning rather than
being forced into an unrelated available canonical field.'''


def pin(packet):
    value={'policy':POLICY,'fields':DEFINITIONS}
    return packet if packet.get('claimFieldMeanings')==value else {**packet,'claimFieldMeanings':value}


def dependencies(values,graph,packet):
    context=packet.get('claimFieldMeanings',{})
    if context.get('policy') not in (LEGACY_POLICY,POLICY):return values
    result=dict(values)
    for claim in graph['claims']:
        meaning=context.get('fields',{}).get(claim['field'])
        target='claim:'+claim['id']
        if meaning and target in result:
            # Extending the vocabulary must not invalidate an unchanged field's
            # exact native acceptance, including retained legacy packets.
            result[target]=digest({'dependency':result[target],'fieldMeaning':meaning,
                                   'policy':FIELD_POLICIES.get(claim['field'],context['policy'])})
    return result


def refresh(db,version_id):
    """Completed old readings receive a native review of affected claims only."""
    import json
    from . import blobs,knowledge as k
    from .interpretation import graph_for,check_status,next_review
    rows=db.execute('''SELECT i.* FROM interpretation_units i WHERE i.version_id=%s
        AND i.state='complete' AND NOT EXISTS(SELECT 1 FROM units u
            WHERE u.input->>'rootId'=i.id::text AND u.receipt IS NULL)
        AND EXISTS(SELECT 1 FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
            WHERE p.interpretation_id=i.id AND f.field=ANY(%s) AND f.ready
            AND NOT f.superseded AND NOT f.removed)
        AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id
            AND a.action='interpretation.claim_meanings_reviewed' AND a.details->>'policy'=%s
            AND a.details->>'revisionId'=i.revision_id::text)
        ORDER BY i.ordinal LIMIT 8 FOR UPDATE OF i SKIP LOCKED''',
        (version_id,list(DEFINITIONS),POLICY)).fetchall()
    queued=0
    for row in rows:
        graph=graph_for(db,row);packet=pin(json.loads(blobs.read(row['evidence_blob'])))
        deps,checks=check_status(db,row,graph,packet)
        targets=['claim:'+c['id'] for c in graph['claims'] if c['field'] in DEFINITIONS
                 and checks.get('claim:'+c['id'])!='accepted']
        if targets:
            next_review(db,row,packet,graph,scope=targets,cycle=POLICY,
                instructions=GUIDANCE+'\nApply the supplied claimFieldMeanings to these claims. '
                'Verify the category without rewriting supported source wording or unrelated geometry.')
            db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s",(version_id,))
            db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s',(version_id,))
            queued+=1
        audit(db,None,'interpretation.claim_meanings_reviewed',row['id'],{
            'policy':POLICY,'revisionId':str(row['revision_id']),'targets':targets,
            'candidateChanged':False,'nativeChecksAuthored':False,'humanApprovalCreated':False})
    return queued
