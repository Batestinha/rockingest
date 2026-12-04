"""Observe an acknowledged marked claim separately from the owner's effective record."""
import os
import time

import httpx

from . import climb_assembly, fact_revisions, guide_marked_reconciliation
from . import guide_literal_offer as wire
from .db import connect
from .delivery import token


def snapshot(source):
    """Keep replay bounded even when the owner cannot report publication."""
    origin=os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN']
    address=origin.rstrip('/')+'/v1/climbing/sources/'+source+'/assembly-snapshot'
    headers={'authorization':'Bearer '+token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')}
    end=time.monotonic()+5
    with httpx.Client(timeout=2,follow_redirects=False) as client, client.stream('GET',address,headers=headers) as response:
        response.raise_for_status()
        raw=bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            raw.extend(chunk)
            if len(raw)>32*1024**2 or time.monotonic()>=end:
                raise ValueError('guide_marked_publication_snapshot_limit')
    return climb_assembly._snapshot_body(source,raw)


def mark_matches(claim,value,source,target,record):
    if not isinstance(claim,dict) or not record:
        return False
    expected={'field':'description','reason':'DOUBTFUL','note':wire.NOTE}
    mark=any({k:v for k,v in mark.items() if k!='since'}==expected for mark in claim.get('unverified',[]))
    return bool(mark and claim.get('key')==f'rocksuite:{source}:{target["climbId"]}'
                and claim.get('withdrawn') is False and claim.get('revision')==record['revision']
                and claim.get('fields',{}).get('description')==value
                and set(claim.get('claimIds',[]))==set(record['evidenceIds']))


def outcome(owner,target,value,payload):
    unknown={'state':'unconfirmed','effectiveDescription':'unconfirmed'}
    source=payload['sourceId']
    climb=target['climbId']
    if owner.get('sourceId')!=source:
        return unknown
    heads=[head for head in owner['heads'] if head['climb_id']==climb]
    states=[state for state in owner['records'] if state['record']['id']==climb]
    if len(heads)!=1 or len(states)!=1:
        return unknown
    head,state=heads[0],states[0]
    head_id=head['revision_id']
    if not wire.identifier(head_id):
        return unknown
    shown=state['record']['description']
    display='offer_value' if shown==value else 'different_value' if shown else 'empty'
    summary={'effectiveDescription':display,'currentOwnerRevisionId':head_id}
    if head['operation']=='WITHDRAW':
        return {'state':'withdrawn',**summary}
    if head_id!=payload['revisionId']:
        return {'state':'replaced',**summary}
    if head['operation']!='UPSERT' or str(head['revision'])!=str(payload['revision']):
        return unknown
    records=[record for record in payload['records'] if record['id']==climb]
    if len(records)!=1:
        return unknown
    record=records[0]
    pending=state.get('pendingUpdate') or {}
    if (pending.get('requestId')==payload['assembly']['id'] and
            mark_matches(pending.get('contribution'),value,source,target,record)):
        return {'state':'pending_human_review','pendingRequestId':pending['requestId'],**summary}
    if any(mark_matches(claim,value,source,target,record) for claim in state.get('contributions',[])):
        if display!='offer_value':
            return {'state':'accepted_not_displayed',**summary}
        marks=(state['record'].get('verification') or {}).get('unverified',[])
        verified=[mark for mark in marks if mark['field']=='description']
        if any(source in mark['sourceIds'] for mark in verified):
            return {'state':'displayed_marked',**summary}
        if not verified:
            return {'state':'displayed_unmarked',**summary}
        return {'state':'displayed_other_mark',**summary}
    return unknown


def reader_outcome(db,version,target,receipt,value):
    original=receipt['factRevisionId']
    for pair in guide_marked_reconciliation.pairs(db,version,[target['subjectId']]):
        if str(pair['marked_revision'])==original:
            _,identifier=guide_marked_reconciliation.key_for(version,guide_marked_reconciliation.observation(pair))
            stored=db.execute('SELECT input FROM units WHERE id=%s',(identifier,)).fetchone()
            return {'state':'disagreed','readerRevisionId':str(pair['reader_revision']),
                    **({'engineeringItemId':identifier} if stored else {})}
    observation=db.execute('SELECT observation_id FROM source_fact_revisions WHERE id=%s',(original,)).fetchone()
    current=fact_revisions.latest_approved(db,observation['observation_id']) if observation else None
    if current and str(current['id'])!=original:
        authored=current['payload']
        if (authored['sourceVersionId']==str(version) and authored['value']==value and not authored['uncertain']
                and authored['operation']=='upsert' and authored['derivation']['recipe'].split('/',1)[0]==
                guide_marked_reconciliation.NATIVE_RECIPE):
            return {'state':'agreed','readerRevisionId':str(current['id'])}
        return {'state':'replaced','readerRevisionId':str(current['id'])}
    return {'state':'pending'}


def readback(data,receipt):
    offer=data['offer']
    with connect() as db:
        row=db.execute("""SELECT payload,receipt FROM climb_outbox WHERE id=%s AND source_id=%s AND version_id=%s
            AND state='delivered' AND payload_sha256=%s AND payload->>'revisionId'=%s""",
            (receipt['deliveryId'],offer['sourceId'],offer['editionId'],receipt['payloadSha256'],receipt['revisionId'])).fetchone()
        reader=reader_outcome(db,offer['editionId'],data['target'],receipt,data['value']) if row else None
    unknown={'state':'unconfirmed','effectiveDescription':'unconfirmed'}
    if not row:
        return {'ownerPublication':unknown,'audiencePublication':'not_observed'}
    owner_receipt=row['receipt'] or {}
    extra={}
    if wire.identifier(owner_receipt.get('id')):
        extra['receiptId']=owner_receipt['id']
    try:
        owner=snapshot(offer['sourceId'])
        publication=outcome(owner,data['target'],data['value'],row['payload'])
    except (httpx.HTTPError,ValueError,TypeError,KeyError,AttributeError,RuntimeError,OSError):
        publication=unknown
    return {'ownerPublication':publication,'readerReconciliation':reader,'audiencePublication':'not_observed',**extra}
