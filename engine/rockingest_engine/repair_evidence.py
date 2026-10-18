"""Recover exact native step evidence without changing a paid request."""
from uuid import UUID


def missing_images(packet,evidence):
    from .image_sources import attached,original
    images={a['id']:a for a in packet['anchors'] if a['kind']=='image'}
    supplied={original(a) for a in attached(packet)}
    return [ref for ref in evidence or () if ref in images and original(images[ref]) not in supplied]


def identifier(value):
    try:return str(UUID(str(value)))
    except (ValueError,TypeError,AttributeError):return None


def for_unit(db,unit,seen=()):
    data=unit['input']
    if data.get('evidenceScope') is not None:return data['evidenceScope']
    scope=set(data.get('scope') or [])
    if not scope or str(unit['id']) in seen or len(seen)>=3:return None
    seen=(*seen,str(unit['id']))
    recipe=identifier(data.get('recipeId'))
    if recipe:
        native=db.execute('''SELECT r.instructions FROM interpretation_recipes r
            JOIN units u ON u.id=r.work_id WHERE r.id=%s AND r.version_id=%s
            AND r.interpretation_id::text=%s AND u.kind='diagnose_interpretation'
            AND u.receipt->'diagnosis'=r.instructions''',
            (recipe,unit['version_id'],data['rootId'])).fetchone()
        if native:
            steps=native['instructions']['steps']
            matches=[(n,s) for n,s in enumerate(steps) if set(s['targets'])==scope]
            exact=[s for n,s in matches if steps[n+1:]==(data.get('repairPlan') or [])]
            if len(exact)==1:return exact[0]['evidence']
            # Invalid native steps can have been filtered before queuing. A
            # unique matching scope still identifies its exact source request.
            if len(matches)==1:return matches[0][1]['evidence']
    cycle=identifier(data.get('cycle'))
    if cycle:
        parent=db.execute('''SELECT input FROM units WHERE id=%s AND version_id=%s
            AND input->>'rootId'=%s AND kind='review_interpretation'
            AND receipt IS NOT NULL''',(cycle,unit['version_id'],data['rootId'])).fetchone()
        remaining=(parent or {}).get('input',{}).get('repairPlan') or []
        if (remaining and set(remaining[0]['targets'])==scope
                and remaining[1:]==(data.get('repairPlan') or [])):
            return remaining[0]['evidence']
    revision=identifier(data.get('revisionId'))
    if unit['kind']=='review_interpretation' and revision:
        origin=db.execute('''SELECT u.* FROM interpretation_revisions r JOIN units u ON u.id=r.work_id
            WHERE r.id=%s AND r.interpretation_id::text=%s AND u.version_id=%s
            AND u.kind='repair_interpretation' ''',
            (revision,data['rootId'],unit['version_id'])).fetchone()
        if (origin and set(origin['input'].get('scope') or [])==scope
                and (origin['input'].get('repairPlan') or [])==(data.get('repairPlan') or [])):
            return for_unit(db,origin,seen)
    return None
