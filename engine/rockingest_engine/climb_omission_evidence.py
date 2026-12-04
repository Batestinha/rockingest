"""Original evidence for an omission question, independent of assembly churn.

Field selection is retrieval, never an absence verdict. Native assessment must
still establish that the resulting source scope can answer the question.
"""
import re

from .current_publications import active_sql
from .climb_readiness import REQUIRED_FIELDS
from .db import stable_id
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
        elif element=='approach':fields.update(('access','access_description','approach','approach_description','source_access',
            'source_landing','source_info','description','hazard','approach_route','served_by_parking','spatial_observation'))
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
        if not ids or any(p not in pages for p in ids):
            continue
        originals=sorted((pages[p] for p in ids),key=lambda p:(p['number'],str(p['id'])))
        for element in elements:
            whole_source=None
            if candidate.get('_letteredTextOnly'):
                from lettered_pdf_absence import ELEMENTS, scope
                if element in ELEMENTS:
                    whole_source=scope(db,version,candidate,element)
            scope_sha,source_pages=whole_source or (None,originals)
            shown=attached_documents(db,version,element,original_links(db,version,element,source_pages))
            result.append({'elements':[element],'subjectIds':list(related),'pages':shown,
                           **({'sourceScopeSha256':scope_sha} if scope_sha else {})})
    return result


SHARED_LOCATION_SCOPE = ('Shared SECTOR question: decide whether the supplied originals give a precise or estimated '
    'geographic position (coordinates, a marker on a georeferenced map, a measured distance and bearing) for ANY '
    'individual climb or rock of this sector. ABSENT means none does; PRESENT names the climbs or rocks that have one; '
    'UNRESOLVED when this slice cannot establish it. Originals marked imageOmitted are photographs or topos: they show '
    'where a line runs on its rock, not a geographic position, so only their printed text is part of this question. '
    'Guide maps keep their images. Assess this complete slice; other slices in scopeManifest are assessed separately.')


SHARED_APPROACH_SCOPE = ('Shared SECTOR access question: decide whether the supplied originals state how to walk to this '
    'sector: written directions, a path or trail, a walking time or distance from a parking, road or landmark, a map or '
    'linked map that draws the walk, or words saying its rocks stand right by the parking. A parking, a road or the '
    'sector\'s position alone is not an approach. Words written for another sector count only where they also describe '
    'reaching this one. PRESENT: name the page and say exactly where the directions are, so the source interpretation '
    'can recover them. ABSENT: no supplied original states any way to walk to this sector; cite every page you '
    'inspected. UNRESOLVED when this slice cannot establish it (illegible, cut off, or the directions are on a page not '
    'supplied: name it). Assess this complete slice; other slices in scopeManifest are assessed separately.')


def shared_approach(db, version, structure, sector, node):
    """One approach question shared by every climb of an outline sector (access_omission), or None.

    It reads the full original pages, never the readings: the sector's own, its qualifying sibling's and its parent
    area's (sector_access.shared_places), so directions the readings dropped come back PRESENT instead of being
    declared missing (Praia da Ursa, 2026-11-19: what Rockingest did not find is not what the guide does not say).
    Every page keeps its image: a map, a topo or a photograph can draw the walk. Sent as text only, Praia Adraga's 13
    pictures left its answer UNRESOLVED, "a path drawn on them is unread and absence is not established" (Cabo da Roca,
    2026-11-20), and an absence is never accepted over originals the assessor has not seen."""
    from . import original_signals
    from .sector_access import shared_places
    members = sector_members(db, version, structure, node)
    subjects = set(members)
    places = shared_places(db, version, structure, node, members)
    if places:
        siblings, parent = places
        for sibling in siblings:
            subjects |= sector_members(db, version, structure, sibling)
        subjects |= {parent} | {s for s, n in structure['legacy'].items() if n == parent}
    scope = [str(r['page_id']) for r in db.execute('''SELECT DISTINCT f.page_id FROM facts f
        JOIN source_entity_bindings b ON b.entity_key=f.subject_key WHERE f.version_id=%s
        AND b.source_subject_id=ANY(%s::uuid[]) AND f.page_id IS NOT NULL AND NOT f.superseded AND NOT f.removed
        AND '''+active_sql()+''' LIMIT 2049''', (version['id'], sorted(subjects))).fetchall()]
    if not scope or len(scope) > 2048:
        return None
    pages = list(db.execute('''SELECT id,number,sha256,image_blob,text,title,url FROM pages
            WHERE id=ANY(%s::uuid[]) ORDER BY number,id''', (sorted(scope),)).fetchall())
    return {'elements': ['approach'], 'subjectIds': sorted(subjects), 'pages': original_signals.annotate(db, version, pages),
            'shared': {'scope': 'sector', 'id': sector['id'], 'name': sector['fields'].get('name', ''), 'subjectId': node}}


