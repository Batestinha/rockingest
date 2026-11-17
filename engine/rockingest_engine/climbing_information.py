"""Source-field classification; values remain qualified source observations.

The shared owner supplies characteristic keys and applicability. These mappings
name Raw Facts for native interpretation; they do not add canonical enums.
"""
from . import climbing_core

INFORMATION_FIELDS = {
    'first_ascent': 'history', 'first_free_ascent': 'history',
    'opened_by': 'history', 'opened_at': 'history',
    'equipped_by': 'history', 'equipped_at': 'history',
    'rebolted_by': 'history', 'rebolted_at': 'history',
    'closure': 'accessRules', 'capacity_limit': 'accessRules',
    'permission': 'accessRules', 'site_practice': 'accessRules',
    'equipment_condition': 'equipment',
    'descent': 'descents', 'downclimb': 'descents', 'rappel': 'descents', 'lower_off': 'descents',
}
REFERENCE_FIELDS = ('start_position', 'finish_rule')


def native_fields():
    return [*climbing_core.narrative_characteristics(), *INFORMATION_FIELDS]


def applies(subject_kind, field):
    characteristic = climbing_core.narrative_characteristics().get(field)
    if characteristic:
        return climbing_core.characteristic_applies(subject_kind, characteristic)
    category = INFORMATION_FIELDS.get(field)
    return category is None or climbing_core.information_applies(subject_kind, category)


def related_value(claim, entities):
    """Bind reviewed graph identity to source identity, never canonical IDs.

    An uncertain reading keeps its alternatives and never becomes an asserted
    relationship. The assembler separately requires an accepted same-rock target.
    """
    if (claim['field'] not in REFERENCE_FIELDS or claim.get('uncertain')
            or not isinstance(claim.get('value'), str) or not claim['value'].strip()):
        return None
    target = entities.get(claim.get('targetId'))
    if not target or target['kind'].lower() != 'problem':
        return None
    return {'text': claim['value'], 'relatedSourceSubjectId': target['sourceSubjectId']}


GUIDANCE = '''Retain full source wording and qualifications on the exact subject
described. New observation fields are: '''+', '.join(climbing_core.narrative_characteristics())+'''.
Use drying_time for stated drying estimates; wet_sensitive for sensitivity to wet
rock; wall_angle, hold_types and movement_style for their distinct meanings;
morpho for stated body-size or reach dependence, never an invented minimum height
or a hazard solely because of an exclamation mark. Rock_stability, sea_exposure,
sun_exposure, wind_exposure and seasonal_suitability retain their conditions and
exceptions. Collective descriptions stay on their area/sector/rock; never copy
them onto each climb. Rock_type can describe a physical rock or container.
Start_position and finish_rule describe boulder problems. When a start or finish
explicitly references another problem, targetId may name that declared problem
on the same boulder. Keep the complete statement in value. If the reference is
uncertain or cannot be identified, targetId is null and the narrative remains.
Keep the existing SIT_START/TRAVERSE and explicit variant meanings. LANDING stays
the existing source attribute; do not manufacture stars from landing narrative.
First_ascent and first_free_ascent require explicitly stated ascent history.
Opened_by/opened_at, equipped_by/equipped_at and rebolted_by/rebolted_at are
distinct events and never imply a first ascent. A year or approximate date stays
printed text; do not supply an invented day. Equipment_condition retains a
condition observation, not an installation event; 'not rebolted' does not mean
unsafe. Closure, capacity_limit, permission and site_practice preserve their
scope, dates, seasonal periods, units, exceptions and whether the source actually
states a requirement. Do not assume a local practice is mandatory. Different
seasonal limits are separate observations. Descent, downclimb, rappel and
lower_off retain full instructions: shared descent belongs to the physical rock,
a climb-specific exit belongs to the climb. Use descent when the mode is not
stated, never guess WALK versus DOWNCLIMB, and never turn a rappel into approach.
All these field values remain text. Do not infer structured numbers, types,
observed dates or star ratings merely to fill optional fields. Conflicting source
statements remain distinct, cited claims rather than one overwritten value.'''
