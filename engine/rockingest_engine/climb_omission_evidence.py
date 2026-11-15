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
        **({'capture':'web-text'} if p.get('url') and not p['image_blob'] else {}),
        'image':images.index(p['image_blob'])+1 if p['image_blob'] else None} for p in pages]
    return originals,images


def manifest(pages):
    # The web-text marker is part of the question: only questions citing a web
    # page's text capture change identity; scanned-guide questions are unchanged.
    return [{'id':str(p['id']),'number':p['number'],'title':p['title'],'sha256':p['sha256'],
        'imageSha256':p['image_blob'],'textSha256':wire_digest(p['text'] or ''),
        'textLength':len(p['text'] or ''),
        **({'capture':'web-text'} if p.get('url') and not p['image_blob'] else {})} for p in pages]
