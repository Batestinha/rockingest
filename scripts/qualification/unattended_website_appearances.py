"""Independently verify selected whole photographed website appearances in a qualification stack."""
import argparse
from collections import defaultdict
from datetime import datetime
import fcntl
from functools import lru_cache
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import signal
import struct
import sys
import time
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import numpy as np
from PIL import Image, UnidentifiedImageError
import psycopg

from rockingest_engine import capture, source_appearances, source_imports
from rockingest_engine.climb_assets import asset_id
from rockingest_engine.climb_topos import display_ready
from rockingest_engine.db import connect, digest, stable_id
from rockingest_engine.fact_revisions import wire_digest
from rockingest_engine.web_inventory import submitted_path, website_root
from compare_foreground_guide import published_route
from fetch_native_evidence import (NativeEvidenceRefused, NativeEvidenceUnavailable, canonical_uuid,
                                   cut_identity, fetch_native_evidence, valid_sha, validate_rows)
from record_publication_checks import PublicationChanged, record_views, slot_appearances, unique_trace
from unattended_registered_pdf import (DB_CREDENTIAL_ERRORS, MAX_TEMPORARY_RETRIES, DeadlineExceeded,
                                      PeerRefused, PeerUnavailable, database_identity, expired, load, read_peer, save)
from verify_website_receiver import publication_check
from verify_website_source_markings import (NATIVE_GRADE_POLICY, compare_source_markings, marking_controls,
                                             native_grade_region)
from verify_website_background import (BACKGROUND_POLICY, ROCK_ERROR_LIMIT, compare_rock, measured_source_paint,
                                       observed_swatches, preview, rendered_foreground)
from website_photo_reference import ordered_line_error


MAX_BYTES = 32 * 1024**2
MAX_PIXELS = 16_000_000
MAX_FROZEN_JPEG_PIXELS = 32_000_000
MAX_APPEARANCES = 128
MAX_SECTION_ROWS = 1024
MAX_COMPARISONS = 4
PUBLIC_CARD_BATCH_SIZE = 24
PUBLIC_CARD_MAX_RESPONSE = 512 * 1024
PUBLIC_CARD_WAIT = {'delivery_not_current','public_record_unavailable','public_card_unavailable','public_card_binding_mismatch'}
TOLERANCE = 9  # Reference width is 1000.
SCOPE = 'website_appearance_comparison'
COMPARISON_POLICY = 'frozen_source_markings_and_catalog_frame_v2'


class ObservationPending(ValueError):
    """Some exact evidence is still missing or has changed."""


class EvidenceConflict(ValueError):
    """Identity or bytes already fixed by retained evidence contradict the comparison."""


class AmbiguousPublication(EvidenceConflict):
    def __init__(self, background, count, contexts):
        super().__init__('receiver_has_multiple_public_cards_for_this_appearance')
        self.details = {'backgroundSha256':background,'projectionCount':count,'projections':contexts}


@lru_cache(maxsize=MAX_APPEARANCES)
def projected_frame(path, original, registered, size, source_jpeg_limit=MAX_PIXELS):
    """Independently recover the whole-frame JPEG digest from the frozen publisher original."""
    data = hashed_bytes(path,MAX_BYTES,original)
    with Image.open(io.BytesIO(data)) as decoded:
        if not whole_image(decoded,source_jpeg_limit):
            raise EvidenceConflict('source_photo_frame_cannot_be_projected')
        with decoded.convert('RGB') as frame:
            if original!=registered:
                # The historical website capture renders the original within 2400 pixels.
                frame.thumbnail((2400,2400))
            if frame.size!=size:
                raise EvidenceConflict('registered_source_frame_is_not_the_full_frozen_photo')
            out = io.BytesIO()
            frame.save(out,'JPEG',quality=92)
            return sha256(out.getvalue()).hexdigest(),out.tell()


def hashed_bytes(path, limit, expected):
    with path.open('rb') as stream:
        body = stream.read(limit+1)
    if len(body)>limit or sha256(body).hexdigest()!=expected:
        raise ValueError('Frozen verifier input exceeds its byte bound or has changed')
    return body


def points(value, frame):
    if not isinstance(value,(list,np.ndarray)) or not 2<=len(value)<=1024:
        raise ValueError('The appearance must have one bounded ordered path')
    path = np.asarray(value,dtype=float)
    if (path.shape!=(len(value),2) or not np.isfinite(path).all() or (path<0).any() or
            (path>frame).any() or not 0<np.linalg.norm(np.diff(path,axis=0),axis=1).sum()<=6000):
        raise ValueError('The appearance path falls outside its frame or length bound')
    return path


def whole_image(photo, source_jpeg_limit):
    limit = source_jpeg_limit if photo.format=='JPEG' else MAX_PIXELS
    return photo.width*photo.height<=limit and getattr(photo,'n_frames',1)==1


def photo_samples(data, frame=None, *, source_jpeg_limit=MAX_PIXELS, grade_box=None):
    with Image.open(io.BytesIO(data)) as original:
        if not whole_image(original,source_jpeg_limit) or original.format not in ('JPEG','PNG','WEBP'):
            raise ValueError('Photograph exceeds its pixel bound or uses an unsupported format')
        size = original.size
        image = original.convert('RGB')
        sample = preview(image)
        measured = np.asarray(image.resize(tuple(frame),Image.Resampling.LANCZOS)) if frame else None
        result = size,sample,original.format,measured
        return (*result,native_grade_region(image,grade_box,frame)) if grade_box is not None else result


