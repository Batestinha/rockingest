"""Semantic claims owned by Rockexplorer; generated schemas travel with the image.

Ingestion retains citations and uncertainty. It does not decide the final shared
record, replace a human correction, or manufacture missing coordinates.
"""
import json
from functools import lru_cache
from pathlib import Path

import jsonschema

DIRECTORY = Path(__file__).with_name('contracts')
# The producer consumes the owner's complete generated claim registry.
CLAIMS = json.loads((DIRECTORY / 'rockexplorer.manifest.json').read_text())['claims']
FIELDS = frozenset(CLAIMS)
HIERARCHY = json.loads((DIRECTORY / 'rockexplorer.hierarchy.json').read_text())


def current_source_kind(kind):
    kind=kind.upper()
    if kind=='LOW_CLIFF':return 'BOULDER'  # Decode retained Raw Facts; never emit the retired kind.
    return _characteristics()['sourceKindAliases'].get(kind,kind)


def valid_container_parent(kind, parent_kind):
    """Use the owner's container levels while retaining absent source context."""
    kind = current_source_kind(kind)
    if kind not in (*HIERARCHY['containerKinds'], 'CLIFF', 'ROUTE', 'PITCH'):
        return True
    return parent_kind is None or parent_kind.upper() in HIERARCHY['parentKinds'][kind]


@lru_cache(maxsize=len(CLAIMS)+1)
def _validator(field):
    filename = 'rockexplorer.climbing_place_stage.schema.json' if field == 'climbing_place_stage' else CLAIMS[field]
    schema = json.loads((DIRECTORY / filename).read_text())
    jsonschema.Draft7Validator.check_schema(schema)
    return jsonschema.Draft7Validator(schema)


@lru_cache(maxsize=1)
def _characteristics():
    return json.loads((DIRECTORY / 'rockexplorer.characteristics.json').read_text())


def characteristic_applies(subject_kind, key):
    registry = _characteristics()
    kind = current_source_kind(subject_kind)
    return kind in registry['definitions'][key]['appliesTo']


def validate_claim(subject_kind, field, value):
    if field not in FIELDS:
        return
    registry = _characteristics()
    kind = current_source_kind(subject_kind)
    # BUSTED is a search outcome, not a stage of an imported climbing place.
    _validator('climbing_place_stage' if field == 'development_stage' and kind != 'SEARCH_AREA' else field).validate(value)
    if field in ('served_by_parking', 'approach_route') and kind != 'SECTOR':
        raise ValueError('Access belongs to a sector')
    if field == 'roped_climb' and kind not in ('ROUTE', 'PITCH'):
        raise ValueError('Roped details belong to a route or pitch')
    if field == 'cliff_details' and kind != 'CLIFF':
        raise ValueError('Cliff details belong to a cliff')
    if field == 'pitch_sequence':
        ids = value['pitchSourceSubjectIds']
        if kind != 'ROUTE' or len(set(ids)) != len(ids) or (value['sequenceComplete'] and (not ids or value['statedPitchCount'] not in (None, len(ids)))):
            raise ValueError('Pitch sequence requires a route and a complete, unique stated sequence')
    if field == 'characteristic' and not characteristic_applies(subject_kind, value['key']):
        raise ValueError('Characteristic does not apply to this subject')
