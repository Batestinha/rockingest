"""One-off: give each sector printed on a shared Baia map page its own record.

The extraction read each page title ("BIKINI & ENDOMORFISMO") as one sector, but each
page prints two named groups with their own coordinates. The guide draws no border
between them, so each boulder joins the group whose printed coordinates are nearest.

Approved facts get successor revisions and an automatic delivery, as in
place_migration; unreviewed facts stay drafts for the person reviewing those pages.
Earlier revisions and decisions stay as history. A second run does nothing.

Usage: python -m rockingest_engine.sector_split
"""
import copy
import math

from psycopg.types.json import Jsonb

from . import fact_revisions
from .db import connect, stable_id
from .place_positions import deliver, located_markers

SOURCE = 'Baia do Mexilhoeiro'
SPLITS = {'BIKINI & ENDOMORFISMO': {'Bikini': (-9.435138889, 38.693222222), 'Endomorfismo': (-9.435, 38.693055556)},
          'PORCO VOADOR & PRETO E BRANCO': {'Porco Voador': (-9.434333333, 38.692527778), 'Preto e Branco': (-9.434055556, 38.692194444)}}
# Nearest by a metre or two, but printed touching B', which Preto e Branco takes.
ASSIGNED = {"C'": 'Preto e Branco'}
REASON = 'one printed map page holds two sectors'
SHARED_FIELDS = ('access', 'climbing_discipline')  # True of every sector on the page.
DROPPED_FIELDS = ('name', 'source_heading', 'subject_relation')  # Replaced by each new sector's own.


def _metres(a, b):
    return math.hypot((a[0] - b[0]) * 111320 * math.cos(math.radians(a[1])), (a[1] - b[1]) * 110540)


def nearest(point, sectors):
    return min(sectors, key=lambda name: (_metres(point, sectors[name]), name))


