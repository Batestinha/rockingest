"""Historical source benchmark: trusted replay of retained evidence, stock native broker.

Not ordinary intake or a current producer API. No database, owner, marked write,
source mutation, model credentials, target patch, or checker input is used here.
The historical adapter signs only admitted immutable bytes. The operator chooses
one historical case and the stock commissioned consumer performs the native turn.
"""
import argparse,hashlib,hmac,inspect,json,os,re,secrets,stat,subprocess,time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
from zipfile import ZipFile

HASH=re.compile(r'[a-f0-9]{64}\Z');OID=re.compile(r'[a-f0-9]{40}\Z')
CONTRACT='rockingest.engineering-benchmark-case.v1'
PROFILE='reader-source-mapping-v1'
MAX_BLOB=64*1024**2; MAX_CHUNK=64*1024; MAX_NATIVE_TEXT=16000

def need(v,r):
    if not v:raise ValueError(r)
def sha(b):return hashlib.sha256(b).hexdigest()
def canonical(v):return json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
def digest(v):return sha(canonical(v))
def safe_file(p,cap=MAX_BLOB):
    p=Path(p).absolute();s=p.lstat()
    need(p==p.resolve(strict=True) and stat.S_ISREG(s.st_mode) and 0<s.st_size<=cap,'retained_file_scope_or_size')
    raw=p.read_bytes();need(len(raw)==s.st_size,'retained_file_changed')
    return raw
def save(path,data,mode=0o400):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,mode)
    with os.fdopen(fd,'wb') as f:f.write(data if isinstance(data,bytes) else canonical(data)+b'\n');f.flush();os.fsync(f.fileno())
def json_read(p):return json.loads(safe_file(p))
def resolve(e,mapping,repo):
    need(set(e)=={'locator','sha256','role'} and HASH.fullmatch(e['sha256']),'bad_evidence_pin')
    key=e['sha256'];loc=e['locator']
    if loc=='sha256:'+key:
        m=mapping[key];need(isinstance(m,dict) and set(m)=={'path','bytes'} and type(m['bytes']) is int,'bad_retained_locator')
        p=Path(m['path']);need(p.is_absolute(),'retained_locator_must_be_absolute')
        raw=safe_file(p);need(len(raw)==m['bytes'],'retained_size_changed')
    elif loc.startswith('repo:'):
        rel=Path(loc[5:]);need(not rel.is_absolute() and '..' not in rel.parts and not any(x in ('checks','gold','baselines') for x in rel.parts),'unsafe_repo_locator')
        p=repo/rel;need(p.resolve(strict=True).is_relative_to(repo.resolve(strict=True)),'source_locator_escape')
        raw=safe_file(p)
    else:raise ValueError('unknown_portable_locator')
    need(sha(raw)==key,'retained_evidence_digest_changed')
    return raw
def case_manifest(path):
    raw=safe_file(path,65536);v=json.loads(raw)
    need(set(v)=={'contract','id','base','sourceOriginalSha256','heldEvidence','observedSymptom'} and v['contract']==CONTRACT and OID.fullmatch(v['base']) and HASH.fullmatch(v['sourceOriginalSha256']) and 1<=len(v['heldEvidence'])<=32,'historical_case_invalid')
    need(sum(e['role']=='public_diagnostic' for e in v['heldEvidence'])==1,'missing_public_diagnostic')
    need(not any('expected' in e['role'] or 'check' in e['role'] or 'fix' in e['role'] and not 'pre_fix' in e['role'] for e in v['heldEvidence']),'checker_only_evidence_disallowed')
    return v,sha(raw)
def git(repo,*args,timeout=60):
    env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent','LANG':'C','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0','GIT_NO_LAZY_FETCH':'1','GIT_ALLOW_PROTOCOL':'file'}
    return subprocess.check_output(['/usr/bin/git','--no-replace-objects','-C',str(repo),'-c','gc.auto=0','-c','fetch.writeCommitGraph=false','-c','core.hooksPath=/dev/null',*args],env=env,timeout=timeout,stderr=subprocess.DEVNULL).strip()
