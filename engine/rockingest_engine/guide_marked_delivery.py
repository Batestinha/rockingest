"""Default-off, source-bound admission of one marked PDF description."""
from contextlib import closing
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import tempfile
from time import time
from types import SimpleNamespace

import anyio
import pypdfium2 as pdfium
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from psycopg import Error as DatabaseError
from psycopg.types.json import Jsonb

from . import blobs, climb_assembly, fact_revisions, guide_capture_accounting, guide_capture_coverage, guide_observer
from . import guide_literal_offer as wire
from . import guide_proposal_semantics as semantics
from . import operation_modes, place_positions, source_imports
from .db import audit, connect, digest, foreground_unit, stable_id
from .guide_observer_evidence import page_text, pdf_page


router=APIRouter()
GRANT_FILE='ENGINE_GUIDE_MARKED_GRANT_FILE'
PUBLIC_LITERAL_OPT_IN='ROCKINGEST_GUIDE_MARKED_PUBLIC_LITERAL'
UNIT='guide_marked_literal'
SYSTEM_REASON='source-bound marked PDF description'
MAX_ORIGINAL=256*1024**2


def refuse(reason,status=409):
    raise HTTPException(status,reason)


def unique_pairs(items):
    data=dict(items)
    if len(data)!=len(items):
        raise ValueError('guide_marked_duplicate_request_key')
    return data


def grant():
    if not (path:=os.environ.get(GRANT_FILE)) or not source_imports.enabled():
        raise ValueError('guide_marked_disabled')
    with Path(path).open('rb') as stream:
        raw=stream.read(16_001)
    if len(raw)>16_000:
        raise ValueError('guide_marked_grant_limit')
    cfg=json.loads(raw,object_pairs_hook=unique_pairs)
    if not isinstance(cfg,dict) or not {'token','signingKeyFile','routes'}<=cfg.keys() or (
            set(cfg)-{'token','signingKeyFile','routes','editions','intakeActors'}):
        raise ValueError('guide_marked_grant_invalid')
    exact,actors=cfg.get('editions',[]),cfg.get('intakeActors',[])
    if (not isinstance(cfg['token'],str) or not re.fullmatch(r'[!-~]{32,256}',cfg['token'])
            or not isinstance(exact,list) or not isinstance(actors,list) or not 1<=len(exact)+len(actors)<=32
            or not all(map(wire.identifier,actors)) or not isinstance(cfg['routes'],list) or not 1<=len(cfg['routes'])<=16):
        raise ValueError('guide_marked_grant_invalid')
    editions=set()
    for row in exact:
        if (set(row)!={'sourceId','editionId','originalSha256'} or not wire.identifier(row['sourceId'])
                or not wire.identifier(row['editionId']) or not wire.sha(row['originalSha256'])):
            raise ValueError('guide_marked_grant_invalid')
        editions.add((row['sourceId'],row['editionId'],row['originalSha256']))
    routes=set()
    for row in cfg['routes']:
        if set(row)!={'provider','model','route'} or not all(
                isinstance(row[k],str) and wire.ASCII_ID.fullmatch(row[k]) for k in row):
            raise ValueError('guide_marked_grant_invalid')
        routes.add((row['provider'],row['model'],row['route']))
    signing=wire.key_file(cfg['signingKeyFile'])
    if cfg['token']==signing.hex():
        raise ValueError('guide_marked_grant_invalid')
    return cfg['token'],signing,editions,routes,frozenset(actors)


def allow_route(offer,cfg):
    if tuple(offer['native'][k] for k in ('provider','model','route')) not in cfg[3]:
        refuse('guide_marked_scope_denied',403)


def allow_scope(db,offer,cfg):
    identity=(offer['sourceId'],offer['editionId'],offer['editionSha256'])
    if identity in cfg[2]:
        return
    if not cfg[4] or not db.execute("""SELECT 1 FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE s.id=%s AND v.id=%s AND v.sha256=%s AND s.parent_id IS NULL AND s.actor_id=ANY(%s::uuid[])""",
        (*identity,sorted(cfg[4]))).fetchone():
        refuse('guide_marked_scope_denied',403)


async def boundary(request,call_next):
    from hmac import compare_digest
    try:
        cfg=grant()
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return JSONResponse({'error':'guide_marked_delivery_unavailable'},503)
    if request.method!='POST' or not compare_digest(cfg[0].encode(),request.headers.get(wire.TOKEN,'').encode()):
        return JSONResponse({'error':'guide_marked_credential_required'},403)
    request.state.guide_marked_grant=cfg
    return await call_next(request)


