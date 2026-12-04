"""Run and observe the deterministic reader for a registered numbered PDF."""
import json
import time

from . import blobs, climb_assembly
from .climb_pdf_resume import LegacyTimeoutBasis, TextOnlyReaderBasis
from .db import connect
from .pdf_map_ocr import GuideMapOcrTimeout
from .source_imports import submit


ARTIFACT_LIMIT = 64*1024**2
LEGACY_DELIVERY_PHASE = 'deliver sealed climbs and reconcile receipts'


def legacy_timeout_basis(db,row,reader_basis):
    """Prove the immediately superseded delivery hold from the same PDF bytes."""
    previous=db.execute("""SELECT basis,outcome FROM source_import_runs
        WHERE version_id=%s AND state='superseded' AND input->>'step'='numbered_pdf'
        AND input->>'sha256'=%s AND attempts>0 AND basis<>%s
        ORDER BY updated_at DESC,id DESC LIMIT 1""",(row['id'],row['sha256'],reader_basis)).fetchone()
    if not previous or not (outcome:=previous['outcome']) or outcome.get('retryOn')!='source_reader_or_publication_change':
        return reader_basis
    error=outcome.get('errors') or {}
    if error.get('phase')!=LEGACY_DELIVERY_PHASE or error.get('type')!='TimeoutExpired' or 'code' in error:
        return reader_basis
    sha=(outcome.get('artifacts') or {}).get('run.json')
    if not isinstance(sha,str):
        return reader_basis
    try:
        if blobs.path(sha).stat().st_size>ARTIFACT_LIMIT:
            return reader_basis
        report=json.loads(blobs.read(sha))
    except (OSError,ValueError,RuntimeError):
        return reader_basis
    if (not isinstance(report,dict) or report.get('error')!=error or report.get('status')!='incomplete'
            or report.get('originalSha256')!=row['sha256'] or report.get('versionId')!=str(row['id'])
            or report.get('sourceId')!=str(row['source_id'])):
        return reader_basis
    # A legacy subprocess failure is not diagnosed as an assembler timeout.
    # Use its basis only to test otherwise identical, already accepted evidence.
    return LegacyTimeoutBasis(reader_basis,previous['basis'])


def unchanged_text_basis(db,row,reader_basis):
    """Keep accepted heads across a reader change only when the exact whole-text proof is reproduced."""
    previous=db.execute("""SELECT basis,outcome FROM source_import_runs
        WHERE version_id=%s AND state='superseded' AND input->>'step'='numbered_pdf' AND input->>'sha256'=%s
        AND outcome->>'readerStatus' IN ('delivered_to_owner','delivered') AND basis<>%s
        ORDER BY updated_at DESC,id DESC LIMIT 1""",(row['id'],row['sha256'],reader_basis)).fetchone()
    if not previous or not isinstance(artifact:=(previous['outcome'].get('artifacts') or {}).get('run.json'),str):
        return reader_basis
    try:
        if blobs.path(artifact).stat().st_size>ARTIFACT_LIMIT:
            return reader_basis
        report=json.loads(blobs.read(artifact))
    except (OSError,ValueError,RuntimeError):
        return reader_basis
    if (not isinstance(report,dict) or report.get('error') or report.get('readbackError')
            or report.get('versionId')!=str(row['id']) or report.get('sourceId')!=str(row['source_id'])
            or report.get('originalSha256')!=row['sha256']):
        return reader_basis
    context=report.get('context') or {}
    proof=(context.get('letteredTextOnly') or {}).get('sha256')
    if proof and not context.get('accessHold'):
        return TextOnlyReaderBasis(reader_basis,previous['basis'],proof)
    return reader_basis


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
    if reader_basis:
        with connect() as db:
            args.reader_basis=legacy_timeout_basis(db,row,reader_basis)
            if args.reader_basis==reader_basis:
                args.reader_basis=unchanged_text_basis(db,row,reader_basis)
    args.output=out/'result'
    args.deliver_climb=None
    args.publication_timeout=0
    result=pdf_reader(args)
    artifacts={}
    for name in ('run.json','source-reading.json','owner-before.json','owner-after.json'):
        path=args.output/name
        if path.is_file():
            with path.open('rb') as stream:
                artifacts[name]=blobs.put_stream(stream,ARTIFACT_LIMIT)
    if result.get('awaitingPublicationIds'):
        with connect() as db:
            submit(db,row['id'],'pdf_publication',expectedClimbIds=result['awaitingPublicationIds'])
        return 'completed',{'readerStatus':'delivered_to_owner','publication':'pdf_publication','artifacts':artifacts}
    if result['status']=='delivered':
        with connect() as db:
            submit(db,row['id'],'publication:numbered PDF',section='numbered PDF')
        return 'completed',{'readerStatus':'delivered','publication':'awaiting_comparison','artifacts':artifacts}
    error=result.get('error') or result.get('readbackError') or {}
    if error.get('code')==climb_assembly.AssemblerTimeout.code or GuideMapOcrTimeout.recoverable(error):
        return 'waiting',{'reason':error['code'],'retryOn':'service_recovery','readerStatus':result['status'],
                          'errors':error,'artifacts':artifacts}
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
