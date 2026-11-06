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


@lru_cache(maxsize=len(CLAIMS))
def _validator(field):
    schema = json.loads((DIRECTORY / CLAIMS[field]).read_text())
    jsonschema.Draft7Validator.check_schema(schema)
    return jsonschema.Draft7Validator(schema)


@lru_cache(maxsize=1)
def _characteristics():
    return json.loads((DIRECTORY / 'rockexplorer.characteristics.json').read_text())['definitions']


def validate_claim(subject_kind, field, value):
    if field not in FIELDS:
        return
    kind = {'WALL': 'SECTOR', 'CRAG': 'SECTOR', 'ROUTE': 'PROBLEM', 'PITCH': 'PROBLEM'}.get(subject_kind.upper(), subject_kind.upper())
    _validator(field).validate(value)
    if field in ('served_by_parking', 'approach_route') and kind != 'SECTOR':
        raise ValueError('Access belongs to a sector')
    if field == 'characteristic' and kind not in _characteristics()[value['key']]['appliesTo']:
        raise ValueError('Characteristic does not apply to this subject')
