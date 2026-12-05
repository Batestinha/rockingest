"""Immutable bytes are staged separately. Only assembled records publish their
subject associations; no source facts or line packages cross this boundary."""
import base64
import hashlib
import io
import os
import re

import httpx
from PIL import Image
from psycopg.types.json import Jsonb

from . import blobs, climb_photo_panels as panels
from .db import connect, stable_id, add_unit
from .delivery import checked_json, token
from .fact_revisions import wire_digest


DOCUMENTARY_PHOTO = 'source_documentary_photo'


def asset_id(sha):
    return stable_id('rocksuite-image', sha)


def remember(db, version_id, meta, blob):
    identifier = asset_id(meta['imageSha256'])
    db.execute('''INSERT INTO climb_media_assets(asset_id,version_id,sha256,mime_type,width,height,image_blob)
        VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(asset_id) DO NOTHING''',
        (identifier, version_id, meta['imageSha256'], meta.get('mimeType', 'image/jpeg'), meta['width'], meta['height'], blob))
    return identifier


def associated_photo(fact, photos, parents=None, kinds=None):
    if fact['field']=='rock_photo':return fact
    value=fact['value']
    subjects={fact['sourceSubjectId']};current=fact['sourceSubjectId'];seen=set()
    while parents and current in parents and current not in seen:
        seen.add(current);current=parents[current]
        if (kinds or {}).get(current) in ('boulder','cliff','low_cliff','sector','area','region'):
            subjects.add(current)
    candidates=[p for p in photos if p['sourceSubjectId'] in subjects
                and p['value'].get('imageSha256')==value.get('imageSha256')]
    if fact['field']!='topo_line':return None
    points=value.get('geometry',{}).get('points') or []
    matching=[]
    for photo in candidates:
        geometry=photo['value'].get('geometry') or {}
        if geometry.get('type')!='box':continue
        corners=geometry['points']
        left,right=min(p['x'] for p in corners),max(p['x'] for p in corners)
        top,bottom=min(p['y'] for p in corners),max(p['y'] for p in corners)
        if points and all(left<=p['x']<=right and top<=p['y']<=bottom for p in points):
            matching.append(((right-left)*(bottom-top),photo['revisionId'],photo))
    if matching:return min(matching,key=lambda item:item[:2])[2]
    if candidates:raise ValueError('climb_line_outside_photograph')
    return None


def embedded_photo(page, box, expected):
    """Use the unmodified JPEG only when the cited PDF object occupies this upright crop."""
    from contextlib import closing
    import pypdfium2 as pdfium
    from .source_topos import _image_bytes

    if not expected:
        return None
    if not (page and page.get('pdf') and box):
        raise ValueError('climb_embedded_photo_evidence_mismatch')
    with pdfium.PdfDocument(str(blobs.path(page['pdf']))) as document, closing(document[page['number'] - 1]) as sheet:
        width, height = sheet.get_size()
        for image in sheet.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]):
            matrix = image.get_matrix()
            if matrix.a <= 0 or matrix.d <= 0 or abs(matrix.b) + abs(matrix.c) > .001:
                continue
            left, bottom, right, top = image.get_bounds()
            frame = [left / width, 1 - top / height, (right - left) / width, (top - bottom) / height]
            if max(abs(a - b) for a, b in zip(frame, box)) > .00001:
                continue
            data = _image_bytes(image)
            if hashlib.sha256(data).hexdigest() != expected:
                continue
            with Image.open(io.BytesIO(data)) as decoded:
                if decoded.format == 'JPEG' and decoded.size == image.get_px_size():
                    return data, decoded.width, decoded.height, frame
    raise ValueError('climb_embedded_photo_evidence_mismatch')


def source_photo_jpeg(data, box):
    """Render the ordinary photographic projection, including its applied pixel crop."""
    applied_crop = None
    with Image.open(io.BytesIO(data)) as original:
        if original.width*original.height>80_000_000:raise ValueError('climb_photo_pixel_bound')
        with original.convert('RGB') as image:
            output=io.BytesIO()
            if box:
                x,y,w,h=box
                left,top,right,bottom=round(x*image.width),round(y*image.height),round((x+w)*image.width),round((y+h)*image.height)
                if right<=left or bottom<=top:raise ValueError('climb_photo_crop_empty')
                applied_crop=[left/image.width,top/image.height,(right-left)/image.width,(bottom-top)/image.height]
                with image.crop((left,top,right,bottom)) as cropped:
                    cropped.save(output,'JPEG',quality=92)
                    width,height=cropped.size
            else:
                image.save(output,'JPEG',quality=92)
                width,height=image.size
    return output.getvalue(),width,height,applied_crop


