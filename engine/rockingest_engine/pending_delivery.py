"""Pending review on a climb delivery (user, 2026-11-24).

Automatic mode no longer holds a markable doubt inside Rockingest. The record
carries an ``unverified`` mark, and ``assembly.humanReview`` is ``REQUIRED``
when ``review_doubts`` would have asked a person: every climb of a source whose
own automatic approval is off, and any climb that includes a markable doubt.
A machine-clean climb of an automatic source omits the flag, so the owner
stores it accepted.

A doubt about identity, containment, geometry or position is not markable.
That climb stays held (``awaiting_unverified_marking``) and nothing plain
leaves. A statement a person already sent back stays held
(``awaiting_correction``). ``review_all`` and ``review_doubts`` do not reach
this module: ``operation_modes.approves_doubts`` is false there, so today's
hold is unchanged until the operation mode itself is switched.

The field census is the one frozen on 2026-11-20 (docs/rocksuite-unverified-readings.md
in the owner). A path that is not in it is a hold, never a guess.
"""
import re

from .guide_literal_offer import NOTE as LITERAL_NOTE, RECIPE as LITERAL_RECIPE

# Fact field -> delivered paths (field, key or None). Several facts share one text.
_PATHS = {
    'name': (('name', None),),
    'source_label': (('printedLabel', None),),
    'grade': (('grade', None),),
    'grade_system': (('grade', None),),
    'description': (('description', None),),
    'hazard': (('description', None),),
    'access': (('description', None),),
    'history': (('description', None),),
    'approach': (('description', None),),
    'restrictions': (('description', None),),
    'source_description': (('description', None),),
    'source_access': (('description', None),),
    'source_hazard': (('description', None),),
    'source_notes': (('description', None),),
    'opened_at': (('information', 'history'),),
    'opened_by': (('information', 'history'),),
    'first_ascent': (('roped', 'firstAscent'), ('information', 'history')),
    'protection': (('roped', 'gearNotes'),),
    'gear': (('roped', 'gearNotes'),),
    'climbing_discipline': (('roped', 'protectionStyle'),),
    'quality': (('characteristics', 'QUALITY'),),
    'rock_type': (('characteristics', 'ROCK_TYPE'),),
    'source_morpho': (('characteristics', 'MORPHO'),),
    'drying_time': (('characteristics', 'DRYING_TIME'),),
    'seasonal_suitability': (('characteristics', 'SEASONAL_SUITABILITY'),),
    'location_description': (('climb', 'locationHint'),),
}
# Cited on a record, these are the record's identity or whereabouts. They stay held.
_HELD = frozenset({
    'subject_relation', 'rock_photo', 'topo_line', 'topo_feature', 'topo_reference',
    'spatial_observation', 'map_position', 'media', 'kind', 'parentId',
})
_CHARACTERISTICS = frozenset({
    'LANDING', 'HIGHBALL', 'TIDE_DEPENDENT', 'APPROACH_DISTANCE', 'APPROACH_STEEPNESS', 'APPROACH_SAFETY',
    'SIT_START', 'TRAVERSE', 'QUALITY', 'ROCK_TYPE', 'DRYING_TIME', 'WET_SENSITIVE', 'WALL_ANGLE',
    'HOLD_TYPES', 'MOVEMENT_STYLE', 'MORPHO', 'ROCK_STABILITY', 'SEA_EXPOSURE', 'SUN_EXPOSURE',
    'WIND_EXPOSURE', 'SEASONAL_SUITABILITY', 'START_POSITION', 'FINISH_RULE',
})
_NOTE = re.compile(r'^[^\r\n]{1,200}$')


def doubtful(fact):
    """A reading ``auto_publish.doubt`` would refuse to approve as clean."""
    if not isinstance(fact, dict):
        return False
    if fact.get('uncertain'):
        return True
    note = fact.get('verificationNote') or ''
    if isinstance(note, str) and note.startswith('Open review finding'):
        return True
    value = fact.get('value')
    if isinstance(value, dict) and value.get('type') == 'source_alternatives':
        alternatives = value.get('alternatives') or []
        if value.get('value') is None and not alternatives:
            return False
        return True
    return False


def _reason(fact):
    return 'DOUBTFUL' if fact.get('uncertain') else 'SETTLED_UNREVIEWED'


def _note(fact):
    note = fact.get('verificationNote')
    if not isinstance(note, str):
        return None
    note = note.strip()
    return note if _NOTE.match(note) else None


def _nonempty(value):
    if value is None or value == '' or value == 'UNKNOWN':
        return False
    if isinstance(value, list) and not value:
        return False
    return True


