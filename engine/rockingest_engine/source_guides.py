"""Files that are parts of one guidebook.

A guide's parts are read one at a time, so a part cannot otherwise see what
another prints: an area's introduction, access notes, or the parking a later
sector refers to. Other parts are offered as read-only context, never as evidence,
and the area a file sits under comes from how the guide is arranged.
"""
import copy
import json
import sys

from psycopg.types.json import Jsonb

from . import fact_revisions
from .db import audit, connect, stable_id
from .place_positions import BATCH, deliver

CONTEXT_FIELDS = ('access', 'approach', 'parking', 'description', 'rock_type', 'source_landing', 'source_style', 'source_drying_time')
CONTEXT_BUDGET = 12000
REASON = 'Area from how the guide is arranged'

# Areas in the guide's order, each with its files in order. "2. Gigante.pdf" comes
# from an earlier edition: the current book omits Gigante. "Praia do Cavalo" is not
# a part, because Cabo da Roca's version is more recent.
SINTRA = ('Sintra Boulder Guide', [
    ('Malveira', ['1. Obélix, Satã-Satã, Peter Pan.pdf', '2. Campo Base S, Campo Base N, Katana Wall.pdf', '3. Dinossauros, Monte da Cruz.pdf', '4. Vivendas.pdf']),
    ('Pedra Amarela', ['Pedra Amarela.pdf']),
    ('Peninha', ['Peninha.pdf']),
    ('Capuchos', ['Capuchos.pdf']),
    ('Monte Rodel', ['Monte Rodel.pdf']),
    ('Vale das Acácias', ['Vale das Acácias.pdf']),
    ('Altos Picos', ['Altos Picos.pdf']),
    ('Albarrasintra', ['1. Mito & Meca.pdf', '2. Blairwitch Woods; Cavaleiro Monge, Pedra Branca.pdf']),
    ('São Pedro', ['São Pedro.pdf']),
    ('Tapada', ['1. FHM & Grande Canhão, Éden, Canal & Arca.pdf', '2. Gigante.pdf', '3. Purgatório & Encosta, Paises Baixos, Prison, Fortaleza & Encosta.pdf']),
])
EARLIER_EDITION = {'2. Gigante.pdf'}


def seed(db, guide=SINTRA):
    name, areas = guide
    guide_id = stable_id('source-guide', name)
    db.execute('INSERT INTO source_guides(id,name) VALUES(%s,%s) ON CONFLICT DO NOTHING', (guide_id, name))
    ordinal, missing = 0, []
    for area, files in areas:
        for filename in files:
            ordinal += 1
            source = db.execute("SELECT id FROM sources WHERE display_name=%s AND kind='file' AND retired_at IS NULL", (filename,)).fetchone()
            if not source:
                missing.append(filename)
                continue
            db.execute('''INSERT INTO source_guide_parts(source_id,guide_id,ordinal,area_name,edition) VALUES(%s,%s,%s,%s,%s)
                ON CONFLICT (source_id) DO UPDATE SET guide_id=excluded.guide_id,ordinal=excluded.ordinal,area_name=excluded.area_name,edition=excluded.edition''',
                       (source['id'], guide_id, ordinal, area, 'earlier' if filename in EARLIER_EDITION else 'current'))
    audit(db, None, 'source.guide_arranged', None, {'guide': name, 'parts': ordinal - len(missing), 'missing': missing})
    return {'guide': name, 'parts': ordinal - len(missing), 'missing': missing}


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


def _system_fact(db, version, entity, field, value, template, visibility, origin):
    identifier = stable_id(version['id'], entity['key'], 'guide', field, origin)
    if db.execute('SELECT 1 FROM facts WHERE id=%s', (identifier,)).fetchone():
        return None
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
    if not part:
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


if __name__ == '__main__':
    with connect() as database:
        print(json.dumps(seed(database)), flush=True)
    sys.exit(0)
