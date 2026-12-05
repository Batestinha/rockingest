"""Edition-scoped read API for a separately operated guide observer."""
from contextlib import contextmanager
from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import time
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from . import blobs, source_appearances, source_imports
from .db import canonical, connect, digest
from .guide_observer_evidence import MAX_SPECS, evidence_bytes, evidence_specs, sha

PREFIX = '/guide-observer/v1'
TOKEN_HEADER = 'x-guide-observer-token'
CAPABILITY_HEADER = 'x-guide-evidence-capability'
GRANT_FILE = 'ENGINE_GUIDE_OBSERVER_GRANT_FILE'
MAX_GRANTS = 64
MAX_DISCOVERED = 512
MAX_INVENTORY = 12 * 1024**2
MAX_ENTRIES = 600
MAX_ITEMS = 1200
MAX_PAGE_BYTES = 512 * 1024
MAX_ITEM_BYTES = 96 * 1024
MAX_CAPABILITY = 7000
WEBSITE_CAPABILITY_WINDOW = 4 * 60 * 60
READER_JOB_STAGE = 'numbered_pdf'
READER_LAYOUT_REASONS = frozenset(('unsupported_numbered_pdf_layout','unrecognized_pdf_route_panel',
                                   'lettered_table_rows_unverified'))
READER_JOB_SCOPE = 'edition-numbered-pdf'
MAX_READER_PAGES = 4
PRINTED_GRADE_DISCREPANCY = 'printed_panel_grade_discrepancy'
router = APIRouter(prefix=PREFIX)


def scoped_path(path):
    return path == PREFIX or path.startswith(PREFIX + '/')


def grants():
    path = os.environ.get(GRANT_FILE)
    if not path or not source_imports.enabled():
        raise ValueError('observer_disabled')
    with Path(path).open('rb') as stream:
        raw = stream.read(32 * 1024 + 1)
    if len(raw) > 32 * 1024:
        raise ValueError('observer_configuration_limit')
    result = json.loads(raw)
    if not isinstance(result, dict) or set(result)-{'token','evidenceSigningKey','editions','sources','originals','intakeActors'}:
        raise ValueError('observer_configuration_invalid')
    token = result.get('token')
    signing = result.get('evidenceSigningKey')
    allowed,sources,originals,actors = groups = [result.get(key,[]) for key in ('editions','sources','originals','intakeActors')]
    if (not isinstance(token, str) or not re.fullmatch(r'[!-~]{32,256}', token) or not sha(signing) or signing==token or
            not all(isinstance(group,list) for group in groups) or
            not 1 <= sum(map(len,groups)) <= MAX_GRANTS or not all(map(sha,originals))):
        raise ValueError('observer_configuration_invalid')
    pairs = set()
    for entry in allowed:
        if not isinstance(entry, dict) or set(entry) != {'sourceId','editionId'}:
            raise ValueError('observer_configuration_invalid')
        pair = tuple(str(UUID(entry[key])) for key in ('sourceId','editionId'))
        if pair in pairs:
            raise ValueError('observer_configuration_duplicate')
        pairs.add(pair)
    return token.encode('ascii'), {'signingKey':bytes.fromhex(signing),'editions':tuple(sorted(pairs)),
                                  'sources':tuple(sorted({str(UUID(value)) for value in sources})),
                                  'intakeActors':tuple(sorted({str(UUID(value)) for value in actors})),
                                  'originals':tuple(sorted(set(originals)))}


async def boundary(request, call_next):
    if request.method != 'GET':
        return JSONResponse({'error':'guide_observer_read_only'}, 403)
    try:
        token, allowed = grants()
    except (OSError, ValueError, TypeError, AttributeError):
        return JSONResponse({'error':'guide_observer_unavailable'}, 503)
    supplied = request.headers.get(TOKEN_HEADER, '').encode()
    if not hmac.compare_digest(token, supplied):
        return JSONResponse({'error':'guide_observer_credential_required'}, 403)
    request.state.guide_observer_grant = allowed
    response = await call_next(request)
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@contextmanager
def reading():
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        if db.execute("SELECT current_setting('rockingest.qualification',true) AS lane").fetchone()['lane'] != 'foreground':
            raise HTTPException(503, 'guide_observer_unavailable')
        yield db


def identity(source, edition):
    return {'sourceId':str(source),'editionId':str(edition)}


EDITION_COLUMNS = """SELECT v.id,v.source_id,v.current,v.sha256,v.original_blob,v.capture_closed,v.media_type,
    s.retired_at,s.actor_id,s.parent_id, EXISTS(SELECT 1 FROM source_import_sections i
      JOIN units u ON u.id=i.inventory_id AND u.version_id=i.version_id AND u.kind='source_entry_inventory'
      WHERE i.version_id=v.id AND u.input->>'section'=i.section) AS inventoried,
    (v.media_type='application/pdf' AND EXISTS(SELECT 1 FROM source_copy_receipts c WHERE c.version_id=v.id
      AND c.receipt->>'sourceDocumentId'=v.id::text AND c.receipt->>'sha256'=v.sha256
      AND c.receipt->>'receiptSha256' ~ '^[0-9a-f]{64}$')) AS archived_pdf
    FROM versions v JOIN sources s ON s.id=v.source_id """


def edition_row(db, source, edition):
    return db.execute(EDITION_COLUMNS+"WHERE v.source_id=%s AND v.id=%s",
        (source,edition)).fetchone()


def edition_state(row):
    if row is None:
        return 'edition_missing'
    if row['retired_at'] or not row['current']:
        return 'edition_superseded'
    if not sha(row['sha256']) or row['sha256'] != row['original_blob']:
        return 'edition_not_sealed'
    if not row['capture_closed']:
        if not (row['inventoried'] or row.get('archived_pdf')):
            return 'edition_not_sealed'
        return 'partial' if blobs.path(row['original_blob']).is_file() else 'edition_original_not_retained'
    return 'ready' if row['inventoried'] else 'awaiting_inventory'


def current(db, request, source, edition):
    grant = request.state.guide_observer_grant
    row = edition_row(db,source,edition)
    actor = row and row['parent_id'] is None and str(row['actor_id']) in grant['intakeActors']
    if ((str(source),str(edition)) not in grant['editions'] and str(source) not in grant['sources'] and
            not (row and row['sha256']==row['original_blob'] and row['sha256'] in grant['originals']) and not actor):
        raise HTTPException(404, 'guide_observer_edition_unknown')
    status = edition_state(row)
    if status not in ('ready','partial','awaiting_inventory'):
        raise HTTPException(404 if row is None else 409, status)
    return row


def window(items, offset, limit):
    return {'items':items[offset:offset+limit], 'total':len(items),
            'nextOffset':offset+limit if offset+limit<len(items) else None}


