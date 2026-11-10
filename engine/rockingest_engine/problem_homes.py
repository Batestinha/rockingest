"""Which boulder a problem is on, read again from the page that lists it.

A guide files a problem under a sector or an area when the reading missed the boulder
heading, the lettered label or the topo it hangs from. RockExplorer holds such a problem
back as a private draft; here the page is read once more with one question only: for
each of these problems, which of the boulders this page shows holds it? The answer is a
parent relation on the problem, delivered like the engine's other automatic readings,
and the owner's own rule then puts the problem on its boulder. Nothing is guessed from
proximity or page order: a problem the model cannot place stays where it was.
"""
import hashlib
import json
import re

import jsonschema
from psycopg.types.json import Jsonb

from . import fact_revisions
from .db import stable_id

STAGE = 'problem_homes'
UNIT_VERSION = 'problem-homes-v2'
RECIPE = 'problem-homes-v1'
FIELD = 'subject_relation'
MOST_PROBLEMS = 60
MOST_BOULDERS = 80
PHYSICAL = ('boulder',)
CONTAINERS = ('sector', 'area', 'region', 'place', 'crag', 'wall')
# A printed number or line counts as on a boulder when its box touches the boulder's marker, outline or topo box,
# or lies within this fraction of the page of it (the printed mark, not the reading's box, may sit just outside).
GAP = 0.02
KINDS = {'map_position': 'marker', 'topo_feature': 'topo'}
# Evidence that only claims nearness is not a printed link; one naming a printed link is.
NEAR_ONLY = re.compile(r'\b(near|nearest|closest|close to|next to|beside|adjacent|proximity|nearby)\b|\bwithin\b[^.,;]{0,30}\bof\b', re.I)
# Only contact counts as a printed spatial link: printed/drawn ON, INSIDE or TOUCHING the boulder, not beside it.
CONTACT = re.compile(r'\b(?:printed|written|drawn|marked|placed|sits?|lies?)\s+(?:on|onto|inside|over|within(?![^.,;]{0,30}\bof\b))\b|\btouch\w*\b|\binside\b|\bwithin\b(?![^.,;]{0,30}\bof\b)'
                     r'|\bon\s+(?:the|its|this)\s+(?:outline|marker|boulder|topo|photo)\b', re.I)

SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['homes'], 'properties': {
    'homes': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False, 'required': ['problem', 'boulder', 'evidence'], 'properties': {
        'problem': {'type': 'string'}, 'boulder': {'type': ['string', 'null']}, 'evidence': {'type': 'string'}}}}}}

PROMPT = '''This image is one page of a climbing guidebook. Below it is a list of problems (climbs) this page
mentions whose boulder we do not know, and a list of the boulders this page shows or names, each with a short
reference. For each problem, say which boulder it is on, using the boulder's reference, or null when this page
does not say. Use only what is printed: a heading over the problem list, a lettered or numbered label the problem
shares with a boulder's topo photo or sketch marker, a problem number printed ON or TOUCHING a boulder's marker or
outline on a sketch map, a line drawn on a boulder's topo photo, a caption, or the text.
The DASHED CYAN boxes with a reference (P1, B7) are ours, not printed: they only show where each listed problem
and boulder is on this page, and are never themselves evidence. Several topos on one page may each number their
problems from 1, so a number alone does not place a problem: the printed mark must sit on or touch that boulder.
Do not guess from nearness, position on the page or nearby names; a problem you cannot place from a printed link
on this page is null. Quote the printed words, or describe the printed mark (for example "13 printed on the
outline of the boulder in box B7"), as evidence.

'''


def _spelled(text):
    return ''.join(ch for ch in (text or '').lower() if ch.isalnum())


def homeless_problems(db, version_id):
    """Problems whose current parent is not a boulder, by the page that mentions them."""
    rows = db.execute("""SELECT e.key,e.name,e.source_label,e.parent_key,p.kind AS parent_kind,
            (SELECT f.page_id FROM facts f WHERE f.subject_key=e.key AND f.version_id=e.version_id AND NOT f.superseded AND NOT f.removed AND f.page_id IS NOT NULL
             ORDER BY f.field='name' DESC,f.field='source_label' DESC,f.id LIMIT 1) AS page_id
        FROM entities e LEFT JOIN entities p ON p.key=e.parent_key AND p.version_id=e.version_id
        WHERE e.version_id=%s AND e.kind IN ('problem','route') AND (p.kind IS NULL OR p.kind<>ALL(%s))
        AND EXISTS(SELECT 1 FROM source_entity_bindings b WHERE b.entity_key=e.key)""", (version_id, list(PHYSICAL))).fetchall()
    by_page = {}
    for row in rows:
        if row['page_id']:
            by_page.setdefault(str(row['page_id']), []).append(row)
    return by_page


