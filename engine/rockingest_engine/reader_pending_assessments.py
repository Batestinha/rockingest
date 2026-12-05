"""Reader-first pending named-sector assessment. A roster is never a verdict."""
from . import capture, guide_website_assessment as website, website_sector_capture as sector
from .db import digest, stable_id
from .guide_observer_evidence import read_blob
from .fact_revisions import wire_digest

POLICY = 'rockingest.reader-pending-assessment.v1'
REASONS = {
    'location': 'The named cliff position requires independent source assessment',
    'container_maps': 'The captured sector originals require independent guidebook map assessment',
}


def roster(scope, *, reopen=False):
    """Exact source original bindings, never cropped or cleanup derivatives."""
    if (not scope or not scope['complete'] or scope['holds'] or
            scope['evidenceSha256']!=digest({key:value for key,value in scope.items() if key!='evidenceSha256'}) or
            not scope['pages'] or not scope['images'] or len(scope['images'])>website.MAX_IMAGES):
        return None
    pages = {page['url'] for page in scope['pages']}
    items = [(website.TEXT,'publisherPage',page['sha256'],page['url']) for page in scope['pages']]
    if scope['mapSha256']:
        items.append((website.MAP,'linkedMap',scope['mapSha256'],None))
    for image in scope['images']:
        if website.image_provenance(image,pages,scope['mapSha256']) is None:
            return None
        items.append((website.IMAGE,'placemarkImage' if image.get('mapSha256') else 'publisherImage',
                      image['sha256'],image['url']))
    if len(items)>=website.MAX_REFS or len(set(items))!=len(items):
        return None
    result = []
    if reopen:
        from .linked_maps import MOST_BYTES
        from .website_map_capture import kml_root
        try:
            for kind,role,ref,url in items:
                if kind==website.MAP:
                    kml_root(read_blob(ref,MOST_BYTES))
                elif kind==website.IMAGE:
                    read_blob(ref,capture.MAX_IMAGE)
                else:
                    read_blob(ref,capture.MAX_HTML)
        except (ValueError,OSError,RuntimeError):
            return None
        except Exception as error:
            # Source evidence helper can raise HTTPException on a missing original.
            from fastapi import HTTPException
            from xml.etree.ElementTree import ParseError
            if isinstance(error,(HTTPException,ParseError)):
                return None
            raise
    for kind,role,ref,url in sorted(items,key=lambda x:(x[0],x[1],x[2],x[3] or '')):
        result.append({'id':digest([POLICY,scope['evidenceSha256'],kind,role,ref,url]),
                       'kind':kind,'role':role,'sha256':ref})
    return result


def unknown_position(fields):
    s=fields.get('spatial') or {}
    return s.get('precision')=='UNKNOWN' and not any(s.get(key) for key in ('point','footprint','measurement','measurements'))


def pending_question(db,version,point,scope,element):
    # Ordinary questions are created by climb_assessment, not invented by this delivery path.
    rows=db.execute('''SELECT input,receipt FROM units WHERE version_id=%s AND kind='climb_assess'
        AND input->'climb'->>'id'=%s AND input->'elements'->>0=%s
        AND input->'sectorCapture'->>'evidenceSha256'=%s ORDER BY ordinal LIMIT 32''',
        (version['id'],point,element,scope['evidenceSha256'])).fetchall()
    if not rows or len(rows)>=32:
        return None
    question = {row['input']['dependencySha256'] for row in rows}
    original_set={page['sha256'] for page in scope['pages']}|{image['sha256'] for image in scope['images']}
    covered=set()
    for row in rows:
        data=row['input']; accounting=data['sectorCapture']
        if (not accounting.get('complete') or accounting.get('holds') or
                accounting['section']!=scope['section'] or accounting['originalSha256']!=version['sha256'] or
                data.get('sourceCaptureClosed') is not False or
                row.get('receipt') and any(a.get('status')=='PRESENT' for a in row['receipt'].get('assessments',()))):
            return None
        if {page['sha256'] for page in data['scopeManifest']}!=original_set:
            return None
        if element=='location':
            from . import original_signals as signals
            from .climb_assessment import signals_identity
            if signals.refused(element,data['evidence'],signals_identity(data['climb'])):
                return None
        covered.update(page['sha256'] for page in data['evidence'])
    if covered!=original_set or len(question)!=1:
        return None
    # Already verified absence is separately materialized by the ordinary path.
    if db.execute("""SELECT 1 FROM units WHERE version_id=%s AND kind='climb_verify_absence'
        AND input->>'dependencySha256'=%s AND (receipt->>'absenceVerified'='true'
        OR receipt->'assessments' @> '[{"status":"PRESENT"}]'::jsonb) LIMIT 1""",
        (version['id'],next(iter(question)))).fetchone():
        return None
    return next(iter(question))