@router.get('/editions')
def editions(request: Request, offset: int = Query(0, ge=0, le=MAX_GRANTS+MAX_DISCOVERED), limit: int = Query(16, ge=1, le=32),
             snapshot: str | None = Query(None,pattern='^[a-f0-9]{64}$')):
    grant = request.state.guide_observer_grant
    rows = []
    with reading() as db:
        discovered = db.execute(EDITION_COLUMNS+"""WHERE v.current AND s.retired_at IS NULL AND
            (v.source_id=ANY(%s::uuid[]) OR (v.sha256=ANY(%s::text[]) AND v.sha256=v.original_blob) OR
             (s.parent_id IS NULL AND s.actor_id=ANY(%s::uuid[]))) ORDER BY v.source_id,v.id LIMIT %s""",
            (list(grant['sources']),list(grant['originals']),list(grant['intakeActors']),MAX_DISCOVERED+1)).fetchall()
        if len(discovered)>MAX_DISCOVERED:
            raise HTTPException(422,'guide_observer_edition_limit')
        allowed = {(str(row['source_id']),str(row['id'])):row for row in discovered}
        for pair in grant['editions']:
            if pair not in allowed:
                allowed[pair] = edition_row(db,*pair)
        for (source,edition),row in sorted(allowed.items()):
            rows.append({**identity(source,edition),'state':edition_state(row),
                         'originalSha256':row['sha256'] if row else None,'mediaType':row['media_type'] if row else None,
                         'captureClosed':row['capture_closed'] if row else None})
    basis = digest(rows)
    if (offset and snapshot is None) or snapshot is not None and snapshot != basis:
        raise HTTPException(409,'guide_observer_catalog_changed')
    return {**window(rows,offset,limit),'snapshot':basis}


@router.get('/editions/{source}/{edition}/sections')
def sections(request: Request, source: UUID, edition: UUID, offset: int = Query(0, ge=0, le=4096),
             limit: int = Query(16, ge=1, le=32), snapshot: str | None = Query(None,pattern='^[a-f0-9]{64}$'),
             includeReaderStatus: bool = False):
    with reading() as db:
        row = current(db,request,source,edition)
        found = db.execute("""SELECT i.section,i.inventory_id,i.updated_at FROM source_import_sections i
            JOIN units u ON u.id=i.inventory_id AND u.version_id=i.version_id AND u.kind='source_entry_inventory'
            WHERE i.version_id=%s AND u.input->>'section'=i.section ORDER BY i.section LIMIT 513""",(edition,)).fetchall()
        from . import website_inventory_continuity as continuity
        histories=continuity.summaries(db,edition,[r['section'] for r in found]) if row['media_type']=='application/zip' else {}
        status = reader_status(db,row) if includeReaderStatus and not offset and row['media_type']=='application/pdf' else None
    if len(found)>512:
        raise HTTPException(422,'guide_observer_section_limit')
    summaries = [{'section':r['section'],'inventoryId':str(r['inventory_id']),
                  'updatedAt':r['updated_at'].isoformat(),
                  **({'inventoryContinuity':histories[r['section']]} if histories.get(r['section']) else {})} for r in found]
    basis = digest(summaries)
    if (offset and snapshot is None) or snapshot is not None and snapshot != basis:
        raise HTTPException(409,'guide_observer_catalog_changed')
    result = {**identity(source,edition),'originalSha256':row['sha256'],
            'captureClosed':row['capture_closed'],
            **window(summaries,offset,limit),'snapshot':basis}
    if status:
        if status['state']=='held':
            status['item'] = signed_item(request,row,READER_JOB_SCOPE,status['snapshot'],status['item'])
        result['readerStatus'] = status
    return result


def reader_status(db, row):
    """Project a source reading that can fail before it has a section or rows."""
    item_key = digest([READER_JOB_SCOPE,str(row['source_id']),str(row['id']),row['sha256']])
    core = {'stage':READER_JOB_STAGE,'scope':'edition','itemKey':item_key}
    if not row.get('archived_pdf') or not blobs.path(row['original_blob']).is_file():
        return {**core,'state':'unavailable','reason':'reader_original_not_retained'}
    jobs = db.execute("""SELECT id,state,basis,input->>'reader' AS reader,
          outcome->>'reason' AS reason,outcome->'errors'->>'phase' AS phase,
          outcome->'artifacts'->>'source-reading.json' AS reading
        FROM source_import_runs WHERE version_id=%s AND input->>'step'=%s
          AND input->>'sha256'=%s AND state<>'superseded' ORDER BY id LIMIT 2""",
        (row['id'],READER_JOB_STAGE,row['sha256'])).fetchall()
    if len(jobs)!=1 or not sha(jobs[0]['basis']) or not sha(jobs[0]['reader']):
        return {**core,'state':'unavailable',
                'reason':'reader_job_not_started' if not jobs else 'reader_job_identity_unverified'}
    job, = jobs
    core.update(jobId=str(job['id']),readerBasis=job['basis'])
    if job['state'] not in ('blocked','completed'):
        return {**core,'state':'in_progress','jobState':job['state']}
    held = job['state']=='blocked' and job['reason'] in READER_LAYOUT_REASONS and job['phase']=='read original'
    found = db.execute("""SELECT s.inventory_id,u.input->'entries'->0 IS NOT NULL AS has_entries,
          coalesce(u.input->'unresolved' @> jsonb_build_array(jsonb_build_object('code',%s::text)),false) AS represented
        FROM source_import_sections s
        JOIN units u ON u.id=s.inventory_id AND u.version_id=s.version_id AND u.kind='source_entry_inventory'
        WHERE s.version_id=%s AND s.section='numbered PDF' AND u.input->>'section'=s.section
          AND u.input->>'basis'=%s""",(job['reason'],row['id'],digest([row['sha256'],job['reader']]))).fetchone()
    if held and not (found and found['represented']):
        return reader_layout_hold(db,row,core,job)
    # A formerly held reader has progressed only if its own current inventory
    # contains at least one source entry. Terminal downstream failures alone
    # cannot prove progress. A matching section hold remains unresolved there.
    if not found or not (held or (found['has_entries'] and sha(job['reading']) and job['reason'] not in READER_LAYOUT_REASONS)):
        return {**core,'state':'unavailable','reason':'reader_progress_unproven'}
    proof = {**core,'state':'represented_in_inventory' if held else 'layout_read','inventoryId':str(found['inventory_id'])}
    return {**proof,'snapshot':digest(proof)}


