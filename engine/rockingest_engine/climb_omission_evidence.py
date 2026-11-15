"""Original evidence for an omission question, independent of assembly churn.

Field selection is retrieval, never an absence verdict. Native assessment must
still establish that the resulting source scope can answer the question.
"""
import re

from .current_publications import active_sql
from .climb_readiness import REQUIRED_FIELDS
from .fact_revisions import wire_digest

POLICY = 'climb-omission-question-v2'
GEOGRAPHY = REQUIRED_FIELDS | {'source_label','topo_feature','description','access',
    'access_description','approach','approach_description','source_description','source_access'}


def contextual(field):
    return field in GEOGRAPHY or bool(re.fullmatch(
        r'source_.*(?:map|location|whereabouts|access|approach|description).*',field))


def recovery_targets(graph,elements,published):
    """An omission question rechecks its evidence, not unrelated grades/prose."""
    fields=set();features=set()
    for element in elements:
        if element=='name':fields.update(('name','source_name','subject_kind'))
        elif element in ('sector','area','region'):fields.update(('parent','subject_relation','spatial_observation','subject_kind'))
        elif element=='location':fields.update(('latitude','longitude','map_position','spatial_observation','location_description','whereabouts','source_whereabouts'));features.add('map_marker')
        elif element=='photograph':fields.update(('rock_photo','topo_reference'));features.update(('rock_photo','topo_reference'))
        elif element=='line':fields.update(('topo_line','topo_reference'));features.update(('route_line','topo_reference'))
        elif element=='guidebook_map':fields.add('spatial_observation');features.update(('map_figure','map_marker'))
    selected={t for t in published if t.startswith('entity:')}
    selected.update('claim:'+c['id'] for c in graph['claims'] if c['field'] in fields and 'claim:'+c['id'] in published)
    selected.update('feature:'+f['id'] for f in graph['features'] if f['kind'] in features and 'feature:'+f['id'] in published)
    return sorted(selected)


def questions(db, version, candidate):
    """Use current primary AND supporting originals; exclude retired readings."""
    subjects=set(candidate['dependencies'])
    direct={s['subjectId'] for r in candidate['records']
        if r['fields']['kind'] in ('PROBLEM','ROUTE','PITCH','BOULDER','CLIFF')
        for s in r['fields'].get('sources',[]) if s['sourceId']==str(version['source_id'])}
    if candidate.get('subjectId'):direct.add(candidate['subjectId'])
    facts=db.execute('''SELECT DISTINCT f.id,f.page_id,f.field,b.source_subject_id
        FROM facts f JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND b.source_subject_id=ANY(%s::uuid[])
        AND NOT f.superseded AND NOT f.removed AND '''+active_sql()+''' LIMIT 100001''',
        (version['id'],sorted(subjects))).fetchall()
    if len(facts)>100000:raise ValueError('climb_omission_evidence_bound')
    primary={str(f['id']):{str(f['page_id'])} for f in facts}
    for extra in db.execute('SELECT fact_id,page_id FROM fact_evidence WHERE fact_id=ANY(%s::uuid[])',
                            (list(primary),)).fetchall():
        primary[str(extra['fact_id'])].add(str(extra['page_id']))
    groups={}
    for element in sorted(candidate['missing']):
        chosen=[f for f in facts if str(f['source_subject_id']) in direct
            or element!='name' and contextual(f['field'])]
        ids=sorted({p for f in chosen for p in primary[str(f['id'])]})
        related=sorted({str(f['source_subject_id']) for f in chosen})
        key=(tuple(ids),tuple(related))
        groups.setdefault(key,[]).append(element)
    all_pages=sorted({p for ids,_ in groups for p in ids})
    if len(all_pages)>2048:raise ValueError('climb_omission_evidence_bound')
    pages={str(r['id']):r for r in db.execute('''SELECT id,number,sha256,image_blob,text,title,url
        FROM pages WHERE id=ANY(%s::uuid[]) ORDER BY number,id''',(all_pages,)).fetchall()}
    result=[]
    for (ids,related),elements in groups.items():
        if not ids or any(p not in pages for p in ids):return []
        originals=sorted((pages[p] for p in ids),key=lambda p:(p['number'],str(p['id'])))
        for element in elements:
            result.append({'elements':[element],'subjectIds':list(related),'pages':originals})
    return result


SHARED_LOCATION_SCOPE = ('Shared SECTOR question: decide whether the supplied originals give a precise or estimated '
    'geographic position (coordinates, a marker on a georeferenced map, a measured distance and bearing) for ANY '
    'individual climb or rock of this sector. ABSENT means none does; PRESENT names the climbs or rocks that have one; '
    'UNRESOLVED when this slice cannot establish it. Originals marked imageOmitted are photographs or topos: they show '
    'where a line runs on its rock, not a geographic position, so only their printed text is part of this question. '
    'Guide maps keep their images. Assess this complete slice; other slices in scopeManifest are assessed separately.')


