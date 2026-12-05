"""Historical external findings use precisely the durable independent finding contract."""
import argparse
from hashlib import sha256
import hmac
import json
from pathlib import Path
import secrets
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import time
from urllib.parse import urlsplit,parse_qs

import replay

def prepare(a):
    from rockingest_guide_observer import external_finding as ext
    case,case_sha=replay.case_manifest(a.case);mapping=replay.json_read(a.locators);scope=replay.json_read(a.scopes)[case['id']]
    inputs=[(e,replay.resolve(e,mapping,a.repo)) for e in case['heldEvidence']]
    public_e,public_raw=next((e,x) for e,x in inputs if e['role']=='public_diagnostic')
    public=json.loads(public_raw)
    replay.need((public['sourceId'],public['editionId'],public['sourceOriginalSha256'])==
        (scope['sourceId'],scope['editionId'],case['sourceOriginalSha256']) and public['historicalProjectionSha256'] in {e['sha256'] for e,_ in inputs},
        'retained_external_source_authority_mismatch')
    # The checked historical witness is the retained pre-fix producer/owner
    # projection; never an inferred live source inventory or reference answer.
    authority={'contract':ext.AUTHORITY,'sourceId':scope['sourceId'],'editionId':scope['editionId'],
      'originalSha256':case['sourceOriginalSha256'],'sourceInventoryId':scope.get('sourceInventoryId'),
      'section':scope.get('section'),'format':a.format,'sourceSnapshotSha256':public['historicalProjectionSha256'],'kind':'retained_historical'}
    ext.authority(authority)
    stage=a.stage.absolute();replay.need(not stage.exists() and stage.parent.resolve()==stage.parent,'new_private_external_stage_required')
    stage.mkdir(mode=0o700);root=stage/'source';root.mkdir(mode=0o700);(stage/'client').mkdir(mode=0o700)
    store=root/'external-store';store.mkdir(mode=0o700)
    # Independent reviewer trust key is confined to the historical source
    # service; the broker/actor receives only normal signed evidence refs.
    issuer=secrets.token_bytes(32);key=secrets.token_bytes(32);token=secrets.token_urlsafe(48)
    replay.save(root/'issuer-key',issuer);replay.save(root/'signing-key',key);replay.save(stage/'feed-token',token.encode())
    specs=[];native={};entries=[];structured=[]
    for e,raw in inputs:
        digest=e['sha256'];replay.save(root/digest,raw)
        mime=('image/jpeg' if raw.startswith(b'\xff\xd8\xff') else 'image/png' if raw.startswith(b'\x89PNG\r\n\x1a\n') else 'application/zip' if raw.startswith(b'PK\x03\x04') else 'application/octet-stream')
        entries.append({'blobSha256':digest,'sourceSha256':digest,'bytes':len(raw),'role':e['role'],'mime':mime})
        if e['role']=='public_diagnostic':
            material=replay.diagnostic_text(raw)
            specs.append({'bytesSha256':ext.blob_digest(material),'sourceSha256':digest,'byteSize':len(material),'mime':'text/plain','role':'public_diagnostic'})
            native[ext.blob_digest(material)]=material
        elif mime.startswith('image/') and len(raw)<=ext.MAX_BLOB and len(specs)<ext.MAX_EVIDENCE:
            specs.append({'bytesSha256':digest,'sourceSha256':digest,'byteSize':len(raw),'mime':mime,'role':'source_original_image'})
            native[digest]=raw
        elif len(raw)<=365000:
            try:obj=json.loads(raw)
            except (ValueError,UnicodeError):continue
            if isinstance(obj,(dict,list)) and len(ext.canonical([*structured,obj]))<=370000:structured.append({'sha256':digest,'role':e['role'],'data':obj})
    details={'projection':{'historicalReplay':True,'historicalEvidenceClass':scope['evidenceClass'],
       'retainedObservation':public,'retainedStructuredEvidence':structured,'retainedEvidenceIndex':entries},'logs':[]}
    record={'contract':ext.RECORD,'reporterId':'historical_audit','reportType':'historical_reconstruction',
       'sourceAuthoritySha256':ext.digest(authority),'observedAt':int(time.time()),'code':scope['code'],'row':scope['row'],'view':scope.get('view'),
       'diagnosticSha256':ext.digest(details),'evidence':specs}
    ext.register(store,record,ext.sign(issuer,record),authority,native,details,trusted_keys={'historical_audit':issuer},
       verify_source=lambda witness:witness==authority and witness['sourceSnapshotSha256']==public['historicalProjectionSha256'])
    offered=ext.offer(record,authority,lambda value:ext.sign(key,value));obs=offered['observation'];marker=obs['externalFinding'];v=record['view']
    hold={'workId':obs['id'],'scope':'historical-'+marker['findingId'][:24],'sourceId':authority['sourceId'],'editionId':authority['editionId'],
       'originalSha256':authority['originalSha256'],'section':None,'inventoryId':None,'itemKey':obs['itemKey'],'row':record['row'],'view':v,'code':record['code']}
    store_manifest={str(p.relative_to(root)):replay.sha(replay.safe_file(p)) for p in sorted(store.rglob('*')) if p.is_file()}
    index={'contract':'rockingest.historical-benchmark-feed.v1','external':True,'scope':hold,'snapshot':marker['snapshot'],
       'externalFinding':marker,'entries':entries,'storeFiles':store_manifest,'recordSha256':ext.digest(record),'authoritySha256':ext.digest(authority)}
    replay.save(root/'index.json',index)
    tree=replay.baseline_repo(a.repo,case['base'],stage/'client/baseline.git')
    replay.save(stage/'client/observation.json',{'contract':'rockingest.historical-benchmark-observation.v1','baseline':case['base'],
       'baselineTree':tree,'format':a.format,'hold':hold,'refs':offered['refs'],'sourceSnapshot':marker['snapshot'],
       'evidenceClass':scope['evidenceClass'],'firstSeen':record['observedAt'],'externalFinding':marker,
       'candidateTimestampBasis':'actual_retrospective_registration_time'})
    receipt={'contract':'rockingest.historical-benchmark-prepared.v1','caseSha256':case_sha,'originalSha256':case['sourceOriginalSha256'],
       'baseline':case['base'],'baselineTree':tree,'historicalEvidenceClass':scope['evidenceClass'],'sourceIndexSha256':replay.sha(replay.safe_file(root/'index.json')),
       'clientObservationSha256':replay.sha(replay.safe_file(stage/'client/observation.json')),'nativeRefs':len(specs),'allEvidenceObjects':len(entries),
       'heldSourceObjects':[e['sha256'] for e,_ in inputs],'externalFindingId':marker['findingId'],'sourceInventoryId':authority['sourceInventoryId'],
       'providerCalls':0,'ownerWrites':0}
    replay.save(stage/'prepared.json',receipt);print(replay.canonical(receipt).decode())