def reader_layout_hold(db, row, core, job):
    # Capture units are the bounded native page projections already retained by
    # the ordinary PDF reader. A blank text layer remains an observable fact.
    pages = db.execute("""WITH chosen AS (
           SELECT p.id,row_number() OVER (ORDER BY p.number,p.id)-1 AS i,count(*) OVER () AS total
           FROM (SELECT id,number,unit_id,version_id FROM pages WHERE version_id=%s AND number>0
                 ORDER BY number,id LIMIT 201) p
           JOIN units u ON u.id=p.unit_id AND u.version_id=p.version_id AND u.kind='foreground_capture'
        )
        SELECT p.id,p.number,p.sha256,p.blob,p.image_blob,c.total,
           u.receipt->>'imageSha256' AS image_sha,u.receipt->>'textSha256' AS captured_sha,
           p.text !~ '[^[:space:]]' AS empty_text
        FROM chosen c JOIN pages p USING(id) JOIN units u ON u.id=p.unit_id
        WHERE c.i IN (0,(c.total-1)/3,(c.total-1)*2/3,c.total-1)
        ORDER BY p.number,p.id LIMIT %s""",(row['id'],MAX_READER_PAGES)).fetchall()
    declared, specs = [], []
    for page in pages:
        loc = {'page':page['number'],'pageId':str(page['id'])}
        text = page['sha256']
        text_bound = sha(text) and text==page['blob']==page['captured_sha']
        text_retained = text_bound and blobs.path(text).is_file()
        image = page['image_blob']
        image_retained = sha(image) and image==page['image_sha'] and blobs.path(image).is_file()
        text_state = 'unbound' if not text_bound else 'missing' if not text_retained else 'empty' if page['empty_text'] else 'retained'
        declared.append({**loc,'textLayer':text_state,'image':'retained' if image_retained else 'unavailable'})
        common = {**loc,'appearanceKey':None,'expectedTextSha256':text if text_bound else None,'quote':None,'region':None}
        if text_state=='retained':
            specs.append({**common,'kind':'page-text','sourceSha256':text})
        if image_retained:
            specs.append({**common,'kind':'page-image','sourceSha256':image,
                          'representation':{'frame':'full-original-page'}})
    key = core['itemKey']
    hold = {'key':digest([key,'layout']),'kind':'readerJob','code':job['reason'],
            'locator':{'scope':'edition','stage':READER_JOB_STAGE},
            'detail':{'phase':job['phase'],'pages':declared,'additionalPages':bool(pages and pages[0]['total']>len(pages)),
                      'evidenceState':'available' if specs else 'captured_page_evidence_unavailable'}}
    if sha(job['reading']):
        hold['detail']['sourceReadingSha256'] = job['reading']
    item = {'key':key,'kind':'readerJob','holds':[hold],
            'evidence':[{'id':digest([key,spec]),**spec} for spec in specs]}
    semantic = {**core,'state':'held','item':item}
    return {**semantic,'snapshot':digest(semantic)}


def bound_inventory(db, edition, inventory):
    bound = db.execute("""SELECT s.section,s.updated_at,octet_length(u.input::text) AS bytes,
          u.input->>'basis' AS basis,u.input->'stage' AS stage,
          u.input->'captureScope'->>'complete'='true' AS website_scope_ready,
          jsonb_array_length(u.input->'entries') AS count,
          ARRAY(SELECT DISTINCT appearance->>'originalSha256' FROM jsonb_array_elements(u.input->'entries') AS entry
             CROSS JOIN LATERAL jsonb_array_elements(entry->'appearances') AS appearance
             WHERE appearance ? 'originalSha256' ORDER BY appearance->>'originalSha256' LIMIT 257) AS originals
        FROM source_import_sections s JOIN units u ON u.id=s.inventory_id AND u.version_id=s.version_id
        WHERE s.version_id=%s AND s.inventory_id=%s AND u.kind='source_entry_inventory' AND u.input->>'section'=s.section""",
        (edition,inventory)).fetchone()
    if bound is None:
        prior = db.execute("SELECT 1 FROM units WHERE id=%s AND version_id=%s AND kind='source_entry_inventory'",
                           (inventory,edition)).fetchone()
        raise HTTPException(409 if prior else 404, 'inventory_superseded' if prior else 'guide_observer_inventory_unknown')
    if bound['bytes'] > MAX_INVENTORY or bound['count'] > MAX_ENTRIES:
        raise HTTPException(422, 'guide_observer_inventory_limit')
    return bound


def current_inventory(db,edition,inventory):
    row = db.execute("""SELECT 1 FROM source_import_sections i JOIN units u
        ON u.id=i.inventory_id AND u.version_id=i.version_id AND u.kind='source_entry_inventory'
        WHERE i.version_id=%s AND i.inventory_id=%s AND u.input->>'section'=i.section""",
                     (edition,inventory)).fetchone()
    if row is None:
        raise HTTPException(409,'inventory_superseded')


def encode(part):
    return urlsafe_b64encode(part).rstrip(b'=').decode('ascii')


def sign(request,value):
    data = canonical(value)
    key = request.state.guide_observer_grant['signingKey']
    return encode(data)+'.'+hmac.digest(key,data,'sha256').hex()


def open_capability(request):
    token = request.headers.get(CAPABILITY_HEADER,'')
    if not token or len(token)>MAX_CAPABILITY:
        raise HTTPException(403,'guide_observer_evidence_capability_required')
    try:
        body,mac = token.split('.')
        data = urlsafe_b64decode(body+'='*(-len(body)%4))
        key = request.state.guide_observer_grant['signingKey']
        if not sha(mac) or not hmac.compare_digest(hmac.digest(key,data,'sha256').hex(),mac):
            raise ValueError('bad signature')
        value = json.loads(data)
        if not isinstance(value,dict):
            raise ValueError('invalid capability')
        expires = value.get('expiresAt')
        if expires is not None and (type(expires) is not int or expires<=time.time()):
            raise HTTPException(403,'guide_observer_evidence_capability_expired')
        return value
    except (ValueError,TypeError,Base64Error):
        raise HTTPException(403,'guide_observer_evidence_capability_invalid') from None


def evidence_scope(row,inventory,item,evidence_ref,snapshot):
    return [str(row['source_id']),str(row['id']),row['sha256'],str(inventory),item,evidence_ref,snapshot]


def signed_item(request,row,inventory,snapshot,item,*,expires=None):
    output = dict(item)
    refs = []
    for spec in item['evidence']:
        bound = evidence_scope(row,inventory,item['key'],spec['id'],snapshot)
        value = {'scope':bound,'evidence':spec,'climbId':item.get('climbId'),'ownerReceipt':item.get('ownerReceipt')}
        if expires is not None:
            value['expiresAt'] = expires
        capability = sign(request,value)
        if len(capability)>MAX_CAPABILITY:
            raise HTTPException(422,'guide_observer_evidence_locator_limit')
        refs.append({**spec,'capability':capability})
    output['evidence'] = refs
    return output


def verify_receipt(db,edition,value):
    if not value['climbId']:
        return
    ack = db.execute("""SELECT payload_sha256,revision FROM climb_outbox WHERE version_id=%s AND climb_id=%s
      AND state='delivered' AND receipt->>'payloadSha256'=payload_sha256 ORDER BY revision DESC LIMIT 1""",
      (edition,value['climbId'])).fetchone()
    owner = {'payloadSha256':ack['payload_sha256'],'revision':ack['revision']} if ack else None
    if owner!=value['ownerReceipt']:
        raise HTTPException(409,'guide_observer_owner_receipt_changed')