def frozen_reference(path, expected):
    ref = json.loads(hashed_bytes(path,1024**2,expected))
    if ref['schemaVersion']!=2 or not valid_sha(ref['editionSha256']) or ref['scope'] not in ('website','section','page'):
        raise ValueError('Unsupported website appearance reference')
    source_jpeg_limit = ref.get('sourceJpegPixelLimit',MAX_PIXELS)
    if type(source_jpeg_limit) is not int or not MAX_PIXELS<=source_jpeg_limit<=MAX_FROZEN_JPEG_PIXELS:
        raise ValueError('Invalid frozen publisher JPEG pixel bound')
    try:
        url = capture.normalized_url(ref['registrationUrl'])
        section = capture.normalized_url(ref['section'])
    except capture.CaptureError as error:
        raise ValueError('The appearance reference requires valid website and section URLs') from error
    if capture.pdf_url(url) or capture.pdf_url(section):
        raise ValueError('The appearance reference requires an HTML website and section')
    ref['registrationUrl'] = website_root(url) if ref['scope']=='website' and not submitted_path(url) else url
    ref['section'] = section
    if not capture.in_scope(section,url,ref['scope']):
        raise ValueError('The referenced section is outside the registered website scope')

    def relative(name):
        target = (path.parent/name).resolve()
        if Path(name).is_absolute() or not target.is_relative_to(path.parent.resolve()):
            raise ValueError('Frozen input must be relative to its reference directory')
        return target

    controls = ref['lineReference']
    gold = json.loads(hashed_bytes(relative(controls['file']),8*1024**2,controls['sha256']))
    marking_file = ref['markingReference']
    markings = json.loads(hashed_bytes(relative(marking_file['file']),8*1024**2,marking_file['sha256']))
    if (markings['sourceEdition'],markings['sourceLineFile'])!=(ref['editionSha256'],controls['sha256']):
        raise ValueError('Frozen source marking controls identify a different edition or path reference')
    if not any(item.get('url')==section for item in markings['sources'].values()):
        raise ValueError('Frozen source marking controls identify a different website section')
    rows = {}
    locations,originals = set(),set()
    if not isinstance(ref['plates'],list) or not 1<=len(ref['plates'])<=MAX_APPEARANCES:
        raise ValueError('The frozen reference must list a bounded set of gallery plates')
    for selected in ref['plates']:
        slot = selected['slot']
        if type(slot) is not int or slot<1:
            raise ValueError('Invalid reference plate or coordinate frame')
        plate = gold[str(slot)]
        measured = markings['plates'][str(slot)]
        frame = plate['frame']
        original = plate['originalSha256']
        if (plate['slot']!=slot or not valid_sha(original) or
                not isinstance(selected['place'],str) or not 0<len(selected['place'])<=256 or
                not isinstance(selected['numbers'],list) or not 1<=len(selected['numbers'])<=MAX_APPEARANCES or
                len(frame)!=2 or frame[0]!=1000 or type(frame[1]) is not int or not 1<=frame[1]<=4000):
            raise ValueError('Invalid reference plate or coordinate frame')
        image = relative(selected['originalFile'])
        size,preview,_,_ = photo_samples(hashed_bytes(image,MAX_BYTES,original),source_jpeg_limit=source_jpeg_limit)
        if abs((size[0]/size[1])/(frame[0]/frame[1])-1)>.004:
            raise ValueError('Frozen original and ordered path use different frames')
        if (measured['slot'],measured['place'],measured['rawSha256'],measured['frame'])!=(
                slot,selected['place'],original,frame):
            raise ValueError('Frozen source marking controls identify a different gallery placement')
        plate_keys = []
        for number in selected['numbers']:
            if not isinstance(number,str) or not 0<len(number)<=32:
                raise ValueError('Invalid printed appearance number')
            route = plate['routes'][number]
            place=selected['place']
            key = (place,number,slot,original)
            if (key[:3] in locations or (place,number,original) in originals or
                    route['extent']!='full' or len(rows)>=MAX_APPEARANCES):
                raise ValueError('Each selected whole appearance needs a distinct slot and original for its source climb')
            marks = measured['routes'][number]
            if marks['sourcePath']!=route['points']:
                raise ValueError('Frozen source marking controls identify a different ordered path')
            control = {'sourceInkLab':marks.get('sourceInkLab'),'gradeBox':marks.get('gradeBox'),
                       'naturalControls':measured.get('naturalControls')}
            marking_controls(control,frame)
            rows[key] = {'slot':slot,'original':original,'frame':frame,'path':points(route['points'],frame),
                         'size':size,'preview':preview,'originalFile':image,'sourceJpegPixelLimit':source_jpeg_limit,**control}
            plate_keys.append(key)
            locations.add(key[:3])
            originals.add((place,number,original))
        # One independent sample path per printed pigment in this exact photo.
        paint_controls = {}
        for key in plate_keys:
            row = rows[key]
            paint_controls.setdefault(tuple(row['sourceInkLab']),{'sourceInkLab':row['sourceInkLab'],'path':row['path']})
        for key in plate_keys:
            rows[key]['platePaintControls'] = tuple(paint_controls.values())
    if not rows:
        raise ValueError('The frozen reference identifies no appearances')
    return ref,rows


def registered_website(db, ref):
    url,scope = ref['registrationUrl'],ref['scope']
    rows = db.execute('''SELECT s.id AS source,v.id AS version,s.created_at,v.captured_at,
        v.media_type,v.sha256,v.original_blob FROM sources s LEFT JOIN versions v ON v.source_id=s.id AND v.current
        WHERE s.kind='web' AND s.retired_at IS NULL AND (s.identity=%s OR
            (s.scope=%s AND (s.url=%s OR s.url_aliases ? %s))) ORDER BY s.created_at LIMIT 2''',
        (f'web:{url}:{scope}',scope,url,url)).fetchall()
    if len(rows)>1:
        raise ValueError('The submitted website matches several active sources')
    return rows[0] if rows else None


def bind_edition(row, ref, armed_at, allow_existing, bound):
    if not row:
        if bound:
            raise ValueError('The selected website registration disappeared')
        return None
    if not allow_existing and row['created_at']<datetime.fromisoformat(armed_at):
        raise ValueError('The matching website was registered before this verifier was armed')
    if not row['original_blob'] and not bound:
        return None
    if (row['media_type']!='application/zip' or row['sha256']!=ref['editionSha256'] or
            row['original_blob']!=ref['editionSha256']):
        raise ValueError('The matching website has a different or unsupported sealed edition')
    edition = {k:str(row[k]) for k in ('source','version')}
    if bound and bound!=edition:
        raise ValueError('The selected website edition changed')
    return edition


def source_view(row, reference):
    views,held = slot_appearances(row,reference['slot'])
    if len(views)>1 or held:
        raise ObservationPending('source_appearance_slot_is_not_unique')
    if not views:
        if row.get('ownerReceipt') and any(v.get('visibility')=='visible' and v.get('trace')=='verified' and
                v.get('originalSha256')==reference['original'] for v in row['appearances']):
            raise EvidenceConflict('frozen_source_original_is_registered_at_a_different_slot')
        raise ObservationPending('waiting_for_numbered_appearance')
    view, = views
    if (view.get('slot'),view.get('number'),view.get('originalSha256'))!=(reference['slot'],row['number'],reference['original']):
        failure = EvidenceConflict if view.get('trace')=='verified' and row.get('ownerReceipt') else ObservationPending
        raise failure('source_appearance_differs_from_frozen_reference')
    if view.get('panel') is not None or view.get('trace')!='verified' or view.get('visibility')!='visible' or not view.get('traceRequirementId'):
        raise ObservationPending('waiting_for_verified_full_photo_trace')
    if not unique_trace(row,view):
        raise EvidenceConflict('source_trace_is_reused_by_multiple_appearances')
    if not row.get('subjectId') or not row.get('climbId') or not row.get('ownerReceipt'):
        raise ObservationPending('waiting_for_source_subject_and_receiver_receipt')
    if not {'assetId','verificationId'} <= (view.get('cleanPhoto') or {}).keys():
        raise ObservationPending('waiting_for_clean_photo_preparation')
    return view