@router.post(wire.PATH)
async def receive(request:Request):
    cfg=request.state.guide_marked_grant
    try:
        length=int(request.headers.get('content-length','0'))
        if not 0<length<=wire.MAX_BODY:
            refuse('guide_marked_offer_size_limit',413)
        body=bytearray()
        with anyio.fail_after(10):
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body)>length:
                    refuse('guide_marked_offer_size_limit',413)
        if len(body)!=length:
            refuse('guide_marked_offer_incomplete',400)
        envelope = json.loads(body,object_pairs_hook=unique_pairs)
        from . import reader_cliff_offer
        cliff = isinstance(envelope,dict) and isinstance(envelope.get('offer'),dict) and envelope['offer'].get('contract')==reader_cliff_offer.CONTRACT
        if cliff:
            reader_cliff_offer.checked_envelope(envelope,cfg[1])
        else:
            offer,key=wire.unwrap(envelope,cfg[1])
    except (ValueError,TypeError,KeyError,TimeoutError,RecursionError):
        refuse('guide_marked_offer_invalid',400)
    if cliff:
        from .guide_cliff_admission import admit as admit_cliff
        result=await anyio.to_thread.run_sync(admit_cliff,envelope,cfg)
    else:
        allow_route(offer,cfg)
        result=await anyio.to_thread.run_sync(admit,offer,key,cfg)
    return JSONResponse(result,202 if result['state']=='queued' else 200,headers={'Cache-Control':'private, no-store'})


def active(db):
    try:
        source_imports.check_lane(db)
    except RuntimeError:
        refuse('guide_marked_delivery_unavailable',503)
    if not operation_modes.approves_doubts(db):
        refuse('guide_marked_review_unavailable')


def edition(db,offer):
    row=db.execute("""SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND v.source_id=%s AND v.current AND s.retired_at IS NULL
          AND v.capture_closed AND v.media_type='application/pdf' AND v.sha256=%s AND v.sha256=v.original_blob
        FOR SHARE OF v,s""",
        (offer['editionId'],offer['sourceId'],offer['editionSha256'])).fetchone()
    if not row:
        refuse('guide_marked_edition_changed')
    return row


def inventory_subject(db,offer,prior=None):
    bound=db.execute("""SELECT u.id,u.input->>'basis' AS basis,u.input->'entries' AS entries
        FROM source_import_sections i JOIN units u ON u.id=i.inventory_id AND u.version_id=i.version_id
        WHERE i.version_id=%s AND i.section=%s AND u.kind='source_entry_inventory' AND u.input->>'section'=i.section
          AND octet_length(u.input::text)<=%s AND (u.input->>'stage')::int>=2""",
        (offer['editionId'],wire.SECTION,guide_observer.MAX_INVENTORY)).fetchone()
    if not bound or (str(bound['id'])!=offer['inventoryId'] and (not prior or bound['basis']!=prior['inventoryBasis'])):
        refuse('guide_marked_inventory_changed')
    rows=[row for row in bound['entries'] if (semantics.rock_key(row.get('place')),semantics.rock_key(row.get('number')))==
          (semantics.rock_key(offer['place']),semantics.rock_key(offer['number'])) and row['source'].get('page')==offer['page']]
    if len(rows)!=1 or rows[0].get('namedVariant') or rows[0]['source'].get('table'):
        refuse('guide_marked_subject_ambiguous')
    row=rows[0]
    if not wire.identifier(row.get('subjectId')) or not wire.identifier(row.get('climbId')):
        refuse('guide_marked_subject_not_established')
    if prior and (row['subjectId'],row['climbId'])!=(prior['subjectId'],prior['climbId']):
        refuse('guide_marked_subject_changed')
    entity=db.execute("""SELECT e.key,e.kind,e.name FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        JOIN entities parent ON parent.key=e.parent_key AND parent.version_id=e.version_id AND parent.kind='boulder'
        WHERE e.version_id=%s AND b.source_subject_id=%s AND e.kind='problem'
          AND e.source_label IS NOT DISTINCT FROM %s AND parent.source_label IS NOT DISTINCT FROM %s LIMIT 2""",
        (offer['editionId'],row['subjectId'],row['number'],row['place'])).fetchall()
    if len(entity)!=1:
        refuse('guide_marked_entity_binding_changed')
    return {'subjectId':row['subjectId'],'climbId':row['climbId'],'entityKey':str(entity[0]['key']),
            'subjectName':entity[0]['name'],'inventoryBasis':bound['basis']}


def literal(raw,offer,item_key):
    lines,truncated=semantics.native_pdf_lines(raw)
    place,number=(semantics.rock_key(offer[k]) for k in ('place','number'))
    records=[r for r in semantics.pdf_fields(lines) if (
        semantics.rock_key(r['subject']['place']),semantics.rock_key(r['subject']['number']))==(place,number)]
    descriptions=[r for r in records if r['field']==wire.FIELD]
    if truncated or len([r for r in records if r['field']=='pdfGrade'])!=1 or len(descriptions)!=1 or not descriptions[0]['whole']:
        refuse('guide_marked_description_extent_unverified')
    selected=descriptions[0]
    loc={k:selected[k] for k in ('line','entryLine','endLine','byteSpan','subject')}
    accounted=guide_capture_accounting.disposition({'key':item_key},wire.FIELD,'coverage_hold',wire.HOLD,**loc)
    expected={k:selected[k] for k in ('line','entryLine','endLine','byteSpan')}
    if offer['location']!={**expected,'captureItemKey':item_key,'accountingKey':accounted['key']}:
        refuse('guide_marked_byte_span_changed')
    quote=raw[slice(*selected['byteSpan'])].decode()
    if quote!=offer['quote'] or not (value:=' '.join(quote.split())):
        refuse('guide_marked_literal_mismatch')
    return value