def locator(value):
    """Retain the source location independently of reader-run and approval identities."""
    value = value if isinstance(value,dict) else {}
    return {key:value[key] for key in (
        'pageId','page','pageNumber','panel','panelId','slot','number','sourceUrl','sourceSha256','domPath','stateRow',
        'block','row','rowRegion','region','sourcePixelBox','panelBox','legendBox','box','point','label',
    ) if key in value and isinstance(value[key],(str,int,list,dict))}


def location(issue):
    selected = issue.get('source') or issue.get('citation') or issue.get('possibleSourceRow') or {}
    return {**locator(selected),**locator(issue),**locator(issue.get('crop'))}


def limited(value, limit=3500):
    data = canonical(value)
    return value if len(data)<=limit else {'contentOmitted':'guide_observer_detail_limit','sha256':digest(value)}


def hold(code, kind, anchor, issue, *, fallback=None):
    if not isinstance(code,str) or not code:
        return None
    place = location(issue) or fallback or {}
    detail_limit = 8_000 if kind=='sourceHolds' and code==PRINTED_GRADE_DISCREPANCY else 3500
    return {'key':digest([anchor,kind,code,place]),'code':code,'kind':kind,'locator':place,
            'detail':limited(issue,limit=detail_limit)}


def item_source(raw):
    candidate = raw.get('source') or raw.get('citation') or {}
    return limited(candidate)


def add_hold(target, code, kind, anchor, issue, *, fallback=None):
    if found := hold(code,kind,anchor,issue,fallback=fallback):
        target.setdefault(found['key'],found)


def holds_for(issues, bag, kind, anchor, fallback=None):
    for issue in issues or ():
        if isinstance(issue,dict):
            add_hold(bag,issue.get('code'),kind,anchor,issue,fallback=fallback)


def entry_item(row, scope):
    source = row.get('source') or {}
    origin = locator(source)
    printed = [row.get('place'),row.get('number'),source.get('quote') or (None if origin else row.get('name')),origin]
    anchor = [scope,'entry',row.get('sourceRowKey') or printed]
    result = {'kind':'entry','key':digest(anchor),'place':row['place'],'number':row['number'],
              'name':row['name'],'sourceSubjectId':row.get('subjectId'),'climbId':row.get('climbId'),
              'source':item_source(row),'ownerReceipt':row.get('ownerReceipt'),
              'allViewsChecked':bool(row.get('allViewsChecked')),'pendingWork':row.get('pendingWork',[]),
              'missing':row.get('missing',[]),'appearances':[]}
    holds = {}
    fallback = locator(source)
    for check in row.get('pendingWork',[]):
        add_hold(holds,'pending_work:'+check['element'],'pendingWork',anchor,check,fallback=fallback)
    for code in row.get('assemblyErrors',[]):
        if not (isinstance(code,str) and code.startswith('pending_work:') and
                any(code=='pending_work:'+work['element'] for work in row.get('pendingWork',[]))):
            add_hold(holds,code,'assembly',anchor,{},fallback=fallback)
    for field in ('sourceHolds','appearanceHolds','linkedPitchHolds'):
        holds_for(row.get(field),holds,field,anchor,fallback)
    for refusal in row.get('ownerDeliveryRefusals',[]):
        # Stable work identity for the same physical refusing record/chunk:
        # revision/delivery identity is current evidence, not a new hold key.
        if found:=hold(refusal.get('code'),'ownerDelivery',
                       [anchor,refusal.get('recordId'),refusal.get('chunkId')],{},fallback=fallback):
            found['detail']=limited(refusal)
            holds.setdefault(found['key'],found)
    for review in row.get('reviewHolds',[]):
        add_hold(holds,review['code'],'reviewHolds',[anchor,review['engineeringItemId']],review,fallback=fallback)
    for photo in row.get('documentaryPhotos',[]):
        if photo.get('status') in ('held','pending'):
            add_hold(holds,photo.get('statusReason') or photo.get('code'),'documentaryPhoto',anchor,photo,fallback=fallback)
    specs = list(evidence_specs(row))
    for issue in row.get('sourceHolds',()):
        if issue.get('code')!=PRINTED_GRADE_DISCREPANCY:
            continue
        tables = issue['websiteTable']['rows']
        captions = [item['source'] for item in issue['websiteCaptions']]
        for citation in [*tables[:2],*captions[:4]]:
            specs.extend(evidence_specs({'source':citation}))
    for view in row['appearances']:
        panel = view.get('panel') if isinstance(view.get('panel'),dict) else {}
        placement = [view.get('page'),view.get('slot'),view.get('number'),panel.get('panelId')]
        view_anchor = [anchor,'appearance',placement]
        issues = {}
        view_source = locator(view.get('source')) or locator(view)
        holds_for(view.get('issues'),issues,'appearance',view_anchor,view_source)
        # A resolved low-level observation remains a signed hold with the
        # same identity and evidence. Only the ordinary source proof projector
        # supplies this field; all other holds retain normal state.
        proofs={p['issueSha256']:p for p in view.get('resolvedIssueProofs',()) if isinstance(p,dict) and sha(p.get('issueSha256'))}
        if proofs and len(proofs)==len(view.get('issues',())):
            for original in view['issues']:
                h=hold(original.get('code'),'appearance',view_anchor,original,fallback=view_source)
                proof=proofs.get(digest(original))
                if h and proof and h['key'] in issues and original.get('code')=='disconnected_numbered_markers':
                    issues[h['key']]['resolvedBy']=proof

        for field in ('photoHold','pendingPhotoProjectionHold'):
            if isinstance(problem:=view.get(field),dict):
                add_hold(issues,problem.get('code') or problem.get('reason'),field,view_anchor,
                         {'slot':view.get('slot'),'source':view.get('source'),
                          'originalSha256':view.get('originalSha256'),**problem},fallback=view_source)
        if isinstance(photo_status:=view.get('photoPublication'),dict) and photo_status.get('state')=='held' and row.get('ownerReceipt'):
            add_hold(issues,photo_status['code'],'photoPublication',view_anchor,
                     {'slot':view.get('slot'),'originalSha256':view.get('originalSha256'),'source':view.get('source'),**photo_status},fallback=view_source)
        if not issues and view.get('trace') in ('blocked','awaiting_reader'):
            add_hold(issues,'appearance_trace_'+view['trace'],'appearance',view_anchor,{},fallback=view_source)
        if (row.get('ownerReceipt') and view.get('trace')=='verified' and not view.get('publicationCheck')
                and not view.get('absenceChecked')):
            add_hold(issues,'appearance_publication_unverified','publication',view_anchor,{},fallback=view_source)
        view_key = digest(view_anchor)
        specs.extend(evidence_specs(view,appearance=view_key))
        result['appearances'].append({'key':view_key,'page':placement[0],'slot':placement[1],'number':placement[2],
           'panelId':placement[3],'originalSha256':view.get('originalSha256'),'source':item_source(view),
           'trace':view.get('trace'),'visibility':view.get('visibility'),'traceRequirementId':view.get('traceRequirementId'),
           'cleanPhoto':view.get('cleanPhoto'),'publicationCheck':limited(view.get('publicationCheck')),
           'photoPublication':view.get('photoPublication'),'assemblyPhoto':view.get('assemblyPhoto'),
           'absenceChecked':bool(view.get('absenceChecked')),'holds':list(issues.values())})
    result['holds'] = list(holds.values())
    return result,specs


