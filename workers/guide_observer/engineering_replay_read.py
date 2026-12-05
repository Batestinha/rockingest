"""Read-only independent controller for a settled ordinary replay fork."""
from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import ssl
import sys
from uuid import UUID

import engineering_full_replay as replay
import engineering_gate as gate

PAGE=50
MAX_ROWS=5000
MAX_BODY=32*1024**2


def require(value,code):
    if not value: raise ValueError(code)


def get(client,path,params=None,cap=MAX_BODY):
    with client.stream('GET',path,params=params) as response:
        require(response.status_code==200,'ordinary_authenticated_read_refused')
        parts=[];size=0
        for block in response.iter_bytes():
            size+=len(block);require(size<=cap,'ordinary_authenticated_read_bound')
            parts.append(block)
    data=b''.join(parts)
    return json.loads(data),{'status':200,'bytes':len(data),'sha256':sha256(data).hexdigest()}


def source_ledger(client,source,edition,scopes):
    found=[];pages=[];base=None;offset=0
    while True:
        page,http=get(client,'/sources/'+source+'/import-progress',
                      {'documentId':edition,'offset':offset,'limit':PAGE})
        require(page['versionId']==edition and 'entries' in page,'ordinary_source_ledger_edition_differs')
        entries=page['entries'];context={k:v for k,v in page.items() if k not in ('entries','offset','limit')}
        if base is None: base=context
        # The endpoint may include wall-clock due ages in fields; the actual
        # source is paused and no revisions/section/run can change between
        # pages. Compare stable full content other than documented age-only
        # scalar if present; no ignoring actual hold/source fields.
        require(context==base,'ordinary_source_ledger_changed_during_pagination')
        require(type(page['totalEntries']) is int and 0<=page['totalEntries']<=MAX_ROWS and len(entries)<=PAGE and
                len(found)+len(entries)<=page['totalEntries'],'ordinary_source_ledger_page_invalid')
        pages.append({'offset':offset,**http})
        found.extend(entries);offset+=len(entries)
        if offset==page['totalEntries']:break
        require(bool(entries),'ordinary_source_ledger_gap')
    require({v['section'] for v in base['sections']}==set(scopes) and len(base['sections'])==len(scopes),
            'ordinary_source_ledger_enrolled_sections_incomplete')
    require(all(r['section'] in scopes for r in found),'ordinary_source_ledger_foreign_entry')
    keys=[(r['section'],r.get('subjectId'),r.get('place'),r.get('number'),r.get('name')) for r in found]
    require(len(keys)==len(set(keys)),'ordinary_source_ledger_duplicate_entry')
    require(all(r['state'] in ('completed','blocked','superseded') for r in base['runs']),'ordinary_source_worker_not_settled')
    return {**base,'entries':found},pages


def receipts_read(client,db,source,edition):
    rows=db.execute("""SELECT id::text,climb_id,revision,payload_sha256,state,receipt,error_code
        FROM climb_outbox WHERE source_id=%s AND version_id=%s ORDER BY id LIMIT 20001""",
        (source,edition)).fetchall()
    require(len(rows)<=20000,'ordinary_receipt_roster_bound')
    receipts=[];observed=[];pending=[]
    for row in rows:
        if row['state']!='delivered':
            pending.append({'key':row['id'],'state':row['state'],'reason':row['error_code']})
            continue
        raw,http=get(client,'/v1/climbing/climb-deliveries/'+row['id']+'/receipt',
                     {'payloadSha256':row['payload_sha256']},cap=1024*1024)
        require(raw==row['receipt'] and raw['climbId']==row['climb_id'] and str(raw['revision'])==str(row['revision']) and
                raw['idempotencyKey']==row['id'] and raw['payloadSha256']==row['payload_sha256'],
                'ordinary_owner_receipt_binding_differs')
        receipts.append({'climbId':row['climb_id'],'revision':row['revision'],'payloadSha256':row['payload_sha256'],
            'idempotencyKey':row['id'],'receipt':raw})
        observed.append({'key':row['id'],**http})
    return receipts,observed,pending