def boulders_on_page(db, version_id, page_id):
    """The boulders this page shows or names: a map marker, a topo, a name or a label on the page."""
    return db.execute("""SELECT DISTINCT e.key,e.name,e.source_label,e.parent_key FROM entities e JOIN facts f ON f.subject_key=e.key AND f.version_id=e.version_id
        WHERE e.version_id=%s AND e.kind='boulder' AND f.page_id=%s AND NOT f.superseded AND NOT f.removed
        AND EXISTS(SELECT 1 FROM source_entity_bindings b WHERE b.entity_key=e.key) ORDER BY e.name,e.key""", (version_id, page_id)).fetchall()


def regions_on_page(db, version_id, page_id, keys):
    """Where each subject is on this page, and what it is there: a sketch marker, a topo, or printed text."""
    found = {}
    for row in db.execute("""SELECT subject_key,field,citation->'locator'->'region' AS region FROM facts
            WHERE version_id=%s AND page_id=%s AND subject_key=ANY(%s::text[]) AND NOT superseded AND NOT removed
            AND jsonb_typeof(citation->'locator'->'region')='object'
            ORDER BY field='topo_feature' DESC,field='map_position' DESC,id""", (version_id, page_id, [str(k) for k in keys])).fetchall():
        key = str(row['subject_key'])
        region = row['region'] or {}
        box = [region.get(name) for name in ('x', 'y', 'width', 'height')]
        if not all(isinstance(v, (int, float)) for v in box):
            continue
        box = [round(float(v), 4) for v in box]
        # The first (marker or topo first) is shown; every box the subject has on the page is checked.
        entry = found.setdefault(key, {'region': box, 'kind': KINDS.get(row['field'], 'text'), 'regions': []})
        if box not in entry['regions']:
            entry['regions'].append(box)
    return found


def context_for(db, version_id, page_id, problems):
    boulders = boulders_on_page(db, version_id, page_id)
    if not boulders:
        return None
    problems = sorted(problems, key=lambda r: str(r['key']))[:MOST_PROBLEMS]
    boulders = boulders[:MOST_BOULDERS]
    placed = regions_on_page(db, version_id, page_id, [r['key'] for r in problems] + [r['key'] for r in boulders])
    return {'pageId': str(page_id),
            'problems': {f'P{i}': {'key': str(row['key']), 'name': row['name'], 'label': row['source_label'], 'filedUnder': row['parent_kind'],
                                   **placed.get(str(row['key']), {})} for i, row in enumerate(problems, 1)},
            'boulders': {f'B{i}': {'key': str(row['key']), 'name': row['name'], 'label': row['source_label'],
                                   **placed.get(str(row['key']), {})} for i, row in enumerate(boulders, 1)}}


def due(db, version_id):
    """One reading per page that still lists a homeless problem, once per set of problems and boulders."""
    if db.execute("SELECT 1 FROM units WHERE version_id=%s AND receipt IS NULL AND kind IN ('page','interpretation') LIMIT 1", (version_id,)).fetchone():
        return []
    wanted = []
    for page_id, problems in homeless_problems(db, version_id).items():
        context = context_for(db, version_id, page_id, problems)
        if not context:
            continue
        shown = {'problems': sorted(v['key'] for v in context['problems'].values()), 'boulders': sorted(v['key'] for v in context['boulders'].values())}
        key = f"{UNIT_VERSION}:{page_id}:{hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()[:16]}"
        if db.execute('SELECT 1 FROM units WHERE version_id=%s AND input_key=%s', (version_id, key)).fetchone():
            continue
        wanted.append({'key': key, 'input': {'stage': STAGE, 'pageId': str(page_id), 'context': context}})
    return wanted