def proof(db,row,offer):
    loc={'page':offer['page'],'pageId':None,'expectedTextSha256':offer['pageSha256']}
    loc['pageId']=str(pdf_page(db,row,loc)['id'])
    item_key=digest([offer['editionId'],guide_capture_coverage.RECIPE,loc])
    spec={'kind':'page-text',**loc,'quote':None,'region':None}
    if offer['evidenceId']!=digest([item_key,spec]):
        refuse('guide_marked_evidence_identity_changed')
    raw,_,_=page_text(db,row,spec)
    value=literal(raw,offer,item_key)
    return value,loc['pageId']


def observation(row,target):
    return stable_id(row['source_id'],target['subjectId'],'observation','foreground-poppler-table-v1:description')


def field_state(db,row,target,value,fact_id=None):
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
               ('source-observation:'+observation(row,target),))
    human=db.execute("""SELECT 1 FROM source_fact_revisions r JOIN decisions d ON d.fact_id=r.fact_id AND d.fact_sha256=r.sha256
        JOIN decision_requests q ON q.id=d.request_id
        WHERE r.observation_id IN (SELECT id FROM source_observation_identities WHERE source_id=%s AND source_subject_id=%s)
          AND r.payload->>'field'='description' AND NOT (q.input ? 'system')
          AND (d.decision IN ('rejected','corrected') OR r.payload->>'operation'='retract') LIMIT 1""",
        (row['source_id'],target['subjectId'])).fetchone()
    if human:
        return 'held','guide_marked_human_decision_exists'
    facts=db.execute("""SELECT f.id,f.value,f.removed,f.uncertain,f.recipe,
          EXISTS(SELECT 1 FROM decisions d JOIN decision_requests q ON q.id=d.request_id
            WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved' AND q.state='committed'
              AND NOT EXISTS(SELECT 1 FROM deliveries old WHERE old.id=q.id AND old.state='revoked')) AS approved
        FROM facts f JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND b.source_subject_id=%s AND f.field='description' AND NOT f.superseded
        ORDER BY f.id LIMIT 17""",(row['id'],target['subjectId'])).fetchall()
    if len(facts)>16 or any(f['removed'] or f['recipe']=='reviewer-edit-v1' or f['value']!=value for f in facts):
        return 'held','guide_marked_current_reading_conflicts'
    if any(f['approved'] and not f['uncertain'] and f['recipe']!=wire.RECIPE for f in facts):
        return 'unchanged','guide_marked_already_verified'
    if any(f['recipe']==wire.RECIPE and str(f['id'])!=fact_id for f in facts):
        return 'held','guide_marked_other_offer_already_bound'
    return 'ready',None


def existing(db,version,key):
    return db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                      (version,UNIT,key)).fetchone()


def replay(db,prior):
    response=prior['input']['response']
    if response['jobId']:
        job=db.execute('SELECT state,outcome,due_at FROM source_import_runs WHERE id=%s',(response['jobId'],)).fetchone()
        if job:
            offer=prior['input'].get('offer')
            acknowledged={}
            if offer and not prior.get('receipt') and job['state']!='completed':
                row={'id':offer['editionId'],'source_id':offer['sourceId']}
                acknowledged=accepted(db,row,prior['input']['target'],stable_id(row['id'],wire.RECIPE,response['offerKey']))
            outcome=job['outcome'] or {}
            result=prior.get('receipt') or acknowledged or outcome
            ordinary=outcome.get('ordinaryErrors')
            if not isinstance(ordinary,list):
                ordinary=[]
            errors=[code for code in ordinary[:64] if status_code(code)][:12]
            response={**response,'jobState':job['state'],'jobReason':status_code(outcome.get('reason')),
                      'receipt':{k:result[k] for k in ('deliveryId','revisionId','payloadSha256','factRevisionId','receiptId')
                                 if k in result}}
            if ordinary:
                response.update(ordinaryErrors=errors,additionalOrdinaryErrors=len(ordinary)-len(errors))
            if outcome.get('retryBudgetExhausted') is True:
                response['retryBudgetExhausted']=True
            if job.get('due_at'):
                response['jobDueAt']=int(job['due_at'].timestamp())
    return {**response,'replay':True}


def status_code(value):
    return value if isinstance(value,str) and re.fullmatch(r'[a-z0-9_][a-zA-Z0-9_.:>\-]{0,159}',value) else None


