"""Files that are parts of one guidebook.

A guide's parts are read one at a time, so a part cannot otherwise see what
another prints: an area's introduction, access notes, or the parking a later
sector refers to. Other parts are offered as read-only context, never as evidence,
and the area a file sits under comes from how the guide is arranged.
"""
import copy
import json

from psycopg.types.json import Jsonb

from . import fact_revisions
from .db import audit, connect, stable_id
from .place_positions import BATCH, deliver

CONTEXT_FIELDS = ('access', 'approach', 'parking', 'description', 'rock_type', 'source_landing', 'source_style', 'source_drying_time')
CONTEXT_BUDGET = 12000
REASON = 'Area from how the guide is arranged'
RECIPE = 'source-guide-v1'



SEPARATED = 'sources.book_separated'


def separated(db, source_id):
    """Whether a person decided this source is a guidebook of its own (the user, 2026-11-21: the José Carlos Sousa / Ana
    Marisa Correia guides are separate books by one author; Penha, Penoita, Serra da Freita… are books of their own).
    Sticky: no reading groups it. The audit indexes lead with resource_id, so this is an index lookup."""
    return bool(db.execute('SELECT 1 FROM audit WHERE resource_id=%s AND action=%s LIMIT 1', (str(source_id), SEPARATED)).fetchone())


def arrange_book(db, name, parts):
    """Record what a reading found: parts in order, as (source id, area name). What is already arranged stays.

    A source a person decided is a book of its own is never a part. A book left with fewer than two parts that is not
    already arranged is no book: no empty guide row (the stray "1. Obélix, Satã-Satã, Peter Pan.pdf", 11-04)."""
    parts = [(source_id, area) for source_id, area in parts if not separated(db, source_id)]
    # Parts another book already holds stay where they are (below), so they make no new book either: 18:59:49 on 2026-11-21 the
    # reading of Albarracín's six parts, already arranged by the user's decision, made an empty "ALBARRACIN Bouldering AREA".
    free = [part for part in parts if not db.execute('SELECT 1 FROM source_guide_parts WHERE source_id=%s', (part[0],)).fetchone()]
    if len(free) < 2 and not db.execute('SELECT 1 FROM source_guides WHERE name=%s', (name,)).fetchone():
        return None
    guide_id = stable_id('source-guide', name)
    db.execute('INSERT INTO source_guides(id,name) VALUES(%s,%s) ON CONFLICT DO NOTHING', (guide_id, name))
    guide_id = db.execute('SELECT id FROM source_guides WHERE name=%s', (name,)).fetchone()['id']
    ordinal = db.execute('SELECT coalesce(max(ordinal),0) AS n FROM source_guide_parts WHERE guide_id=%s', (guide_id,)).fetchone()['n']
    added = 0
    for source_id, area in parts:
        if db.execute('SELECT 1 FROM source_guide_parts WHERE source_id=%s', (source_id,)).fetchone():
            continue
        ordinal += 1
        added += 1
        db.execute('INSERT INTO source_guide_parts(source_id,guide_id,ordinal,area_name) VALUES(%s,%s,%s,%s)', (source_id, guide_id, ordinal, area or ''))
    if added:
        audit(db, None, 'source.guide_arranged', None, {'guide': name, 'parts': added})
    return guide_id


def part_of(db, version_id):
    return db.execute('''SELECT p.*,g.name AS guide,s.display_name FROM source_guide_parts p JOIN source_guides g ON g.id=p.guide_id
        JOIN sources s ON s.id=p.source_id JOIN versions v ON v.source_id=s.id WHERE v.id=%s''', (version_id,)).fetchone()


def _text(value):
    return value if isinstance(value, str) else None