def section_issue(issue, scope, kind, row_anchor=None):
    item = {'kind':kind,'source':item_source(issue)}
    anchor = [scope,kind,issue.get('code'),location(issue),issue.get('number'),issue.get('label'),issue.get('quote'),
              row_anchor]
    item['key'] = digest(anchor)
    item['holds'] = [hold(issue['code'],kind,anchor,issue)]
    return item,list(evidence_specs(issue))


def legend_witness(issue):
    return issue.get('printedLegendRow') or issue.get('printedKeyRow')


def legend_box(issue):
    row = legend_witness(issue)
    if not isinstance(row,dict):
        return None
    bounds = row.get('box')
    return bounds if isinstance(bounds,list) and len(bounds)==4 and all(type(value) in (int,float) for value in bounds) else None


def overlaps(left,right):
    if not left or not right:
        return False
    return max(left[1],right[1])<min(left[3],right[3]) and max(left[0],right[0])<min(left[2],right[2])


def section_issues(issues,scope,kind):
    grouped = {}
    overlaid = {}
    for issue in issues:
        if not isinstance(issue,dict) or not issue.get('code'):
            continue
        # Overlaid key cells use labels (including letters), a namespace, and
        # native distinct row/column bounds, not composite panel number fields.
        # Never collapse a whole unread column with a separately observed row.
        if issue.get('code','').startswith('overlaid_photo_key_') and issue.get('namespace') in ('letter','number'):
            printed=issue.get('printedKeyRow') or {}
            native=printed.get('nativeRowBox') or issue.get('columnBox')
            pixels=issue.get('pixels')
            if (isinstance(native,list) and len(native)==4 and all(type(v) is int for v in native) and
                    isinstance(pixels,list) and len(pixels)==2 and all(type(v) is int and v>0 for v in pixels) and
                    0<=native[0]<native[2]<=pixels[0] and 0<=native[1]<native[3]<=pixels[1]):
                label=printed.get('label')
                anchor=['overlaid_key',issue['namespace'],label,native]
                item,evidence=section_issue(issue,scope,kind,anchor)
                area=[native[i]/pixels[i%2] for i in range(4)]
                item['holds'][0]['locator'].update(keyNamespace=issue['namespace'],columnBox=issue.get('columnBox'),
                                                   sourcePixelBox=native,box=area)
                if isinstance(label,str) and label:
                    item['printedLegendNumber']=label
                    item['holds'][0]['locator']['printedLegendRows']=[{'number':label,'box':area,
                        'name':str(printed.get('name') or '')[:240],'text':''}]
                # exact duplicates can share one occurrence; divergent rows
                # and namespaces must keep distinct independent observations.
                overlaid.setdefault(item['key'],(item,evidence,{}))[2][digest(issue)]=limited(issue)
                continue
        printed = legend_witness(issue)
        row = printed.get('number') if isinstance(printed,dict) else None
        item,_ = section_issue(issue,scope,kind,row)
        grouped.setdefault(item['key'],[]).append((issue,row))
    for item,evidence,diagnostics in overlaid.values():
        if len(diagnostics)>1:
            item['holds'][0]['diagnostics']=[diagnostics[k] for k in sorted(diagnostics)][:16]
        yield item,evidence
    for records in grouped.values():
        groups = []
        for issue,row in sorted(records,key=lambda entry:(legend_box(entry[0]) or [],digest(entry[0]))):
            cluster = next((cluster for cluster in groups if not row or
                            all(legend_box(previous)==legend_box(issue) or overlaps(legend_box(previous),legend_box(issue))
                                for previous,_ in cluster)),None)
            if cluster is None:
                groups.append([(issue,row)])
            else:
                cluster.append((issue,row))
        for cluster in groups:
            issue,row = cluster[0]
            row_anchor = row if len(groups)==1 else [row,legend_box(issue)]
            item,evidence = section_issue(issue,scope,kind,row_anchor)
            diagnostics = {digest(other):limited(other) for other,_ in cluster}
            if len(diagnostics)>1:
                item['holds'][0]['diagnostics'] = [diagnostics[key] for key in sorted(diagnostics)]
            if row:
                item['printedLegendNumber'] = row
                witnesses = []
                for other,_ in cluster:
                    observed = legend_witness(other)
                    witness = {'number':row,'box':legend_box(other),
                               'name':str(observed.get('name') or '')[:240],
                               'text':str(observed.get('text') or '')[:500]}
                    if witness not in witnesses:
                        witnesses.append(witness)
                item['holds'][0]['locator']['printedLegendRows'] = witnesses[:16]
                if len(witnesses)>16:
                    item['holds'][0]['locator']['additionalPrintedLegendRows'] = len(witnesses)-16
            yield item,evidence


def ledger(db, edition, bound):
    from .guide_marked_reconciliation import decorate
    from .guide_review_output import projected
    owner = decorate(db,source_appearances.report(db,edition['source_id'],edition['id'],
                                                 section=bound['section'],limit=MAX_ENTRIES,include_historical_receipts=False))
    if edition.get('media_type')=='application/zip':
        from .source_optical_resolution import annotate
        annotate(db,edition,[r for r in owner['entries'] if r.get('inventoryState')!='refresh_pending'])
    else:
        for row in owner['entries']:
            for view in row.get('appearances',[]):view.pop('resolvedIssueProofs',None)
    scope = [str(edition['id']),bound['section']]
    outputs = projected(db,edition,[r for r in owner['entries'] if not r.get('inventoryState')])
    added = []
    for row in owner['entries']:
        item,specs = entry_item(row,scope)
        if output:=outputs.get((row.get('climbId'),row.get('subjectId'))):
            item['reviewOutput'] = output
        added.append((item,specs))
    summary = owner['sections'][0]
    for field in ('unresolved','documentaryMediaHolds'):
        added.extend(section_issues(summary.get(field,[]),scope,field))
    if len(added)>MAX_ITEMS:
        raise HTTPException(422, 'guide_observer_item_limit')
    records = {}
    for item,specs in added:
        index = {digest([item['key'],spec]):spec for spec in specs}
        if len(index)>MAX_SPECS:
            raise HTTPException(422,'guide_observer_evidence_limit')
        item['evidence'] = [{'id':key,**spec} for key,spec in index.items()]
        if len(canonical(item))>MAX_ITEM_BYTES:
            raise HTTPException(422, 'guide_observer_item_detail_limit')
        if item['key'] in records and records[item['key']][0] != item:
            raise HTTPException(422, 'guide_observer_item_identity_conflict')
        records[item['key']] = item,index
    return dict(sorted(records.items()))