def admit(offer,key,cfg):
    with connect() as db:
        result,data=admit_once(db,offer,key,cfg)
    if data and result.get('receipt'):
        from .guide_marked_publication import readback

        try:
            status=readback(data,result['receipt'])
        except (DatabaseError,ValueError,TypeError,KeyError,AttributeError):
            status={'ownerPublication':{'state':'unconfirmed','effectiveDescription':'unconfirmed'},
                    'audiencePublication':'not_observed'}
        if receipt_id:=status.pop('receiptId',None):
            result['receipt']['receiptId']=receipt_id
        result.update(status)
    return result


def public_literal_enabled():
    return os.environ.get(PUBLIC_LITERAL_OPT_IN)=='1'


def public_literal_scope(offer,cfg):
    # The public revision lane requires an explicitly configured edition,
    # never an intake-actor-wide grant. No authority is added to the signer.
    return (offer['sourceId'],offer['editionId'],offer['editionSha256']) in cfg[2]


def public_literal_head(owner,source,target):
    """Pin an existing accepted, public, otherwise unmarked head with unknown description."""
    if owner.get('sourceId')!=source:
        return None
    heads=[h for h in owner['heads'] if h['climb_id']==target['climbId']]
    states=owner_states(owner,target)
    if len(heads)!=1 or len(states)!=1:
        return None
    head,state=heads[0],states[0]
    record=state['record']
    if (head['operation']!='UPSERT' or not wire.identifier(str(head['revision_id'])) or
            record.get('kind')!='PROBLEM' or record.get('stage')=='ARCHIVED' or
            record.get('visibility')!='PUBLIC' or record.get('review') is not None or
            record.get('verification') or record.get('description')!='' or
            not record.get('name') or state.get('pendingUpdate') or state.get('pendingCompletion') or
            state.get('reviewHold') or state.get('pendingCorrections') or 'description' in (state.get('corrections') or {})):
        return None
    owned=[c for c in state.get('contributions',[]) if c['key']==f"rocksuite:{source}:{target['climbId']}" and not c['withdrawn']]
    if len(owned)!=1 or owned[0]['fields'].get('description')!='':
        return None
    return {'revisionId':str(head['revision_id']),'revision':int(head['revision']),
            'recordRevision':record['revision'],'stateSha256':fact_revisions.wire_digest(state)}


def public_literal_prior_receipt(db,row,target,head):
    deliveries=db.execute("""SELECT id,payload,payload_sha256,receipt FROM climb_outbox
        WHERE source_id=%s AND version_id=%s AND climb_id=%s AND revision=%s
          AND state='delivered' LIMIT 2""", (row['source_id'],row['id'],target['climbId'],head['revision'])).fetchall()
    if len(deliveries)!=1:
        return None
    delivery=deliveries[0];payload=delivery['payload'];receipt=delivery['receipt'] or {}
    expected={'sourceId':str(row['source_id']),'sourceDocumentId':str(row['id']),'sourceSha256':row['sha256'],
              'revision':head['revision'],'revisionId':head['revisionId'],'climbId':target['climbId'],
              'operation':'UPSERT','idempotencyKey':str(delivery['id'])}
    if (any(payload.get(key)!=value for key,value in expected.items()) or
            any(receipt.get(key)!=payload[key] for key in ('revision','revisionId','climbId','operation','idempotencyKey')) or
            not wire.identifier(receipt.get('id')) or receipt.get('contract')!='rocksuite.climb-receipt.v1' or
            receipt.get('payloadSha256')!=delivery['payload_sha256'] or fact_revisions.wire_digest(payload)!=delivery['payload_sha256']):
        return None
    return {'receiptId':receipt['id'],'payloadSha256':delivery['payload_sha256']}


def public_literal_intent(db,row,offer,target,cfg,owner=None):
    from .reader_delivery_capabilities import available
    from .reader_delivery import automatic_source
    if (not public_literal_enabled() or not public_literal_scope(offer,cfg) or
            not automatic_source(db,row) or 'markedPublicReview' not in available()):
        refuse('guide_marked_public_literal_not_ready')
    allow_route(offer,cfg)
    try:
        owner=owner if owner is not None else climb_assembly.snapshot(str(row['source_id']))
    except (climb_assembly.OwnerUnavailable,RuntimeError,OSError):
        refuse('guide_marked_public_literal_owner_unavailable',503)
    head=public_literal_head(owner,str(row['source_id']),target)
    if not head:
        refuse('guide_marked_public_literal_prior_head_ineligible')
    if not (receipt:=public_literal_prior_receipt(db,row,target,head)):
        refuse('guide_marked_public_literal_prior_receipt_unconfirmed')
    return {**head,**receipt}


def public_literal_recheck(db,row,data,owner=None):
    if data.get('publicLiteral') is None:
        return
    if public_literal_intent(db,row,data['offer'],data['target'],grant(),owner)!=data['publicLiteral']:
        refuse('guide_marked_public_literal_prior_head_changed')