def exact_revisions(version, raw_rows, subject, accepted, fields):
    from .reader_delivery import canonical_source_fact
    return sorted({str(row['revision_id']) for row in raw_rows
                   if canonical_source_fact(row,version,subject) and row['payload'].get('field') in fields
                   and not row['payload'].get('uncertain') and str(row['revision_id']) in accepted})


def same_source(record,version):
    matches=[item['subjectId'] for item in record['fields'].get('sources',()) if item['sourceId']==str(version['source_id'])]
    return matches[0] if len(matches)==1 else None


def raw_map_geometry(raw,links,sector_name):
    """Check the original XML, including feature forms omitted by a compact marker projection."""
    from .website_map_capture import kml_root
    from .linked_maps import KML, parse_map
    from .web_sector_reading import normalized
    from xml.etree.ElementTree import ParseError
    try:
        root=kml_root(raw)
        markers=[];lines=[]
        for place in root.iter(KML+'Placemark'):
            name=(place.findtext(KML+'name') or '').strip()
            geometry=[part for part in place if part.tag in {KML+name for name in (
                'Point','LineString','Polygon','MultiGeometry','Model','LinearRing')}]
            if not name or len(geometry)!=1 or geometry[0].tag not in (KML+'Point', KML+'LineString'):
                return False
            # A complex/nested geometry or unsupported extension does not certify this scope.
            if any(part.tag.rsplit('}',1)[-1] in ('Track','MultiTrack') for part in place.iter()):
                return False
            if geometry[0].tag==KML+'Point':
                markers.append(name)
            else:
                lines.append(name)
        found=parse_map(raw)
        if (len(markers)!=len(found['markers']) or sorted(markers)!=sorted(marker['name'] for marker in found['markers']) or
                len(lines)!=len(found['lines']) or sorted(lines)!=sorted(line['name'] for line in found['lines'])):
            return False
        if any(marker['kind']!='parking' and normalized(marker['name'])!=sector_name for marker in found['markers']):
            return False
        compact=[{'name':line['name'],'points':len(line['points']),'start':line['points'][0],'end':line['points'][-1]}
                 for line in found['lines'] if line['points']]
        return bool(links) and all(link.get('map',{}).get('markers')==found['markers'] and
                                   (not lines or link.get('targetScope')=='sector' and link['map'].get('lines')==compact)
                                   for link in links)
    except (AttributeError,KeyError,ValueError,TypeError,IndexError,ParseError):
        return False


def scope_locations(scope,root,cliff,sector_record,*,reopen=False):
    """Do not mislabel a mapped cliff or a competing geometry as merely unplaced."""
    from . import original_signals as signals
    from .web_sector_reading import normalized
    identity=signals.location_identity(root['fields'],[cliff['fields']['name']])
    sector_name=normalized(sector_record['fields']['name'])
    for page in scope['pages']:
        if signals.refused('location',[{'id':page['sha256'],'originalLinks':page['links']}],identity):
            return False
        for link in page['links']:
            if link['kind']=='my_map':
                markers=(link.get('map') or {}).get('markers')
                if (markers is None or any(marker['kind']!='parking' and normalized(marker['name'])!=sector_name for marker in markers)
                        or any(signals.attributable(line['name'],identity) for line in (link.get('map') or {}).get('lines',()))):
                    return False
            elif link['kind'] in signals.POSITION_KINDS and link.get('point') and link['kind']!='earth_view':
                # A different direct position linked by the source needs attribution.
                if normalized(link.get('text') or '')!=sector_name:
                    return False
    links=[link for page in scope['pages'] for link in page['links'] if link['kind']=='my_map']
    if reopen and scope.get('mapSha256'):
        from .linked_maps import MOST_BYTES
        from fastapi import HTTPException
        try:
            if not raw_map_geometry(read_blob(scope['mapSha256'],MOST_BYTES),links,sector_name):
                return False
        except (HTTPException,OSError):
            return False
    return True