def capture(args):
    import httpx
    import psycopg
    from psycopg.rows import dict_row
    from rockingest_engine.db import database_url
    root=replay.review.checked_directory(args.root.absolute())
    case=json.loads(args.case.read_bytes())
    source=str(UUID(case['sourceId']));edition=str(UUID(case['editionId']));run_id=case['runId']
    bind={k:case[k] for k in ('runId','sourceId','editionId','originalSha256','commit','tree')}
    actor=str(UUID(args.actor));ca=ssl.create_default_context(cafile=str(args.ca))
    engine_headers={'x-engine-token':args.engine_token.read_text().strip(),'x-engine-actor':actor}
    owner_headers={'authorization':'Bearer '+args.owner_token.read_text().strip()}
    with closing(psycopg.connect(database_url(),row_factory=dict_row,autocommit=True,
                 options='-c default_transaction_read_only=on -c statement_timeout=10000')) as db:
        check=db.execute("""SELECT current_setting('rockingest.qualification',true) lane,
            (SELECT paused FROM settings WHERE id=1) paused,
            (SELECT count(*) FROM versions WHERE id=%s AND source_id=%s AND current AND sha256=%s) edition""",
            (edition,source,case['originalSha256'])).fetchone()
        require(check=={'lane':'foreground','paused':True,'edition':1},'ordinary_readback_not_frozen_current_private_source')
        with httpx.Client(base_url='http://intake-client:4105',headers=engine_headers,timeout=90,
                          follow_redirects=False,trust_env=False) as engine, httpx.Client(
                base_url='https://owner:8443',headers=owner_headers,timeout=35,follow_redirects=False,
                trust_env=False,verify=ca) as owner:
            ledger,pages=source_ledger(engine,source,edition,args.sections)
            owner_doc,owner_http=get(owner,'/v1/climbing/sources/'+source+'/assembly-snapshot')
            require(owner_doc['sourceId']==source and isinstance(owner_doc['heads'],list) and isinstance(owner_doc['records'],list),
                    'ordinary_owner_snapshot_scope_differs')
            receipts,http,pending=receipts_read(owner,db,source,edition)
            # Independently retain actual producer receipts matched against
            # authenticated owner lookup, including non-delivered source seals
            # in a separate accounting record.
            artifacts={k:replay.put(root,'physical-'+k+'-'+run_id,v) for k,v in
                       (('ledger',ledger),('owner',owner_doc),('receipts',receipts))}
            raw=replay.put(root,'physical-http-census-'+run_id,{'bind':bind,'ledgerPages':pages,
                'owner':owner_http,'receiptReads':http,'nonDeliveredSeals':pending})
            readback={'contract':'rockingest.independent-owner-readback-http.v1','bind':bind,'status':200,
                      **{k+'Sha256':v['sha256'] for k,v in artifacts.items()},'entryCount':len(ledger['entries']),
                      'receiptCount':len(receipts),'rawHttpCensus':raw}
            print(gate.canonical({**artifacts,'readback':replay.put(root,'physical-readback-'+run_id,readback),
                'httpCensus':raw,'entries':len(ledger['entries']),'receiptsCount':len(receipts)}).decode())


def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);p.add_argument('--case',type=Path,required=True)
    for x in ('engine-token','owner-token','ca'):p.add_argument('--'+x,type=Path,required=True)
    p.add_argument('--actor',required=True);p.add_argument('--sections',nargs='+',required=True)
    args=p.parse_args()
    try:capture(args);return 0
    except ValueError as exc:
        s=str(exc);print(gate.canonical({'error':s if s.startswith('ordinary_') and len(s)<120 else 'ordinary_authenticated_read_failed'}).decode(),file=sys.stderr)
    except Exception:
        print(gate.canonical({'error':'ordinary_authenticated_read_failed'}).decode(),file=sys.stderr)
    return 2


if __name__=='__main__':
    raise SystemExit(main())