SHARED_SCOPES = {'location': SHARED_LOCATION_SCOPE, 'approach': SHARED_APPROACH_SCOPE}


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


def book_members(db, version, structure):
    """Every reading of this source the verified outline did not reject: the places the book's region holds.

    At the REGION level the book reading governs (book_reading.govern_outline_region), so the book region holds the
    whole guide. Its map question is asked over all of their originals, one question per source: with only its own
    subject it found no original and stayed pending without asking anything (16e, 2026-11-21: 57 climbs of five
    sources on container_map_assessment_pending)."""
    members = {str(r['source_subject_id']) for r in db.execute('''SELECT DISTINCT b.source_subject_id
        FROM facts f JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed LIMIT 20001''', (version['id'],)).fetchall()}
    if len(members) > 20000:
        raise ValueError('climb_shared_location_bound')
    # A reading the outline rejected is not part of the book's places.
    return {s for s in members if (structure.get('legacy') or {}).get(s, 0) is not None}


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
    pages = original_links(db, version, 'location', pages)
    return {'elements': ['location'], 'subjectIds': sorted(members), 'pages': pages,
            'shared': {'scope': 'sector', 'id': sector['id'], 'name': sector['fields'].get('name', ''), 'subjectId': node}}


def original_links(db, version, element, pages):
    """A location question also shows what its pages' originals link to (map markers, coordinates).

    The text capture of a web page or PDF drops its link targets; an absence judged from
    that text alone shares the capture's blind spot. Other elements keep their evidence."""
    from . import original_signals
    if element not in original_signals.LOCATION_ELEMENTS:
        return pages
    return original_signals.annotate(db, version, pages)


def attached_documents(db, version, element, pages, *, linked_from=None):
    """A photograph or line question also shows the pictures of the source's own documents its pages link
    (an attachment's topo), after its own pages, once each, when they are few enough to show whole
    (original_signals.SHOWN_PICTURES). A larger document is never cut short: its absence is judged by
    whether the parent's verified reading of it accounted for every line it found (absence_blockers).
    Other elements keep their evidence."""
    from . import original_signals
    if element not in original_signals.PICTURE_ELEMENTS:
        return pages
    have = {str(p['id']) for p in pages}
    added = [p for p in original_signals.attachment_pages(
        db, version, linked_from if linked_from is not None else sorted(have)) if str(p['id']) not in have]
    return [*pages, *added] if added else pages


def batches(pages):
    """Pack by actual text/image cost, not an arbitrary four-page count."""
    result=[];current=[];images=set();characters=0
    for page in pages:
        text=page['text'] or ''
        for start in range(0,max(1,len(text)),16000):
            part={**page,'text':text[start:start+16000],'textStart':start,'textEnd':min(start+16000,len(text)),
                  'textLength':len(text)}
            if start:part.pop('originalLinks',None)  # A page's links are shown once, with its first part.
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
        **({'originalLinks':p['originalLinks']} if p.get('originalLinks') else {}),
        'image':images.index(p['image_blob'])+1 if p['image_blob'] else None} for p in pages]
    return originals,images


def manifest(pages):
    # The web-text marker is part of the question: only questions citing a web
    # page's text capture change identity; scanned-guide questions are unchanged.
    return [{'id':str(p['id']),'number':p['number'],'title':p['title'],'sha256':p['sha256'],
        'imageSha256':p.get('imageOmitted') or p['image_blob'],'textSha256':wire_digest(p['text'] or ''),
        'textLength':len(p['text'] or ''),
        **({'imageOmitted':True} if p.get('imageOmitted') else
           {'capture':'web-text'} if p.get('url') and not p['image_blob'] else {}),
        # A page whose original links nothing keeps its manifest entry, and so its question.
        **({'originalLinksSha256':wire_digest(p['originalLinks'])} if p.get('originalLinks') else {})} for p in pages]