def producer_evidence(db, edition, row, view):
    version = edition['version']
    trace = db.execute("""SELECT input,receipt FROM climb_requirements WHERE version_id=%s AND id=%s
        AND kind='source_appearance_trace' AND state='verified'""",(version,view['traceRequirementId'])).fetchone()
    expected = {'subjectId':row['subjectId'],'slot':view['slot'],'number':view['number'],
                'originalSha256':view['originalSha256'],'source':view['source']}
    if not trace:
        raise ObservationPending('waiting_for_verified_trace_evidence')
    if not (all(trace['input'].get(k)==v for k,v in expected.items()) and
            valid_sha(trace['input'].get('geometrySha256')) and
            trace['receipt']=={k:trace['input'][k] for k in ('originalSha256','geometrySha256')}):
        raise EvidenceConflict('verified_trace_evidence_does_not_bind_this_source_appearance')
    clean = view['cleanPhoto']
    unit = db.execute("""SELECT input,receipt FROM units WHERE version_id=%s AND id=%s
        AND kind='climb_topo_verify'""",(version,clean['verificationId'])).fetchone()
    if not unit or not display_ready(unit['receipt']):
        raise ObservationPending('waiting_for_verified_display_preparation')
    verified, preparation_input = unit['receipt'],unit['input']
    preparation = verified['preparation']
    lines = verified.get('lines') or []
    matched = [line for line in lines if (line['subjectId'],line.get('label'))==(row['subjectId'],view['number'])]
    pages = preparation.get('sourcePages')
    original_asset = preparation_input.get('assetId')
    if (verified.get('assetId')!=clean['assetId'] or not canonical_uuid(original_asset) or
            not isinstance(pages,list) or len(pages)!=1 or type(pages[0]) is not int or
            preparation_input.get('sourcePages')!=pages or preparation_input.get('historicalPanel') or
            len(matched)!=1 or wire_digest(lines)!=preparation.get('lineMatchingSha256') or
            any(preparation.get(k)!=v for k,v in {
                'verificationId':clean['verificationId'],'owner':'ROCKINGEST','sourceId':edition['source'],
                'sourceDocumentId':version,'originalSha256':preparation_input.get('originalSha256')}.items())):
        raise EvidenceConflict('clean_preparation_does_not_bind_this_source_photo')
    photo = db.execute("""SELECT p.id,p.image_blob,p.width,p.height,p.number,p.sha256,p.url,c.receipt AS registration
        FROM pages p JOIN units c ON c.id=p.unit_id AND c.kind='foreground_photo_check' AND c.version_id=p.version_id
        WHERE p.version_id=%s AND p.number=%s""",(version,pages[0])).fetchone()
    if not photo or not photo['registration']:
        raise ObservationPending('waiting_for_sealed_source_photo_registration')
    size = photo['width'],photo['height']
    if (photo['sha256']!=view['originalSha256'] or not valid_sha(photo['image_blob']) or not photo['url'] or
            any(photo['registration'].get(key)!=value for key,value in {
                'originalSha256':view['originalSha256'],'imageSha256':photo['image_blob'],'sourceUrl':photo['url']}.items()) or
            any(type(n) is not int or n<1 for n in size) or size[0]*size[1]>MAX_PIXELS):
        raise EvidenceConflict('clean_preparation_has_no_exact_sealed_source_photo')
    projected = db.execute("""SELECT sha256,image_blob,mime_type,width,height,receipt FROM climb_media_assets
        WHERE asset_id=%s""",(original_asset,)).fetchone()
    if not projected or not projected['receipt']:
        raise ObservationPending('waiting_for_catalog_original_receipt')
    catalog = projected['receipt']
    if (not valid_sha(projected['sha256']) or original_asset!=asset_id(projected['sha256']) or
            not (projected['sha256']==projected['image_blob']==preparation['originalSha256']==preparation_input.get('imageBlob')) or
            (projected['width'],projected['height'])!=size or projected['mime_type']!='image/jpeg' or
            any(catalog.get(k)!=v for k,v in {'assetId':original_asset,'sha256':projected['sha256'],
                'schemaVersion':1,'contract':'rocksuite.photo-asset.receipt.v1',
                'width':size[0],'height':size[1],'mimeType':'image/jpeg'}.items()) or
            type(catalog.get('byteSize')) is not int or not 0<catalog['byteSize']<=MAX_BYTES or
            wire_digest({k:v for k,v in catalog.items() if k!='receiptSha256'})!=catalog.get('receiptSha256')):
        raise EvidenceConflict('catalog_original_receipt_differs_from_full_frame_preparation')
    summary = row['ownerReceipt']
    deliveries = db.execute("""SELECT id,receipt,payload FROM climb_outbox WHERE source_id=%s AND version_id=%s
         AND climb_id=%s AND revision=%s AND payload_sha256=%s AND state='delivered' LIMIT 2""",
        (edition['source'],version,row['climbId'],summary['revision'],summary['payloadSha256'])).fetchall()
    if not deliveries:
        raise ObservationPending('waiting_for_exact_receiver_receipt')
    if len(deliveries)!=1:
        raise EvidenceConflict('ambiguous_receipts_for_this_owner_delivery')
    delivery, = deliveries
    receipt = delivery['receipt']
    if any(receipt.get(k)!=v for k,v in {
            'climbId':row['climbId'],'operation':'UPSERT','revision':summary['revision'],
            'idempotencyKey':str(delivery['id']),'payloadSha256':summary['payloadSha256']}.items()):
        raise EvidenceConflict('receiver_receipt_does_not_bind_this_delivery')
    association = full_frame_association(db,version,row,photo,original_asset,delivery['payload'])
    frame = {'registeredSha256':photo['image_blob'],'rawSha256':view['originalSha256'],'pageId':str(photo['id']),
             'associationId':association,'assetId':original_asset,'projectedSha256':catalog['sha256'],
             'projectedBytes':catalog['byteSize'],'size':list(size)}
    return {'preparation':preparation,'size':size,'receipt':receipt,'frame':frame}


def full_frame_association(db, version, row, photo, original_asset, payload):
    """Follow reviewed evidence and the existing content-addressed association primary keys."""
    roots = [r for r in payload['records'] if r['id']==row['climbId']]
    if len(roots)!=1 or payload.get('sourceDocumentId')!=version:
        raise EvidenceConflict('sealed_photo_claim_does_not_bind_this_edition')
    evidence = [identifier for identifier in roots[0]['evidenceIds'] if canonical_uuid(identifier)]
    claims = db.execute("""SELECT r.id,r.payload->'value' AS value FROM source_fact_revisions r
        JOIN facts f ON f.id=r.fact_id WHERE r.id=ANY(%s::uuid[]) AND f.version_id=%s AND f.page_id=%s
        AND f.field='rock_photo' AND r.payload->>'sourceSubjectId'=%s AND r.payload->>'sourceVersionId'=%s
        AND r.payload->>'operation'='upsert' AND r.payload->'citation'->>'pageId'=%s""",
        (evidence,version,photo['id'],row['subjectId'],version,str(photo['id']))).fetchall()
    keys = {}
    crop = [0,0,1,1]
    for claim in claims:
        value = claim['value']
        geometry = value.get('geometry') or {}
        if value.get('imageSha256')!=photo['image_blob'] or geometry.get('type')!='box':
            continue
        corners = geometry['points']
        if not corners or not all(0<=pt['x']<=1 and 0<=pt['y']<=1 for pt in corners):
            continue
        xs,ys = [p['x'] for p in corners],[p['y'] for p in corners]
        if (min(xs),min(ys),max(xs),max(ys))!=(0,0,1,1):
            continue
        revision = str(claim['id'])
        key = stable_id('rocksuite-photo-association',revision,revision,wire_digest(crop))
        keys[key] = revision
    if not keys:
        raise EvidenceConflict('sealed_photo_claim_has_no_full_frame_source_evidence')
    matches = db.execute("""SELECT id,revision_id,crop FROM climb_photo_associations
        WHERE id=ANY(%s::uuid[]) AND asset_id=%s""",(list(keys),original_asset)).fetchall()
    if len(matches)!=1 or matches[0]['crop']!=crop or keys[str(matches[0]['id'])]!=str(matches[0]['revision_id']):
        raise EvidenceConflict('catalog_original_has_no_unique_full_frame_photo_association')
    return str(matches[0]['id'])