def _shown(record, path):
    fields = record.get('fields') or {}
    asserted = record.get('assertedFields')
    field, key = path
    if asserted is not None and field not in asserted:
        return False
    if key is None:
        return _nonempty(fields.get(field))
    if field == 'characteristics':
        return any(item.get('key') == key and _nonempty(item.get('value')) for item in fields.get('characteristics') or []
                   if isinstance(item, dict))
    parent = fields.get(field)
    return isinstance(parent, dict) and _nonempty(parent.get(key))


def _other_whereabouts(record):
    """A location hint is markable only beside some other whereabouts."""
    fields = record.get('fields') or {}
    spatial = fields.get('spatial') or {}
    climb = fields.get('climb') or {}
    point = spatial.get('point')
    cited = bool(spatial.get('evidenceIds')) and (
        spatial.get('footprint') or (point and spatial.get('precision') not in (None, 'UNKNOWN')))
    return bool(cited or (climb.get('ownership') == 'ROCK' and climb.get('rockId')))


def _characteristic_key(fact):
    value = fact.get('value')
    field = fact.get('field') or ''
    if field == 'source_name_note' and isinstance(value, dict):
        key = value.get('characteristic')
        return key if isinstance(key, str) else None
    if field == 'characteristic' and isinstance(value, dict):
        key = value.get('key')
        return key if isinstance(key, str) else None
    if field.startswith('characteristic:'):
        return field.split(':', 1)[1] or None
    return None


def _paths(fact, record):
    """Mark paths for one doubtful fact, ``[]`` when the assembler did not show it, or ``'HOLD'``."""
    field = fact.get('field') or ''
    if field in _PATHS:
        paths = []
        for path in _PATHS[field]:
            if not _shown(record, path):
                continue
            if path == ('climb', 'locationHint') and not _other_whereabouts(record):
                return 'HOLD'
            paths.append(path)
        if paths:
            return paths
        if field in ('location_description', 'climbing_discipline'):
            return 'HOLD'
        return []
    key = _characteristic_key(fact)
    if key is not None:
        path = ('characteristics', key)
        if not _shown(record, path):
            return []
        return [path] if key in _CHARACTERISTICS else 'HOLD'
    if field in _HELD or field.startswith('topo_') or field.startswith('spatial_'):
        return 'HOLD'
    return 'HOLD'


def _add(record, paths, reason, note):
    marks = list(record.get('unverified') or [])
    seen = {(mark.get('field'), mark.get('key')) for mark in marks}
    for field, key in paths:
        if (field, key) in seen:
            continue
        mark = {'field': field, 'reason': reason}
        if key is not None:
            mark['key'] = key
        if note:
            mark['note'] = note
        marks.append(mark)
        seen.add((field, key))
    marks.sort(key=lambda mark: (mark['field'], mark.get('key') or ''))
    record['unverified'] = marks


def stamp_unverified(records, rows, *, cliff_binding=None):
    """Attach marks to the records a doubtful fact actually states.

    Returns ``(marked, held)``. ``held`` means at least one doubtful fact is
    cited on a record and cannot be marked; the climb must not leave.
    """
    cited = {}
    for record in records or []:
        if not isinstance(record, dict) or 'referenceRevision' in record:
            continue
        for evidence in record.get('evidenceIds') or []:
            cited.setdefault(str(evidence), []).append(record)
    marked = held = False
    for row in rows or []:
        payload = row.get('payload') if isinstance(row, dict) else None
        if not isinstance(payload, dict) or payload.get('operation') == 'retract' or not doubtful(payload):
            continue
        revision = str(payload.get('revisionId') or (row.get('revision_id') if isinstance(row, dict) else '') or '')
        targets = cited.get(revision) or []
        if not targets:
            continue
        reason, note = _reason(payload), _note(payload)
        for record in targets:
            if (cliff_binding and record['id'] in (cliff_binding['rootId'],cliff_binding['cliffId']) and
                    revision in cliff_binding['statement']['evidenceIds']):
                continue  # The exact atomic parent mark is handled by the Rules 8 path.
            paths = _paths(payload, record)
            if paths == 'HOLD':
                # Cited, and the value is identity, geometry, position or the climb's only whereabouts.
                held = True
                continue
            if not paths:
                continue
            _add(record, paths, reason, note)
            marked = True
    return marked, held


def correction_pending(db, version_id, subjects):
    """A person already rejected this statement. Automatic mode does not bring it back."""
    from .auto_publish import sent_back
    from .climb_assembly import subject_scope
    if not subjects:
        return False
    scope, ids = subject_scope(list(subjects))
    if not ids:
        return False
    return db.execute('''SELECT 1 FROM facts f
        JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
        WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed AND f.ready
        ''' + scope + ' AND ' + sent_back('r') + ' LIMIT 1', (version_id, list(subjects), ids)).fetchone() is not None