def _where(item):
    """Kind and box of a reference, as the model reads them on the gridded page."""
    if 'region' not in item:
        return {}
    x, y, w, h = item['region']
    return {'shown as': item['kind'], 'box': f'x {x:.2f}-{x + w:.2f}, y {y:.2f}-{y + h:.2f}'}


def _shown(context):
    return {'problems': {ref: {'name': item['name'], 'label': item['label'], 'filed under': item['filedUnder'], **_where(item)}
                         for ref, item in context['problems'].items()},
            'boulders': {ref: {'name': item['name'], 'label': item['label'], **_where(item)} for ref, item in context['boulders'].items()}}


def perform(unit, settings):
    from . import provider
    from .db import connect
    from .place_positions import labelled
    with connect() as db:
        page = db.execute('SELECT * FROM pages WHERE id=%s', (unit['input']['pageId'],)).fetchone()
    context = unit['input']['context']
    refs = {ref: item['region'] for group in ('problems', 'boulders') for ref, item in context[group].items() if 'region' in item}
    images = [labelled(page['image_blob'], refs, UNIT_VERSION)] if page and page['image_blob'] else None
    prompt = PROMPT + json.dumps(_shown(unit['input']['context']), ensure_ascii=False)
    result = provider.invoke('topo_extraction', prompt, SCHEMA, str(unit['id']), unit['attempt'], settings, image_blobs=images, quality_first=True)
    jsonschema.validate(result['output'], SCHEMA)
    return {'reading': result['output'], 'provider': result['provider']}


def commit(db, unit, result):
    receipt = {'reading': result['reading'], 'provider': result['provider']}
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL WHERE id=%s', (Jsonb(receipt), unit['id']))
    return receipt


def _gap(a, b):
    """Distance between two boxes on the page (0 when they touch or overlap), in page fractions."""
    dx = max(0.0, a[0] - (b[0] + b[2]), b[0] - (a[0] + a[2]))
    dy = max(0.0, a[1] - (b[1] + b[3]), b[1] - (a[1] + a[3]))
    return (dx * dx + dy * dy) ** 0.5


def checked_homes(context, reading):
    """Answers this page supports, and the ones it does not with why.

    An answer counts only when it names a listed problem and a shown boulder with printed evidence. Evidence that
    claims only nearness is not a printed link; only contact (printed on, inside or touching) is. When the page shows
    both boxes, the printed mark must be on or touching one of the boulder's boxes: a problem box away from all of
    them contradicts the answer, whatever it says. When only the boulder's box is known, contact must be stated."""
    found, rejected = {}, []
    for answer in reading.get('homes') or []:
        problem = context['problems'].get(answer['problem'])
        boulder = context['boulders'].get(answer['boulder'] or '')
        evidence = (answer.get('evidence') or '').strip()
        if not (problem and boulder and evidence):
            continue
        reason = None
        boxes = boulder.get('regions') or ([boulder['region']] if 'region' in boulder else [])
        if NEAR_ONLY.search(evidence) and not CONTACT.search(evidence):
            reason = 'near_only'
        elif 'region' in problem and boxes:
            if min(_gap(problem['region'], box) for box in boxes) > GAP:
                reason = 'contradiction'
        elif boxes and not CONTACT.search(evidence):
            # The page shows the boulder but we cannot see the problem's mark: only a stated contact places it.
            reason = 'unlocated'
        if reason:
            rejected.append({'problem': problem['key'], 'boulder': boulder['key'], 'reason': reason, 'evidence': evidence[:500],
                             'problemRegion': problem.get('region'), 'boulderRegion': boulder.get('region')})
            continue
        found[problem['key']] = (boulder['key'], evidence[:500])
    return found, rejected


def homes(context, reading):
    """(problem key, boulder key, evidence) for every answer that names a problem and a boulder this page shows."""
    return checked_homes(context, reading)[0]


NOTE = 'The page that lists this problem names its boulder.'
REJECTED = 'problem_home.rejected'
GONE = 'the page reading no longer places this problem'