def owner_index(snapshot):
    def unique(rows,key):
        by_id = {row[key]:row for row in rows}
        if len(by_id)!=len(rows):
            raise ValueError('The receiver returned ambiguous source identities')
        return by_id

    records = unique([w['record'] for w in snapshot['records']],'id')
    heads = unique(snapshot['heads'],'climb_id')
    imports = unique(snapshot['imports'],'id')
    aliases = dict(snapshot['aliases'])
    if len(aliases)!=len(snapshot['aliases']):
        raise ValueError('The receiver returned ambiguous subject aliases')
    media, assets, publications = defaultdict(list),defaultdict(list),defaultdict(list)
    for record in records.values():
        for item in record.get('media',[]):
            media[item['id']].append(item)
            assets[item.get('assetId')].append(item)
            if publication:=item.get('publication'):
                context = {'recordId':record['id'],'kind':record.get('kind'),'recordRevision':record.get('revision'),
                           'mediaId':item['id'],'assetId':item.get('assetId'),'publishedRevisionId':item.get('versionId'),
                           'publishedSha256':item.get('sha256')}
                for cid in publication['expectedClimbIds']:
                    publications[cid,publication['photoSha256']].append((context,item))
    return SimpleNamespace(records=records,heads=heads,imports=imports,aliases=aliases,media=media,assets=assets,
                           publications=publications,source=snapshot['sourceId'])


def check_media_identity(owner, item, *, publication=False):
    """Metadata for another climb may differ; relevant assets must still bind the same bytes and kind."""
    fields = ('id','assetId','sha256','byteSize','mimeType','provider','kind','versionId')
    related = owner.media[item['id']]+owner.assets[item.get('assetId')]
    if any((other!=item if publication else any(other.get(k)!=item.get(k) for k in fields)) for other in related):
        raise EvidenceConflict('receiver_has_conflicting_copies_of_this_publication' if publication else
                               'receiver_has_conflicting_identity_or_bytes_for_this_photo')


def public_target(observed):
    row,view,producer = observed
    receipt,preparation,frame = (producer[key] for key in ('receipt','preparation','frame'))
    return {'climbId':row['climbId'],'subjectId':row['subjectId'],'receiptId':receipt['id'],
            'idempotencyKey':receipt['idempotencyKey'],'revisionId':receipt['revisionId'],
            'revision':receipt['revision'],'payloadSha256':receipt['payloadSha256'],
            'originalAssetId':frame['assetId'],'originalSha256':frame['projectedSha256'],
            'cleanedAssetId':view['cleanPhoto']['assetId'],'backgroundSha256':preparation['outputSha256'],
            'preparationId':preparation['verificationId']}


def public_cut_identity(cut):
    if not isinstance(cut,dict):
        raise ValueError('The public appearance peer returned an invalid cut identity')
    values = tuple(cut.get(key) for key in ('mediaId','assetId','revisionId','pngSha256'))
    if any(not isinstance(value,str) or not 1<=len(value)<=512 for value in values) or not valid_sha(values[-1]):
        raise ValueError('The public appearance peer returned an invalid cut identity')
    return values


def snapshot_cut_identity(item):
    return item.get('id'),item.get('assetId'),item.get('versionId'),item.get('sha256')


def overlay_placements(owner, publication):
    """Use only the current typed drawings on the selected publication's own prepared photo."""
    topo = publication['publication']
    placements = defaultdict(list)
    for route in topo['routes']:
        record = owner.records.get(route['climbId'])
        if not record or record.get('kind')!=route.get('kind') or record.get('stage')=='ARCHIVED':
            continue
        paths = [drawing['points'] for drawing in (record.get('climb') or {}).get('drawings') or []
                 if drawing.get('photoSha256')==topo['photoSha256']]
        if len(paths)==1:
            placements[route['color']].append(paths[0])
    return dict(placements)


def receiver_cut(owner, row, view, producer, public):
    status = public['status']
    if status in PUBLIC_CARD_WAIT:
        raise ObservationPending('receiver_'+status)
    cid,subject = row['climbId'],row['subjectId']
    record,head = owner.records.get(cid),owner.heads.get(cid)
    receipt = producer['receipt']
    if not (record and head and cid in owner.imports):
        raise ObservationPending('waiting_for_receiver_head')
    if (head.get('operation')!='UPSERT' or (head.get('revision_id'),str(head.get('revision')))!=
            (receipt['revisionId'],str(receipt['revision']))):
        raise ObservationPending('receiver_head_differs_from_current_producer_receipt')
    if (owner.aliases.get(f'climbing_ingest:{owner.source}:{subject}')!=cid or
            {s['subjectId'] for s in record['sources'] if s['sourceId']==owner.source}!={subject} or
            record.get('stage')=='ARCHIVED' or record.get('kind') not in ('ROUTE','PROBLEM')):
        raise ObservationPending('receiver_record_does_not_bind_this_source_subject')
    preparation = producer['preparation']
    target_asset,target_sha = view['cleanPhoto']['assetId'],preparation['outputSha256']
    drawings = [d for d in (record.get('climb') or {}).get('drawings') or []
                if d.get('photoId')==target_asset or d.get('photoSha256')==target_sha]
    if len(drawings)>1:
        raise EvidenceConflict('receiver_has_multiple_stored_drawings_for_this_appearance')
    if not drawings or (drawings[0].get('photoId'),drawings[0].get('photoSha256'),drawings[0].get('label'))!=(
            target_asset,target_sha,view['number']):
        raise ObservationPending('receiver_does_not_have_one_matching_full_drawing')
    drawing, = drawings
    images = [m for m in record.get('media',[]) if m.get('imageView') and
              (m.get('kind'),m.get('provider'),m.get('status'))==('PHOTO','CATALOG','READY')]
    cleaned = [m for m in images if m['imageView']['role']=='CLEANED' and
               (m['assetId'],m['sha256'])==(drawing['photoId'],drawing['photoSha256'])]
    if (len(cleaned)!=1 or cleaned[0].get('preparation')!=preparation or
            cleaned[0]['assetId']!=view['cleanPhoto']['assetId'] or cleaned[0]['sha256']!=preparation['outputSha256']):
        raise ObservationPending('receiver_clean_background_differs_from_verified_preparation')
    clean, = cleaned
    originals = [m for m in images if m['imageView']['role']=='ORIGINAL' and
                 m['sha256']==clean['imageView']['originalSha256']==preparation['originalSha256'] and
                 m['imageView']['id']==clean['imageView']['id']]
    if len(originals)!=1:
        raise ObservationPending('receiver_original_does_not_bind_the_prepared_background')
    original, = originals
    frame = producer['frame']
    if (original['assetId'],original['sha256'],original['byteSize'],original.get('mimeType'),original['imageView']['id'])!=(
            frame['assetId'],frame['projectedSha256'],frame['projectedBytes'],'image/jpeg',frame['assetId']):
        raise EvidenceConflict('receiver_original_differs_from_bound_catalog_projection')
    check_media_identity(owner,original)
    check_media_identity(owner,clean)
    candidates = owner.publications[cid,clean['sha256']]
    if status=='public_card_ambiguous':
        contexts = []
        for cut in public['cuts']:
            identity = public_cut_identity(cut)
            placements = [context for context,item in candidates if snapshot_cut_identity(item)==identity]
            contexts.append({**cut,'contexts':sorted(placements,key=lambda context:context['recordId'])[:8]})
        raise AmbiguousPublication(clean['sha256'],public['count'],contexts)
    public_cut = public['cut']
    selected = [item for _,item in candidates if snapshot_cut_identity(item)==public_cut_identity(public_cut)]
    if not selected:
        raise ObservationPending('public_card_not_in_current_receiver_snapshot')
    for item in selected:
        check_media_identity(owner,item,publication=True)
    # A single immutable media entry may appear in several holder projections.
    # Identity and native facts must agree; holder ordering has no authority.
    if len({digest(item) for item in selected})!=1:
        raise EvidenceConflict('receiver_public_card_has_conflicting_stored_media')
    publications = selected[:1]
    try:
        publication,route = published_route(publications,clean['sha256'],cid)
    except ValueError as error:
        raise ObservationPending('waiting_for_unique_numbered_publication') from error
    if (publication.get('kind'),publication.get('provider'),publication.get('status'))!=('TOPO','ROCKDEV','READY'):
        raise EvidenceConflict('receiver_numbered_publication_is_not_ready_native_media')
    if (publication['byteSize'],digest(route))!=(public_cut['byteSize'],digest(public_cut['route'])):
        raise EvidenceConflict('receiver_public_card_differs_from_stored_native_media')
    cut = dict(climb=cid,revision=publication['versionId'],png=publication['sha256'],background=clean['sha256'])
    source = {'section':row['section'],'place':row['place'],'subjectId':subject,'slot':view['slot'],
              'traceRequirementId':view['traceRequirementId'],'cleanedAssetId':clean['assetId']}
    basis = {'sourceView':source,'cut':cut,'receiverRevision':head['revision_id'],
             'payloadSha256':receipt['payloadSha256'],'preparation':preparation['verificationId'],
             'originalSha256':view['originalSha256'],'sourceFrame':frame,'publicCardSha256':digest(public),
             'gradeMeasurement':NATIVE_GRADE_POLICY,'backgroundMeasurement':BACKGROUND_POLICY,
             'comparisonSha256':digest([drawing,original,clean,publication,route,producer['size']])}
    placements = overlay_placements(owner,publication)
    basis['overlayPathsSha256'] = digest(placements)
    return basis, drawing, original, clean, publication, placements