def render_photo_asset(db, version_id, page, box, embedded, rendered):
    """The ordinary Catalog photo projection, shared by attachments and gallery proofs."""
    whole = not embedded and box == (0,0,1,1)
    key = (page['image_blob'],None if whole else box,embedded)
    projection = rendered.get(key)
    if projection is None:
        source = embedded_photo(page, box, embedded)
        if source:
            data,width,height,crop = source
        else:
            data,width,height,crop = source_photo_jpeg(blobs.read(page['image_blob']),key[1])
        sha = blobs.put(data)
        identifier = remember(db,version_id,{'imageSha256':sha,'width':width,'height':height},sha)
        projection = {'assetId':identifier,'sha256':sha,'width':width,'height':height,'byteSize':len(data),'crop':crop}
        rendered[key] = projection
    return {**projection,'crop':[0,0,1,1]} if whole else projection



def documentary_reference(fact, citation, source_id):
    # The public assembler fact omits publisher locators. Only the exact retained revision can supply the original.
    if not citation:
        return None
    reviewed = fact['citation']
    value = fact['value']
    photo = (citation.get('locator') or {}).get('documentaryPhoto') or {}
    original = photo.get('originalSha256')
    evidence = citation.get('evidenceSha256')
    if not (source_id and fact.get('uncertain') is False and fact.get('revisionId') and
            citation.get('sourceDocumentId')==reviewed.get('sourceDocumentId')==fact.get('sourceVersionId') and
            citation.get('pageId')==reviewed.get('pageId') and evidence==reviewed.get('evidenceSha256') and
            photo.get('sourceUrl') and photo.get('assetSha256')==value.get('assetSha256') and
            citation.get('sourceText')==value.get('attribution') and
            all(isinstance(s,str) and re.fullmatch(r'[0-9a-f]{64}',s) for s in (original,evidence,value.get('assetSha256')))):
        return None
    return {'sourceId':str(source_id),'sourceDocumentId':fact['sourceVersionId'],'sourceSubjectId':fact['sourceSubjectId'],
            'evidenceId':fact['revisionId'],'evidenceSha256':evidence,'originalSha256':original}