def marked_location_relation(db,version,candidate,raw_rows,scope,cliff,sector_record,row,accepted,owner):
    """An independently listed cliff may have doubtful placement, never a doubtful coordinate.

    Require the elected relation and the current deterministic panel unit, then
    carry the exact prospective placement mark through the pending-assessment
    witness. Do not use a remembered native offer, an arbitrary source name or
    a conflicting verified location proof as a substitute.
    """
    from . import guide_legend_cliff as legend, reader_delivery as reader
    from .operation_modes import approves_doubts
    if (owner is None or not approves_doubts(db) or 'referenceRevision' in cliff or
            any(head['climb_id']==candidate['id'] for head in owner['heads'])):
        return None
    mark=reader.marked_cliff(version,candidate,raw_rows,owner)
    if not mark or mark['reference'] is not None or mark['statement']['reason']!='DOUBTFUL':
        return None
    root=candidate['records'][0]; fields=root['fields']; subject=candidate['subjectId']
    parent=same_source(cliff,version)
    if same_source(root,version)!=subject or not row or row.get('websiteLocationProof'):
        return None
    proof=row.get('websiteCliffAssociation')
    if not isinstance(proof,dict) or scope.get('originalSha256')!=version['sha256']:
        return None
    try:
        original=proof['original']
        publisher_rows=proof['publisherRows']
        pages={(page['url'],page['sha256']):page.get('language') for page in scope['pages']}
        locators=[party['locator'] for party in publisher_rows]
        source_rows={party['record']['sourceRowId'] for party in publisher_rows}
        gallery=original['galleryCitations']
        digest_url=(original['imageUrl'],original['originalSha256'])
        px=original['pixels']; x,y,x1,y1=original['routeRowBox']
        region={'x':x/px[0],'y':y/px[1],'width':(x1-x)/px[0],'height':(y1-y)/px[1]}
        appearances=[view for view in row.get('appearances',()) if view.get('slot')==original['slot']]
        if len(appearances)!=1:
            return None
        appearance=appearances[0]
        frame=appearance.get('galleryFrame') or {}
        if (appearance.get('originalSha256')!=original['originalSha256'] or
                appearance.get('traceRequirementId')!=original['traceRequirementId'] or
                (appearance.get('panel') or {}).get('panelId')!=original['panelId'] or
                frame.get('sourceUrl')!=original['imageUrl'] or not frame.get('stagedFrameSha256')):
            return None
        if ((proof['sourceId'],proof['editionId'],proof['originalSha256'],proof['section'])!=
                (str(version['source_id']),str(version['id']),version['sha256'],scope['section']) or
                (proof['sourceSubjectId'],proof['cliffSourceSubjectId'],proof['sectorSourceSubjectId'])!=
                (subject,parent,same_source(sector_record,version)) or
                (proof['name'],proof['cliffName'])!=(fields['name'],cliff['fields']['name']) or
                not reader.source_number_evidence(root,raw_rows,version,subject,proof['number']) or
                (mark['rootId'],mark['cliffId'],mark['cliffSubjectId'])!=(root['id'],cliff['id'],parent) or
                row.get('number')!=proof['number'] or row.get('climbId') not in (None,root['id']) or
                not original['panelId'] or original['heading']!=cliff['fields']['name'] or
                original['printedRow']['number']!=proof['number'] or
                len(publisher_rows)!=2 or len(source_rows)!=1 or not all(source_rows) or
                len(gallery)!=2 or {p['language'] for p in locators}!={'pt','en'} or
                {g['language'] for g in gallery}!={'pt','en'} or
                any(pages.get((p['sourceUrl'],p['sourceSha256']))!=p['language'] for p in [*locators,*gallery]) or
                sum((image['url'],image['sha256'])==digest_url for image in scope['images'])!=1 or
                not 0<=x<x1<=px[0] or not 0<=y<y1<=px[1] or
                not legend.current(db,version,proof)):
            return None
    except (TypeError,KeyError,IndexError,ZeroDivisionError,AttributeError):
        return None
    evidence=mark['statement']['evidenceIds']
    if len(evidence)!=1:
        return None
    selected=[fact for fact in raw_rows if str(fact['revision_id'])==evidence[0]]
    if len(selected)!=1:
        return None
    fact=selected[0]
    # approved_rows deliberately strips sourceText and locator from its hot
    # projection. Reopen only the one elected, accepted revision, and match
    # every exposed field against that current approved projection.
    stored=db.execute("""SELECT payload FROM source_fact_revisions
        WHERE id=%s AND payload->>'sourceVersionId'=%s LIMIT 1""",(fact['revision_id'],str(version['id']))).fetchone()
    if not stored:
        return None
    p=stored['payload']
    citation=p.get('citation') or {}; loc=citation.get('locator') or {}
    projection={**p,'citation':{**citation,'sourceText':'','locator':{}}}
    if fact['payload'] not in (p,projection):
        return None
    if (not reader.canonical_source_fact(fact,version,subject) or p.get('field')!='subject_relation' or
            p.get('uncertain') is not True or p.get('verificationNote')!=legend.NOTE or
            (p.get('derivation') or {}).get('recipe','').split('/')[0]!=legend.RECIPE or
            (p.get('value') or {}).get('relation')!='parent' or
            (p.get('value') or {}).get('targetSourceSubjectId')!=parent or
            evidence[0]!=p.get('revisionId') or evidence[0] not in accepted or evidence[0] not in root['evidenceIds'] or
            loc.get('publisherCliffLegend')!=proof or loc.get('panelAssociationKey')!=digest(proof) or
            (loc.get('sourceUrl'),loc.get('sourceOriginalSha256'))!=digest_url or
            loc.get('sourceSha256')!=original['originalSha256'] or
            (citation.get('pageId'),citation.get('pageNumber'),loc.get('imageSha256'))!=
                (frame.get('pageId'),frame.get('page'),frame.get('stagedFrameSha256')) or
            not frame.get('pageId') or type(frame.get('page')) is not int or
            loc.get('region')!=region or citation.get('sourceText')!=proof['cliffName'] or
            citation['evidenceSha256']!=digest({k:v for k,v in citation.items() if k!='evidenceSha256'})):
        return None
    return mark