def baseline_repo(source,base,dest):
    need(not dest.exists() and source.resolve(strict=True)==source and OID.fullmatch(base),'baseline_path')
    # Fetch only the historic commit and its tree into a new shallow bare
    # store. No source remotes, future fixes, alternates, refs or checkout.
    need(git(source,'rev-parse',base+'^{commit}').decode()==base,'baseline_missing')
    dest.mkdir(mode=0o700)
    git(dest,'init','--bare')
    git(dest,'fetch','--depth=1','--no-tags','--no-recurse-submodules','--no-auto-gc',str(source),base+':refs/heads/baseline')
    need(git(dest,'for-each-ref','--format=%(refname):%(objectname)').decode()=='refs/heads/baseline:'+base and not git(dest,'remote') and not (dest/'objects/info/alternates').exists(),'historical_repository_not_isolated')
    return git(dest,'rev-parse',base+'^{tree}').decode()
def diagnostic_text(raw):
    """Project a bounded neutral first-line report; retain exact full blob for reads."""
    try:v=json.loads(raw)
    except ValueError:return raw[:MAX_NATIVE_TEXT].decode('utf-8','ignore').encode()
    if len(raw)<=MAX_NATIVE_TEXT:return raw
    # Keep every observed grade row, not a correctness-filtered selection.
    result=[v.get('observedSymptom','Historical retained diagnostic')]
    for subject in v.get('subjects',[]):
        if 'catalogue' in subject:
            cat=subject['catalogue'];rows=cat.get('sourceRows',[])
            fields=[x.get('fields',{}) for x in rows]
            item={'place':cat.get('place'),'number':cat.get('number'),'name':cat.get('name'),
                  'literalSourceFields':fields,'ownerGradeContributions':subject.get('ownerGradeContributions'),
                  'ownerRecordDisplayedGrade':subject.get('ownerRecordDisplayedGrade')}
        else:
            item={k:subject[k] for k in ('place','number','name','slot','printedViewNumber','trace','sourceSubjectId') if k in subject}
            item['issueCodes']=[v.get('code') for v in subject.get('issues',[]) if isinstance(v,dict)]
            if isinstance(subject.get('printedKeyRow'),dict):
                item['literalPrintedKey']={k:subject['printedKeyRow'][k] for k in ('number','name','grade','text') if k in subject['printedKeyRow']}
        result.append(json.dumps(item,ensure_ascii=False,separators=(',',':')))
    text=('\n'.join(result)+'\n').encode()
    need(len(text)<=MAX_NATIVE_TEXT,'historical_diagnostic_needs_bounded_partition')
    return text
