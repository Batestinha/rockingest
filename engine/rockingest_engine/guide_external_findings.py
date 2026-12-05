"""Optional read-only independently attributed external finding feed.

The checker supplies signed observations to a separate private store. This
router cannot register findings, mutate owner state or grant wider source access.
"""
import json
import os
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter,HTTPException,Query,Request
from fastapi.responses import Response

from . import guide_observer as observer

router=APIRouter(prefix=observer.PREFIX)
BASE='/editions/{source}/{edition}/external-findings'
HASH='^[a-f0-9]{64}$'

def configured():
    root=os.environ.get('GUIDE_EXTERNAL_FINDINGS_ROOT')
    key_file=os.environ.get('GUIDE_EXTERNAL_FINDINGS_KEYS_FILE')
    if not root or not key_file:raise HTTPException(404,'external_finding_feed_disabled')
    global ext
    try:
        from rockingest_guide_observer import external_finding as ext
        key_path=Path(key_file)
        meta=key_path.stat()
        if meta.st_mode & 0o077 or meta.st_uid not in (0,os.geteuid()):raise ext.Invalid('external_finding_reporter_permissions')
        keys=json.loads(ext.load_private(key_path,32*1024))
        if not isinstance(keys,dict) or not 1<=len(keys)<=64 or not all(ext.matches(ext.REPORTER,k) and ext.matches(ext.SHA,v) for k,v in keys.items()):
            raise ext.Invalid('external_finding_reporter_config')
        return ext.private_root(Path(root)),{k:bytes.fromhex(v) for k,v in keys.items()}
    except (OSError,ValueError,TypeError,ImportError):
        raise HTTPException(503,'external_finding_feed_unavailable') from None

def source_authority(db,row,inventory):
    status=observer.edition_state(row)
    if status!='ready' and status!='awaiting_inventory' or not row['capture_closed']:
        raise ext.Invalid('external_finding_source_not_closed')
    format_name={'application/pdf':'numbered_pdf','application/zip':'website'}.get(row['media_type'])
    if not format_name:raise ext.Invalid('external_finding_source_format')
    source,edition=str(row['source_id']),str(row['id'])
    core={'sourceId':source,'editionId':edition,'originalSha256':row['sha256'],'sourceInventoryId':inventory,
          'section':None,'format':format_name,'kind':'current_edition'}
    inventory_basis=None
    if inventory is not None:
        bound=observer.bound_inventory(db,UUID(edition),UUID(inventory))
        core['section']=bound['section']
        inventory_basis={'basis':bound['basis'],'stage':bound['stage'],'count':bound['count']}
    return {'contract':ext.AUTHORITY,**core,'sourceSnapshotSha256':ext.digest([core,inventory_basis])}

def current_binding(db,row,record,a):
    if record['reportType']!='current_verified' or a['kind']!='current_edition':
        return False
    try:return source_authority(db,row,a['sourceInventoryId'])==a
    except (HTTPException,ext.Invalid):return False

@router.get(BASE)
def findings(request:Request,source:UUID,edition:UUID,offset:int=Query(0,ge=0,le=512),
             limit:int=Query(16,ge=1,le=16),snapshot:str|None=Query(None,pattern=HASH)):
    root,keys=configured()
    try:
        with observer.reading() as db:
            row=observer.current(db,request,source,edition)
            pairs=[];authorities={}
            for record,a in ext.listed(root,str(source),str(edition),keys):
                if record['reportType']!='current_verified' or a['kind']!='current_edition':continue
                inv=a['sourceInventoryId']
                if inv not in authorities:
                    try:authorities[inv]=source_authority(db,row,inv)
                    except (HTTPException,ext.Invalid):authorities[inv]=None
                if authorities[inv]==a:pairs.append((record,a))
        items=[ext.offer(record,a,lambda x:observer.sign(request,x)) for record,a in pairs]
        basis=ext.digest([item['observation']['externalFinding'] for item in items])
        if offset and snapshot is None or snapshot is not None and snapshot!=basis:raise HTTPException(409,'external_finding_snapshot_changed')
        return {**observer.window(items,offset,limit),'snapshot':basis}
    except (OSError,ValueError,TypeError,KeyError):
        raise HTTPException(503,'external_finding_feed_unavailable') from None

def scoped(request,source,edition,finding_id,evidence_id,item,snapshot):
    root,keys=configured()
    try:
        with observer.reading() as db:
            row=observer.current(db,request,source,edition)
            pair=ext.selected(root,str(source),str(edition),finding_id,keys)
            if pair is None:raise HTTPException(404,'external_finding_unknown')
            record,a=pair
            if not current_binding(db,row,record,a):raise HTTPException(409,'external_finding_source_changed')
        marker=ext.marker_for(record,a)
        offered=ext.offer(record,a,lambda x:observer.sign(request,x))
        e=next((e for e in offered['observation']['evidence'] if e['id']==evidence_id),None)
        cap=observer.open_capability(request)
        scope=[ext.MARKER,finding_id,str(source),str(edition),a['originalSha256'],item,evidence_id,snapshot,marker['evidenceSetSha256']]
        if e is None or offered['observation']['itemKey']!=item or marker['snapshot']!=snapshot or cap!={'scope':scope}:
            raise HTTPException(403,'external_finding_evidence_refused')
        return root,record,a,marker,e
    except (OSError,ValueError,TypeError,KeyError):
        raise HTTPException(503,'external_finding_feed_unavailable') from None