def apply(db, version):
    """State the boulder of every problem a page reading placed, and deliver it for approved problems."""
    from .place_positions import _approved, _subject, deliver
    units = db.execute("""SELECT id,input,receipt FROM units WHERE version_id=%s AND input->>'stage'=%s AND receipt IS NOT NULL ORDER BY completed_at""",
                       (version['id'], STAGE)).fetchall()
    if not units:
        return
    keep, source = set(), str(version['source_id'])
    for unit in units:
        found, rejected = checked_homes(unit['input']['context'], unit['receipt']['reading'])
        for answer in rejected:
            # Visible to review, once per reading, problem and reason: the page answered but did not support it.
            if not db.execute("""SELECT 1 FROM audit WHERE action=%s AND resource_id=%s AND details->>'unitId'=%s AND details->>'reason'=%s""",
                              (REJECTED, answer['problem'], str(unit['id']), answer['reason'])).fetchone():
                db.execute('INSERT INTO audit(actor_id,action,resource_id,details) VALUES(NULL,%s,%s,%s)',
                           (REJECTED, answer['problem'], Jsonb({**answer, 'unitId': str(unit['id']), 'pageId': unit['input']['pageId'], 'recipe': RECIPE})))
        for problem_key, (boulder_key, evidence) in found.items():
            if not _approved(db, version['id'], problem_key):
                continue
            problem, boulder = _subject(db, problem_key), _subject(db, boulder_key)
            if not problem or not boulder:
                continue
            # The page and printed box the answer rests on travel with the delivered parent, so owner and audit can trace it.
            citation = db.execute("""SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed AND field<>%s
                ORDER BY page_id=%s DESC,jsonb_typeof(citation->'locator'->'region')='object' DESC NULLS LAST,
                field='name' DESC LIMIT 1""", (version['id'], problem_key, FIELD, unit['input']['pageId'])).fetchone()
            if not citation:
                continue
            value = {'schemaVersion': 1, 'contract': 'source.subject-relation.v1', 'relation': 'parent', 'targetSourceSubjectId': str(boulder['source_subject_id'])}
            identifier = stable_id(version['id'], problem_key, RECIPE, FIELD, 'home')
            keep.add(identifier)
            observation = fact_revisions.observation_id(db, source, str(problem['source_subject_id']), 'problem-home')
            found = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
            note = NOTE + ' ' + evidence
            if not found:
                db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                    fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,%s,true,%s)''',
                    (identifier, version['id'], unit['input']['pageId'], unit['id'], problem_key, problem['kind'], citation['subject_name'], FIELD, Jsonb(value),
                     Jsonb(citation['citation']), stable_id(identifier, 'draft').replace('-', '') * 2, citation['evidence_sha256'], note, RECIPE))
                found = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
                fact_revisions.materialize(db, found, subject_id=str(problem['source_subject_id']), observation=str(observation), visibility='MEMBERS')
            elif found['value'] != value or found['removed']:
                db.execute('UPDATE facts SET value=%s,removed=false,verification_note=%s WHERE id=%s', (Jsonb(value), note, identifier))
                found = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
                fact_revisions.materialize(db, found, subject_id=str(problem['source_subject_id']), observation=str(observation), visibility='MEMBERS', successor=True)
            # The producer's own index follows the reading, so later passes see the problem on its boulder.
            db.execute('UPDATE entities SET parent_key=%s WHERE key=%s AND version_id=%s', (boulder_key, problem_key, version['id']))
    for fact in db.execute('''SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        WHERE f.version_id=%s AND f.recipe=%s AND NOT f.removed AND NOT f.superseded AND NOT f.id=ANY(%s::uuid[])''', (version['id'], RECIPE, [str(i) for i in keep])).fetchall():
        subject = _subject(db, fact['subject_key'])
        db.execute('UPDATE facts SET removed=true,verification_note=%s WHERE id=%s', (GONE, fact['id']))
        fact_revisions.materialize(db, {**fact, 'removed': True, 'verification_note': GONE}, subject_id=str(subject['source_subject_id']),
                                   observation=str(fact['observation_id']), visibility='MEMBERS', successor=True, reason=GONE)
    pending = db.execute("""SELECT f.* FROM facts f WHERE f.version_id=%s AND f.recipe=%s AND f.ready AND NOT f.superseded AND f.delivery_revision_id IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256) ORDER BY f.id LIMIT 200""", (version['id'], RECIPE)).fetchall()
    if pending:
        deliver(db, version, pending, 'the boulder each page says its problems are on')