def _subject_id(db, key):
    return str(db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s', (key,)).fetchone()['source_subject_id'])


def _approved_fact(db, fact):
    return bool(db.execute("SELECT 1 FROM decisions WHERE fact_id=%s AND decision='approved' LIMIT 1", (fact['id'],)).fetchone())


def _revise(db, fact, value, visibility, changes, **columns):
    """Store a changed value as the next revision of the same observation."""
    assignments = ''.join(f',{name}=%s' for name in columns)
    db.execute(f'UPDATE facts SET value=%s{assignments} WHERE id=%s', (Jsonb(value), *columns.values(), fact['id']))
    current = db.execute('''SELECT f.*,r.observation_id,o.source_subject_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        JOIN source_observation_identities o ON o.id=r.observation_id WHERE f.id=%s''', (fact['id'],)).fetchone()
    approved = _approved_fact(db, fact)
    fact_revisions.materialize(db, current, subject_id=str(current['source_subject_id']), observation=str(current['observation_id']),
                               visibility=visibility, successor=approved)
    if approved:
        changes.append(str(fact['id']))


def _copy_fact(db, version, fact, key, subject, value, approved, visibility, changes, origin):
    """The same cited source statement, made about another subject."""
    identifier = stable_id(version['id'], key, 'sector-split', origin)
    if db.execute('SELECT 1 FROM facts WHERE id=%s', (identifier,)).fetchone():
        return
    entity = db.execute('SELECT kind,name FROM entities WHERE key=%s', (key,)).fetchone()
    db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,
        evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true,%s)''',
        (identifier, version['id'], fact['page_id'], fact['unit_id'], key, entity['kind'], entity['name'], fact['field'], Jsonb(value),
         Jsonb(fact['citation']), stable_id(identifier, 'draft').replace('-', '') * 2, fact['evidence_sha256'], fact['uncertain'],
         fact['verification_note'], fact['recipe']))
    copied = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
    observation = fact_revisions.observation_id(db, str(version['source_id']), subject, 'sector-split:' + origin)
    fact_revisions.materialize(db, copied, subject_id=subject, observation=str(observation), visibility=visibility)
    if approved:
        changes.append(identifier)


def _sector(db, version, old, name):
    """A place already recorded under this name becomes the sector; otherwise a new record."""
    existing = db.execute('''SELECT key FROM entities WHERE version_id=%s AND parent_key=%s AND kind='place' AND name=%s''',
                          (version['id'], old['key'], name)).fetchone()
    path = [*old['identity_path'][:-1], 'sector:' + name.casefold()]
    if existing:
        db.execute("UPDATE entities SET kind='sector',parent_key=%s,identity_path=%s WHERE key=%s",
                   (old['parent_key'], Jsonb(path), existing['key']))
        return existing['key'], True
    key = stable_id(version['id'], 'sector-split', old['key'], name)
    db.execute('''INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
        VALUES(%s,%s,'sector',%s,'',%s,%s,%s) ON CONFLICT DO NOTHING''',
               (key, version['id'], name, old['parent_key'], Jsonb(path), Jsonb(old['citation'])))
    fact_revisions.bind_subject(db, str(version['source_id']), {'key': key})
    return key, False


def _pointed_at(value, subject):
    return isinstance(value, dict) and (value.get('targetSourceSubjectId') == subject
                                        or (value.get('subject') or {}).get('parentSourceSubjectId') == subject)


def _repointed(value, subject, target, kind=None):
    if not isinstance(value, dict):
        return value
    updated = copy.deepcopy(value)
    if updated.get('targetSourceSubjectId') == subject:
        updated['targetSourceSubjectId'] = target
    if (updated.get('subject') or {}).get('parentSourceSubjectId') == subject:
        updated['subject']['parentSourceSubjectId'] = target
    if kind and updated.get('subject'):
        updated['subject']['kind'] = kind
    return updated


def split(db, version, sector_name, sectors, positions):
    """Returns the boulders each new sector received. `positions` maps boulder key to (lon, lat)."""
    old = db.execute("SELECT * FROM entities WHERE version_id=%s AND kind='sector' AND name=%s", (version['id'], sector_name)).fetchone()
    if not old:
        return None  # Already done.
    source = str(version['source_id'])
    visibility = db.execute('SELECT fact_visibility FROM sources WHERE id=%s', (source,)).fetchone()['fact_visibility']
    old_subject = _subject_id(db, old['key'])
    area_subject = _subject_id(db, old['parent_key'])
    facts = db.execute('SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed',
                       (version['id'], old['key'])).fetchall()
    heading = next(fact for fact in facts if fact['field'] == 'name')
    live = _approved_fact(db, heading)
    relation = next(fact for fact in facts if fact['field'] == 'subject_relation' and fact['value'].get('relation') == 'parent')
    changes, keys, subjects = [], {}, {}
    for name in sectors:
        key, promoted = _sector(db, version, old, name)
        keys[name], subjects[name] = key, _subject_id(db, key)
        if promoted:
            # Its own name and printed coordinates carry over, still unreviewed.
            for fact in db.execute('''SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed
                AND delivery_revision_id IS NOT NULL''', (version['id'], key)).fetchall():
                _revise(db, fact, _repointed(fact['value'], old_subject, area_subject, 'sector'), visibility, changes, subject_kind='sector')
        else:
            _copy_fact(db, version, heading, key, subjects[name], name, live, visibility, changes, 'name')
            _copy_fact(db, version, relation, key, subjects[name], {**relation['value'], 'targetSourceSubjectId': area_subject},
                       live, visibility, changes, 'parent')
    # Page facts: printed coordinates go to their sector, shared facts to each, map furniture to the area.
    area = db.execute('SELECT key FROM entities WHERE key=%s', (old['parent_key'],)).fetchone()['key']
    for fact in facts:
        approved = _approved_fact(db, fact)
        printed = fact['field'] == 'spatial_observation' and (fact['value'].get('normalized') or {}).get('geometry', {}).get('type') == 'Point'
        if printed and fact['value']['raw']['basis'] == 'printed_coordinates':
            name = nearest(tuple(fact['value']['normalized']['geometry']['coordinates']), sectors)
            value = _repointed(fact['value'], old_subject, area_subject)
            value['subject'].update(sourceSubjectId=subjects[name], kind='sector', parentSourceSubjectId=area_subject)
            _copy_fact(db, version, fact, keys[name], subjects[name], value, approved, visibility, changes, 'printed:' + str(fact['id']))
        elif fact['field'] in SHARED_FIELDS:
            for name in sectors:
                value = _repointed(fact['value'], old_subject, area_subject)
                _copy_fact(db, version, fact, keys[name], subjects[name], value, approved, visibility, changes, 'shared:' + str(fact['id']))
        elif fact['field'] == 'spatial_observation':
            if fact['value']['raw']['basis'] == 'source_geometry':
                continue  # Calculated from its boulders; each new sector gets its own.
            value = copy.deepcopy(fact['value'])
            value['subject'].update(sourceSubjectId=area_subject, kind='area', parentSourceSubjectId=None)
            _copy_fact(db, version, fact, area, area_subject, value, approved, visibility, changes, 'page:' + str(fact['id']))
        elif fact['field'] not in DROPPED_FIELDS:
            _copy_fact(db, version, fact, area, area_subject, fact['value'], approved, visibility, changes, 'page:' + str(fact['id']))
    # Everything under the old sector moves to its new parent.
    members = {name: [] for name in sectors}
    children = db.execute('SELECT * FROM entities WHERE version_id=%s AND parent_key=%s', (version['id'], old['key'])).fetchall()
    for child in children:
        if child['key'] in keys.values():
            continue
        if child['kind'] == 'boulder':
            if child['key'] not in positions:
                raise ValueError('boulder_without_map_position:' + child['name'])
            name = ASSIGNED.get(child['source_label']) or nearest(positions[child['key']], sectors)
            target_key, target = keys[name], subjects[name]
            members[name].append(child['source_label'] or child['name'])
        else:
            target_key, target = old['parent_key'], area_subject  # Parking and the like belong to the area.
        path = [*db.execute('SELECT identity_path FROM entities WHERE key=%s', (target_key,)).fetchone()['identity_path'], child['identity_path'][-1]]
        db.execute('UPDATE entities SET parent_key=%s,identity_path=%s WHERE key=%s', (target_key, Jsonb(path), child['key']))
        for fact in db.execute('''SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed
            AND delivery_revision_id IS NOT NULL''', (version['id'], child['key'])).fetchall():
            if _pointed_at(fact['value'], old_subject):
                _revise(db, fact, _repointed(fact['value'], old_subject, target), visibility, changes)
    # The combined sector ends: withdrawn where it was delivered, set aside where it was only a draft.
    for fact in facts:
        if _approved_fact(db, fact):
            _revise(db, fact, fact['value'], visibility, changes, removed=True, verification_note=REASON)
        else:
            db.execute('UPDATE facts SET superseded=true WHERE id=%s', (fact['id'],))
    db.execute("UPDATE entities SET name=%s WHERE key=%s", (old['name'] + ' (split)', old['key']))
    if changes:
        rows = db.execute('SELECT * FROM facts WHERE id=ANY(%s::uuid[]) ORDER BY id', (changes,)).fetchall()
        deliver(db, version, rows, REASON + ': ' + sector_name)
    return members


def repair_promoted(db, version):
    """Places made sectors with an unchanged value kept the place's revision. Give them their own."""
    rows = db.execute('''SELECT f.*,r.observation_id,r.payload->>'sourceSubjectId' AS subject_id,s.fact_visibility FROM facts f
        JOIN source_fact_revisions r ON r.id=f.delivery_revision_id JOIN versions v ON v.id=f.version_id JOIN sources s ON s.id=v.source_id
        WHERE f.version_id=%s AND f.subject_kind='sector' AND r.payload->>'subjectKind'<>'sector' AND NOT f.superseded
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)''', (version['id'],)).fetchall()
    for fact in rows:
        fact_revisions.materialize(db, fact, subject_id=fact['subject_id'], observation=str(fact['observation_id']),
                                   visibility=fact['fact_visibility'], reason='sector')
    return len(rows)


def main():
    with connect() as db:
        version = db.execute('''SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
            AND s.display_name=%s''', (SOURCE,)).fetchone()
        if db.execute('''SELECT 1 FROM decision_requests WHERE source_id=%s AND state='prepared' LIMIT 1''', (version['source_id'],)).fetchone():
            raise SystemExit('A review of this source is in progress; finish it first.')
        positions = {marker['subject_key']: (lon, lat) for marker, lon, lat, _, _ in located_markers(db, version)}
        for sector_name, sectors in SPLITS.items():
            print(sector_name, split(db, version, sector_name, sectors, positions), flush=True)
            db.commit()
        print('repaired', repair_promoted(db, version), flush=True)
        db.commit()


if __name__ == '__main__':
    main()