def admit_once(db,offer,key,cfg):
    allow_scope(db,offer,cfg)
    if prior:=existing(db,offer['editionId'],key):
        return replay(db,prior),prior['input'] if prior['input'].get('offer') else None
    active(db)
    current=edition(db,offer)
    if not wire.fresh(offer['native']['startedAt'],int(time())):
        refuse('guide_marked_offer_expired')
    subject=inventory_subject(db,offer)
    value,page=proof(db,current,offer)
    state,reason=field_state(db,current,subject,value)
    if prior:=existing(db,current['id'],key):
        return replay(db,prior),prior['input']
    job=None
    public=None
    if state=='ready' and public_literal_enabled():
        public=public_literal_intent(db,current,offer,subject,cfg)
    if state=='ready':
        step=wire.STEP+key
        job=source_imports.submit(db,current['id'],step,section=wire.SECTION,offerKey=key)
        state='queued'
    result={'offerKey':key,'state':state,'reason':reason,'jobId':job}
    unit=foreground_unit(db,current['id'],UNIT,key,{'offer':offer,'target':subject,'pageId':page,'value':value,
                         'response':result,**({'publicLiteral':public} if public is not None else {})})
    audit(db,None,'guide_marked.offer_recorded',unit,{'offerKey':key,'state':state,'reason':reason,
          'subjectId':subject['subjectId'],'jobKey':offer['jobKey'],'attemptId':offer['native']['attemptId']})
    return result,None


def original(row,offer):
    source=blobs.path(row['original_blob'])
    with source.open('rb') as stream:
        if source.stat().st_size>MAX_ORIGINAL:
            refuse('guide_marked_original_limit')
        if file_digest(stream,'sha256').hexdigest()!=row['sha256']:
            refuse('guide_marked_original_digest_mismatch')
    try:
        with pdfium.PdfDocument(str(source)) as document:
            if not 1<=offer['page']<=len(document):
                refuse('guide_marked_original_page_not_retained')
            with closing(document[offer['page']-1]) as page, closing(page.get_textpage()) as text:
                # The ordinary capture stores the exact PDFium native page text.
                # OCR replacements or independent page blobs cannot attest this field.
                if sha256(text.get_text_range().encode()).hexdigest()!=offer['pageSha256']:
                    refuse('guide_marked_original_native_text_changed')
    except pdfium.PdfiumError:
        refuse('guide_marked_original_native_text_unavailable')
    return source