def sector_members(db, version, structure, node):
    """Earlier readings the verified outline placed in one sector, with their climbs and rocks."""
    members = {node} | {s for s, n in structure['legacy'].items() if n == node} | \
        {s for s, n in structure.get('legacyRocks', {}).items() if n == node}
    rocks = {s for s, n in structure['nodes'].items() if n['parentSubjectId'] == node}
    members |= rocks | {s for s, n in structure['legacy'].items() if n in rocks}
    for _ in range(3):
        children = {str(r['source_subject_id']) for r in db.execute('''SELECT DISTINCT b.source_subject_id
            FROM facts f JOIN source_entity_bindings b ON b.entity_key=f.subject_key
            WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed AND f.field='subject_relation'
            AND f.value->>'relation'='parent' AND f.value->>'targetSourceSubjectId'=ANY(%s)
            UNION SELECT child.source_subject_id FROM entities e
            JOIN source_entity_bindings child ON child.entity_key=e.key
            JOIN source_entity_bindings parent ON parent.entity_key=e.parent_key
            WHERE e.version_id=%s AND parent.source_subject_id=ANY(%s::uuid[]) LIMIT 20001''',
            (version['id'], sorted(members), version['id'], sorted(members))).fetchall()}
        if len(children) > 20000:
            raise ValueError('climb_shared_location_bound')
        # A reading the outline rejected is not part of this sector.
        children = {c for c in children if structure['legacy'].get(c, 0) is not None}
        if children <= members:
            break
        members |= children
    return members


def shared_location(db, version, structure, candidate):
    """One location-absence question shared by every climb of an outline sector.

    Returns a question for the candidate's 'location' element, or None when the
    shared scope does not cover the climb's own originals (it then keeps its own).
    """
    sector = next((r for r in candidate['records'] if r['fields']['kind'] == 'SECTOR'), None)
    node = next((s['subjectId'] for s in (sector or {'fields': {'sources': []}})['fields']['sources']
                 if s['subjectId'] in structure['nodes']), None)
    if not node:
        return None
    members = sector_members(db, version, structure, node)
    rows = db.execute('''SELECT DISTINCT f.page_id,b.source_subject_id FROM facts f
        JOIN source_entity_bindings b ON b.entity_key=f.subject_key WHERE f.version_id=%s
        AND NOT f.superseded AND NOT f.removed AND b.source_subject_id=ANY(%s::uuid[]) LIMIT 100001''',
        (version['id'], sorted(members | set(candidate['dependencies'])))).fetchall()
    if len(rows) > 100000:
        raise ValueError('climb_shared_location_bound')
    scope = {str(r['page_id']) for r in rows if str(r['source_subject_id']) in members}
    own = {str(r['page_id']) for r in rows if str(r['source_subject_id']) == candidate['subjectId']}
    if not own or not own <= scope or len(scope) > 2048:
        return None
    maps = {n for n in structure['nodes'][node]['guideMaps']['pageNumbers']} | {r['number'] for r in db.execute(
        '''SELECT p.number FROM source_map_calibrations c JOIN pages p ON p.id=c.page_id
        WHERE c.version_id=%s AND c.status='fitted' ''', (version['id'],)).fetchall()}
    pages = []
    for page in db.execute('''SELECT id,number,sha256,image_blob,text,title,url FROM pages
            WHERE id=ANY(%s::uuid[]) ORDER BY number,id''', (sorted(scope),)).fetchall():
        if page['image_blob'] and page['number'] not in maps:
            page = {**page, 'image_blob': None, 'imageOmitted': page['image_blob']}
        pages.append(page)
    return {'elements': ['location'], 'subjectIds': sorted(members), 'pages': pages,
            'shared': {'scope': 'sector', 'id': sector['id'], 'name': sector['fields'].get('name', ''), 'subjectId': node}}


def batches(pages):
    """Pack by actual text/image cost, not an arbitrary four-page count."""
    result=[];current=[];images=set();characters=0
    for page in pages:
        text=page['text'] or ''
        for start in range(0,max(1,len(text)),16000):
            part={**page,'text':text[start:start+16000],'textStart':start,'textEnd':min(start+16000,len(text)),
                  'textLength':len(text)}
            added={page['image_blob']} if page['image_blob'] else set()
            if current and (characters+len(part['text'])>64000 or len(images|added)>4 or len(current)>=64):
                result.append(current);current=[];images=set();characters=0
            current.append(part);images|=added;characters+=len(part['text'])
    if current:result.append(current)
    if len(result)>2048:raise ValueError('climb_omission_evidence_bound')
    return result


def evidence(pages):
    images=list(dict.fromkeys(p['image_blob'] for p in pages if p['image_blob']))
    originals=[{'id':str(p['id']),'number':p['number'],'sha256':p['sha256'],
        'imageSha256':p['image_blob'],'title':p['title'],'text':p['text'],
        **{k:p[k] for k in ('textStart','textEnd','textLength') if k in p},
        # A web page's text capture has no page image by design: its pictures
        # are separate originals. Say so, rather than leave a missing image.
        **({'imageOmitted':True} if p.get('imageOmitted') else
           {'capture':'web-text'} if p.get('url') and not p['image_blob'] else {}),
        'image':images.index(p['image_blob'])+1 if p['image_blob'] else None} for p in pages]
    return originals,images


def manifest(pages):
    # The web-text marker is part of the question: only questions citing a web
    # page's text capture change identity; scanned-guide questions are unchanged.
    return [{'id':str(p['id']),'number':p['number'],'title':p['title'],'sha256':p['sha256'],
        'imageSha256':p.get('imageOmitted') or p['image_blob'],'textSha256':wire_digest(p['text'] or ''),
        'textLength':len(p['text'] or ''),
        **({'imageOmitted':True} if p.get('imageOmitted') else
           {'capture':'web-text'} if p.get('url') and not p['image_blob'] else {})} for p in pages]