def prove_projection(reference, producer):
    frame = producer['frame']
    # Only the hashed publisher JPEG can use the opt-in source bound. The authenticated media uses the capture bound.
    actual = projected_frame(reference['originalFile'],reference['original'],frame['registeredSha256'],producer['size'],
                             reference.get('sourceJpegPixelLimit',MAX_PIXELS))
    if actual!=(frame['projectedSha256'],frame['projectedBytes']):
        raise EvidenceConflict('catalog_original_bytes_do_not_reproduce_the_full_frozen_source_frame')
    return actual


def compare_appearance(reference, selected, producer, raw, tape, args):
    basis,drawing,original,clean,publication,placements = selected
    cut = basis['cut']
    expected_sha,expected_size = prove_projection(reference,producer)
    raw_photo = raw('catalog',original)
    if (sha256(raw_photo).hexdigest(),len(raw_photo))!=(expected_sha,expected_size):
        raise EvidenceConflict('authenticated_catalog_original_bytes_differ_from_frozen_projection')
    repaired_photo = raw('catalog',clean)
    rendered = raw('rockdev',publication)
    frame = reference['frame']
    grade_box = reference['gradeBox']
    size,source_preview,_,original_frame,original_grade = photo_samples(raw_photo,frame,grade_box=grade_box)
    repaired_size,repaired_preview,_,cleaned_frame,cleaned_grade = photo_samples(repaired_photo,frame,grade_box=grade_box)
    png_size,png_preview,png_format,published_frame,published_grade = photo_samples(rendered,frame,grade_box=grade_box)
    if size!=repaired_size or size!=png_size or size!=producer['size'] or png_format!='PNG':
        raise ValueError('Projected, prepared and published photographs use different frames')
    if abs((size[0]/size[1])/(reference['size'][0]/reference['size'][1])-1)>.004:
        raise ValueError('Projected photograph does not retain the frozen source frame')
    source_error = float(np.abs(source_preview-reference['preview']).mean())
    clean_error = float(np.abs(repaired_preview-source_preview).mean())
    published_error = float(np.abs(png_preview-repaired_preview).mean())
    if source_error>3.5:
        raise ValueError('Projected original differs from the frozen source photograph')
    original_bytes = hashed_bytes(reference['originalFile'],MAX_BYTES,reference['original'])
    _,_,_,source_pixels,source_grade = photo_samples(original_bytes,frame,grade_box=grade_box,
        source_jpeg_limit=reference.get('sourceJpegPixelLimit',MAX_PIXELS))
    marking_reference = {**reference,'sourcePixels':source_pixels}
    frame = np.array(frame)
    hand = reference['path']
    stored = points(np.asarray([[p['x'],p['y']] for p in drawing['points']])*frame,frame)
    markup, = tape['markup']['strokes']
    points(np.asarray([[p['x'],p['y']] for p in markup['points']])*frame,frame)
    error = ordered_line_error(hand,stored,TOLERANCE)
    if error is None or error>TOLERANCE:
        raise ValueError('Stored receiver line differs from the full ordered source path')
    result = {k:basis[k] for k in ('sourceView','payloadSha256','preparation','originalSha256','sourceFrame','publicCardSha256')}
    result.update(climbId=cut['climb'],number=drawing['label'],cleanedSha256=clean['sha256'],storedLineError=error,
                  frameComparison={'projectedOriginalError':round(source_error,3),'cleanError':round(clean_error,3),
                                   'publicationBackgroundError':round(published_error,3)})
    publication_check(result,args,lambda *_:rendered,{publication['id']:publication},clean,cut['climb'],size,hand,frame,
                      TOLERANCE,{cut_identity(cut):tape})
    actual = result.get('publication',{})
    recording = result.get('nativeRecording',{})
    drawing_verified = ((actual.get('revisionId'),actual.get('sha256'))==(cut['revision'],cut['png']) and
                        actual.get('inkError') is not None and actual['inkError']<=TOLERANCE and
                        actual['bottomAnchorError']<=TOLERANCE and recording.get('passed'))
    marking_check = compare_source_markings(marking_reference,original_frame,cleaned_frame,published_frame,
        native_grades=(source_grade,original_grade,cleaned_grade,published_grade),frame_size=size,
        publication=publication['publication'] if drawing_verified else None)
    result['sourceMarkings'] = marking_check
    background_matches = check_background(reference,source_pixels,raw_photo,repaired_photo,rendered,
        (clean_error,published_error),publication if drawing_verified else None,placements,recording,
        result['frameComparison'])
    result['passed'] = bool(marking_check['passed'] and drawing_verified and background_matches)
    if not result['passed']:
        if not background_matches:
            result['issue'] = 'Unexplained prepared or published background changes at the frozen source photograph'
        elif not marking_check['passed']:
            failed = ', '.join(check for check,passed in marking_check['checks'].items() if not passed)
            result['issue'] = 'Frozen source marking checks failed for '+failed
        else:
            result['issue'] = recording.get('issue') or result.get('publicationIssue') or 'The own-layer native or published ink differs from the ordered source appearance'
    return result


