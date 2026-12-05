"""Keep a publisher-listed cliff association separate from drawing and location proof."""
from hashlib import sha256

from . import blobs, guide_cliff_admission, operation_modes, semantics, source_imports
from .db import digest,foreground_unit


RECIPE = 'publisher-local-cliff-association-v1'
NOTE = 'Printed cliff association requires independent review'
UNIT = 'guide_panel_cliff_association'


def bound_proof(version,section,proof):
    return {'sourceId':str(version['source_id']),'editionId':str(version['id']),'originalSha256':version['sha256'],
            'section':section,**proof}


def approved_position_exists(db,version,subject):
    # Keep an accepted reading and any current explicit decision in its
    # existing lifecycle. This first association carries no revision override.
    return db.execute('''SELECT 1 FROM climb_outbox o WHERE o.source_id=%s AND o.version_id=%s
        AND o.state IN ('delivered','pending','waiting') AND EXISTS (
            SELECT 1 FROM jsonb_array_elements(o.payload->'records') r WHERE r->>'id'=o.climb_id
            AND r->'fields'->'sources' @> jsonb_build_array(jsonb_build_object('subjectId',%s::text))) LIMIT 1''',
        (version['source_id'],version['id'],subject)).fetchone() is not None


def stage(db,version,proof,rock,page,entity):
    """The observer proof remains available even when delivery is disabled."""
    source_imports.check_lane(db)
    subject = proof['sourceSubjectId']
    original = proof['original']
    if (entity['kind']!='route' or rock['kind']!='cliff' or not operation_modes.approves_doubts(db) or
            approved_position_exists(db,version,subject) or rock['sourceSubjectId']!=proof['cliffSourceSubjectId'] or
            (page['sha256'],page['url'])!=(original['originalSha256'],original['imageUrl'])):
        return False
    x,y,x1,y1 = original['routeRowBox']
    w,h = original['pixels']
    cite = semantics.citation(page,proof['cliffName'],{'x':x/w,'y':y/h,'width':(x1-x)/w,'height':(y1-y)/h})
    key = digest(proof)
    cite['locator'].update(panelAssociationKey=key,publisherCliffLegend=proof,sourceOriginalSha256=page['sha256'])
    unit = foreground_unit(db,version['id'],UNIT,key,proof)
    guide_cliff_admission.record_relation(db,version,unit,page,entity,subject,rock,cite,
                recipe=RECIPE,note=NOTE,expected_original=original['originalSha256'])
    return True


def current(db,version,proof):
    from .reader_delivery import current_inventory
    if (not proof or (proof.get('sourceId'),proof.get('editionId'),proof.get('originalSha256'))!=
            (str(version['source_id']),str(version['id']),version['sha256']) or not proof.get('sourceSubjectId')):
        return None
    row = current_inventory(db,version,proof['section'],proof['sourceSubjectId'])
    if not row or row.get('rock') or row.get('websiteCliffAssociation')!=proof:
        return None
    stored = db.execute('SELECT input FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                        (version['id'],UNIT,digest(proof))).fetchone()
    return row if stored and stored['input']==proof else None


def check_approval(db,version,fact):
    loc = fact['citation']['locator']
    proof = loc.get('publisherCliffLegend')
    source_imports.check_lane(db)
    if (not operation_modes.approves_doubts(db) or not current(db,version,proof) or loc.get('panelAssociationKey')!=digest(proof) or
            fact.get('field')!='subject_relation' or fact.get('uncertain') is not True or fact.get('verificationNote')!=NOTE or
            fact['sourceSubjectId']!=proof['sourceSubjectId'] or fact['citation']['sourceText']!=proof['cliffName'] or
            fact['value'].get('targetSourceSubjectId')!=proof['cliffSourceSubjectId'] or
            loc.get('sourceOriginalSha256')!=proof['original']['originalSha256']):
        guide_cliff_admission.fail('guide_panel_cliff_association_evidence_changed')
    original = proof['original']['originalSha256']
    target = db.execute('''SELECT e.name,e.kind FROM source_entity_bindings s JOIN entities e ON e.key=s.entity_key
        WHERE s.source_subject_id=%s AND e.version_id=%s LIMIT 2''',(proof['cliffSourceSubjectId'],version['id'])).fetchall()
    if (len(target)!=1 or target[0]['name']!=proof['cliffName'] or target[0]['kind']!='cliff' or
            sha256(blobs.read(original)).hexdigest()!=original):
        guide_cliff_admission.fail('guide_panel_cliff_association_evidence_changed')