# One photograph/line question per stable group of a sector's inventory climbs
# (2026-11-19). A per-climb question re-read ~112 originals (90 of them pictures)
# in ~25 slices for every climb: Cabo da Roca owed ~7,600 such slices for 194
# climbs. The group question reads each sector picture once for up to GROUP_SIZE
# climbs, with one answer per climb. A climb still owns its verdict: it is
# answered here only when the group scope covers all of its own picture pages, an
# answer counts for it only when the independent check agrees for that climb and
# cites only its own pages, and anything else falls back to its own question.
SHARED_PHOTO_POLICY = 'climb-omission-shared-photo-v1'
SHARED_PHOTO_ELEMENTS = ('photograph', 'line')
GROUP_SIZE = 20
SHARED_PHOTO_SCOPE = ('Shared CLIMB GROUP question. Assess EACH listed climb separately and return exactly one answer '
    'per listed climb and element. photograph: an actual photograph of that climb\'s own rock in these originals. '
    'line: that climb\'s own line drawn on such a photograph. ABSENT only when this slice\'s originals establish that '
    'none shows it. PRESENT must cite the page and say where that climb\'s rock is on it and, for a line, the printed '
    'label or name that identifies that line as this climb\'s. A photo or line of a different climb or rock (for '
    'example label 17 when the climb is 7) is not this climb\'s. UNRESOLVED when this slice cannot establish it. '
    'Cite only pages that show or concern that climb\'s own rock. Text-only originals cannot hold a photograph and '
    'are omitted from this question. Maps, sketches and diagrams are not photographs. Assess this complete slice; '
    'other slices in scopeManifest are assessed separately.')


def picture_pages(pages):
    """The originals of a question that can hold a photograph."""
    return {str(p['id']) for p in pages if p.get('image_blob')}


def outline_ancestors(structure, node):
    """The outline places above a sector, and the earlier readings mapped onto them."""
    places = set()
    current = structure['nodes'][node].get('parentSubjectId')
    while current and current in structure['nodes'] and current not in places:
        places.add(current)
        current = structure['nodes'][current].get('parentSubjectId')
    return places | {s for s, n in structure['legacy'].items() if n in places}


def climb_group(inventory, subject):
    """The stable group of an adopted sector inventory holding one climb reading.

    Groups partition ALL the inventory's climbs in id order, so completions never
    shift them; they change only when the inventory itself is re-adopted."""
    structure = (inventory or {}).get('structure') or {}
    entry = structure.get('readings', {}).get(str(subject))
    climbs = structure.get('climbs') or {}
    if not entry or entry.get('disposition') != 'SAME_CLIMB' or entry.get('climbId') not in climbs:
        return None
    ids = sorted(climbs)
    index = ids.index(entry['climbId']) // GROUP_SIZE
    members = ids[index * GROUP_SIZE:(index + 1) * GROUP_SIZE]
    subjects = {cid: sorted(s for s, e in structure['readings'].items()
                            if e.get('disposition') == 'SAME_CLIMB' and e.get('climbId') == cid) for cid in members}
    return {'index': index, 'climbId': entry['climbId'], 'members': members, 'subjects': subjects,
            'climbs': climbs, 'inventorySha256': structure.get('inventorySha256') or inventory.get('inventory_sha256')}