def attachments(db, version_id, plan=False, *, subjects=None, rendered=None):
    from .climb_assembly import approved_rows
    reviewed = approved_rows(db, version_id, subjects)
    result = {}
    if rendered is None:
        rendered = {}
    documentary = {}
    documentary_conflicts = set()
    detected = {}
    active=[r['payload'] for r in reviewed if r['payload']['operation']=='upsert']
    photos=[f for f in active if f['field']=='rock_photo' and isinstance(f['value'],dict)]
    documentary_ids=[f['revisionId'] for f in active if f['field']==DOCUMENTARY_PHOTO]
    documentary_citations={str(row['id']):row for row in db.execute('''
        SELECT r.id,r.payload->'citation' AS citation,v.source_id
        FROM source_fact_revisions r JOIN facts f ON f.id=r.fact_id JOIN versions v ON v.id=f.version_id
        WHERE v.id=%s AND r.id=ANY(%s::uuid[]) AND f.field='source_documentary_photo'
        ''',(version_id,documentary_ids)).fetchall()} if documentary_ids else {}
    # The public fact envelope redacts its private PDF locator. Resolve it
    # against the exact approved revision inside the producer.
    embedded_by_revision = {str(row['id']):row['sha'] for row in db.execute('''
        SELECT r.id, f.citation#>>'{locator,embeddedPhotoSha256}' AS sha
        FROM source_fact_revisions r JOIN facts f ON f.id=r.fact_id
        WHERE r.id=ANY(%s::uuid[]) AND f.field='rock_photo'
          AND f.citation->'locator' ? 'embeddedPhotoSha256' ''',
        ([f['revisionId'] for f in photos],)).fetchall()}
    parent_claims={};kinds={f['sourceSubjectId']:f['subjectKind'] for f in active}
    for fact in active:
        value=fact['value']
        if not isinstance(value,dict):continue
        parent=None
        if fact['field']=='subject_relation' and value.get('relation')=='parent':parent=value.get('targetSourceSubjectId')
        if fact['field']=='spatial_observation':parent=(value.get('subject') or {}).get('parentSourceSubjectId')
        if parent:parent_claims.setdefault(fact['sourceSubjectId'],set()).add(parent)
    # Conflicting parent evidence is held by assembly; it cannot select a photo.
    parents={subject:next(iter(values)) for subject,values in parent_claims.items() if len(values)==1}
    # The parent reads its attachments' pages as its own (source_attachments): their images are its originals too.
    from .source_attachments import current_versions
    documents=[str(version_id),*current_versions(db,version_id)]
    for fact in active:
        try:
            value=fact['value']
            if fact['field']==DOCUMENTARY_PHOTO:
                review = documentary_citations.get(fact['revisionId'],{})
                if (fact['subjectKind'] in ('route','problem','pitch') and isinstance(value,dict) and
                        isinstance(value.get('assetSha256'),str) and value.get('assetId')==asset_id(value['assetSha256']) and
                        isinstance(value.get('attribution'),str) and value['attribution'].strip() and
                        (reference:=documentary_reference(fact,review.get('citation'),review.get('source_id')))):
                    key = (fact['sourceSubjectId'],value['assetId'])
                    if key in documentary and documentary[key]['documentaryPhoto']!=reference:
                        documentary_conflicts.add(key)
                    documentary.setdefault(key,{'subjectId':key[0],'assetId':key[1],'assetSha256':value['assetSha256'],
                        'attribution':value['attribution'],'kind':'PHOTO','documentary':True,'documentaryPhoto':reference,
                        'photographEstablished':True})
                continue
            if fact['field'] not in ('rock_photo','topo_line','topo_reference') or not isinstance(value,dict):continue
            established=fact['field']=='rock_photo';reference=fact['field']=='topo_reference'
            photo=associated_photo(fact,photos,parents,kinds)
            geometry=(photo or fact)['value'].get('geometry') or {}
            box=None
            if (photo or established or reference) and geometry.get('type')=='box':
                points=geometry['points'];x=min(p['x'] for p in points);y=min(p['y'] for p in points)
                box=(x,y,max(p['x'] for p in points)-x,max(p['y'] for p in points)-y)
                if min(x,y)<0 or min(box[2:])<=0 or x+box[2]>1.000001 or y+box[3]>1.000001:raise ValueError('invalid_photo_crop')
            page=db.execute('''SELECT p.id,p.image_blob,p.number,p.version_id,
                CASE WHEN v.media_type='application/pdf' THEN v.original_blob END AS pdf
                FROM pages p JOIN versions v ON v.id=p.version_id
                WHERE p.version_id=ANY(%s::uuid[]) AND p.image_blob=%s
                ORDER BY p.version_id=%s::uuid DESC,p.number=%s DESC,p.number LIMIT 1''',
                (documents,value.get('imageSha256'),str(version_id),fact['citation']['pageNumber'])).fetchone()
            if page is None and value.get('featureId'):
                feature=db.execute('''SELECT f.image_sha256 image_blob FROM topo_features f JOIN interpretation_units i ON i.id=f.interpretation_id
                    WHERE f.id=%s AND f.image_sha256=%s AND i.version_id=%s AND f.ready AND NOT f.superseded''',
                    (value['featureId'],value.get('imageSha256'),version_id)).fetchone()
                page=feature
            key=stable_id('rocksuite-photo-association',fact['revisionId'],photo['revisionId'] if photo else '',wire_digest(box))
            embedded = embedded_by_revision.get((photo or fact)['revisionId'])
            if embedded:
                key = stable_id(key, 'original-pdf-jpeg', embedded)
            trace = value.get('geometry') or {}
            points = trace.get('points') or []
            citation = fact['citation']
            panel_key = None
            if (not photo and fact['field']=='topo_line' and trace.get('type')=='polyline' and page
                    and str(page.get('version_id'))==str(version_id)==citation.get('sourceDocumentId')
                    and str(page.get('id'))==citation.get('pageId') and page.get('number')==citation['pageNumber']):
                pdf=page.get('pdf')
                if pdf:
                    panel_key=stable_id(panels.POLICY,version_id,pdf,page['number'],page['image_blob'],
                                        fact['revisionId'],wire_digest(points))
            saved=db.execute('SELECT * FROM climb_photo_associations WHERE id=%s',(panel_key or key,)).fetchone()
            if not saved and panel_key:
                # Read/seal uses the stored decision. Only preparation opens the PDF.
                fallback=db.execute('SELECT * FROM climb_photo_associations WHERE id=%s',(key,)).fetchone()
                if plan:
                    page_id=(pdf,page['number'],page['image_blob'])
                    if page_id not in detected:
                        detected[page_id]=panels.detect(pdf,page['number'],page['image_blob'])
                    size, boxes=detected[page_id]
                    if boxes is not None:
                        key=panel_key
                        bounds=panels.crop(points,boxes,size)
                        if bounds:
                            left,top,right,bottom=bounds
                            box=(left/size[0],top/size[1],(right-left)/size[0],(bottom-top)/size[1])
                        elif fallback:
                            # Keep an established fallback and memoise the negative decision.
                            saved=fallback
                            db.execute('INSERT INTO climb_photo_associations(id,revision_id,asset_id,crop) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                                       (key,fact['revisionId'],saved['asset_id'],Jsonb(saved['crop'])))
                    else:
                        saved=fallback
                else:
                    saved=fallback
            if not saved and plan and page:
                projection=render_photo_asset(db,version_id,page,box,embedded,rendered)
                identifier,applied_crop=projection['assetId'],projection['crop']
                db.execute('INSERT INTO climb_photo_associations(id,revision_id,asset_id,crop) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',(key,fact['revisionId'],identifier,Jsonb(applied_crop)))
                saved={'asset_id':identifier,'crop':applied_crop}
            if not saved:
                result[(fact['sourceSubjectId'],key)]={'subjectId':fact['sourceSubjectId'],'assetId':key,'kind':'PHOTO',
                    'attribution':'','drawing':None,'unavailable':True,'revisionId':fact['revisionId'],
                    'errorCode':'climb_original_image_unavailable' if not page else 'climb_image_assembly_pending'}
                continue
            identifier=str(saved['asset_id']);asset=db.execute('SELECT sha256 FROM climb_media_assets WHERE asset_id=%s',(identifier,)).fetchone()
            drawing=None
            if fact['field']=='topo_line':
                points=value.get('geometry',{}).get('points') or []
                if len(points)<2:raise ValueError('climb_line_unavailable')
                if saved['crop']:
                    x,y,w,h=saved['crop'];points=[{'x':(p['x']-x)/w,'y':(p['y']-y)/h} for p in points]
                # Only absorb floating point roundoff at the inferred crop's exact raster edge.
                if panel_key and saved['crop']:
                    tolerance=1e-12
                    if any(not -tolerance<=p[axis]<=1+tolerance for p in points for axis in ('x','y')):
                        raise ValueError('climb_line_outside_photograph')
                    points=[{axis:min(1,max(0,p[axis])) for axis in ('x','y')} for p in points]
                if any(not 0<=p['x']<=1 or not 0<=p['y']<=1 for p in points):raise ValueError('climb_line_outside_photograph')
                drawing={'photoId':identifier,'photoSha256':asset['sha256'],'points':points,**({'label':value['label']} if value.get('label') else {})}
            previous=result.get((fact['sourceSubjectId'],identifier))
            result[(fact['sourceSubjectId'],identifier)]={'subjectId':fact['sourceSubjectId'],'assetId':identifier,
                'kind':'TOPO' if reference and not photo else 'PHOTO','attribution':value.get('meaning','')[:2000],
                'sourcePages':sorted(set([fact['citation']['pageNumber'],*((previous or {}).get('sourcePages') or [])])),
                **({'originalPage':{'number':page['number'],'crop':saved['crop']}} if page and page.get('number') and saved['crop'] else {}),
                'drawings':[*((previous or {}).get('drawings') or []),*([drawing] if drawing else [])],
                'photographEstablished':established or photo is not None or bool((previous or {}).get('photographEstablished'))}
        except (ValueError,OSError,KeyError,Image.DecompressionBombError) as error:
            key=stable_id('rocksuite-media-recovery',fact['revisionId'])
            result[(fact['sourceSubjectId'],key)]={'subjectId':fact['sourceSubjectId'],'assetId':key,'kind':'PHOTO','attribution':'',
                'drawing':None,'unavailable':True,'revisionId':fact['revisionId'],'errorCode':type(error).__name__+':'+str(error)[:160]}
    for value in map_attachments(db,version_id,subjects,plan):
        result[(value['subjectId'],value['id'])]=value
    for key,value in documentary.items():
        if key not in documentary_conflicts:
            result.setdefault(key,value)
    return list(result.values())


def map_attachments(db,version_id,subjects,plan=False):
    result = {}
    maps=db.execute('''SELECT DISTINCT ON(subject_key) * FROM source_maps WHERE version_id=%s
        AND (%s::text[] IS NULL OR payload->>'sourceSubjectId'=ANY(%s::text[]))
        ORDER BY subject_key,revision DESC''',(version_id,subjects,subjects)).fetchall()
    for row in maps:
        for order,(meta,images) in enumerate(zip(row['payload']['maps'],row['images'],strict=True)):
            originals = meta.get('originals', [])
            if not originals:
                from .source_maps import map_pages
                footprint = map_pages(version_id, meta)
                if footprint and len(footprint)>1:
                    # Legacy composite bytes are not an original page. Require reassembly from verified leaves.
                    hold = stable_id('guide-original-pages', meta['mapId'])
                    subject = row['payload']['sourceSubjectId']
                    result[(subject,hold)] = {'subjectId':subject,'id':hold,'assetId':hold,'kind':'SOURCE_MAP','unavailable':True}
                    continue
            if originals:
                refs = [('PAGE', page['page'], page['image'], blob,
                         {'printedPage': page['printedPage']} if page.get('printedPage') else {})
                        for page, blob in zip(originals, images['originals'], strict=True)]
                key = 'cropped' if meta['cropped'] else 'full'
                refs.append(('FIGURE', meta['page'], meta[key], images[key], {'joinedPages': meta['pages'], 'joins': meta['joins']}))
            else:
                refs = [(role, meta['page'], meta[key], images[key],
                         {'printedPage': meta['printedPage']} if meta.get('printedPage') else {})
                        for role, key in [('PAGE','full'),('FIGURE','cropped')] if meta[key]]
            for role, page, image, blob, extra in refs:
                identifier = asset_id(image['imageSha256'])
                if plan: remember(db, version_id, image, blob)
                media_id = stable_id('rocksuite-guide-map', meta['mapId'], role, str(page)) if role=='PAGE' and page!=meta['page'] else stable_id('rocksuite-guide-map',meta['mapId'],role)
                result[(row['payload']['sourceSubjectId'],media_id)] = {'subjectId':row['payload']['sourceSubjectId'],
                    'assetId':identifier,'id':media_id,'kind':'SOURCE_MAP','attribution':meta['citation'],'drawing':None,
                    'source':{'sourceId':row['payload']['sourceId'],'sourceDocumentId':str(version_id),'mapId':meta['mapId'],
                              'page':page,'role':role,'crop':meta['crop'] if role=='FIGURE' else None,'order':order,**extra}}
    return list(result.values())


def acknowledge_maps(db,payload):
    """Only owner acceptance of every direct original and figure can acknowledge its source set."""
    if payload.get('operation')!='UPSERT':
        return
    for record in payload['records']:
        fields=record['fields']
        if 'referenceRevision' in record or fields['kind'] not in ('REGION','AREA','SECTOR') or not fields.get('container'):
            continue
        subjects=[s['subjectId'] for s in fields['sources'] if s['sourceId']==payload['sourceId']]
        if not subjects: continue
        media=[m for m in fields['media'] if m['kind']=='SOURCE_MAP' and m['source']['sourceId']==payload['sourceId']]
        for edition in payload['sources']:
            version=edition['sourceDocumentId']
            issued={(m['source']['mapId'],m['source']['page'],m['source']['role'],m['sha256']) for m in media
                    if m['source']['sourceDocumentId']==version}
            rows=db.execute("""SELECT DISTINCT ON(subject_key) id,payload,state FROM source_maps WHERE version_id=%s
                AND payload->>'sourceSubjectId'=ANY(%s) ORDER BY subject_key,revision DESC""",(version,subjects))
            for row in rows:
                if row['state']!='pending': continue
                expected=set()
                for m in row['payload']['maps']:
                    originals=m.get('originals')
                    if originals:
                        expected.update((m['mapId'],o['page'],'PAGE',o['image']['imageSha256']) for o in originals)
                        expected.add((m['mapId'],m['page'],'FIGURE',(m['cropped'] or m['full'])['imageSha256']))
                    else:
                        expected.add((m['mapId'],m['page'],'PAGE',m['full']['imageSha256']))
                        if m['cropped']:expected.add((m['mapId'],m['page'],'FIGURE',m['cropped']['imageSha256']))
                if issued==expected and (issued or fields['container']['guideMaps']['status']=='ABSENT'):
                    db.execute("""UPDATE source_maps SET state='delivered',delivered_at=now(),error_code=NULL,retry_at=NULL
                        WHERE id=%s AND state='pending'""",(row['id'],))


def plan(db,version_id, *, subjects=None):
    values=attachments(db,version_id,True,subjects=subjects)
    for value in values:
        if value.get('unavailable') and value.get('revisionId'):
            from .climb_recovery import recheck_attachment
            recheck_attachment(db,version_id,value['revisionId'],value['errorCode'])
        if value.get('unavailable') or value['kind']!='PHOTO' or value.get('photographEstablished'):continue
        asset=db.execute('SELECT * FROM climb_media_assets WHERE asset_id=%s',(value['assetId'],)).fetchone()
        add_unit(db,version_id,'climb_photo_check',str(asset['asset_id']),{'assetId':str(asset['asset_id']),
            'imageSha256':asset['sha256'],'images':[asset['image_blob']]})
    from .climb_topos import plan as plan_topos
    plan_topos(db,version_id,values)
    return values


def bind_requirements(db, version_id, job, values):
    """In a fresh transaction, bind each proof or attach its consumer before a verifier can settle it."""
    from . import climb_requirements as requirements
    from .climb_topos import groups,prepared,DISPLAY_POLICY

    photos = groups(values)
    if photos:
        # The verifier takes this same row before committing its receipt and
        # waking consumers. Keep the proof read a separate READ COMMITTED
        # statement so it sees a verifier that committed while we waited.
        requirements.lock_source_version(db, version_id)
    ready = prepared(db, version_id, values) if photos else {}
    candidate={'_workId':job['id'],'_generation':job['generation']}
    for asset,group in photos.items():
        proof=ready.get(asset)
        # Non-blocking: the climb delivers on the original photograph. A later
        # clean receipt still wakes it and replaces that image.
        requirements.unit(db,version_id,candidate,'photo:'+asset,'photo-preparation',
            {'assetId':asset,'lines':group['lines'],'displayPolicy':DISPLAY_POLICY},[],
            {'preparation':proof['preparation']} if proof else None, blocking=False)
    staged={v['assetId'] for v in values if not (v.get('unavailable') or v.get('documentary'))}
    staged.update(p['assetId'] for p in ready.values())
    for asset in sorted(staged):
        row=db.execute('SELECT sha256,receipt FROM climb_media_assets WHERE asset_id=%s',(asset,)).fetchone()
        if row:
            requirements.unit(db,version_id,candidate,'asset:'+asset,'media-staging',
                {'assetId':asset,'sha256':row['sha256']},[],row['receipt'])


def stage(row, *, wake=True):
    data=blobs.read(row['image_blob'])
    body={'schemaVersion':1,'contract':'rocksuite.photo-asset.v1','assetId':str(row['asset_id']),'sha256':row['sha256'],
        'mimeType':row['mime_type'],'width':row['width'],'height':row['height'],'imageBase64':base64.b64encode(data).decode()}
    with httpx.Client(timeout=120,follow_redirects=False) as client:
        receipt=checked_json(client.post(os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN']+'/v1/climbing/assets',
            headers={'authorization':'Bearer '+token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')},json=body))
    if any(receipt[k]!=body[k] for k in ('assetId','sha256','mimeType','width','height')) or receipt['byteSize']!=len(data) or \
            wire_digest({k:v for k,v in receipt.items() if k!='receiptSha256'})!=receipt['receiptSha256']:
        raise ValueError('climb_asset_receipt_mismatch')
    with connect() as db:
        saved=db.execute('UPDATE climb_media_assets SET receipt=%s,error_code=NULL,retry_at=NULL WHERE asset_id=%s AND receipt IS NULL RETURNING asset_id',(Jsonb(receipt),row['asset_id'])).fetchone()
        from .climb_assembly import request
        if saved and wake:request(db,row['version_id'],asset_id=row['asset_id'])
    return receipt


def stage_pending():
    with connect() as db:
        rows=db.execute('''SELECT * FROM climb_media_assets WHERE receipt IS NULL AND (retry_at IS NULL OR retry_at<=now())
            ORDER BY asset_id LIMIT 3''').fetchall()
    for row in rows:
        try:
            stage(row)
        except Exception:
            with connect() as db:
                db.execute("UPDATE climb_media_assets SET retry_at=now()+interval '5 minutes',error_code='climb_asset_staging_pending' WHERE asset_id=%s AND receipt IS NULL",(row['asset_id'],))


# The guide's original illustration (a drawn topo): an ORIGINAL view that is final, not pending a cleaned version. The
# contract (Rockexplorer 2.4.4) has no role of its own for it; TOPO + ORIGINAL + READY is what tells it apart from a
# photograph's provisional original (PHOTO + ORIGINAL + PENDING).
ILLUSTRATION_PROCESSING = 'READY'

# Climbs held on unfinished media before drawn topos stopped being owed are judged again once, a window at a time.
DRAWN_WAKE = 'climbs.drawn_topos_rejudged'
DRAWN_WAKE_RESOURCE = '6d1f3e2a-5b0c-5e8f-9a4d-d7a0a11c0e01'
DRAWN_WAKE_PER_PASS = 300
DRAWN_WAKE_EVERY_SECONDS = 600
_drawn_checked = {'at': None, 'after': None}
# The wake starts only once switched on (contract session, 2026-11-20): it must not overlap another wave on the same serial
# executor. python -m rockingest_engine.climb_assets --drawn-wake on --by NAME --request ID
DRAWN_WAKE_SWITCH = 'climbs.drawn_topos_wake_switch'


def drawn_wake_on(db):
    row = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at DESC LIMIT 1',
                     (DRAWN_WAKE_RESOURCE, DRAWN_WAKE_SWITCH)).fetchone()
    return bool(row and (row['details'] or {}).get('enabled') is True)


def switch_drawn_wake(db, enabled, by, request_id):
    from .db import audit
    if not by or not request_id:
        raise ValueError('drawn_wake_switch_incomplete')
    audit(db, None, DRAWN_WAKE_SWITCH, DRAWN_WAKE_RESOURCE, {'enabled': bool(enabled), 'by': by, 'requestId': request_id})


ORIGINAL_TOPO_PER_PASS = 40


def maintain_original_topos(db):
    """Wake climbs held for a cleaned photograph whose original is already staged.

    Assembly then delivers that original. The clean-topo requirement stays attached
    and non-blocking, so the cleaned image replaces it when the check finishes.
    A window at a time: Cabo's unfinished-media set is large, and a pass must not
    fill the completion queue.
    """
    rows = db.execute('''WITH due AS (
            SELECT w.id FROM versions v
            JOIN climb_work w ON w.version_id=v.id
            WHERE v.current AND w.state NOT IN ('imported','withdrawn','superseded','running')
              AND w.generation<=w.queued_generation
              AND w.blocker::text LIKE '%%unfinished\\_media%%'
              AND EXISTS (
                SELECT 1 FROM climb_dependencies d
                JOIN climb_requirements r ON r.id=d.requirement_id
                JOIN units u ON u.version_id=w.version_id AND u.kind='climb_photo_check'
                  AND u.input_key=r.input->>'assetId' AND u.receipt->>'photograph'='true'
                JOIN climb_media_assets a ON a.asset_id::text=r.input->>'assetId' AND a.receipt IS NOT NULL
                WHERE d.work_id=w.id AND d.blocking
                  AND d.generation>=w.completed_generation
                  AND d.generation<=greatest(w.completed_generation,w.queued_generation)
                  AND r.kind='photo-preparation' AND r.input->>'displayPolicy'='clean-topo-pixels-v1')
            ORDER BY w.id LIMIT %s FOR UPDATE OF w SKIP LOCKED)
        UPDATE climb_work w SET generation=w.generation+1,updated_at=now()
        FROM due WHERE w.id=due.id RETURNING w.id''', (ORIGINAL_TOPO_PER_PASS,)).fetchall()
    return len(rows)


def maintain_drawn_wake(db, *, clock=None):
    """From climb_work.maintain: judge again, DRAWN_WAKE_PER_PASS at a time and once through, the climbs whose blocker
    says unfinished_media, so a drawn topo no longer owed releases them; done once the last window is passed."""
    import time
    from .db import audit
    if db.execute('SELECT 1 FROM audit WHERE resource_id=%s AND action=%s LIMIT 1', (DRAWN_WAKE_RESOURCE, DRAWN_WAKE)).fetchone():
        return 0
    if not drawn_wake_on(db):
        return 0
    now = (clock or time.monotonic)()
    if _drawn_checked['at'] is not None and now - _drawn_checked['at'] < DRAWN_WAKE_EVERY_SECONDS:
        return 0
    _drawn_checked['at'] = now
    rows = db.execute('''UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE id IN (
        SELECT w.id FROM climb_work w JOIN versions v ON v.id=w.version_id AND v.current
        WHERE w.state NOT IN ('imported','withdrawn','superseded') AND w.blocker::text LIKE '%%unfinished\\_media%%'
        AND (%s::uuid IS NULL OR w.id>%s::uuid) ORDER BY w.id LIMIT %s) RETURNING id''',
        (_drawn_checked['after'], _drawn_checked['after'], DRAWN_WAKE_PER_PASS)).fetchall()
    if len(rows) < DRAWN_WAKE_PER_PASS:
        audit(db, None, DRAWN_WAKE, DRAWN_WAKE_RESOURCE, {'policy': 'drawn-topos-not-owed-v1'})
    _drawn_checked['after'] = max(str(r['id']) for r in rows) if rows else None
    return len(rows)


def photos(db,version_id, *, subjects=None, selections=None):
    result=[];pending=set()
    values=attachments(db,version_id,subjects=subjects)
    from .climb_topos import prepared
    topoes=prepared(db,version_id,values) if selections is None else prepared(db,version_id,values,selections=selections)
    def append(value, kind, asset_id, *, preparation=None, drawings=None, original=None, processing='PENDING'):
        asset=db.execute('SELECT receipt FROM climb_media_assets WHERE asset_id=%s',(asset_id,)).fetchone()
        plain = value.get('documentary')
        if not asset or not asset['receipt']:
            if not plain: pending.add(value['subjectId'])
            return None
        receipt=asset['receipt']
        if plain and (receipt.get('assetId')!=asset_id or receipt['sha256']!=value['assetSha256'] or receipt['mimeType']!='image/jpeg'):
            return None
        for drawing in drawings or [None]:
            result.append({'subjectId':value['subjectId'],'drawing':drawing,'media':{
                'id':value['id'] if kind=='SOURCE_MAP' else asset_id,'kind':kind,'assetId':asset_id,'revision':1,'problemIds':[],
                'provider':'CATALOG','sha256':receipt['sha256'],'byteSize':receipt['byteSize'],'mimeType':receipt['mimeType'],
                'status':'READY','attribution':value['attribution'],
                **({} if kind=='SOURCE_MAP' or plain else {'imageView':{'id':value['assetId'],'role':'CLEANED' if preparation else 'ORIGINAL',
                    'originalSha256':original or receipt['sha256'],'processing':processing}}),
                **({'documentaryPhoto':value['documentaryPhoto']} if plain else {}),
                **({'preparation':preparation} if preparation else {}),
                **({'source':value['source']} if 'source' in value else {})}})
        return receipt
    map_pending = set()
    for value in values:
        if value.get('documentary'):
            append(value,'PHOTO',value['assetId'])
            continue
        if value.get('kind')=='SOURCE_MAP':
            if value.get('unavailable') or not append(value, 'SOURCE_MAP', value['assetId']):
                map_pending.add(value['subjectId'])
            continue
        if value.get('unavailable'):
            pending.add(value['subjectId']);continue
        kind=value['kind']
        judged=False
        if kind=='PHOTO' and not value.get('photographEstablished'):
            check=db.execute("SELECT receipt FROM units WHERE version_id=%s AND kind='climb_photo_check' AND input_key=%s",(version_id,value['assetId'])).fetchone()
            if not check or not check['receipt'] or check['receipt']['photograph'] is None:
                # The image is verified evidence even while its interpretation is pending.
                pending.add(value['subjectId'])
                append(value,'TOPO',value['assetId']);continue
            if not check['receipt']['photograph']:kind='TOPO';judged=True
        if kind!='PHOTO' and not judged:
            # A topo the guide DRAWS (a sketch, or a picture the photo check judged not a photograph) has nothing to clean:
            # the drawing itself is the guide's original illustration, final as it is, shown read-only and never an
            # editable drawing base, like a source map; a photo topo found later replaces it (user, 2026-11-20). It is
            # not owed: before, every such subject was pending for good, and 1,220 climbs could never deliver.
            # A photograph is delivered on its original first; cleaning replaces that image later (user, 2026-11-23).
            append(value,kind,value['assetId'],processing=ILLUSTRATION_PROCESSING)
            continue
        original=append(value,kind,value['assetId'])
        if kind!='PHOTO':
            # Judged not a photograph by the photo check: it can be a drawing, or a whole guide PAGE carrying photographs
            # with printed lines (spot check 2026-11-20: Serra da Freita's 7 and one of Penoita's were such pages, Cabo's 7
            # and pdurso's 4 drawings). Not told apart, it waits, as before.
            pending.add(value['subjectId']);continue
        if not original:continue
        if kind=='PHOTO':
            topo=topoes.get(value['assetId'])
            if not topo:
                # Original is already appended (ORIGINAL, PENDING). Do not hold the climb for ink removal.
                continue
            preparation=topo['preparation']
            drawings=[
                {'photoId':topo['assetId'],'photoSha256':preparation['outputSha256'],'points':line['points'],
                 **({'label':line['label']} if line.get('label') else {})}
                for line in topo['lines'] if line['subjectId']==value['subjectId']]
            append(value,kind,topo['assetId'],preparation=preparation,drawings=drawings,
                   original=original['sha256'])
    result = [r for r in result if r['media']['kind']!='SOURCE_MAP' or r['subjectId'] not in map_pending]
    return result,sorted(pending)


if __name__ == '__main__':
    import argparse
    import json
    pass
    parser = argparse.ArgumentParser(description='Switch the one-time wake of climbs held on drawn topos.')
    parser.add_argument('--drawn-wake', choices=('on', 'off'), required=True)
    parser.add_argument('--by', required=True)
    parser.add_argument('--request', required=True)
    args = parser.parse_args()
    with connect() as db:
        switch_drawn_wake(db, args.drawn_wake == 'on', args.by, args.request)
        print(json.dumps({'drawnWake': drawn_wake_on(db)}))