def prepare(a):
    case,case_sha=case_manifest(a.case);m=json_read(a.locators);scopes=json_read(a.scopes)
    s=scopes[case['id']]
    need(s['originalSha256']==case['sourceOriginalSha256'] and HASH.fullmatch(s['authoritySha256']),'historical_scope_mismatch')
    from uuid import UUID
    for k in ('sourceId','editionId','inventoryId'):need(str(UUID(s[k]))==s[k],'invalid_historical_scope_uuid')
    stage=a.stage.absolute();need(not stage.exists() and stage.parent.resolve(strict=True)==stage.parent,'new_private_stage_required')
    # Check all inputs before creating the new stage.
    inputs=[(e,resolve(e,m,a.repo)) for e in case['heldEvidence']]
    stage.mkdir(mode=0o700);(stage/'source').mkdir(mode=0o700);(stage/'client').mkdir(mode=0o700)
    identity=digest(['historical-observation-v1',case_sha,s['sourceId'],s['editionId'],s['inventoryId'],s['section'],s['authoritySha256']])
    item=s.get('actualItemKey') or digest(['historical-observation-item',identity])
    work=digest(['historical-benchmark-work',identity,item])
    snapshot=digest(['historical-evidence-snapshot',identity,[e['sha256'] for e,_ in inputs]])
    hold={k:s[k] for k in ('sourceId','editionId','inventoryId','section','originalSha256','row','view','code')}
    hold.update(workId=work,itemKey=item,scope='historical-'+identity[:24])
    feed_token=secrets.token_urlsafe(48);key=secrets.token_bytes(32)
    save(stage/'feed-token',feed_token.encode());save(stage/'source/signing-key',key)
    entries=[];native=[]
    for e,raw in inputs:
        keysha=e['sha256'];save(stage/'source'/keysha,raw)
        mime='image/jpeg' if raw.startswith(b'\xff\xd8\xff') else 'image/png' if raw.startswith(b'\x89PNG\r\n\x1a\n') else 'application/zip' if raw.startswith(b'PK\x03\x04') else 'text/plain'
        entries.append({'blobSha256':keysha,'sourceSha256':keysha,'bytes':len(raw),'mime':mime,'role':e['role'],'native':False})
        if e['role']=='public_diagnostic':
            projection=diagnostic_text(raw);nsha=sha(projection)
            if nsha!=keysha:
                save(stage/'source'/nsha,projection)
                entries.append({'blobSha256':nsha,'sourceSha256':keysha,'bytes':len(projection),'mime':'text/plain','role':'bounded_historical_diagnostic','native':True})
                native.append(entries[-1])
            else:entries[-1]['native']=True;native.append(entries[-1])
        elif mime.startswith('image/') and len(raw)<=1024**2 and len(native)<5:
            entries[-1]['native']=True;native.append(entries[-1])
    refs=[]
    for e in entries:
        e['id']=digest(['historical-evidence',snapshot,item,e['blobSha256'],e['role']])
        message=canonical([hold['sourceId'],hold['editionId'],hold['inventoryId'],item,snapshot,e['id']])
        e['capability']=hmac.new(key,message,hashlib.sha256).hexdigest()
        if e['native']:refs.append({'workId':work,'itemKey':item,'evidenceId':e['id'],'snapshot':snapshot,'capability':e['capability']})
    need(refs and len(refs)<=5,'native_evidence_unavailable')
    public=next(raw for e,raw in inputs if e['role']=='public_diagnostic')
    try:reporter=json.loads(public)
    except ValueError:reporter={'retainedText':public.decode('utf-8')}
    structured=[]
    for e,raw in inputs:
        if e['role']=='public_diagnostic' or len(raw)>365000:continue
        try:obj=json.loads(raw)
        except (ValueError,UnicodeError):continue
        if isinstance(obj,(dict,list)) and len(canonical([*structured,obj]))<=370000:
            structured.append({'sha256':e['sha256'],'role':e['role'],'data':obj})
    details={'historicalReplay':True,'historicalEvidenceClass':s['evidenceClass'],'retainedObservation':reporter,
             'retainedEvidenceIndex':[{k:e[k] for k in ('blobSha256','sourceSha256','role','mime','bytes')} for e in entries],
             'retainedStructuredEvidence':structured}
    need(len(canonical(details))<=500000,'historical_diagnostic_projection_bound')
    # Historical observations are deliberately labelled; no fabricated job
    # logs. Any actual held log remains available through admitted bytes.
    index={'contract':'rockingest.historical-benchmark-feed.v1','scope':hold,'snapshot':snapshot,'entries':entries,
           'diagnostic':{'projection':details,'logs':s.get('logs',[])}}
    save(stage/'source/index.json',index)
    tree=baseline_repo(a.repo,case['base'],stage/'client/baseline.git')
    save(stage/'client/observation.json',{'contract':'rockingest.historical-benchmark-observation.v1','baseline':case['base'],'baselineTree':tree,'format':a.format,
         'hold':hold,'refs':refs,'sourceSnapshot':snapshot,'evidenceClass':s['evidenceClass'],'firstSeen':s['firstSeen'],'candidateTimestampBasis':s.get('candidateTimestampBasis','retained_history_observation')})
    receipt={'contract':'rockingest.historical-benchmark-prepared.v1','caseSha256':case_sha,'originalSha256':case['sourceOriginalSha256'],
             'baseline':case['base'],'baselineTree':tree,'historicalEvidenceClass':s['evidenceClass'],
             'sourceIndexSha256':sha(safe_file(stage/'source/index.json')),'clientObservationSha256':sha(safe_file(stage/'client/observation.json')),
             'nativeRefs':len(refs),'allEvidenceObjects':len(entries),'heldSourceObjects':[e['sha256'] for e,_ in inputs],'providerCalls':0,'ownerWrites':0}
    save(stage/'prepared.json',receipt);print(json.dumps(receipt,sort_keys=True))