def approve(db,row,unit,target,key,fact_id):
    """Use the existing system principal and audited approval contract."""
    data=unit['input']
    existing_fact=db.execute('SELECT * FROM facts WHERE id=%s',(fact_id,)).fetchone()
    if existing_fact:
        if (existing_fact['unit_id']!=unit['id'] or existing_fact['value']!=data['value']
                or not existing_fact['uncertain'] or existing_fact['recipe']!=wire.RECIPE):
            refuse('guide_marked_fact_identity_conflict')
        return place_positions.deliver(db,row,[existing_fact],SYSTEM_REASON,request_assembly=False)
    loc={**data['offer']['location'],'sourceSha256':data['offer']['pageSha256'],'offerKey':key,
         'sourceOriginalSha256':row['sha256'],'evidenceId':data['offer']['evidenceId']}
    citation={'sourceDocumentId':str(row['id']),'pageId':data['pageId'],'pageNumber':data['offer']['page'],
              'sourceText':data['offer']['quote'],'imageUrl':None,'locator':loc}
    citation['evidenceSha256']=digest(citation)
    fact=db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,
         subject_name,field,value,citation,fact_sha256,evidence_sha256,uncertain,ready,recipe,verification_note)
         VALUES(%s,%s,%s,%s,%s,'problem',%s,'description',%s,%s,%s,%s,true,true,%s,%s) RETURNING *""",
        (fact_id,row['id'],data['pageId'],unit['id'],target['entityKey'],target['subjectName'],Jsonb(data['value']),
         Jsonb(citation),digest([fact_id,citation]),citation['evidenceSha256'],wire.RECIPE,wire.NOTE)).fetchone()
    slot=fact_revisions.observation_id(db,str(row['source_id']),target['subjectId'],'foreground-poppler-table-v1:description')
    fact_revisions.materialize(db,fact,subject_id=target['subjectId'],observation=slot,visibility='MEMBERS')
    fact=db.execute('SELECT * FROM facts WHERE id=%s',(fact_id,)).fetchone()
    return place_positions.deliver(db,row,[fact],SYSTEM_REASON,request_assembly=False)


def accepted(db,row,target,fact_id,*,owner=None):
    from .pending_delivery import exact_mark

    head=None
    if owner is not None:
        heads=[h for h in owner['heads'] if h['climb_id']==target['climbId']]
        if owner['sourceId']!=str(row['source_id']) or len(heads)!=1 or heads[0]['operation']!='UPSERT':
            return None
        head=heads[0]['revision_id']
    fact=db.execute('SELECT delivery_revision_id,value FROM facts WHERE id=%s',(fact_id,)).fetchone()
    if not fact:
        return None
    revision=str(fact['delivery_revision_id'])
    rows=db.execute("""SELECT id,payload,payload_sha256,receipt FROM climb_outbox WHERE version_id=%s AND source_id=%s
         AND climb_id=%s AND state='delivered' AND payload->>'operation'='UPSERT'
         AND (%s::text IS NULL OR payload->>'revisionId'=%s)
         AND EXISTS (SELECT 1 FROM jsonb_array_elements(payload->'records') r
            WHERE r->>'id'=climb_id AND r->'evidenceIds' ? %s)
         ORDER BY revision LIMIT 1""",(row['id'],row['source_id'],target['climbId'],head,head,revision)).fetchall()
    for delivery in rows:
        payload=delivery['payload']
        receipt=delivery['receipt'] or {}
        if payload['assembly'].get('humanReview')!='REQUIRED' or not exact_mark(payload['records'],target['climbId'],revision,fact['value']):
            continue
        if ((receipt.get('idempotencyKey'),receipt.get('payloadSha256'),receipt.get('revisionId'),receipt.get('climbId'))!=
                (str(delivery['id']),delivery['payload_sha256'],payload['revisionId'],target['climbId'])):
            refuse('guide_marked_owner_receipt_identity_changed')
        if owner is not None and not owner_retains_mark(owner,target,row,payload,fact['value']):
            continue
        return {'deliveryId':str(delivery['id']),'revisionId':payload['revisionId'],
                'payloadSha256':delivery['payload_sha256'],'factRevisionId':revision,
                **({'receiptId':receipt['id']} if wire.identifier(receipt.get('id')) else {})}


def sealed_source_job(db,row):
    reader=source_imports.reader_revision('application/pdf')
    base=db.execute("""SELECT basis,state FROM source_import_runs WHERE version_id=%s AND input->>'step'='numbered_pdf'
        AND input->>'reader'=%s AND input->>'sha256'=%s AND state<>'superseded'""",
        (row['id'],reader,row['sha256'])).fetchone()
    return base['basis'] if base and base['state'] in ('completed','blocked') else None


def owner_description(owner,target,value):
    states=owner_states(owner,target)
    if len(states)>1:
        return 'blocked','guide_marked_owner_description_ambiguous'
    if states and ((states[0].get('pendingUpdate') or {}).get('contribution') or {}).get('fields',{}).get('description'):
        return 'blocked','guide_marked_owner_description_pending'
    if states and (record:=states[0]['record'])['description']:
        if record['description']!=value:
            return 'blocked','guide_marked_owner_description_present'
        if description_marks(record):
            return 'blocked','guide_marked_owner_description_unverified'
        return 'unchanged','guide_marked_owner_already_has_value'
    return None


def owner_states(owner,target):
    return [item for item in owner['records'] if item['record']['id']==target['climbId']]


def description_marks(record):
    return [mark for mark in (record.get('verification') or {}).get('unverified',[]) if mark['field']=='description']


def owner_retains_mark(owner,target,row,payload,value):
    from .climb_pdf_resume import contribution
    from .guide_marked_publication import mark_matches

    states=owner_states(owner,target)
    records=[r for r in payload['records'] if r['id']==target['climbId']]
    if len(states)!=1 or len(records)!=1:
        return False
    source=str(row['source_id'])
    pending=states[0].get('pendingUpdate') or {}
    if (pending.get('requestId') and pending['requestId']==payload['assembly'].get('id') and
            mark_matches(pending.get('contribution'),value,source,target,records[0])):
        return True
    shown=states[0]['record']
    if shown['description']!=value or not any(source in mark['sourceIds'] for mark in description_marks(shown)):
        return False
    actual=contribution(states[0],source,records[0],exact=True)
    return bool(actual and actual['fields']['description']==value and any(
        mark['field']=='description' for mark in actual.get('unverified',[])))


def recorded(db,row,target,fact_id,unit):
    if result:=accepted(db,row,target,fact_id):
        if db.execute('UPDATE units SET receipt=%s WHERE id=%s AND receipt IS NULL RETURNING id',
                      (Jsonb(result),unit['id'])).fetchone():
            audit(db,None,'guide_marked.owner_acknowledged',str(unit['id']),result)
        return 'completed',{'reason':'guide_marked_owner_acknowledged',**result}


def pending_delivery(db,row,target,fact_id):
    """Find only this offer's exact unpublished acknowledgement."""
    from .pending_delivery import exact_mark

    fact=db.execute('SELECT delivery_revision_id,value FROM facts WHERE id=%s',(fact_id,)).fetchone()
    if not fact:
        return None
    revision=str(fact['delivery_revision_id'])
    rows=db.execute("""SELECT id,payload,payload_sha256 FROM climb_outbox WHERE version_id=%s AND source_id=%s
         AND climb_id=%s AND state IN ('pending','waiting') AND payload->>'operation'='UPSERT'
         AND EXISTS (SELECT 1 FROM jsonb_array_elements(payload->'records') r
            WHERE r->>'id'=climb_id AND r->'evidenceIds' ? %s)
         ORDER BY revision LIMIT 2""",(row['id'],row['source_id'],target['climbId'],revision)).fetchall()
    matching=[]
    for delivery in rows:
        payload=delivery['payload']
        if (payload['assembly'].get('humanReview')=='REQUIRED' and
                payload['idempotencyKey']==str(delivery['id']) and fact_revisions.wire_digest(payload)==delivery['payload_sha256'] and
                exact_mark(payload['records'],target['climbId'],revision,fact['value'])):
            matching.append(payload)
    if len(matching)>1:
        refuse('guide_marked_pending_delivery_ambiguous')
    return matching[0] if matching else None