def context(db, version_id):
    """What the other parts say about areas and sectors, nearest first, within a budget."""
    part = part_of(db, version_id)
    if not part:
        return None
    others = db.execute('''SELECT p.ordinal,p.area_name,p.edition,s.display_name,v.id AS version_id FROM source_guide_parts p
        JOIN sources s ON s.id=p.source_id JOIN versions v ON v.source_id=s.id AND v.current
        WHERE p.guide_id=%s AND p.source_id<>%s ORDER BY p.area_name<>%s,abs(p.ordinal-%s),p.ordinal''',
                        (part['guide_id'], part['source_id'], part['area_name'], part['ordinal'])).fetchall()
    shared, cost = [], 0
    for other in others:
        # An earlier edition can't speak for the current book, though it can still use the current book.
        if other['edition'] == 'earlier' and part['edition'] == 'current':
            continue
        rows = db.execute('''SELECT f.subject_kind,f.subject_name,f.field,f.value FROM facts f WHERE f.version_id=%s
            AND f.subject_kind IN ('area','sector','place') AND NOT f.superseded AND NOT f.removed AND f.ready
            AND (f.field=ANY(%s) OR (f.field='name' AND f.subject_kind IN ('area','sector')))
            ORDER BY f.subject_kind='area' DESC,f.subject_kind='sector' DESC,f.subject_name,f.field''',
                          (other['version_id'], list(CONTEXT_FIELDS))).fetchall()
        for row in rows:
            text = _text(row['value'])
            if not text:
                continue
            item = {'file': other['display_name'], 'area': other['area_name'], 'kind': row['subject_kind'], 'name': row['subject_name'],
                    'field': row['field'], 'text': text[:600]}
            size = len(json.dumps(item, ensure_ascii=False))
            if cost + size > CONTEXT_BUDGET:
                break
            shared.append(item)
            cost += size
    return {'authority': 'read_only_other_parts_of_this_guide', 'guide': part['guide'], 'file': part['display_name'], 'area': part['area_name'],
            'edition': part['edition'],
            'parts': [{'file': other['display_name'], 'area': other['area_name'], 'edition': other['edition']} for other in others],
            'statements': shared}


def attach(db, row, packet):
    """Fixed once for a page, so later progress elsewhere doesn't reopen finished work."""
    if 'guideContext' in packet:
        return packet
    found = context(db, row['version_id'])
    return {**packet, 'guideContext': found} if found else packet


def _subject(db, key):
    return db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s', (key,)).fetchone()['source_subject_id']


def _area(db, version, part):
    """The part's own area record, or a new one where the file prints no introduction."""
    found = db.execute("SELECT * FROM entities WHERE version_id=%s AND kind='area' AND lower(name)=lower(%s)", (version['id'], part['area_name'])).fetchone()
    if found:
        return found
    key = stable_id(version['id'], 'guide-area', part['area_name'])
    first = db.execute('''SELECT f.* FROM facts f JOIN pages p ON p.id=f.page_id WHERE f.version_id=%s AND f.field='name'
        AND NOT f.superseded AND NOT f.removed AND f.ready ORDER BY p.number,f.id LIMIT 1''', (version['id'],)).fetchone()
    if not first:
        return None
    db.execute('''INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
        VALUES(%s,%s,'area',%s,'',NULL,%s,%s) ON CONFLICT DO NOTHING''',
               (key, version['id'], part['area_name'], Jsonb(['area:' + part['area_name'].casefold()]), Jsonb(first['citation'])))
    fact_revisions.bind_subject(db, str(version['source_id']), {'key': key})
    return db.execute('SELECT * FROM entities WHERE key=%s', (key,)).fetchone()


def _revive(db, identifier):
    """Rereading a page withdraws what was filed under it, and an arrangement is not that page's to withdraw."""
    return db.execute("""UPDATE facts SET superseded=false,ready=true WHERE id=%s AND superseded AND NOT removed RETURNING id""", (identifier,)).fetchone()