def serve(a):
    root=a.source.absolute();index=json_read(root/'index.json')
    if index.get('external'):
        import external_replay
        return external_replay.serve(a)
    key=safe_file(root/'signing-key',32);token=safe_file(a.token,256).decode()
    hold=index['scope'];entries={e['id']:e for e in index['entries']}
    need(len(entries)==len(index['entries']) and len(key)==32,'historical_feed_index')
    root_path='/guide-observer/v1/editions/'+hold['sourceId']+'/'+hold['editionId']+'/sections/'+hold['inventoryId']
    prefix=root_path+'/evidence/'
    diagnostics=root_path+'/reader-diagnostics/'
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def end(self,status,data,mime='application/json',headers=None):
            self.send_response(status);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','private,no-store')
            for k,v in (headers or {}).items():self.send_header(k,v)
            self.end_headers();self.wfile.write(data)
        def denied(self,status=403,code='historical_scope_refused'):self.end(status,canonical({'error':code}))
        def do_POST(self):self.denied()
        do_PUT=do_PATCH=do_DELETE=do_POST
        def do_GET(self):
            try:
                if not hmac.compare_digest(self.headers.get('X-Guide-Observer-Token',''),token):return self.denied()
                u=urlsplit(self.path);query=parse_qs(u.query,strict_parsing=True)
                is_diagnostic=u.path.startswith(diagnostics)
                if not u.path.startswith(prefix) and not is_diagnostic:return self.denied()
                eid=u.path[len(diagnostics if is_diagnostic else prefix):]
                if eid not in entries:return self.denied(404,'historical_evidence_unavailable')
                e=entries[eid]
                if query.get('item')!=[hold['itemKey']] or query.get('snapshot')!=[index['snapshot']]:return self.denied(409,'historical_snapshot_changed')
                message=canonical([hold['sourceId'],hold['editionId'],hold['inventoryId'],hold['itemKey'],index['snapshot'],eid])
                cap=hmac.new(key,message,hashlib.sha256).hexdigest()
                if not hmac.compare_digest(self.headers.get('X-Guide-Evidence-Capability',''),cap):return self.denied()
                if is_diagnostic:
                    if set(query)!={'item','snapshot'}:return self.denied()
                    if not e['native']:return self.denied()
                    result={'contract':'rockingest.guide-reader-diagnostic.v1',**{k:hold[k] for k in ('sourceId','editionId','originalSha256','inventoryId','itemKey')},'snapshot':index['snapshot'],**index['diagnostic']}
                    return self.end(200,canonical(result))
                raw=safe_file(root/e['blobSha256']);need(len(raw)==e['bytes'] and sha(raw)==e['blobSha256'],'historical_evidence_changed')
                # Native exact read uses only pre-admitted renderable blobs.
                if set(query)=={'item','snapshot'} and e['native']:
                    return self.end(200,raw,e['mime'],{'X-Evidence-Id':eid,'X-Evidence-Sha256':e['blobSha256'],
                        'X-Evidence-Source-Sha256':e['sourceSha256'],'X-Evidence-Edition-Sha256':hold['originalSha256']})
                # Operator/actor scoped chunk query, never arbitrary local paths.
                if set(query)=={'item','snapshot','offset','limit'}:
                    off=int(query['offset'][0]);lim=int(query['limit'][0])
                    if not 0<=off<len(raw) or not 1<=lim<=MAX_CHUNK:return self.denied(422,'historical_chunk_invalid')
                    part=raw[off:off+lim]
                    return self.end(200,part,'application/octet-stream',{'X-Evidence-Id':eid,'X-Evidence-Source-Sha256':e['sourceSha256'],'X-Evidence-Sha256':sha(part),'X-Evidence-Offset':str(off)})
                return self.denied(422,'historical_read_form_refused')
            except (ValueError,OSError,KeyError,TypeError):self.denied(409,'historical_evidence_refused')
    server=ThreadingHTTPServer((a.host,a.port),Handler);server.daemon_threads=True
    server.serve_forever(poll_interval=.5)