def headers(marker):
    return {'X-External-Finding-Id':marker['findingId'],'X-External-Finding-Evidence-Set-Sha256':marker['evidenceSetSha256']}

@router.get(BASE+'/{finding_id}/evidence/{evidence_id}')
def evidence(request:Request,source:UUID,edition:UUID,finding_id:str,evidence_id:str,
             item:str=Query(pattern=HASH),snapshot:str=Query(pattern=HASH)):
    root,record,a,marker,e=scoped(request,source,edition,finding_id,evidence_id,item,snapshot)
    try:
        raw=ext.read_blob(root,e['bytesSha256'])
        if len(raw)!=e['byteSize']:raise ext.Invalid('external_finding_evidence_changed')
    except (OSError,ValueError):raise HTTPException(409,'external_finding_evidence_changed') from None
    return Response(raw,media_type=e['mime'],headers={**headers(marker),'X-Evidence-Id':evidence_id,
      'X-Evidence-Sha256':e['bytesSha256'],'X-Evidence-Source-Sha256':e['sourceSha256'],'X-Evidence-Edition-Sha256':a['originalSha256']})

@router.get(BASE+'/{finding_id}/reader-diagnostics/{evidence_id}')
def diagnostic(request:Request,source:UUID,edition:UUID,finding_id:str,evidence_id:str,
               item:str=Query(pattern=HASH),snapshot:str=Query(pattern=HASH)):
    root,record,a,marker,e=scoped(request,source,edition,finding_id,evidence_id,item,snapshot)
    try:
        material=json.loads(ext.read_blob(root,record['diagnosticSha256'],ext.MAX_DIAGNOSTIC))
        ext.clean_projection(material)
        projection={'externalAttribution':{'reporterId':record['reporterId'],'reportType':record['reportType'],
            'observedAt':record['observedAt'],'sourceInventoryId':a['sourceInventoryId'],'sourceSnapshotSha256':a['sourceSnapshotSha256']},
            'checkedSource':material['projection']}
        body={'contract':'rockingest.guide-reader-diagnostic.v1','sourceId':str(source),'editionId':str(edition),
            'originalSha256':a['originalSha256'],'inventoryId':None,'itemKey':item,'snapshot':snapshot,'projection':projection,'logs':material['logs']}
        raw=ext.canonical(body)
        if len(raw)>512*1024:raise ext.Invalid('external_finding_diagnostic_bound')
    except (OSError,ValueError,KeyError):raise HTTPException(409,'external_finding_diagnostic_changed') from None
    return Response(raw,media_type='application/json',headers=headers(marker))


def main():
    """Trusted independent checker's local intake, never a public write API."""
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='action',required=True)
    p=sub.add_parser('authority');p.add_argument('--source',required=True);p.add_argument('--edition',required=True);p.add_argument('--inventory')
    p=sub.add_parser('register')
    for k in ('record','authority','projection','signature','blob-directory'):p.add_argument('--'+k,type=Path,required=True)
    p=sub.add_parser('resolve')
    for k in ('proof','signature','proof-bytes'):p.add_argument('--'+k,type=Path,required=True)
    a=parser.parse_args();root,keys=configured()
    def document(path,cap=ext.MAX_DIAGNOSTIC):return json.loads(ext.load_private(path,cap))
    if a.action=='authority':
        with observer.reading() as db:
            row=observer.edition_row(db,UUID(a.source),UUID(a.edition))
            if row is None:raise ext.Invalid('external_finding_source_unknown')
            result=source_authority(db,row,a.inventory)
    elif a.action=='register':
        record,authority,projection=document(a.record),document(a.authority),document(a.projection)
        signature=ext.load_private(a.signature,128).decode('ascii').strip()
        ext.valid_record(record,authority)
        if authority['kind']!='current_edition':raise ext.Invalid('historical_finding_not_live_intake')
        if a.blob_directory.name!='blobs':raise ext.Invalid('external_finding_blob_directory')
        ext.private_root(a.blob_directory)
        blobs={e['bytesSha256']:ext.read_blob(a.blob_directory.parent,e['bytesSha256']) for e in record['evidence']}
        def verify_source(witness):
            with observer.reading() as db:
                row=observer.edition_row(db,UUID(witness['sourceId']),UUID(witness['editionId']))
                return row is not None and source_authority(db,row,witness['sourceInventoryId'])==witness
        result=ext.register(root,record,signature,authority,blobs,projection,trusted_keys=keys,verify_source=verify_source)
    else:
        proof=document(a.proof);signature=ext.load_private(a.signature,128).decode('ascii').strip()
        raw=ext.load_private(a.proof_bytes,ext.MAX_DIAGNOSTIC)
        result={'resolved':ext.resolve(root,proof,signature,trusted_keys=keys,proof_bytes=raw,verify_proof=lambda expected:ext.blob_digest(raw)==expected)}
    print(ext.canonical(result).decode())
if __name__=='__main__':main()