def serve(a):
    from rockingest_guide_observer import external_finding as ext
    root=a.source.absolute();index=replay.json_read(root/'index.json');key=replay.safe_file(root/'signing-key',32);issuer=replay.safe_file(root/'issuer-key',32);token=replay.safe_file(a.token,256).decode()
    marker=index['externalFinding'];store=root/'external-store';keys={'historical_audit':issuer}
    for p,d in index['storeFiles'].items():replay.need(replay.sha(replay.safe_file(root/p))==d,'external_store_file_changed')
    pair=ext.selected(store,marker['sourceId'],marker['editionId'],marker['findingId'],keys)
    replay.need(pair is not None,'external_finding_store_unavailable')
    record,authority=pair;replay.need(ext.marker_for(record,authority)==marker,'external_finding_marker_changed')
    offered=ext.offer(record,authority,lambda value:ext.sign(key,value));refs={r['evidenceId']:r for r in offered['refs']}
    specs={e['id']:e for e in offered['observation']['evidence']}
    base='/guide-observer/v1/editions/'+marker['sourceId']+'/'+marker['editionId']+'/external-findings/'+marker['findingId']
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def end(self,status,data,mime='application/json',headers=None):
            self.send_response(status);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','private,no-store')
            for k,v in (headers or {}).items():self.send_header(k,v)
            self.end_headers();self.wfile.write(data)
        def denied(self,code='external_finding_scope_refused',status=403):self.end(status,replay.canonical({'error':code}))
        def do_POST(self):self.denied()
        do_PUT=do_PATCH=do_DELETE=do_POST
        def do_GET(self):
            try:
                if not hmac.compare_digest(self.headers.get('X-Guide-Observer-Token',''),token):return self.denied()
                url=urlsplit(self.path);query=parse_qs(url.query,strict_parsing=True)
                path=url.path
                mode='reader-diagnostics' if path.startswith(base+'/reader-diagnostics/') else 'evidence' if path.startswith(base+'/evidence/') else None
                if not mode:return self.denied()
                eid=path[len(base+'/'+mode+'/'):];ref=refs.get(eid);spec=specs.get(eid)
                if ref is None or spec is None:return self.denied('external_finding_unknown',404)
                if query!={'item':[ref['itemKey']],'snapshot':[marker['snapshot']]} or not hmac.compare_digest(self.headers.get('X-Guide-Evidence-Capability',''),ref['capability']):return self.denied()
                headers={'X-External-Finding-Id':marker['findingId'],'X-External-Finding-Evidence-Set-Sha256':marker['evidenceSetSha256']}
                if mode=='reader-diagnostics':
                    raw=ext.read_blob(store,record['diagnosticSha256'],ext.MAX_DIAGNOSTIC);material=json.loads(raw)
                    result={'contract':'rockingest.guide-reader-diagnostic.v1','sourceId':marker['sourceId'],'editionId':marker['editionId'],
                        'originalSha256':marker['originalSha256'],'inventoryId':None,'itemKey':ref['itemKey'],'snapshot':marker['snapshot'],
                        'projection':{**material['projection'],'externalAttribution':{'reportType':'historical_reconstruction','sourceInventoryId':authority['sourceInventoryId'],'observedAt':record['observedAt']}},'logs':material['logs']}
                    return self.end(200,replay.canonical(result),headers=headers)
                raw=ext.read_blob(store,spec['bytesSha256'])
                return self.end(200,raw,spec['mime'],{**headers,'X-Evidence-Id':eid,'X-Evidence-Sha256':spec['bytesSha256'],
                    'X-Evidence-Source-Sha256':spec['sourceSha256'],'X-Evidence-Edition-Sha256':marker['originalSha256']})
            except (OSError,ValueError,KeyError,TypeError):self.denied('external_finding_evidence_changed',409)
    server=ThreadingHTTPServer((a.host,a.port),Handler);server.daemon_threads=True;server.serve_forever(.5)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ('case','locators','scopes','repo','stage'):p.add_argument('--'+k,type=Path,required=True)
    p.add_argument('--format',choices=('website','numbered_pdf'),required=True);prepare(p.parse_args())
if __name__=='__main__':main()