def stock(a):
    from rockingest_guide_observer import engineering_native_protocol as wire
    from rockingest_guide_observer import engineering_consumer as consumer
    gate=wire.gate_module(str(a.gate),a.gate_sha)
    row=json_read(a.client/'observation.json')
    # New runtime accepts profile explicitly; old can only be requested under
    # the old contract. Never fall back silently from new to legacy.
    profile=a.access_profile
    bkw={'policy_sha256':a.policy_sha}
    rkw={}
    if profile:
        need('access_profile' in inspect.signature(consumer.CandidateRepo).parameters and getattr(wire,'EXTENDED_PROFILE',None)==profile,
             'stock_consumer_profile_not_installed')
        rkw['access_profile']=profile
    repo=consumer.CandidateRepo(a.client/'baseline.git',row['baseline'],gate,a.client,**rkw)
    broker=consumer.Broker(a.broker_origin,a.broker_token,a.timeout,gate,**bkw)
    return wire,consumer,gate,row,repo,broker
def prepare_request(a):
    wire,consumer,gate,row,repo,broker=stock(a)
    routes=broker.routes();need(routes['routeCount']>0,'commissioned_route_unavailable')
    if a.access_profile and 'access_profile' in inspect.signature(repo.readers).parameters:
        readers=repo.readers(row['format'],access_profile=a.access_profile)
    else:readers=repo.readers(row['format'])
    request={'contract':wire.CONTRACT,'baseline':row['baseline'],'format':row['format'],'primaryWorkId':row['hold']['workId'],
             'holds':[row['hold']],'refs':row['refs'],'readers':readers,'routeEpoch':routes['routeEpoch'],'policySha256':a.policy_sha}
    request['responseContract']=wire.EXTENDED_RESPONSE_CONTRACT if a.access_profile else wire.RESPONSE_CONTRACT
    if a.access_profile:
        if hasattr(consumer,'expanded_reader_context'):
            need(a.context_mode is not None,'explicit_changed_context_profile_required')
            consumer.expanded_reader_context(repo,row['format'],[row['hold']],request,mode=a.context_mode)
        else:
            need(a.context_mode is None,'historical_context_profile_unavailable')
            catalog=repo.source_index()
            request.update(accessProfile=a.access_profile,sourceIndex=catalog,sourceIndexSha256=wire.digest(catalog))
            if wire.EXTENDED_RESPONSE_CONTRACT=='reader-source-mapping-edits-v3':
                editable=[{'path':r['path'],'sha256':r['sha256']} for r in readers]
                initial=[];size=0
                for r in readers:
                    length=len(r['content'].encode())
                    if size+length<=wire.EXTENDED_CONTEXT_BYTES:initial.append(r);size+=length
                request.update(editableIndex=editable,readers=initial)
    if row.get('externalFinding'):
        need(a.access_profile==wire.EXTENDED_PROFILE,'external_finding_profile_required');request['externalFinding']=row['externalFinding']
    request['key']=wire.request_key(request);request=wire.parse_request(gate,request)
    return request,routes,wire,consumer,repo,broker,row
def plan(a):
    req,routes,*_=prepare_request(a)
    save(a.client/'request.json',req)
    report={'contract':'rockingest.historical-native-benchmark-plan.v1','baseline':req['baseline'],'requestKey':req['key'],
         'requestSha256':sha(safe_file(a.client/'request.json')),'policySha256':req['policySha256'],'routeEpoch':req['routeEpoch'],
         'responseContract':req['responseContract'],'nativeCalls':0,'historicalReplay':True,'refs':[r['evidenceId'] for r in req['refs']],
         'readerPaths':[r['path'] for r in req['readers']],'routes':routes['routes']}
    save(a.client/'plan.json',report);print(json.dumps(report,sort_keys=True))
def confirm_native_reply(consumer,reply,request,routes,repo):
    """Pass the exact private historical repo to stock deferred-anchor checks."""
    parameters=inspect.signature(consumer.confirmed_reply).parameters
    if request.get('accessProfile'):
        need('repo' in parameters,'expanded_deferred_reader_confirmation_unavailable')
    return consumer.confirmed_reply(reply,request,policy_routes=routes,
        **({'repo':repo} if 'repo' in parameters else {}))