def recover_pending(row,target,fact_id,unit,owner=None):
    with connect() as db:
        if done:=recorded(db,row,target,fact_id,unit):
            return done
        pending=pending_delivery(db,row,target,fact_id)
    if not pending:
        return None
    if owner is None:
        owner=climb_assembly.snapshot(str(row['source_id']))
    claim=pending['revisionId']
    if not any(h['climb_id']==target['climbId'] and h['revision_id']==claim and h['operation']=='UPSERT'
               for h in owner['heads']):
        return None
    # Supplying receipt_heads uses the ordinary authenticated receipt lookup
    # and never POSTs again. Recover the exact revision the owner already holds.
    from foreground_delivery import deliver

    deliver(row['id'],climb_id=target['climbId'],receipt_heads={target['climbId']:claim})
    with connect() as db:
        if done:=recorded(db,row,target,fact_id,unit):
            return done
    return 'waiting',{'reason':'guide_marked_receipt_lookup_pending','retryOn':'service_recovery'}


def admit_legacy_receipt_recovery(db):
    """Revisit older empty assembly holds with an unresolved offer envelope once."""
    if not os.environ.get(GRANT_FILE):
        return
    try:
        cfg=grant()
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return
    rows=db.execute("""SELECT j.id,u.input FROM source_import_runs j
        JOIN versions v ON v.id=j.version_id AND v.current
        JOIN units u ON u.version_id=v.id AND u.kind=%s AND u.input_key=j.input->>'offerKey'
        WHERE j.state='blocked' AND j.attempts<%s AND j.outcome->>'reason'='guide_marked_ordinary_assembly_held'
          AND j.outcome->'ordinaryErrors'='[]'::jsonb AND NOT (j.outcome ? 'markedReceiptRecoveryAdmitted')
          AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=j.id
                         AND a.action='guide_marked.legacy_receipt_recovery_admitted')
          AND EXISTS(SELECT 1 FROM climb_outbox o WHERE o.version_id=j.version_id
                AND o.climb_id=u.input#>>'{target,climbId}' AND o.state IN ('pending','waiting'))
        ORDER BY j.updated_at,j.id LIMIT 32""",(UNIT,source_imports.MAX_ATTEMPTS)).fetchall()
    for job in rows:
        offer=job['input']['offer']
        try:
            allow_route(offer,cfg)
            allow_scope(db,offer,cfg)
            row=edition(db,offer)
            fact_id=stable_id(row['id'],wire.RECIPE,digest(offer))
            if not pending_delivery(db,row,job['input']['target'],fact_id):
                continue
        except HTTPException:
            continue
        saved=db.execute("""UPDATE source_import_runs SET state='waiting',due_at=now(),
            outcome=outcome||'{"markedReceiptRecoveryAdmitted":true}'::jsonb
            WHERE id=%s AND state='blocked' AND NOT (outcome ? 'markedReceiptRecoveryAdmitted')""",(job['id'],))
        if saved.rowcount:
            audit(db,None,'guide_marked.legacy_receipt_recovery_admitted',str(job['id']),{})


