"""Retained delivery envelope plus Rockexplorer semantics for Python producers."""
import json
import math
from functools import lru_cache
from pathlib import Path

import jsonschema

from .fact_revisions import wire_digest
from .climbing_core import validate_claim


@lru_cache(maxsize=8)
def validator(name):
    return jsonschema.Draft7Validator(json.loads((Path(__file__).with_name('contracts')/(name+'.schema.json')).read_text()),
                                     format_checker=jsonschema.FormatChecker())


def validate_schema(name, value):
    validator(name).validate(value)


def validate_spatial(value):
    validate_schema('source.spatial-observation.v1',value)
    for key in ('crs','datum','axisOrder'):
        if value['raw'][key] is None and not value['unknownReasons'][key]:
            raise ValueError('spatial_unknown_reason_missing:'+key)
    for key in ('sourcePrecision','positionalUncertainty','extent'):
        if value[key] is None and not value['unknownReasons'][key]:
            raise ValueError('spatial_unknown_reason_missing:'+key)
    if value['normalized'] is None:
        if not value['unknownReasons']['normalization'] or value['normalization'] is not None or value['extent'] is not None:
            raise ValueError('spatial_unresolved_geometry')
    elif not value['normalization'] or not value['raw']['crs'] or not value['raw']['axisOrder']:
        raise ValueError('spatial_reference_missing')
    for geometry in (value['normalized']['geometry'] if value['normalized'] else None,value['extent']):
        if geometry and geometry['type']=='Polygon' and any(ring[0]!=ring[-1] for ring in geometry['coordinates']):
            raise ValueError('spatial_ring_not_closed')


def validate_value(value):
    count=0
    def valid(item,depth=0):
        nonlocal count
        count+=1
        if depth>20 or count>10000:return False
        if item is None or isinstance(item,bool):return True
        if isinstance(item,str):return len(item)<=100000
        if isinstance(item,(int,float)):return math.isfinite(item) and abs(item)<=9007199254740991
        if isinstance(item,list):return len(item)<=1000 and all(valid(child,depth+1) for child in item)
        if isinstance(item,dict):return len(item)<=500 and all(len(key)<=240 and valid(child,depth+1) for key,child in item.items())
        return False
    if not valid(value):raise ValueError('reviewed_value_exceeds_shared_bounds')


def validate_envelope(payload):
    machine = payload.get('schemaVersion') == 3
    validate_schema('rockingest.approved-facts.v3' if machine else 'rockingest.approved-facts.v2',payload)
    actor = payload['submittedByPrincipalId' if machine else 'submittedByUserId']
    if len({fact['revisionId'] for fact in payload['facts']})!=len(payload['facts']):
        raise ValueError('duplicate_reviewed_revision')
    for fact in payload['facts']:
        validate_value(fact['value'])
        if fact['operation'] == 'upsert':
            validate_claim(fact['subjectKind'], fact['field'], fact['value'])
        if fact['approval']['actorPrincipalId' if machine else 'actorUserId']!=actor:
            raise ValueError('reviewed_actor_mismatch')
        if (fact['revision']==1)!=(fact['previousRevisionId'] is None) or fact['revisionId']==fact['previousRevisionId']:
            raise ValueError('invalid_reviewed_predecessor')
        if fact['operation']=='retract':
            if fact['value'] is not None or not fact['retractionReason']:
                raise ValueError('invalid_reviewed_retraction')
        elif fact['retractionReason'] is not None:
            raise ValueError('invalid_reviewed_upsert')
        if fact['approval']['factSha256']!=fact['factSha256'] or fact['approval']['evidenceSha256']!=fact['citation']['evidenceSha256']:
            raise ValueError('reviewed_approval_hash_mismatch')
        if wire_digest({k:v for k,v in fact.items() if k not in ('approval','factSha256')})!=fact['factSha256']:
            raise ValueError('reviewed_fact_hash_mismatch')
        if fact['derivation']['origin']=='SCANNER' and not fact['derivation']['scannerDerived']:
            raise ValueError('reviewed_lineage_mismatch')
        if fact['operation']=='upsert' and fact['field']=='spatial_observation':
            validate_spatial(fact['value'])
            if fact['value']['subject']['sourceSubjectId']!=fact['sourceSubjectId'] or fact['value']['subject']['kind']!=fact['subjectKind']:
                raise ValueError('spatial_subject_mismatch')
        if fact['operation']=='upsert' and fact['field']=='subject_relation':
            validate_schema('source.subject-relation.v1',fact['value'])
        if fact['operation']=='upsert' and fact['field']=='climbing_discipline':
            value=fact['value']
            if not isinstance(value,dict) or set(value)!={'disciplines'} or not isinstance(value['disciplines'],list) or not 1<=len(value['disciplines'])<=6 or any(
                    item not in ('bouldering','sport','trad','multipitch','ice','mixed') for item in value['disciplines']):
                raise ValueError('invalid_climbing_discipline')
