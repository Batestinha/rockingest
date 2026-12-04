"""Semantic claims owned by Rockexplorer; generated schemas travel with the image.

Ingestion retains citations and uncertainty. It does not decide the final shared
record, replace a human correction, or manufacture missing coordinates.
"""
import json
import re
from calendar import monthrange
from datetime import date
from functools import lru_cache
from pathlib import Path

import jsonschema

DIRECTORY = Path(__file__).with_name('contracts')
# The producer consumes the owner's complete generated claim registry.
CLAIMS = json.loads((DIRECTORY / 'rockexplorer.manifest.json').read_text())['claims']
FIELDS = frozenset(CLAIMS)
HIERARCHY = json.loads((DIRECTORY / 'rockexplorer.hierarchy.json').read_text())

# The owner's offset-aware datetime grammar permits minute precision and
# compact offsets. jsonschema silently skips this format without an optional
# dependency, so enforce that grammar and real calendar dates explicitly.
_DATE_TIME = re.compile(r'(\d{4})-(\d{2})-(\d{2})T(?:[01]\d|2[0-3]):[0-5]\d'
                        r'(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})', re.ASCII)


def _format_checker():
    checker = jsonschema.FormatChecker()

    @checker.checks('date-time', raises=ValueError)
    def date_time(value):
        if not isinstance(value, str):
            return True  # The schema checks the property's type.
        match = _DATE_TIME.fullmatch(value)
        if not match:
            return False
        year, month, day = map(int, match.groups())
        return 1 <= day <= monthrange(year, month)[1]

    return checker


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
def _schema(field):
    filename = 'rockexplorer.climbing_place_stage.schema.json' if field == 'climbing_place_stage' else CLAIMS[field]
    return json.loads((DIRECTORY / filename).read_text())


@lru_cache(maxsize=len(CLAIMS)+1)
def _validator(field):
    schema = _schema(field)
    jsonschema.Draft7Validator.check_schema(schema)
    return jsonschema.Draft7Validator(schema, format_checker=_format_checker())


@lru_cache(maxsize=1)
def _characteristics():
    return json.loads((DIRECTORY / 'rockexplorer.characteristics.json').read_text())


def characteristic_applies(subject_kind, key):
    registry = _characteristics()
    kind = current_source_kind(subject_kind)
    return kind in registry['definitions'][key]['appliesTo']


@lru_cache(maxsize=1)
def information_contract():
    return json.loads((DIRECTORY / 'rockexplorer.information.json').read_text())


@lru_cache(maxsize=1)
def narrative_characteristics():
    """Narrative keys come from the owner's observation-valued source schema."""
    return {branch['properties']['key']['const'].lower(): branch['properties']['key']['const']
            for branch in _schema('characteristic')['anyOf']
            if 'observations' in branch['properties']['value'].get('properties', {})}


def information_applies(subject_kind, field):
    return current_source_kind(subject_kind) in information_contract()['appliesTo'][field]


def _path_values(value, path):
    values = [value]
    for component in path.split('.'):
        many = component.endswith('[]')
        key = component[:-2] if many else component
        children = [item[key] for item in values if isinstance(item, dict) and key in item]
        values = [item for child in children for item in child] if many else children
    return values


def _information_rules(kind, field, value):
    """Evaluate owner-exported refinements JSON Schema cannot express.

    Applicability and paths are contract data, not a parallel producer registry.
    A new unsupported operation fails closed until this interpreter supports it.
    """
    for rule in information_contract()['rules']:
        if (rule['schema'] != field or rule.get('subjectKind', kind) != kind
                or any(value.get(key) != expected for key, expected in rule.get('when', {}).items())):
            continue
        for item in _path_values(value, rule['path']):
            operation = rule['operation']
            if operation == 'ordered':
                lower, upper = item.get(rule['lower']), item.get(rule['upper'])
                if lower is not None and upper is not None and lower > upper:
                    raise ValueError('Reversed bounds at '+rule['path'])
            elif operation == 'uniqueBy':
                identities = [entry[rule['field']] for entry in item]
                if len(identities) != len(set(identities)):
                    raise ValueError('Duplicate identity at '+rule['path'])
            elif operation in ('calendarDate', 'monthDay'):
                date.fromisoformat('2000-'+item if operation == 'monthDay' else item)
            elif operation == 'forbidKeys':
                if any(key in item for key in rule['fields']):
                    raise ValueError('Structured equipment belongs to a route or pitch')
            else:
                raise ValueError('Unsupported owner information rule: '+operation)


def validate_claim(subject_kind, field, value):
    if field not in FIELDS:
        return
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
    if field == 'record_information':
        for category in information_contract()['appliesTo']:
            if value.get(category) and not information_applies(subject_kind, category):
                raise ValueError(category+' does not apply to this subject')
    if field in ('characteristic', 'record_information'):
        _information_rules(kind, field, value)