def check_background(reference, source_pixels, original, cleaned, published, errors, publication, placements, recording, findings):
    """Keep the original whole-preview check and account for measured foreground only when needed."""
    clean_error,published_error = errors
    if max(errors)<=ROCK_ERROR_LIMIT:
        return True

    def pixels(body):
        with Image.open(io.BytesIO(body)) as image:
            return np.array(image.convert('RGB'))

    clean = pixels(cleaned)
    if clean_error>ROCK_ERROR_LIMIT:
        swatches = observed_swatches(reference,source_pixels)
        projected = pixels(original)
        foreground = measured_source_paint(projected,swatches)
        findings['preparedBackground'] = compare_rock(projected,clean,foreground)
        del projected,foreground
    if published_error>ROCK_ERROR_LIMIT and publication:
        topo = publication['publication']
        if (topo.get('contract'),topo.get('renderer'))==('rocksuite.topo-publication.v2','rocksuite.topo-renderer.v2'):
            visible = pixels(published)
            foreground = rendered_foreground(clean,visible,placements,recording['brushDiameterPixels'])
            findings['publishedBackground'] = compare_rock(clean,visible,foreground)
    return all(error<=ROCK_ERROR_LIMIT or findings.get(key,{}).get('passed',False)
               for error,key in ((clean_error,'preparedBackground'),(published_error,'publishedBackground')))