def photo_scope(db, version, structure, node):
    """Every picture cited by the sector's readings, or by its ancestors' geography.

    A photo of a climb's rock is often an area or region overview, so ancestors'
    pictures stay in; only text-only originals, which cannot hold a photograph,
    are left out. Chosen by content, never by the citing record's level."""
    members = sector_members(db, version, structure, node)
    ancestors = outline_ancestors(structure, node)
    rows = db.execute('''SELECT DISTINCT f.id,f.page_id,f.field,b.source_subject_id::text subject FROM facts f
        JOIN source_entity_bindings b ON b.entity_key=f.subject_key WHERE f.version_id=%s
        AND NOT f.superseded AND NOT f.removed AND '''+active_sql()+''' AND b.source_subject_id=ANY(%s::uuid[]) LIMIT 100001''',
        (version['id'], sorted(members | ancestors))).fetchall()
    if len(rows) > 100000:
        raise ValueError('climb_shared_photo_bound')
    chosen = {str(r['id']): str(r['page_id']) for r in rows if r['subject'] in members or contextual(r['field'])}
    pages = set(chosen.values())
    for extra in db.execute('SELECT page_id FROM fact_evidence WHERE fact_id=ANY(%s::uuid[])', (list(chosen),)).fetchall():
        pages.add(str(extra['page_id']))
    if len(pages) > 2048:
        raise ValueError('climb_shared_photo_bound')
    pictures = [p for p in db.execute('''SELECT id,number,sha256,image_blob,text,title,url FROM pages
        WHERE id=ANY(%s::uuid[]) AND image_blob IS NOT NULL ORDER BY number,id''', (sorted(pages),)).fetchall()]
    # The sector's text pages link its own topos (attachments): their pictures are this scope's too.
    return attached_documents(db, version, 'photograph', pictures, linked_from=sorted(pages))


def shared_photo(db, version, structure, candidate, own_pages):
    """The group question answering photograph and line for this climb, or None.

    None keeps the climb's own per-climb questions: no adopted inventory lists it,
    or the group scope does not cover every picture of its own question."""
    if not structure:
        return None
    from . import climb_inventory
    if not climb_inventory.enabled(db, version['id']):
        return None
    sector = next((r for r in candidate['records'] if r['fields']['kind'] == 'SECTOR'), None)
    node = next((s['subjectId'] for s in (sector or {'fields': {'sources': []}})['fields']['sources']
                 if s['subjectId'] in structure['nodes']), None)
    if not node or structure['nodes'][node]['kind'] != 'SECTOR':
        return None
    inventory = climb_inventory.adopted(db, version['id'], node)
    group = climb_group(inventory, candidate.get('subjectId'))
    if not group:
        return None
    pages = photo_scope(db, version, structure, node)
    scope = {str(p['id']) for p in pages}
    own = set(own_pages)
    if not own or not own <= scope:
        return None
    rocks = {**{s: n for s, n in structure['nodes'].items() if n['kind'] in ('CLIFF', 'BOULDER')},
             **(((inventory['structure'].get('rocks') or {}).get('rocks')) or {})}
    readings = inventory['structure'].get('readings') or {}
    def identity(cid):
        climb = group['climbs'][cid]
        rock = rocks.get(climb.get('rockId') or '') or {}
        # A topo that numbers its lines apart from the list (a settled label offset)
        # shows both: "list label 11, topo label 4". Only then, so agreeing groups
        # keep their question keys (sidecar-e7, 2026-11-19).
        topo = sorted({str(readings[s]['labelOffset']['readingLabel']) for s in group['subjects'].get(cid, ())
                       if (readings.get(s) or {}).get('labelOffset')} - {str(climb.get('label'))})
        return {'id': cid, 'kind': climb.get('kind'), 'name': climb.get('name'), 'printedLabel': climb.get('label'),
                **({'topoLabel': topo[0] if len(topo) == 1 else topo} if topo else {}),
                'grade': climb.get('grade'), 'rock': ({'kind': rock.get('kind'), 'name': rock.get('name')}
                                                      if rock else None)}
    identifier = stable_id(SHARED_PHOTO_POLICY, version['id'], node, group['inventorySha256'], group['index'])
    return {'elements': list(SHARED_PHOTO_ELEMENTS), 'pages': pages, 'own': sorted(own),
            'subjectIds': sorted({s for cid in group['members'] for s in group['subjects'][cid]}),
            'shared': {'scope': 'climb-group', 'id': identifier, 'sectorSubjectId': node,
                       'name': sector['fields'].get('name', ''), 'climbId': group['climbId'],
                       'climbs': [identity(cid) for cid in group['members']],
                       'subjects': group['subjects']}}