def binding(db,version,candidate,raw_rows,element,*,scope=None,reopen=False,cliff_owner=None):
    root=candidate['records'][0]
    fields=root['fields']; climb=fields.get('climb') or {}
    sector_record=next((r for r in candidate['records'][1:] if r['id']==climb.get('sectorId') and r['fields']['kind']=='SECTOR'),None)
    if (not sector_record or 'referenceRevision' in sector_record or sector_record['fields'].get('generated') or
            fields['kind'] not in ('ROUTE','PITCH') or not same_source(sector_record,version)):
        return None
    if scope is None:
        scope=sector.current(db,version,candidate)
    if not scope or not (originals:=roster(scope,reopen=reopen)):
        return None
    accepted=set(candidate.get('evidenceRevisionIds',()))
    if not accepted:
        accepted={str(row['revision_id']) for row in raw_rows if row['payload'].get('sourceSubjectId') in candidate['dependencies']}
    if element=='location':
        cliff=next((r for r in candidate['records'][1:] if r['id']==climb.get('rockId') and r['fields']['kind']=='CLIFF'),None)
        if (not cliff or not cliff['fields'].get('name') or cliff['fields'].get('generated') or not same_source(cliff,version) or
                fields.get('parentId')!=cliff['id'] or climb.get('ownership')!='ROCK' or
                not unknown_position(fields) or not unknown_position(cliff['fields']) or not scope_locations(scope,root,cliff,sector_record,reopen=True)):
            return None
        from .reader_delivery import current_inventory, canonical_source_fact
        subject=candidate['subjectId']; row=current_inventory(db,version,scope['section'],subject)
        proof=(row or {}).get('websiteLocationProof') or {}
        marked=None
        independent_position_scope=(proof.get('scopeSha256')==scope['evidenceSha256'] and proof.get('rockSubjectId')==same_source(cliff,version) and
                proof.get('routeName')==fields.get('name') and proof.get('proofSha256')==digest({k:v for k,v in proof.items() if k!='proofSha256'}))
        if proof and not independent_position_scope:
            return None
        relation=[str(r['revision_id']) for r in raw_rows if canonical_source_fact(r,version,subject)
                  and r['payload'].get('field')=='subject_relation' and not r['payload'].get('uncertain')
                  and (r['payload'].get('value') or {}).get('relation')=='parent'
                  and (r['payload'].get('value') or {}).get('targetSourceSubjectId')==same_source(cliff,version)
                  and str(r['revision_id']) in accepted and str(r['revision_id']) in root['evidenceIds']]
        if not independent_position_scope:
            if relation:
                from .reader_local_cliff_pending import bind as local_bound
                if len(set(relation))!=1 or not local_bound(db,version,candidate,raw_rows,scope,row,cliff,accepted,relation[0]):
                    return None
            else:
                marked=marked_location_relation(db,version,candidate,raw_rows,scope,cliff,sector_record,row,accepted,cliff_owner)
                if not marked:
                    return None
        if marked:
            if relation: # never exchange a verified relation for a doubtful one
                return None
            evidence=marked['statement']['evidenceIds']
        else:
            if len(set(relation))!=1:
                return None
            evidence=sorted(set(relation))
        point=root['id']; asked='location'
    elif element=='container_maps':
        if any(m['kind']=='SOURCE_MAP' for m in sector_record['fields']['media']):
            return None
        subject=same_source(sector_record,version)
        evidence=exact_revisions(version,raw_rows,subject,accepted&set(sector_record['evidenceIds']),{'name','subject_kind','source_label','description','source_description'})
        if not evidence:
            return None
        point=sector_record['id']; asked='guidebook_map'
    else:
        return None
    question=pending_question(db,version,point,scope,asked)
    if question is None:
        return None
    source={'sourceDocumentId':str(version['id']),'sourceSha256':version['sha256'],'scopeSha256':scope['evidenceSha256'],
            'questionKey':question,'originalsSha256':wire_digest(originals),'evidenceIds':evidence,'sectorId':sector_record['id']}
    statement={'key':stable_id(POLICY,version['id'],point,element,question),'element':element,'status':'PENDING',
               'reason':REASONS[element],'sourceAssessment':source}
    result={'statement':statement,'originals':originals,'section':scope['section']}
    if element=='location' and marked:
        result['markedCliffPlacement']=marked
    return result