def _system_fact(db, version, entity, field, value, template, visibility, origin):
    identifier = stable_id(version['id'], entity['key'], 'guide', field, origin)
    if db.execute('SELECT 1 FROM facts WHERE id=%s', (identifier,)).fetchone():
        return identifier if _revive(db, identifier) else None
    db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,
        evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,%s,true,%s)''',
               (identifier, version['id'], template['page_id'], template['unit_id'], entity['key'], entity['kind'], entity['name'], field, Jsonb(value),
                Jsonb(template['citation']), stable_id(identifier, 'draft').replace('-', '') * 2, template['evidence_sha256'], REASON, 'source-guide-v1'))
    fact = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
    subject = str(_subject(db, entity['key']))
    observation = fact_revisions.observation_id(db, str(version['source_id']), subject, 'guide:' + field + ':' + origin)
    fact_revisions.materialize(db, fact, subject_id=subject, observation=str(observation), visibility=visibility)
    return identifier


def arrange(db, version):
    """Give a finished part its area. Facts only ever add a parent where a sector has none."""
    part = part_of(db, version['id'])
    if not part or not part['area_name']:
        return []
    area = _area(db, version, part)
    if not area:
        return []
    visibility = db.execute('SELECT fact_visibility FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['fact_visibility']
    template = db.execute('''SELECT f.* FROM facts f JOIN pages p ON p.id=f.page_id WHERE f.version_id=%s AND f.field='name'
        AND NOT f.superseded AND NOT f.removed AND f.ready ORDER BY p.number,f.id LIMIT 1''', (version['id'],)).fetchone()
    created = []
    if not db.execute("SELECT 1 FROM facts WHERE version_id=%s AND subject_key=%s AND field='name' AND NOT superseded AND NOT removed", (version['id'], area['key'])).fetchone():
        created.append(_system_fact(db, version, area, 'name', part['area_name'], template, visibility, 'area'))
    target = str(_subject(db, area['key']))
    relation = {'contract': 'source.subject-relation.v1', 'relation': 'parent', 'schemaVersion': 1, 'targetSourceSubjectId': target}
    for sector in db.execute("SELECT * FROM entities WHERE version_id=%s AND kind='sector' AND parent_key IS NULL", (version['id'],)).fetchall():
        db.execute('UPDATE entities SET parent_key=%s WHERE key=%s', (area['key'], sector['key']))
        created.append(_system_fact(db, version, sector, 'subject_relation', copy.deepcopy(relation), template, visibility, 'parent'))
    # Sectors already under this area stay there even after a reread withdrew the statement saying so.
    for sector in db.execute("SELECT key FROM entities WHERE version_id=%s AND kind='sector' AND parent_key=%s", (version['id'], area['key'])).fetchall():
        identifier = stable_id(version['id'], sector['key'], 'guide', 'subject_relation', 'parent')
        created.append(identifier if _revive(db, identifier) else None)
    return [item for item in created if item]


def maintain(db):
    """Arrange finished parts once each, and publish the arrangement once it can be."""
    for version in db.execute('''SELECT v.* FROM versions v JOIN source_guide_parts p ON p.source_id=v.source_id JOIN sources s ON s.id=v.source_id
        JOIN interpretation_runs r ON r.version_id=v.id WHERE v.current AND s.retired_at IS NULL AND r.state='complete' ''').fetchall():
        arrange(db, version)
        rows = db.execute('''SELECT f.* FROM facts f WHERE f.version_id=%s AND f.recipe='source-guide-v1' AND NOT f.superseded AND NOT f.removed
            AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)
            AND EXISTS(SELECT 1 FROM facts other JOIN decisions d ON d.fact_id=other.id JOIN entities e ON e.key=other.subject_key
                WHERE other.version_id=f.version_id AND d.decision='approved' AND (other.subject_key=f.subject_key OR e.parent_key=f.subject_key))
            ORDER BY f.id LIMIT %s''', (version['id'], BATCH)).fetchall()
        if rows:
            deliver(db, version, rows, REASON)