def visible(db, request, source, edition, inventory, expected):
    row = current(db,request,source,edition)
    bound = bound_inventory(db,edition,inventory)
    if row['media_type']=='application/zip':
        from . import website_inventory_continuity as continuity
        bound['inventoryContinuity']=continuity.summary(db,edition,bound['section'])
    # Cached values are unsigned and never substitute for the fresh grant,
    # source/edition, current pointer, or current scoped dependency checks.
    stamp = scope = cached = None
    if row['media_type']=='application/zip' and 'originals' in bound:
        from . import guide_item_snapshot as pages
        scope=(str(source),str(edition),str(inventory))
        stamp=pages.basis(db,row,bound)
        cached=pages.get(scope,stamp)
    if cached:
        index,snapshot=cached
    else:
        index=ledger(db,row,bound)
        snapshot=digest([str(inventory),'guide-observer-acknowledged-records-v2',list(item for item,specs in index.values())])
        if scope and stamp:
            pages.put(scope,stamp,index,snapshot)
    if expected is not None and snapshot != expected:
        raise HTTPException(409, 'guide_observer_snapshot_changed')
    return row,bound,index,snapshot


ITEMS = '/editions/{source}/{edition}/sections/{inventory}'
READER_EVIDENCE = '/editions/{source}/{edition}/reader-evidence/{evidence_id}'


@router.get(READER_EVIDENCE)
def reader_evidence(request: Request, source: UUID, edition: UUID, evidence_id: str,
                    item: str = Query(pattern='^[a-f0-9]{64}$'), snapshot: str = Query(pattern='^[a-f0-9]{64}$')):
    with reading() as db:
        row = current(db,request,source,edition)
        value = open_capability(request)
        if row['media_type']!='application/pdf' or value.get('scope')!=evidence_scope(
                row,READER_JOB_SCOPE,item,evidence_id,snapshot):
            raise HTTPException(404,'guide_observer_evidence_unknown')
        status = reader_status(db,row)
        if status['state']!='held' or status['snapshot']!=snapshot or status['itemKey']!=item:
            raise HTTPException(409,'guide_observer_reader_evidence_stale')
        spec = next((e for e in status['item']['evidence'] if e['id']==evidence_id),None)
        if not spec or spec!=value.get('evidence'):
            raise HTTPException(404,'guide_observer_evidence_unknown')
        data,mime,source_digest = evidence_bytes(db,row,spec)
        if source_digest!=spec['sourceSha256']:
            raise HTTPException(409,'evidence_page_digest_mismatch')
    return Response(data,media_type=mime,headers={'X-Evidence-Sha256':sha256(data).hexdigest(),
        'X-Evidence-Source-Sha256':source_digest,'X-Evidence-Id':evidence_id,
        'X-Evidence-Edition-Sha256':row['sha256'],'X-Evidence-Representation':spec['kind'],
        'X-Evidence-Page':str(spec['page'])})


@router.get(ITEMS + '/items')
def items(request: Request, source: UUID, edition: UUID, inventory: UUID, offset: int = Query(0,ge=0,le=MAX_ITEMS),
          limit: int = Query(10,ge=1,le=32), snapshot: str | None = Query(None,pattern='^[a-f0-9]{64}$')):
    if offset and not snapshot:
        raise HTTPException(409, 'guide_observer_snapshot_required')
    with reading() as db:
        row,bound,index,current_snapshot = visible(db,request,source,edition,inventory,snapshot)
    selected, size = [],0
    for item,_ in list(index.values())[offset:offset+limit]:
        proposed = signed_item(request,row,inventory,current_snapshot,item)
        size += len(canonical(proposed)) + 1
        if size>MAX_PAGE_BYTES:
            if not selected:
                raise HTTPException(422,'guide_observer_item_detail_limit')
            break
        selected.append(proposed)
    stop = offset+len(selected)
    return {**identity(source,edition),'originalSha256':row['sha256'],'inventoryId':str(inventory),'section':bound['section'],
            'captureClosed':row['capture_closed'],
            'readerBasis':bound['basis'],'stage':bound['stage'],'snapshot':current_snapshot,'items':selected,
            **({'inventoryContinuity':bound['inventoryContinuity']} if bound.get('inventoryContinuity') else {}),
            'total':len(index),'nextOffset':stop if stop<len(index) else None}