def native(a):
    req,routes,wire,consumer,repo,broker,row=prepare_request(a)
    planned=json_read(a.client/'plan.json');old=json_read(a.client/'request.json')
    auth=json_read(a.approval);need(sha(safe_file(a.approval))==a.approval_sha and auth['requestKey']==req['key']==planned['requestKey'] and auth['planSha256']==sha(safe_file(a.client/'plan.json')) and auth['expiresAt']>time.time()+a.timeout and type(auth['maxNativeAttempts']) is int and 1<=auth['maxNativeAttempts']<=5 and req==old,'historical_native_authorization_changed')
    save(a.client/'dispatch.json',{'requestKey':req['key'],'planSha256':auth['planSha256'],'mayHaveDispatched':True,'at':time.time()})
    persisted=False;phase='broker_transport'
    try:
        try:reply=broker.propose(req)
        except getattr(consumer,'PreDispatchRefusal',type('_NoRefusal',(Exception,),{})) as refusal:
            result={'historicalReplay':True,'requestKey':req['key'],'status':'predispatch_refused','reason':str(refusal),
                    'stockJournalReconciliationRequired':True}
            save(a.client/'native-outcome.json',result);print(json.dumps(result,sort_keys=True));return
        phase='persist_reply';save(a.client/'native-reply.json',reply);persisted=True
        phase='local_reply_validation';answer=confirm_native_reply(consumer,reply,req,routes['routes'],repo)
        result={'historicalReplay':True,'requestKey':req['key'],'provider':reply.get('provider'),'status':'no_code','reason':reply.get('reason'),'resultSha256':sha(safe_file(a.client/'native-reply.json'))}
        if answer:
            phase='local_candidate_staging'
            try:
                candidate=repo.stage(req,answer,row['firstSeen'])
                repo.stage_ref(req['primaryWorkId'],candidate)
                result.update(status='candidate',candidate=candidate)
            except consumer.StaticGateBlocked as error:
                result.update(status='static_rejected',staticReason=error.proof,candidate=getattr(error,'candidate',None))
        save(a.client/'native-outcome.json',result);print(json.dumps(result,sort_keys=True))
    except BaseException as error:
        if persisted:
            # The broker reply is already durable on the client. An actual
            # local validation/staging refusal is not a transport ambiguity;
            # independent journal/receipt recheck can resolve it without spend.
            reason=str(error)
            result={'historicalReplay':True,'requestKey':req['key'],'status':'local_reply_validation_refused' if phase=='local_reply_validation' else 'local_candidate_staging_refused',
                'reason':reason if re.fullmatch('[a-z0-9_]+',reason) else type(error).__name__,
                'type':type(error).__name__,'phase':phase,'resultSha256':sha(safe_file(a.client/'native-reply.json')),
                'stockJournalReconciliationRequired':True,'retryAuthorized':False}
            save(a.client/'native-local-failure.json',result)
            if not (a.client/'native-outcome.json').exists():save(a.client/'native-outcome.json',result)
        else:
            save(a.client/'native-uncertain.json',{'requestKey':req['key'],'type':type(error).__name__,'phase':phase,
                'replayForbiddenWithoutJournalResolution':True})
        raise
def main():
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest='mode',required=True)
    q=s.add_parser('prepare')
    for k in ('case','locators','scopes','repo','stage'):q.add_argument('--'+k,type=Path,required=True)
    q.add_argument('--format',choices=('website','numbered_pdf'),required=True)
    q=s.add_parser('serve');q.add_argument('--source',type=Path,required=True);q.add_argument('--token',type=Path,required=True);q.add_argument('--host',default='127.0.0.1');q.add_argument('--port',type=int,default=4117)
    for mode in ('plan','native'):
        q=s.add_parser(mode)
        for k in ('client','gate','broker-token'):q.add_argument('--'+k,type=Path,required=True)
        for k in ('gate-sha','broker-origin','policy-sha'):q.add_argument('--'+k,required=True)
        q.add_argument('--access-profile',choices=(PROFILE,));q.add_argument('--context-mode');q.add_argument('--timeout',type=int,default=300)
        if mode=='native':q.add_argument('--approval',type=Path,required=True);q.add_argument('--approval-sha',required=True)
    a=p.parse_args();{'prepare':prepare,'serve':serve,'plan':plan,'native':native}[a.mode](a)
if __name__=='__main__':main()