def marked_literal(fact):
    recipe=(fact.get('derivation') or {}).get('recipe','')
    return recipe.split('/',1)[0]==LITERAL_RECIPE


def exact_mark(records,climb,revision,value):
    return sum(record['id']==climb and record.get('fields',{}).get('kind')=='PROBLEM'
               and record['fields'].get('description')==value and revision in record.get('evidenceIds',[])
               and any(mark=={'field':'description','reason':'DOUBTFUL','note':LITERAL_NOTE}
                       for mark in record.get('unverified',[])) for record in records)==1


def apply(db, version, candidate, rows, *, cliff_owner=None, literal_owner=None):
    """Stamp marks and the review flag. No-op unless automatic mode is delivering doubts."""
    from .climb_proposals import CORRECTION_PENDING, UNVERIFIED_HELD
    from . import guide_marked_reconciliation
    from .operation_modes import approves_doubts, source_automatic_sql
    literals=[row['payload'] for row in rows if marked_literal(row['payload'])
              and row['payload']['sourceSubjectId']==candidate.get('subjectId')]
    if not approves_doubts(db):
        if literals:
            candidate['errors']=sorted({*candidate.get('errors',[]),UNVERIFIED_HELD})
        return
    records=candidate.get('records') or []
    cliff = None
    if cliff_owner is not None and not candidate.get('errors'):
        from .reader_delivery import marked_cliff
        cliff = marked_cliff(version,candidate,rows,cliff_owner)
    marked, held = stamp_unverified(records, rows,cliff_binding=cliff)
    errors = set(candidate.get('errors') or [])
    if held or any(p.get('field')!='description' or not p.get('uncertain') or
                   not exact_mark(records,candidate['id'],p['revisionId'],p['value']) for p in literals):
        errors.add(UNVERIFIED_HELD)
    if literals and guide_marked_reconciliation.enabled() and guide_marked_reconciliation.pairs(
            db,version['id'],[candidate['subjectId']]):
        errors.add(guide_marked_reconciliation.KIND)
    if correction_pending(db, version['id'], candidate.get('dependencies') or []):
        errors.add(CORRECTION_PENDING)
    if errors != set(candidate.get('errors') or []):
        candidate['errors'] = sorted(errors)
    if candidate.get('errors'):
        return
    if literals:
        from .reader_delivery import public_literal_binding
        try:
            binding=public_literal_binding(db,version,candidate,rows,literal_owner)
        except ValueError as error:
            candidate['errors']=sorted({*candidate.get('errors',[]),str(error)})
            return
        if binding:
            candidate.setdefault('readerDelivery',{})['literal']=binding
            candidate['humanReview']='REQUIRED'
            return
    if cliff:
        from .reader_delivery import record_cliff_mark
        record_cliff_mark(candidate,cliff)
        return
    row = db.execute(f'''SELECT {source_automatic_sql()} automatic FROM versions v
        JOIN sources s ON s.id=v.source_id WHERE v.id=%s''', (version['id'],)).fetchone()
    if marked or not (row and row['automatic']):
        candidate['humanReview'] = 'REQUIRED'


# Fact field -> the receipt's record fields that show it. The receipt names record fields, not fact fields.
_RECEIPT_FIELDS = {
    'name': ('name',),
    'source_label': ('printedLabel',),
    'grade': ('grade',),
    'grade_system': ('grade',),
    'description': ('description',),
    'hazard': ('description',),
    'access': ('description',),
    'history': ('description',),
    'approach': ('description',),
    'restrictions': ('description',),
    'source_description': ('description',),
    'source_access': ('description',),
    'source_hazard': ('description',),
    'source_notes': ('description',),
    'opened_at': ('information',),
    'opened_by': ('information',),
    'first_ascent': ('roped', 'information'),
    'protection': ('roped',),
    'gear': ('roped',),
    'climbing_discipline': ('roped',),
    'quality': ('characteristics',),
    'rock_type': ('characteristics',),
    'source_morpho': ('characteristics',),
    'drying_time': ('characteristics',),
    'seasonal_suitability': ('characteristics',),
    'source_name_note': ('characteristics',),
    'characteristic': ('characteristics',),
    'location_description': ('climb',),
}


def fact_passed(field, receipt_fields):
    """``True`` when every receipt field this fact feeds was accepted unchanged.

    ``None`` when the receipt does not speak about this fact.
    """
    names = _RECEIPT_FIELDS.get(field)
    if not names:
        if isinstance(field, str) and field.startswith('characteristic:'):
            names = ('characteristics',)
        else:
            return None
    relevant = [item for item in receipt_fields or [] if item.get('field') in names]
    if not relevant:
        return None
    return not any(bool(item.get('changed')) for item in relevant)