@router.get(ITEMS + '/coverage')
def captured_coverage(request: Request, source: UUID, edition: UUID, inventory: UUID,
                      offset: int = Query(0,ge=0,le=2200), limit: int = Query(12,ge=1,le=32),
                      snapshot: str | None = Query(None,pattern='^[a-f0-9]{64}$')):
    from .guide_capture_coverage import RECIPE, coverage
    from .guide_capture_accounting import ACCOUNTING_VERSION, account, current_inputs, disposition
    from .guide_historical_questions import evidence as question_evidence
    from . import guide_anonymous_face as faces, guide_grade_conflict as grades, guide_physical_rock as physical, guide_related_surface as surfaces, guide_website_assessment as website

    with reading() as db:
        row = current(db,request,source,edition)
        bound = bound_inventory(db,edition,inventory)
        found = coverage(db,row,bound['section'])
        if row['media_type']=='application/zip':
            from . import website_inventory_continuity as continuity
            bound['inventoryContinuity']=continuity.summary(db,edition,bound['section'])
        refreshing=(bound.get('inventoryContinuity') or {}).get('state')=='refresh_pending'
        if refreshing:
            index,reading_basis,limited={},digest(bound['inventoryContinuity']),True
        else:
            index,reading_basis,limited=current_inputs(db,row,inventory,found)
        if row['media_type']=='application/zip' and not limited and not refreshing:
            physical_packets = physical.packets(db,row,inventory,bound['section'],found,index.get('entries',[]))
            grade_packets = grades.packets(db,row,inventory,bound['section'],found,index.get('entries',[]))
            face_packets = faces.ordinary_packets(row,inventory,bound['section'],found,index.get('entries',[]))
            surface_packets = surfaces.packets(db,row,inventory,bound['section'],found,index.get('entries',[]))
            found = [*found,*((item,specs) for item,specs,_ in (*physical_packets,*grade_packets,*face_packets,*surface_packets))]
        if bound.get('website_scope_ready') and not refreshing:
            found = [*found,*((item,specs) for item,specs,_ in website.packets(db,row,inventory))]
    basis = digest([str(inventory),RECIPE,ACCOUNTING_VERSION,found,reading_basis])
    if (offset and snapshot is None) or snapshot is not None and snapshot!=basis:
        raise HTTPException(409,'guide_observer_snapshot_changed')
    selected,size = [],0
    expires = (int(time.time())//WEBSITE_CAPABILITY_WINDOW+2)*WEBSITE_CAPABILITY_WINDOW if row['media_type']=='application/zip' else None
    for entry,specs in found[offset:offset+limit]:
        item = dict(entry) if entry['kind']==website.KIND else account(entry,index,limited)
        if refreshing:
            item['accounting']=[disposition(entry,'sourceCoverage','coverage_hold','website_inventory_refresh_pending')]
        selectors = specs if entry['kind']==website.KIND else [*specs,*question_evidence(item)]
        item['evidence']=[{'id':digest([entry['key'],spec]),**spec} for spec in selectors]
        signed = signed_item(request,row,inventory,basis,item,expires=expires)
        size += len(canonical(signed))+1
        if size>MAX_PAGE_BYTES:
            if not selected:
                raise HTTPException(422,'guide_observer_item_detail_limit')
            break
        selected.append(signed)
    stop = offset+len(selected)
    return {**identity(source,edition),'originalSha256':row['sha256'],'inventoryId':str(inventory),'section':bound['section'],
            'captureClosed':row['capture_closed'],'coverageRecipe':RECIPE,'snapshot':basis,'items':selected,
            **({'inventoryContinuity':bound['inventoryContinuity']} if bound.get('inventoryContinuity') else {}),
            'total':len(found),'nextOffset':stop if stop<len(found) else None}


@router.get(ITEMS + '/anonymous-face-study/{subject}')
def anonymous_face_study(request: Request, source: UUID, edition: UUID, inventory: UUID, subject: UUID):
    """Explicit opt-in, read-only study; not automatically enumerated as native work."""
    from .guide_anonymous_face import packets,unavailable_reason
    from .guide_capture_coverage import website
    with reading() as db:
        row = current(db,request,source,edition)
        bound = bound_inventory(db,edition,inventory)
        if row['media_type']!='application/zip':
            raise HTTPException(409,'anonymous_face_scope_unavailable')
        from . import website_inventory_continuity as continuity
        if (continuity.summary(db,edition,bound['section']) or {}).get('state')=='refresh_pending':
            raise HTTPException(409,'website_inventory_refresh_pending')
        found = website(row,bound['section'],db)
        entries = db.execute("SELECT input->'entries' AS entries FROM units WHERE id=%s AND version_id=%s",
                             (inventory,edition)).fetchone()['entries']
        proposed = packets(row,inventory,bound['section'],found,entries,str(subject))
        if len(proposed)!=1:
            raise HTTPException(409,unavailable_reason(entries,str(subject)))
        item,specs,_ = proposed[0]
        item['evidence'] = [{'id':digest([item['key'],spec]),**spec} for spec in specs]
        expires = (int(time.time())//WEBSITE_CAPABILITY_WINDOW+2)*WEBSITE_CAPABILITY_WINDOW
        return {'snapshot':item['scopeSha256'],'item':signed_item(request,row,inventory,item['scopeSha256'],item,expires=expires)}


@router.get(ITEMS + '/anonymous-face-equivalents/{item_key}')
def anonymous_face_equivalents(request: Request, source: UUID, edition: UUID, inventory: UUID,
                               item_key: str):
    """Current exact same-roster job aliases, not reusable evidence handles."""
    from .guide_anonymous_face import ordinary_enabled,ordinary_equivalents
    from .guide_capture_coverage import website
    if not ordinary_enabled() or not sha(item_key):
        raise HTTPException(404,'anonymous_face_scope_unavailable')
    with reading() as db:
        row=current(db,request,source,edition)
        bound=bound_inventory(db,edition,inventory)
        if row['media_type']!='application/zip':
            raise HTTPException(409,'anonymous_face_scope_unavailable')
        from . import website_inventory_continuity as continuity
        if (continuity.summary(db,edition,bound['section']) or {}).get('state')=='refresh_pending':
            raise HTTPException(409,'website_inventory_refresh_pending')
        found=website(row,bound['section'],db)
        entries=db.execute("SELECT input->'entries' AS entries FROM units WHERE id=%s AND version_id=%s",
                           (inventory,edition)).fetchone()['entries']
        group=ordinary_equivalents(row,inventory,bound['section'],found,entries,item_key)
        if not group:
            raise HTTPException(409,'anonymous_face_scope_stale')
        return {**identity(source,edition),'originalSha256':row['sha256'],'inventoryId':str(inventory),**group}


@router.get(ITEMS + '/evidence/{evidence_id}')
def evidence(request: Request, source: UUID, edition: UUID, inventory: UUID, evidence_id: str,
             item: str = Query(pattern='^[a-f0-9]{64}$'), snapshot: str = Query(pattern='^[a-f0-9]{64}$')):
    with reading() as db:
        row = current(db,request,source,edition)
        current_inventory(db,edition,inventory)
        value = open_capability(request)
        if value['scope']!=evidence_scope(row,inventory,item,evidence_id,snapshot):
            raise HTTPException(404, 'guide_observer_evidence_unknown')
        verify_receipt(db,edition,value)
        spec = value['evidence']
        if packet := spec.get('websiteItem') or spec.get('physicalRockItem') or spec.get('anonymousFaceItem') or spec.get('gradeConflictItem') or spec.get('relatedSurfaceItem'):
            if row['media_type']=='application/zip':
                from . import website_inventory_continuity as continuity
                bound=bound_inventory(db,edition,inventory)
                if (continuity.summary(db,edition,bound['section']) or {}).get('state')=='refresh_pending':
                    raise HTTPException(409,'website_inventory_refresh_pending')
            if not value.get('expiresAt') or packet!=item:
                raise HTTPException(403,'guide_observer_evidence_capability_invalid')
            if spec.get('relatedSurfaceItem'):
                from .guide_capture_coverage import website
                from .guide_related_surface import read
                bound = bound_inventory(db,edition,inventory)
                entries = db.execute("SELECT input->'entries' AS entries FROM units WHERE id=%s AND version_id=%s",
                                     (inventory,edition)).fetchone()['entries']
                data,mime,source_digest = read(db,row,inventory,bound['section'],item,spec,entries,
                                                website(row,bound['section'],db))
            elif spec.get('gradeConflictItem'):
                from .guide_capture_coverage import website
                from .guide_grade_conflict import read
                bound = bound_inventory(db,edition,inventory)
                entries = db.execute("SELECT input->'entries' AS entries FROM units WHERE id=%s AND version_id=%s",
                                     (inventory,edition)).fetchone()['entries']
                data,mime,source_digest = read(db,row,inventory,bound['section'],item,spec,entries,
                                                website(row,bound['section'],db))
            elif spec.get('anonymousFaceItem'):
                from .guide_capture_coverage import website
                from .guide_anonymous_face import read,ordinary_enabled
                bound = bound_inventory(db,edition,inventory)
                if row['media_type']!='application/zip':
                    raise HTTPException(409,'anonymous_face_scope_unavailable')
                found = website(row,bound['section'],db)
                entries = db.execute("SELECT input->'entries' AS entries FROM units WHERE id=%s AND version_id=%s",
                                     (inventory,edition)).fetchone()['entries']
                data,mime,source_digest = read(row,inventory,bound['section'],item,spec,entries,found,snapshot,ordinary=ordinary_enabled())
            elif spec.get('physicalRockItem'):
                from .guide_capture_coverage import website
                from .guide_physical_rock import read
                bound = bound_inventory(db,edition,inventory)
                entries = db.execute("SELECT input->'entries' AS entries FROM units WHERE id=%s AND version_id=%s",
                                     (inventory,edition)).fetchone()['entries']
                data,mime,source_digest = read(db,row,inventory,bound['section'],item,spec,entries,
                                                website(row,bound['section'],db))
            else:
                from .guide_website_assessment import read
                data,mime,source_digest = read(db,row,inventory,item,spec)
            return Response(data,media_type=mime,headers={'X-Evidence-Sha256':sha256(data).hexdigest(),
                'X-Evidence-Source-Sha256':source_digest,'X-Evidence-Id':evidence_id,
                'X-Evidence-Edition-Sha256':row['sha256'],'X-Evidence-Representation':spec['kind'],
                'X-Evidence-Role':spec['role'],'X-Evidence-Page':str(spec['page'] or 0)})
        if (row['media_type']=='application/zip' and spec['kind']=='source-preview' and
                'appearanceKey' not in spec and 'galleryProvenance' not in spec):
            raise HTTPException(409,'coverage_gallery_evidence_stale')
        if spec.get('galleryProvenance'):
            from .guide_capture_coverage import current_gallery_evidence
            if not value.get('expiresAt'):
                raise HTTPException(403,'guide_observer_evidence_capability_invalid')
            bound = bound_inventory(db,edition,inventory)
            current_gallery_evidence(db,row,bound['section'],item,spec)
        data,mime,source_digest = evidence_bytes(db,row,spec)
    location={f'X-Evidence-{key.capitalize()}':str(spec[key]) for key in ('page','slot') if type(spec.get(key)) is int}
    if provenance:=spec.get('galleryProvenance'):
        location['X-Evidence-Archive-Sha256'] = provenance['archiveSha256']
    return Response(data,media_type=mime,headers={'X-Evidence-Sha256':sha256(data).hexdigest(),
                    'X-Evidence-Source-Sha256':source_digest,'X-Evidence-Id':evidence_id,
                    'X-Evidence-Edition-Sha256':row['sha256'],
                    'X-Evidence-Representation':spec['kind'],**location})


def reader_diagnostic_result(db,row,bound,projection,item,snapshot,inventory):
    # Only indexed ordinary source-run metadata for this exact edition and
    # scope. Never include provider output, credentials, raw SQL, or unrelated
    # source jobs. The visible item already belongs to ordinary observer ACL.
    section=bound.get('section') if bound else None
    logs=db.execute("""SELECT id,state,basis,input->>'step' AS step,outcome->>'reason' AS reason,
        outcome->'errors'->>'phase' AS phase FROM source_import_runs
        WHERE version_id=%s AND state<>'superseded' AND input->>'step'<>'discover'
          AND (input->>'section'=%s OR (input->>'step'='numbered_pdf' AND %s::text IN ('numbered PDF','')))
        ORDER BY id LIMIT 12""",(row['id'],section,section or '')).fetchall()
    # Operational reason detail can contain exception messages or external
    # service text. Only fixed safe reason/phase categories are exported;
    # everything else has a comparison digest, never arbitrary raw logs.
    phases={'bind original','receiver baseline','reconcile retained owner acknowledgements','archive frozen original',
            'read original','verify printed cells and request automatic approval','verify photographic route appearances',
            'prepare original and cleaned assets at RockDB','assemble approved source observations',
            'deliver sealed climbs and reconcile receipts','read captured website','source facts','assemble source records'}
    reasons=READER_LAYOUT_REASONS|{'reader_unresolved','service_recovery','climb_assembler_timeout',
        'website_inventory_refresh_pending','climb_owner_changed','climb_evidence_changed','climb_processing_pending'}
    public_logs=[]
    for log in logs:
        reason=log['reason'];phase=log['phase'];step=log['step']
        public_logs.append({'id':str(log['id']),'state':log['state'] if log['state'] in
            ('ready','running','waiting','blocked','completed') else 'unknown',
            'basis':log['basis'] if sha(log['basis']) else None,
            'step':'numbered_pdf' if step=='numbered_pdf' else 'website_section' if isinstance(step,str) and step.startswith('website:') else 'unknown',
            'reason':reason if isinstance(reason,str) and reason in reasons else None,
            'reasonSha256':sha256(reason.encode()).hexdigest() if isinstance(reason,str) else None,
            'phase':phase if isinstance(phase,str) and phase in phases else None,
            'phaseSha256':sha256(phase.encode()).hexdigest() if isinstance(phase,str) else None})
    public={**projection,'evidence':[dict(ref) for ref in projection.get('evidence',[])]}
    for ref in public['evidence']:ref.pop('capability',None)
    result={'contract':'rockingest.guide-reader-diagnostic.v1',**identity(row['source_id'],row['id']),
            'originalSha256':row['sha256'],'inventoryId':str(inventory) if inventory is not None else None,
            'itemKey':item,'snapshot':snapshot,'projection':public,'logs':public_logs}
    if len(canonical(result))>MAX_PAGE_BYTES:
        raise HTTPException(422,'guide_observer_item_detail_limit')
    return result


@router.get(ITEMS+'/reader-diagnostics/{evidence_id}')
def reader_diagnostics(request: Request,source:UUID,edition:UUID,inventory:UUID,evidence_id:str,
        item:str=Query(pattern='^[a-f0-9]{64}$'),snapshot:str=Query(pattern='^[a-f0-9]{64}$')):
    with reading() as db:
        row,bound,index,current_snapshot=visible(db,request,source,edition,inventory,snapshot)
        value=open_capability(request)
        if value.get('scope')!=evidence_scope(row,inventory,item,evidence_id,snapshot):
            raise HTTPException(404,'guide_observer_evidence_unknown')
        found=index.get(item)
        spec=next((ref for ref in found[0]['evidence'] if ref['id']==evidence_id),None) if found else None
        if not spec or value.get('evidence')!=spec:
            raise HTTPException(404,'guide_observer_evidence_unknown')
        verify_receipt(db,edition,value)
        return reader_diagnostic_result(db,row,bound,found[0],item,current_snapshot,inventory)


@router.get('/editions/{source}/{edition}/reader-diagnostics/{evidence_id}')
def edition_reader_diagnostics(request:Request,source:UUID,edition:UUID,evidence_id:str,
        item:str=Query(pattern='^[a-f0-9]{64}$'),snapshot:str=Query(pattern='^[a-f0-9]{64}$')):
    with reading() as db:
        row=current(db,request,source,edition);value=open_capability(request)
        if row['media_type']!='application/pdf' or value.get('scope')!=evidence_scope(row,READER_JOB_SCOPE,item,evidence_id,snapshot):
            raise HTTPException(404,'guide_observer_evidence_unknown')
        status=reader_status(db,row)
        if status['state']!='held' or status['snapshot']!=snapshot or status['itemKey']!=item:
            raise HTTPException(409,'guide_observer_reader_evidence_stale')
        spec=next((ref for ref in status['item']['evidence'] if ref['id']==evidence_id),None)
        if not spec or value.get('evidence')!=spec:
            raise HTTPException(404,'guide_observer_evidence_unknown')
        return reader_diagnostic_result(db,row,None,status['item'],item,snapshot,None)