class Verifier:
    def __init__(self, path):
        with path.open('rb') as stream:
            data = stream.read(1024**2+1)
        if len(data)>1024**2:
            raise ValueError('Verifier configuration exceeds its size bound')
        self.cfg = json.loads(data)
        self.root = Path(self.cfg['stateDirectory'])
        self.reference_path = Path(self.cfg['reference'])
        self.timeout = self.cfg.get('timeoutSeconds',7200)
        self.interval = self.cfg.get('pollSeconds',20)
        self.allow_existing = self.cfg.get('allowExistingEdition',False)
        if not (type(self.timeout) is int and 1<=self.timeout<=48*3600 and
                type(self.interval) is int and 1<=self.interval<=60 and type(self.allow_existing) is bool):
            raise ValueError('Invalid appearance verifier timeout, interval or intake mode')
        self.peers = {}
        for name in ('owner','publicOwner','catalog','rockdev'):
            peer = self.cfg['peers'].get(name,self.cfg['peers']['owner']) if name=='publicOwner' else self.cfg['peers'][name]
            origin = urlsplit(peer['origin'])
            if (origin.scheme!='https' or not origin.hostname or origin.username or origin.password or
                    origin.query or origin.fragment or origin.path.rstrip('/') not in ('','/api')):
                raise ValueError('Evidence peers must use explicit HTTPS service origins')
            self.peers[name] = (peer['origin'].rstrip('/'),Path(peer['tokenFile']),Path(peer['caFile']))
        if any(not p.is_absolute() for p in (self.root,self.reference_path,*(p for _,t,c in self.peers.values() for p in (t,c)))):
            raise ValueError('Verifier configuration paths must be absolute')
        self.state_path = self.root/'state.json'
        self.state = None

    def checkpoint(self, **fields):
        if any(self.state.get(k)!=v for k,v in fields.items()):
            self.state.update(fields)
            save(self.state_path,self.state)

    def save_row(self, key, **fields):
        current = self.state['rows'][key]
        updated = {**current,**fields}
        if updated!=current:
            self.checkpoint(rows=self.state['rows'] | {key:updated})

    def guard(self, db):
        source_imports.check_lane(db)
        if database_identity(db)!=self.state['database']:
            raise ValueError('The verifier database identity changed')

    def restore(self, state, identity, ref_sha):
        error = 'The saved verifier attempt belongs to different inputs or another database'
        if (state['scope'],state.get('comparisonPolicy'),state['configurationSha256'],state['database'],
                state['referenceSha256'])!=(SCOPE,COMPARISON_POLICY,digest(self.cfg),identity,ref_sha):
            raise ValueError(error)
        expected = list(self.references)
        rows = state['rows']
        if list(rows)!=[str(i) for i in range(len(expected))]:
            raise ValueError(error)
        version = state['schemaVersion']
        if version not in (1,2) or (version==1 and len({key[:2] for key in expected})!=len(expected)):
            raise ValueError(error)
        for row,key in zip(rows.values(),expected,strict=True):
            place,number,slot,original = key
            if (row['place'],row['number'])!=(place,number):
                raise ValueError(error)
            if version==2 and (row.get('slot'),row.get('originalSha256'))!=(slot,original):
                raise ValueError(error)
            if basis:=row.get('basis'):
                source=basis['sourceView']
                if (source['place'],source['slot'],basis['originalSha256'])!=(place,slot,original):
                    raise ValueError(error)
            if row.get('comparison') is not None and digest([row['basis'],row['comparison']])!=row.get('comparisonSha256'):
                raise ValueError('The saved appearance comparison failed its integrity check')
        self.state = state
        if version==1:
            self.checkpoint(schemaVersion=2,rows={identifier:{**row,'slot':key[2],'originalSha256':key[3]}
                for (identifier,row),key in zip(rows.items(),expected,strict=True)})

    def arm(self):
        ref_sha = self.cfg['referenceSha256']
        self.ref,self.references = frozen_reference(self.reference_path,ref_sha)
        with connect(5000) as db:
            source_imports.check_lane(db)
            identity = database_identity(db)
            if self.state_path.exists():
                self.restore(load(self.state_path),identity,ref_sha)
                return
            armed_at = db.execute('SELECT clock_timestamp() AS now').fetchone()['now'].isoformat()
            registration = registered_website(db,self.ref)
        self.state = {}
        rows = {str(i):{'place':place,'number':number,'slot':slot,'originalSha256':original,
                        'status':'waiting','reason':'waiting_for_intake'}
                for i,(place,number,slot,original) in enumerate(self.references)}
        self.checkpoint(schemaVersion=2,scope=SCOPE,comparisonPolicy=COMPARISON_POLICY,attemptId=str(uuid4()),configurationSha256=digest(self.cfg),
                        referenceSha256=ref_sha,database=identity,armedAt=armed_at,deadlineUnix=time.time()+self.timeout,
                        registrationUrl=self.ref['registrationUrl'],section=self.ref['section'],
                        editionSha256=self.ref['editionSha256'],stage='waiting_for_intake',rows=rows)
        if registration:
            if not self.allow_existing or not registration['original_blob']:
                raise ValueError('Arm before registration, or explicitly select an already sealed matching edition')
            edition = bind_edition(registration,self.ref,armed_at,True,None)
            self.checkpoint(edition=edition,stage='waiting_for_appearances')

    def observe(self):
        with connect(5000) as db:
            self.guard(db)
            edition = bind_edition(registered_website(db,self.ref),self.ref,self.state['armedAt'],
                                   self.allow_existing,self.state.get('edition'))
            if not edition:
                return None,{}
            report = source_appearances.report(db,edition['source'],edition['version'],section=self.ref['section'],
                                              limit=MAX_SECTION_ROWS)
            if report['totalEntries']>MAX_SECTION_ROWS:
                raise ValueError('The selected source section exceeds the verifier row limit')
            by_key = defaultdict(list)
            for row in report['entries']:
                by_key[row['place'],row['number']].append(row)
            observed = {}
            for key,ref in self.references.items():
                matching = by_key.get(key[:2],())
                if len(matching)!=1:
                    observed[key] = 'source_row_identity_ambiguous' if matching else 'waiting_for_source_row'
                    continue
                row, = matching
                try:
                    view = source_view(row,ref)
                    observed[key] = (row,view,producer_evidence(db,edition,row,view))
                except (ObservationPending,EvidenceConflict) as error:
                    observed[key] = error
        return edition,observed

    def owner(self, source):
        data = json.loads(read_peer(*self.peer_request('owner','/v1/climbing/sources/'+source+'/assembly-snapshot'),MAX_BYTES))
        if data['sourceId']!=source:
            raise ValueError('The receiver returned a different source')
        return data

    def public_cards(self, edition, observations):
        requests = [(key,public_target(observed)) for key,observed in observations.items() if isinstance(observed,tuple)]
        source,version = edition['source'],edition['version']
        if not (canonical_uuid(source) and canonical_uuid(version)):
            raise ValueError('Malformed source identity for public appearance query')
        binding = dict(schemaVersion=1,sourceId=source,sourceDocumentId=version,sourceSha256=self.ref['editionSha256'])
        path = f'/v1/climbing/sources/{source}/public-appearance-cuts'
        results = {}
        for start in range(0,len(requests),PUBLIC_CARD_BATCH_SIZE):
            batch = requests[start:start+PUBLIC_CARD_BATCH_SIZE]
            query = {key:value for key,value in binding.items() if key!='sourceId'}
            query['targets'] = [target for _,target in batch]
            body = json.dumps(query,separators=(',',':')).encode()
            reply = json.loads(read_peer(*self.peer_request('publicOwner',path),PUBLIC_CARD_MAX_RESPONSE,body=body))
            if not isinstance(reply,dict) or any(reply.get(key)!=value for key,value in binding.items()):
                raise ValueError('The public appearance peer returned a different source edition')
            rows = reply.get('targets')
            if not isinstance(rows,list) or len(rows)!=len(batch):
                raise ValueError('The public appearance peer returned an incomplete cut batch')
            for (key,target),row in zip(batch,rows,strict=True):
                if not isinstance(row,dict) or row.get('target')!=target:
                    raise ValueError('The public appearance peer returned a different delivery or photo target')
                status = row.get('status')
                if status=='ready':
                    cut = row.get('cut') or {}
                    public_cut_identity(cut)
                    if (type(cut.get('byteSize')) is not int or
                            not 0<cut['byteSize']<=MAX_BYTES or not isinstance(cut.get('route'),dict)):
                        raise ValueError('The public appearance peer returned a malformed ready cut')
                elif status=='public_card_ambiguous':
                    cuts,count = row.get('cuts'),row.get('count')
                    if (type(count) is not int or count<2 or not isinstance(cuts,list) or len(cuts)!=min(count,8) or
                            len({public_cut_identity(cut) for cut in cuts})!=len(cuts)):
                        raise ValueError('The public appearance peer returned malformed conflicting cuts')
                elif status not in PUBLIC_CARD_WAIT:
                    raise ValueError('The public appearance peer returned an unknown cut status')
                results[key] = row
        return results

    def peer_request(self, name, path):
        origin,token,ca = self.peers[name]
        return origin,path,token,ca

    @lru_cache(maxsize=3)
    def media_body(self, name, path, sha, size):
        body = read_peer(*self.peer_request(name,path),MAX_BYTES)
        if len(body)!=size or sha256(body).hexdigest()!=sha:
            raise ValueError('Authenticated media bytes do not match the owner record')
        return body

    def raw(self, name, item):
        sha,size = item['sha256'],item['byteSize']
        if (not valid_sha(sha) or not canonical_uuid(item['assetId']) or type(size) is not int or
                not 0<size<=MAX_BYTES):
            raise ValueError('The owner media record exceeds its bound or is malformed')
        if name=='catalog':
            path = f"/v1/rockdev-projections/source-maps/{item['assetId']}/{sha}"
        else:
            if not canonical_uuid(item['versionId']):
                raise ValueError('The current published media has an invalid revision')
            path = f"/v1/providers/rockdb-explorer/media/climbing/{item['assetId']}/{item['versionId']}/{sha}"
        return self.media_body(name,path,sha,size)

    def tape(self, cut, deadline):
        scratch = self.root/'.native-row.jsonl'
        staging = self.root/'.native-row.tmp'
        scratch.unlink(missing_ok=True)
        staging.unlink(missing_ok=True)
        try:
            fetch_native_evidence(*self.peers['rockdev'],[cut],scratch,deadline,staging=staging)
            raw, = scratch.read_bytes().splitlines()
            tape, = validate_rows({'schemaVersion':1,'recordings':[json.loads(raw)]},[cut])
            return tape
        finally:
            scratch.unlink(missing_ok=True)
            staging.unlink(missing_ok=True)

    def attach(self, audited, basis, snapshot, observed):
        if not (audited.get('passed') and audited.get('sourceMarkings',{}).get('passed')):
            raise ValueError('The current appearance lacks passing frozen source marking checks')
        source = snapshot['sourceId']
        row,view,producer = observed
        def recheck(source_id):
            current = self.owner(source_id)
            try:
                public = self.public_cards(self.state['edition'],{0:observed})[0]
                new,*_ = receiver_cut(owner_index(current),row,view,producer,public)
            except AmbiguousPublication:
                # Preserve the exact conflicting placements even when they first appear during attachment.
                raise
            except (ObservationPending,EvidenceConflict) as error:
                raise PublicationChanged(str(error)) from error
            if new!=basis:
                raise PublicationChanged('Receiver head, background or numbered publication changed after comparison')
            return current

        if self.state['edition']['source']!=source:
            raise PublicationChanged('The selected edition identifies a different receiver source')
        def check_guard(db):
            self.guard(db)
            try:
                current = producer_evidence(db,self.state['edition'],row,view)
            except (ObservationPending,EvidenceConflict) as error:
                raise PublicationChanged(str(error)) from error
            if current!=producer:
                raise PublicationChanged('Source photo, preparation or exact acknowledgement changed after comparison')

        record_views(self.state['edition']['version'],self.cfg['referenceSha256'],[audited],snapshot,
                     read_current=recheck,guard=check_guard)

    def comparison_recorded(self, view, audited):
        publication = audited['publication']
        expected = {k:audited[k] for k in ('climbId','preparation','originalSha256','payloadSha256')}
        expected.update(reference=self.cfg['referenceSha256'],publishedSha256=publication['sha256'],
                        publishedRevisionId=publication['revisionId'],
                        recordingSha256=audited['nativeRecording']['recordingSha256'],
                        sourceFrameSha256=digest(audited['sourceFrame']),publicCardSha256=audited['publicCardSha256'])
        return view.get('publicationCheck')==expected

    def check_row(self, key, reference, observed, snapshot, index, public, deadline):
        if isinstance(observed,(str,ObservationPending,EvidenceConflict)):
            status = 'evidence_conflict' if isinstance(observed,EvidenceConflict) else 'waiting'
            self.save_row(key,status=status,reason=str(observed),conflict=None)
            return
        row,view,producer = observed
        try:
            selected = receiver_cut(index,row,view,producer,public)
        except ObservationPending as error:
            self.save_row(key,status='waiting',reason=str(error),conflict=None)
            return
        except EvidenceConflict as error:
            self.save_row(key,status='evidence_conflict',reason=str(error),conflict=getattr(error,'details',None))
            return
        basis = selected[0]
        saved = self.state['rows'][key]
        same = saved.get('basis')==basis
        prior = saved.get('comparison') or {}
        if (same and prior.get('passed') and prior.get('sourceMarkings',{}).get('passed') and
                self.comparison_recorded(view,prior)):
            self.save_row(key,status='attached',reason=None,retries=0,retryAfterUnix=0,conflict=None)
            return
        if same and saved['status'] in ('comparison_failed','evidence_conflict') and not saved.get('conflict'):
            return
        if time.time()>=self.state['deadlineUnix']:
            self.save_row(key,status='waiting',reason='current_cut_has_no_completed_comparison')
            return
        if not same:
            audit_count = saved.get('comparisons',0)
            if audit_count>=MAX_COMPARISONS:
                self.save_row(key,status='comparison_failed',reason='current_cut_change_limit_reached',
                              comparison=None,basis=basis)
                return
            self.save_row(key,status='comparing',basis=basis,comparisons=audit_count+1,retries=0,
                          retryAfterUnix=0,comparison=None,reason=None,conflict=None)
            saved = self.state['rows'][key]
        if saved.get('retryAfterUnix',0)>time.time():
            return
        try:
            audited = saved.get('comparison')
            if not audited:
                prove_projection(reference,producer)
                tape = self.tape(basis['cut'],deadline)
                args = SimpleNamespace(rockdev=self.peers['rockdev'][0],rockdev_token=self.peers['rockdev'][1])
                audited = compare_appearance(reference,selected,producer,self.raw,tape,args)
                fingerprint = digest([basis,audited])
                if not audited['passed']:
                    self.save_row(key,status='comparison_failed',reason=audited['issue'],comparison=audited,
                                  comparisonSha256=fingerprint)
                    return
                self.save_row(key,status='record_pending',comparison=audited,comparisonSha256=fingerprint,reason=None)
            self.attach(audited,basis,snapshot,observed)
            self.save_row(key,status='attached',reason=None,retries=0,retryAfterUnix=0,conflict=None)
            return True
        except EvidenceConflict as error:
            self.save_row(key,status='evidence_conflict',reason=str(error),comparison=None,conflict=getattr(error,'details',None))
        except PublicationChanged as error:
            self.save_row(key,status='waiting',reason=str(error),comparison=None)
        except (PeerRefused,NativeEvidenceRefused) as error:
            if error.status in (401,403):
                raise
            if error.status==404:
                self.retry_row(key,f'publication_evidence_unavailable_http_{error.status}')
            else:
                self.save_row(key,status='comparison_failed',reason=str(error),comparison=None)
        except PeerUnavailable as error:
            self.retry_row(key,str(error))
        except NativeEvidenceUnavailable:
            self.retry_row(key,'temporary_evidence_peer_failure')
        except (ValueError,AssertionError,KeyError,TypeError,struct.error,UnidentifiedImageError) as error:
            self.save_row(key,status='comparison_failed',reason=str(error) or 'malformed_appearance_evidence',comparison=None)

    def retry_row(self, key, reason):
        count = self.state['rows'][key].get('retries',0)+1
        status = 'comparison_failed' if count>=MAX_TEMPORARY_RETRIES else 'waiting'
        self.save_row(key,status=status,retries=count,reason=reason,
                      retryAfterUnix=time.time()+min(120,self.interval*2**count))

    def step(self, deadline):
        edition,observed = self.observe()
        if not edition:
            return False
        self.checkpoint(edition=edition,stage='waiting_for_appearances')
        if any(isinstance(item,tuple) for item in observed.values()):
            snapshot = self.owner(edition['source'])
            index = owner_index(snapshot)
            cards = self.public_cards(edition,observed)
        else:
            snapshot = index = None
            cards = {}
        attached = [self.check_row(str(i),ref,observed[key],snapshot,index,cards.get(key),deadline)
                    for i,(key,ref) in enumerate(self.references.items())]
        if not any(attached) and all(row['status']=='attached' for row in self.state['rows'].values()):
            self.checkpoint(stage='appearances_compared')
            return True
        return False

    def run(self, deadline):
        replay = self.state['stage']=='appearances_compared'
        while time.monotonic()<deadline:
            remaining = deadline-time.monotonic()
            retry_delay = self.state.get('nextPeerRetryUnix',0)-time.time()
            if retry_delay>0:
                time.sleep(min(retry_delay,remaining))
                continue
            try:
                if self.step(deadline):
                    return 0
                rows = list(self.state['rows'].values())
                terminal = ('attached','evidence_conflict','comparison_failed')
                if all(row['status'] in terminal for row in rows):
                    failed = [f"{row['place']} {row['number']} (slot {row['slot']}): {row['reason']}"
                              for row in rows if row['status']!='attached']
                    if failed:
                        raise EvidenceConflict(f'{len(failed)} selected appearances failed: '+'; '.join(failed[:5]))
                if replay and time.time()>=self.state['deadlineUnix']:
                    raise DeadlineExceeded('The previously compared appearances no longer describe current published cuts')
                self.checkpoint(peerRetries=0,nextPeerRetryUnix=0)
            except (PeerUnavailable,psycopg.OperationalError) as error:
                if isinstance(error,DB_CREDENTIAL_ERRORS):
                    raise ValueError('The qualification database credential was refused') from error
                count = self.state.get('peerRetries',0)+1
                self.checkpoint(peerRetries=count,nextPeerRetryUnix=time.time()+min(120,self.interval*2**count))
                if count>=MAX_TEMPORARY_RETRIES:
                    reason = str(error) if isinstance(error,PeerUnavailable) else 'qualification database unavailable'
                    raise ValueError('The verifier exhausted its temporary-failure retries for '+reason) from error
            delay = max(self.interval,self.state.get('nextPeerRetryUnix',0)-time.time())
            time.sleep(max(0,min(delay,deadline-time.monotonic())))
        raise DeadlineExceeded('The verifier deadline expired with unresolved appearances')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,required=True)
    options = parser.parse_args(argv)
    previous_umask = os.umask(0o077)
    previous_alarm = signal.signal(signal.SIGALRM,expired)
    try:
        signal.setitimer(signal.ITIMER_REAL,60)
        verifier = Verifier(options.config)
        verifier.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        if verifier.root.is_symlink() or verifier.root.stat().st_mode & 0o077:
            raise ValueError('The verifier requires a private state directory')
        with (verifier.root/'.lock').open('a') as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                return 75
            try:
                verifier.arm()
                state = verifier.state
                if state['stage']=='failed':
                    return 2
                remaining = state['deadlineUnix']-time.time()
                if state['stage']=='appearances_compared':
                    remaining = max(60,remaining)
                if remaining<=0:
                    raise DeadlineExceeded('The verifier deadline expired while stopped')
                signal.setitimer(signal.ITIMER_REAL,remaining)
                return verifier.run(time.monotonic()+remaining)
            except (DeadlineExceeded,PeerRefused,NativeEvidenceRefused,ValueError,RuntimeError,KeyError,TypeError,OSError) as error:
                signal.setitimer(signal.ITIMER_REAL,0)
                if verifier.state is not None:
                    verifier.checkpoint(stage='failed',failure={'type':type(error).__name__,'reason':str(error)})
                raise
    except (DeadlineExceeded,PeerRefused,NativeEvidenceRefused,ValueError,RuntimeError,KeyError,TypeError,OSError) as error:
        print(f'Independent website appearance verification failed: {error}',file=sys.stderr)
        return 2
    except psycopg.OperationalError as error:
        print('The qualification database credential was refused' if isinstance(error,DB_CREDENTIAL_ERRORS)
              else 'The qualification database is temporarily unavailable',file=sys.stderr)
        return 2 if isinstance(error,DB_CREDENTIAL_ERRORS) else 1
    except psycopg.errors.UndefinedTable:
        print('The qualification worker has not prepared the source registry',file=sys.stderr)
        return 1
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
        signal.signal(signal.SIGALRM,previous_alarm)
        os.umask(previous_umask)


if __name__=='__main__':
    raise SystemExit(main())