def process(job):
    """Run on the existing source worker and its retry/receipt lifecycle."""
    key=job['input']['offerKey']
    try:
        with connect() as db:
            active(db)
            unit=existing(db,job['version_id'],key)
            if not unit or unit['input']['response']!={'offerKey':key,'state':'queued','reason':None,'jobId':str(job['id'])}:
                refuse('guide_marked_job_binding_invalid')
            data=unit['input']
            offer=wire.validate(data['offer'])
            if digest(offer)!=key or job['input']['step']!=wire.STEP+key:
                refuse('guide_marked_job_binding_invalid')
            cfg=grant()
            allow_route(offer,cfg)
            allow_scope(db,offer,cfg)
            row=edition(db,offer)
            fact_id=stable_id(row['id'],wire.RECIPE,key)
            target=inventory_subject(db,offer,data['target'] if db.execute('SELECT 1 FROM facts WHERE id=%s',
                                                                              (fact_id,)).fetchone() else None)
            if target!=data['target'] or proof(db,row,offer)!=(data['value'],data['pageId']):
                refuse('guide_marked_job_evidence_changed')
            if done:=recorded(db,row,target,fact_id,unit):
                return done
            state,reason=field_state(db,row,target,data['value'],fact_id)
            if state!='ready':
                return ('completed' if state=='unchanged' else 'blocked'),{'reason':reason}
            basis=sealed_source_job(db,row)
            if not basis:
                return 'waiting',{'reason':'guide_marked_waiting_for_ordinary_reader','retryOn':'service_recovery'}
        source=original(row,offer)
        owner=climb_assembly.snapshot(str(row['source_id']))
        if done:=recover_pending(row,target,fact_id,unit,owner):
            return done
        with connect() as db:
            active(db)
            row=edition(db,offer)
            if done:=recorded(db,row,target,fact_id,unit):
                return done
            public_literal_recheck(db,row,data,owner)
            if owner_result:=owner_description(owner,target,data['value']):
                state,reason=owner_result
                return ('completed' if state=='unchanged' else 'blocked'),{'reason':reason}
            if (inventory_subject(db,offer,target)!=target or sealed_source_job(db,row)!=basis or
                    proof(db,row,offer)!=(data['value'],data['pageId'])):
                refuse('guide_marked_job_evidence_changed')
            state,reason=field_state(db,row,target,data['value'],fact_id)
            if state!='ready':
                return ('completed' if state=='unchanged' else 'blocked'),{'reason':reason}
            approve(db,row,unit,target,key,fact_id)
        # Enter the same PDF worker and its ordinary preparation/assembly. The
        # original reader basis and one explicit climb keep sibling deliveries untouched.
        from foreground_boulder_guide import run as pdf_reader

        staging=blobs.root()/'staging'
        staging.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='marked-literal-',dir=staging) as temp:
            result=pdf_reader(SimpleNamespace(pdf=source,source_id=str(row['source_id']),version_id=str(row['id']),
                sha256=row['sha256'],output=Path(temp)/'result',reader_basis=basis,publication_timeout=0,
                deliver_climb=target['climbId']))
            holds=Path(temp)/'result'/'assembly-holds.json'
            matching=[]
            if holds.is_file() and holds.stat().st_size<=guide_observer.MAX_INVENTORY:
                matching=[h for h in json.loads(holds.read_bytes()) if h['climbId']==target['climbId']]
        if done:=recover_pending(row,target,fact_id,unit):
            return done
        error=result.get('error') or {}
        refusals=[r for r in result.get('delivery',{}).get('refusals',[]) if r.get('climbId')==target['climbId']]
        from .pdf_map_ocr import GuideMapOcrTimeout
        if error.get('code')==climb_assembly.AssemblerTimeout.code or GuideMapOcrTimeout.recoverable(error):
            return 'waiting',{'reason':error['code'],'retryOn':'service_recovery'}
        retry=any(r.get('retryOn')=='service_recovery' for r in refusals)
        if (retry or error.get('type') in ('ConnectError','ReadTimeout','RemoteProtocolError','ReadError','WriteError',
                                           'OperationalError','OwnerUnavailable') or
                error.get('reason')=='climb_receipt_lookup_pending'):
            return 'waiting',{'reason':'guide_marked_owner_unavailable','retryOn':'service_recovery'}
        outcome={'reason':'guide_marked_ordinary_assembly_held',
                 'ordinaryErrors':sorted({issue for hold in matching for issue in hold['errors']})}
        if (job.get('outcome') or {}).get('markedReceiptRecoveryAdmitted') is True:
            outcome['markedReceiptRecoveryAdmitted']=True
        return 'blocked',outcome
    except HTTPException as error:
        return 'blocked',{'reason':error.detail}
    except FileNotFoundError:
        return 'blocked',{'reason':'guide_marked_original_not_retained'}


def check_approval(db,version,fact):
    """A retained system fact still needs its enabled lane and final authority."""
    active(db)
    loc=fact['citation']['locator']
    bound=existing(db,version['id'],loc['offerKey'])
    if not bound:
        refuse('guide_marked_offer_not_retained')
    data=bound['input']
    offer=wire.validate(data['offer'])
    cfg=grant()
    allow_route(offer,cfg)
    allow_scope(db,offer,cfg)
    if not fact['uncertain'] or fact['verificationNote']!=wire.NOTE:
        refuse('guide_marked_authority_changed')
    row=edition(db,offer)
    target=inventory_subject(db,offer,data['target'])
    if ((target,fact['value'],fact['sourceSubjectId'],fact['citation']['sourceText'])!=
            (data['target'],data['value'],data['target']['subjectId'],offer['quote'])
            or proof(db,row,offer)!=(data['value'],data['pageId'])):
        refuse('guide_marked_approval_evidence_changed')
    state,reason=field_state(db,row,target,data['value'],stable_id(version['id'],wire.RECIPE,loc['offerKey']))
    if state!='ready':
        refuse(reason)
    owner=climb_assembly.snapshot(str(row['source_id']))
    owner_result=owner_description(owner,target,data['value'])
    if data.get('publicLiteral') is not None or owner_result:
        if not accepted(db,row,target,stable_id(version['id'],wire.RECIPE,loc['offerKey']),owner=owner):
            public_literal_recheck(db,row,data,owner)
            if owner_result:
                refuse(owner_result[1])
