"""Run and observe the deterministic reader for a registered numbered PDF."""
import time

from . import blobs, climb_assembly
from .db import connect
from .source_imports import submit


def publication(row,job):
    data=job['input']
    sha=row['sha256']
    from foreground_boulder_guide import owner_outcomes
    previous=job.get('outcome') or {}
    deadline=previous.get('deadlineUnix',time.time()+48*3600)
    if time.time()>=deadline:
        return 'blocked',{**previous,'reason':'receiver_publication_deadline','retryOn':'publication_change'}
    etag,snapshot=climb_assembly.changed_snapshot(str(row['source_id']),previous.get('etag'))
    if snapshot is None:
        return 'waiting',{**previous,'advanced':False}
    outcome=owner_outcomes(snapshot,row['id'],sha)
    with connect() as db:
        climb_assembly.reconcile_inventory(db,row,snapshot)
    ids={v['id'] for v in snapshot['imports']}
    if ids==set(data['expectedClimbIds']) and not outcome['awaitingVerification']:
        with connect() as db:
            submit(db,row['id'],'publication:numbered PDF',section='numbered PDF')
        return 'completed',{**outcome,'publication':'awaiting_comparison'}
    old_ids=previous.get('pendingClimbIds')
    return 'waiting',{**outcome,'advanced':old_ids is not None and set(outcome['pendingClimbIds'])<set(old_ids),
                      'reason':'receiver_publication_pending','retryAfterSeconds':60,'retryOn':'publication_change',
                      'etag':etag,'deadlineUnix':deadline}


def read(row,args,path,out,*,reader_basis=None):
    from foreground_boulder_guide import run as pdf_reader
    args.pdf=path
    args.reader_basis=reader_basis
    args.output=out/'result'
    args.deliver_climb=None
    args.publication_timeout=0
    result=pdf_reader(args)
    artifacts={}
    for name in ('run.json','source-reading.json','owner-before.json','owner-after.json'):
        path=args.output/name
        if path.is_file():
            with path.open('rb') as stream:
                artifacts[name]=blobs.put_stream(stream,64*1024**2)
    if result.get('awaitingPublicationIds'):
        with connect() as db:
            submit(db,row['id'],'pdf_publication',expectedClimbIds=result['awaitingPublicationIds'])
        return 'completed',{'readerStatus':'delivered_to_owner','publication':'pdf_publication','artifacts':artifacts}
    if result['status']=='delivered':
        with connect() as db:
            submit(db,row['id'],'publication:numbered PDF',section='numbered PDF')
        return 'completed',{'readerStatus':'delivered','publication':'awaiting_comparison','artifacts':artifacts}
    error=result.get('error') or result.get('readbackError') or {}
    if (error.get('type')=='OwnerUnavailable' or (error.get('reason')=='climb_identity_unavailable'
            and str(error.get('detail') or '').startswith('http_5'))):
        return 'waiting',{'reason':error,'retryOn':'service_recovery','artifacts':artifacts,
                          'disconnectedPeer':'ROCKDB_APPROVED_DELIVERY_ORIGIN'}
    if error.get('type') in ('ConnectError','ReadTimeout','OperationalError') or error.get('reason')=='source archival has not finished':
        return 'waiting',{'reason':error,'retryOn':'service_recovery','artifacts':artifacts}
    refusals=result.get('delivery',{}).get('refusals',[])
    retrying=any(r.get('retryOn')=='service_recovery' for r in refusals)
    return ('waiting' if retrying else 'blocked'),{
        'reason':error.get('reason') or ('delivery_service_unavailable' if retrying else 'source_requirements_outstanding'),
        'readerStatus':result['status'],'errors':error,
        'assembly':result.get('assembly'),'owner':result.get('owner'),'refusals':refusals,
        'artifacts':artifacts,'retryOn':'service_recovery' if retrying else 'source_reader_or_publication_change'}
