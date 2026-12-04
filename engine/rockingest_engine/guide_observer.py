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
      WHERE i.version_id=v.id AND u.input->>'section'=i.section) AS inventoried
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
        if not row['inventoried']:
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
             limit: int = Query(16, ge=1, le=32), snapshot: str | None = Query(None,pattern='^[a-f0-9]{64}$')):
    with reading() as db:
        row = current(db,request,source,edition)
        found = db.execute("""SELECT i.section,i.inventory_id,i.updated_at FROM source_import_sections i
            JOIN units u ON u.id=i.inventory_id AND u.version_id=i.version_id AND u.kind='source_entry_inventory'
            WHERE i.version_id=%s AND u.input->>'section'=i.section ORDER BY i.section LIMIT 513""",(edition,)).fetchall()
    if len(found)>512:
        raise HTTPException(422,'guide_observer_section_limit')
    summaries = [{'section':r['section'],'inventoryId':str(r['inventory_id']),
                  'updatedAt':r['updated_at'].isoformat()} for r in found]
    basis = digest(summaries)
    if (offset and snapshot is None) or snapshot is not None and snapshot != basis:
        raise HTTPException(409,'guide_observer_catalog_changed')
    return {**identity(source,edition),'originalSha256':row['sha256'],
            'captureClosed':row['capture_closed'],
            **window(summaries,offset,limit),'snapshot':basis}


def bound_inventory(db, edition, inventory):
    bound = db.execute("""SELECT s.section,s.updated_at,octet_length(u.input::text) AS bytes,
          u.input->>'basis' AS basis,u.input->'stage' AS stage,
          u.input->'captureScope'->>'complete'='true' AS website_scope_ready,
          jsonb_array_length(u.input->'entries') AS count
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
    return {'key':digest([anchor,kind,code,place]),'code':code,'kind':kind,'locator':place,
            'detail':limited(issue)}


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
    for review in row.get('reviewHolds',[]):
        add_hold(holds,review['code'],'reviewHolds',[anchor,review['engineeringItemId']],review,fallback=fallback)
    for photo in row.get('documentaryPhotos',[]):
        if photo.get('status') in ('held','pending'):
            add_hold(holds,photo.get('statusReason') or photo.get('code'),'documentaryPhoto',anchor,photo,fallback=fallback)
    specs = list(evidence_specs(row))
    for view in row['appearances']:
        panel = view.get('panel') if isinstance(view.get('panel'),dict) else {}
        placement = [view.get('page'),view.get('slot'),view.get('number'),panel.get('panelId')]
        view_anchor = [anchor,'appearance',placement]
        issues = {}
        view_source = locator(view.get('source')) or locator(view)
        holds_for(view.get('issues'),issues,'appearance',view_anchor,view_source)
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
    for issue in issues:
        if not isinstance(issue,dict) or not issue.get('code'):
            continue
        printed = legend_witness(issue)
        row = printed.get('number') if isinstance(printed,dict) else None
        item,_ = section_issue(issue,scope,kind,row)
        grouped.setdefault(item['key'],[]).append((issue,row))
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
                                                 section=bound['section'],limit=MAX_ENTRIES))
    scope = [str(edition['id']),bound['section']]
    outputs = projected(db,edition,owner['entries'])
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
    index = ledger(db,row,bound)
    snapshot = digest([str(inventory),'guide-observer-acknowledged-records-v2',list(item for item,specs in index.values())])
    if expected is not None and snapshot != expected:
        raise HTTPException(409, 'guide_observer_snapshot_changed')
    return row,bound,index,snapshot


ITEMS = '/editions/{source}/{edition}/sections/{inventory}'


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
            'total':len(index),'nextOffset':stop if stop<len(index) else None}


@router.get(ITEMS + '/coverage')
def captured_coverage(request: Request, source: UUID, edition: UUID, inventory: UUID,
                      offset: int = Query(0,ge=0,le=2200), limit: int = Query(12,ge=1,le=32),
                      snapshot: str | None = Query(None,pattern='^[a-f0-9]{64}$')):
    from .guide_capture_coverage import RECIPE, coverage
    from .guide_capture_accounting import ACCOUNTING_VERSION, account, current_inputs
    from .guide_historical_questions import evidence as question_evidence
    from . import guide_physical_rock as physical, guide_website_assessment as website

    with reading() as db:
        row = current(db,request,source,edition)
        bound = bound_inventory(db,edition,inventory)
        found = coverage(db,row,bound['section'])
        index,reading_basis,limited = current_inputs(db,row,inventory,found)
        if row['media_type']=='application/zip' and not limited:
            physical_packets = physical.packets(db,row,inventory,bound['section'],found,index.get('entries',[]))
            found = [*found,*((item,specs) for item,specs,_ in physical_packets)]
        if bound.get('website_scope_ready'):
            found = [*found,*((item,specs) for item,specs,_ in website.packets(db,row,inventory))]
    basis = digest([str(inventory),RECIPE,ACCOUNTING_VERSION,found,reading_basis])
    if (offset and snapshot is None) or snapshot is not None and snapshot!=basis:
        raise HTTPException(409,'guide_observer_snapshot_changed')
    selected,size = [],0
    expires = (int(time.time())//WEBSITE_CAPABILITY_WINDOW+2)*WEBSITE_CAPABILITY_WINDOW if row['media_type']=='application/zip' else None
    for entry,specs in found[offset:offset+limit]:
        item = dict(entry) if entry['kind']==website.KIND else account(entry,index,limited)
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
            'total':len(found),'nextOffset':stop if stop<len(found) else None}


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
        if packet := spec.get('websiteItem') or spec.get('physicalRockItem'):
            if not value.get('expiresAt') or packet!=item:
                raise HTTPException(403,'guide_observer_evidence_capability_invalid')
            if spec.get('physicalRockItem'):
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
