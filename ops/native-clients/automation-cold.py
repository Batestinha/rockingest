#!/usr/bin/env python3
"""Cold automation staged stock solves and per-blob authenticated OCI ingress."""
import argparse,hashlib,importlib.util,json,os,re,stat,sys,time
from pathlib import Path
from types import SimpleNamespace
HERE=Path(__file__).resolve().parent
MAX_LAYER=12*1024**3
TOTAL=24*1024**3
PRESSURE={'pressure_witness_stale','kernel_io_pressure_refused','io_pressure_refused','wabp_refused','guarded_engine_build_pressure_refused','daily_package_pressure','daily_package_upload_resume_required'}
def need(ok,why):
    if not ok:raise ValueError(why)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def secure_open(path,cap):
    st=path.lstat()
    need(path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1 and not st.st_mode&0o022 and 0<st.st_size<=cap,'automation_oci_blob_untrusted')
    f=os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW),'rb')
    if identity(os.fstat(f.fileno()))!=identity(st):f.close();raise ValueError('automation_oci_blob_switched')
    return f,st
def identity(st):return [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns]
def secure_read(path,cap):
    f,st=secure_open(path,cap)
    with f:
        raw=f.read(cap+1);need(len(raw)==st.st_size and identity(os.fstat(f.fileno()))==identity(st),'automation_oci_metadata_changed')
    return raw
def load(path,name):
    spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
def dir_private(path):
    path.mkdir(mode=0o700,exist_ok=True);st=path.lstat()
    need(path.resolve()==path and stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022,'automation_cold_path_untrusted')
def phases(raw,*,local=False):
    lines=raw.splitlines(keepends=True)
    instructions=[]
    start=None
    for i,line in enumerate(lines):
        if start is None:
            if line.strip() and not line.startswith(b'#'):
                need(re.match(rb'[A-Z]+ ',line),'automation_recipe_instruction_invalid');start=i
        if start is not None and not line.rstrip().endswith(b'\\'):
            instructions.append((i+1,b''.join(lines[start:i+1])));start=None
    need(start is None,'automation_recipe_unfinished')
    adds=[block for _,block in instructions if block.startswith(b'ADD --checksum=')]
    need(((not adds and local) or 0<len(adds)<=32 and not local) and all(re.match(rb'ADD --checksum=sha256:[0-9a-f]{64} \\\n  https://',b) for b in adds),'automation_checksum_source_roster_changed')
    out=[(f'http-{i+1:02}',b'FROM scratch\n'+block,True) for i,block in enumerate(adds)]
    # Keep exact original source-order instructions in every prefix. Splits
    # are at durable BuildKit vertices, not inside apt/pip/build commands.
    markers=[
      ('apt',b'RUN apt-get update '),
      ('models',b'RUN find /opt/docling-models '),
      ('npm-runtime',b'RUN set -eux;'),
      ('node-dependencies',b'RUN npm ci'),
      ('python-dependencies',b'RUN python3 -m venv '),
      ('typescript',b'RUN rm -f packages/core/tsconfig.tsbuildinfo '),
      ('python-worker',b'RUN .venv/bin/python -m pip install --no-cache-dir --no-deps'),
      ('runtime-cleanup',b'RUN apt-get purge '),
      ('native-clients',b'RUN NODE_OPTIONS=--max-old-space-size=1024 '),
      ('source-bundle',b'RUN git init -b main '),
    ]
    last=0
    for name,marker in markers:
        ends=[n for n,b in instructions if b.startswith(marker)]
        need(len(ends)==1 and ends[0]>last,'automation_recipe_phase_changed:'+name)
        last=ends[0];out.append((name,b''.join(lines[:last]),False))
    out.append(('publish',raw,False))
    return out

def opened_layout(stock,layout,expected,commit):
    def read_file(path,cap=2*1024**2):
        return secure_read(path,cap)
    def desc(value,types,cap):
        return stock.check_descriptor(value,types,cap)
    def blob(entry):
        path=layout/'blobs'/'sha256'/entry['digest'][7:]
        f,st=secure_open(path,entry['size'])
        if st.st_size!=entry['size']:
            f.close();raise ValueError('automation_oci_blob_size_changed')
        return f,st,path
    def meta(entry):
        f,st,path=blob(entry)
        with f:raw=f.read()
        need(stock.digest(raw)==entry['digest'],'automation_oci_metadata_digest_changed')
        return raw,json.loads(raw)
    need(json.loads(read_file(layout/'oci-layout'))=={'imageLayoutVersion':'1.0.0'},'automation_oci_layout_invalid')
    index_raw=read_file(layout/'index.json');index=json.loads(index_raw)
    need(index.get('schemaVersion')==2 and len(index['manifests'])==1,'automation_oci_single_platform_required')
    top=desc(index['manifests'][0],{stock.OCI_MANIFEST,stock.OCI_INDEX},stock.MAX_METADATA)
    raw,value=meta(top);outer=(top,raw) if top['digest']==expected else None
    # Some exporters produce an index as the immutable target. Only accept a
    # single linux/amd64 manifest, no attestations or other platform.
    if value['mediaType']==stock.OCI_INDEX:
        need(len(value['manifests'])==1,'automation_oci_nested_index_invalid')
        manifest_desc=desc(value['manifests'][0],{stock.OCI_MANIFEST},stock.MAX_METADATA)
        manifest_raw,manifest=meta(manifest_desc)
    else:manifest_desc,manifest_raw,manifest=top,raw,value
    if outer is None:
        need(stock.digest(index_raw)==expected and index.get('mediaType')==stock.OCI_INDEX,'automation_oci_export_digest_mismatch')
        outer=({'mediaType':stock.OCI_INDEX,'digest':expected,'size':len(index_raw)},index_raw)
    need(manifest.get('schemaVersion')==2 and manifest.get('mediaType')==stock.OCI_MANIFEST,'automation_oci_manifest_invalid')
    config_desc=desc(manifest['config'],{stock.CONFIG[stock.OCI_MANIFEST]},stock.MAX_METADATA)
    config_raw,config=meta(config_desc)
    need(config['os']=='linux' and config['architecture']=='amd64' and config['config']['Labels']['org.opencontainers.image.revision']==commit and config['config']['WorkingDir']=='/app' and config['config'].get('User','') in ('','0','0:0','root'),'automation_oci_config_wrong_source')
    layers=[desc(x,stock.BASE_LAYER_TYPES,MAX_LAYER) for x in manifest['layers']]
    need(0<len(layers)<=127 and len(layers)==len(config['rootfs']['diff_ids']) and sum(x['size'] for x in layers)<=TOTAL,'automation_oci_layer_roster_invalid')
    for x in config['rootfs']['diff_ids']:stock.checked_digest(x)
    # No raw layer data is read by this metadata admission.
    for x in layers:
        f,_,_=blob(x);f.close()
    manifests=[(manifest_desc,manifest_raw)]
    if top['digest']!=manifest_desc['digest']:manifests.append((top,raw))
    if outer[0]['digest']!=manifests[-1][0]['digest']:manifests.append(outer)
    return layers,config_desc,config_raw,manifests,blob

def write_same(R,path,value):
    body=value if isinstance(value,bytes) else R.canonical(value)
    if path.exists():need(R.direct(path)==body,'automation_cold_checkpoint_changed')
    else:R.write_package_marker(path,value) if not isinstance(value,bytes) else R.write(path,value)

def deferred(R,checkpoint,reason):
    raise R.EngineCheckpointDeferred(reason,{'path':str(checkpoint),'sha256':sha(R.direct(checkpoint))})

def growth(stage):
    return 1 if stage.startswith('http-') else {'apt':5,'models':1,'npm-runtime':1,'node-dependencies':4,'python-dependencies':12,'typescript':2,'python-worker':2,'runtime-cleanup':2,'native-clients':3,'source-bundle':2,'publish':24}[stage]

def guard_argv(stage,recipe,seed,root,attempt,target,source,bundle,commit,local_adds=None):
    tag=target if stage=='publish' else 'rockingest-direct/automation-cache:'+commit[:12]+'-'+stage
    argv=['docker','buildx','build','--builder','topomare-guarded','--platform','linux/amd64','--progress=plain','--tag',tag,'--label','org.opencontainers.image.revision='+commit]
    if stage=='publish':argv+=['--provenance=false','--sbom=false','--metadata-file',str(attempt/'metadata.json'),'--output=type=oci,tar=false,dest='+str(attempt/'oci')]
    else:argv+=['--output=type=cacheonly']
    if not seed:argv+=['--build-context','rockingest-source='+str(bundle.parent),'--build-context','rockingest-inputs=/srv/topomare-data/rockingest-build-inputs']
    if local_adds is not None:argv+=['--build-context','rockingest-remote-adds='+str(local_adds)]
    argv+=['--file',str(recipe),str(root/'empty' if seed else source)]
    return tag,argv

def retryable_attempt(R,stage,attempt,outcome):
    # Output absence is not proof a dispatched final exporter settled.
    # Only an explicit stock no-dispatch admission refusal may retry the
    # final solve; an actually cancelled final exporter needs reconciliation.
    if outcome['returncode']==0 or (attempt/'metadata.json').exists() or (attempt/'oci').exists():return False
    if outcome['cancelledByGuard']:return stage!='publish'
    return R.admission_pressure_refusal(R.direct(attempt/'automation-build.log'))

def pressure(R,checkpoint):
    try:R.module().pressure()
    except ValueError as e:
        if str(e) in PRESSURE:deferred(R,checkpoint,str(e))
        raise

def build(R,args,x,src,stock_plan):
    started=time.monotonic()
    root=args.root;meta=x['source'];commit=meta['commit'];tree=meta['tree']
    need(not any((root/n).exists() for n in ('automation-build.log','automation-build-exit.json','automation-publish-intent.json')),'automation_legacy_build_requires_reconcile')
    recipe=R.git_file(src,commit,'workers/auto_patch/Dockerfile')
    graph=phases(recipe)
    checkpoint=root/'automation-cold-checkpoint.json'
    marker={'contract':'rockingest.native-client-automation-cold-checkpoint.v1','planSha256':args.plan_sha,'sourceCommit':commit,'sourceTree':tree,'pinsSha256':meta['nativePinsSha256'],'recipeSha256':sha(recipe)}
    write_same(R,checkpoint,marker)
    def slice_admit():
        if time.monotonic()-started>=7200:deferred(R,checkpoint,'automation_cold_slice_complete')
        pressure(R,checkpoint)
    slice_admit()
    scope=root/'automation-cold';dir_private(scope)
    program=src/'ops/direct-release/deploy.py'
    need(sha(R.direct(program))==meta['stockDeploySha256'],'stock_direct_release_changed')
    # Stock source archive is an ordinary append-only direct-release stage.
    # On first build even the source bundle generation is independently guarded.
    source_spec=scope/'source-spec.json';source_receipt=scope/'source-receipt.json'
    source_request={'contract':'rockingest.automation-cold-source-spec.v1','source':str(src),'commit':commit,'tree':tree,'stockDeploySha256':meta['stockDeploySha256'],'recipeSha256':sha(recipe),'checkpointSha256':sha(R.direct(checkpoint))}
    write_same(R,source_spec,source_request)
    helper=src/'ops/native-clients/automation-cold.py'
    need(R.direct(helper)==R.git_file(src,commit,'ops/native-clients/automation-cold.py'),'automation_cold_helper_changed')
    if source_receipt.exists():source_result=json.loads(R.direct(source_receipt))
    else:
        source_result=R.guarded_package_child(args,[R.GUARD,'run','--profile',R.HOST_PROFILE,'--expected-growth-gib','1','--label','rockingest stock automation source archive','--','python3','-B',helper,'source-stage',source_spec,'--sha256',sha(R.direct(source_spec))],
            {'rockingest.automation-cold-source-receipt.v1','rockingest.native-client-automation-cold-deferred.v1'},600,checkpoint)
        if source_result['contract']=='rockingest.native-client-automation-cold-deferred.v1':
            need(source_result['reason'] in PRESSURE,'automation_cold_source_deferral_invalid');deferred(R,checkpoint,source_result['reason'])
        write_same(R,source_receipt,source_result)
    need(source_result['contract']=='rockingest.automation-cold-source-receipt.v1' and source_result['specSha256']==sha(R.direct(source_spec)),'automation_cold_source_receipt_changed')
    source=Path(source_result['source']);bundle=Path(source_result['bundle'])
    need(R.direct(source/'workers/auto_patch/Dockerfile')==recipe and json.loads(R.direct(source/'.direct-source.json'))=={'commit':commit,'tree':tree},'automation_cold_source_archive_changed')
    need(R.cmd('git','bundle','list-heads',str(bundle)).decode().strip()==commit+' refs/heads/main','automation_cold_source_bundle_wrong_head')
    f,st=secure_open(bundle,512*1024**2);f.close()
    need(source_result['bundleIdentity']==identity(st) and re.fullmatch(r'[0-9a-f]{64}',source_result['bundleSha256']),'automation_cold_source_bundle_identity_changed')
    inputs=scope/'inputs.json'
    write_same(R,inputs,{'checkpointSha256':sha(R.direct(checkpoint)),'source':str(source),'bundle':str(bundle),'bundleIdentity':identity(st),'bundleSha256':source_result['bundleSha256'],'stockPlan':stock_plan,'stages':[{'phase':n,'recipeSha256':sha(r)} for n,r,_ in graph]})
    # Only a real terminal stock source-only pressure stop can authorize
    # the alternate, separately attributed exact-byte local ADD graph.
    original_scope=scope;fallback=scope/'remote-fallback.json';local_adds=None
    if fallback.exists():
        evidence=json.loads(R.direct(fallback));old=Path(evidence['attempt'])
        need(old.parent.parent==scope and re.fullmatch(r'[0-9]+',old.name) and re.fullmatch(r'[0-9]+-http-[0-9]+',old.parent.name) and
             evidence['contract']=='rockingest.automation-remote-source-pressure-fallback.v1' and evidence['checkpointSha256']==sha(R.direct(checkpoint)) and evidence['exitSha256']==sha(R.direct(old/'automation-build-exit.json')) and
             json.loads(R.direct(old/'automation-build-exit.json'))['cancelledByGuard'] is True and json.loads(R.direct(old/'automation-build-exit.json'))['maxKernelIoFullAvg10']>=8 and not (old/'metadata.json').exists(),'automation_remote_fallback_unbound')
        remote_path=src/'ops/native-clients/automation-remote-inputs.py'
        need(R.direct(remote_path)==R.git_file(src,commit,'ops/native-clients/automation-remote-inputs.py'),'automation_remote_helper_changed')
        remote=load(remote_path,'cold_remote_inputs');pins=remote.artifacts(recipe);derived=remote.derived(recipe)
        local_adds=scope/'remote-inputs';dir_private(local_adds)
        material={'contract':'rockingest.automation-remote-inputs-spec.v1','source':str(src),'commit':commit,'tree':tree,'checkpointSha256':sha(R.direct(checkpoint)),
                  'fallbackSha256':sha(R.direct(fallback)),'originalRecipeSha256':sha(recipe),'derivedRecipeSha256':sha(derived),'pins':pins,'store':str(local_adds)}
        request=scope/'remote-inputs-spec.json';write_same(R,request,material)
        for index,pin in enumerate(pins):
            slice_admit()
            receipt=local_adds/(pin['sha256']+'.json');file=local_adds/pin['sha256']
            if not receipt.exists():
                result=R.guarded_package_child(args,[R.GUARD,'run','--profile',R.HOST_PROFILE,'--expected-growth-gib','1','--label','rockingest exact slow automation input','--','python3','-B',helper,'remote-input',request,'--sha256',sha(R.direct(request)),'--index',str(index)],
                     {'rockingest.automation-remote-input-result.v1','rockingest.native-client-automation-cold-deferred.v1'},900,checkpoint)
                if result['contract']=='rockingest.native-client-automation-cold-deferred.v1':
                    need(result['reason'] in PRESSURE,'automation_remote_deferral_invalid');deferred(R,checkpoint,result['reason'])
            # Artifact receipt is independently bound to source SHA and
            # exact committed output identity; no guessed remote cache key.
            proof=json.loads(R.direct(receipt));need(proof['pin']==pin and proof['sha256']==pin['sha256'] and proof['bytes']==file.stat().st_size and proof['fileIdentity']==identity(file.lstat()),'automation_remote_artifact_changed')
        scope=scope/'derived';dir_private(scope)
        write_same(R,scope/'recipe-provenance.json',{'kind':'verified_checksum_equivalent_local_adds','originalRecipeSha256':sha(recipe),'derivedRecipeSha256':sha(derived),'inputSpecSha256':sha(R.direct(request)),'materializedReceipts':[sha(R.direct(local_adds/(pin['sha256']+'.json'))) for pin in pins]})
        graph=phases(derived,local=True)
    empty=scope/'empty';dir_private(empty)
    target=R.role_tag('automation',commit)
    need(R.registry_lookup(target,allow_absent=True) is None,'automation_cold_registry_target_requires_reconcile')
    for number,(stage,raw,seed) in enumerate(graph,1):
        slice_admit()
        directory=scope/f'{number:02}-{stage}';dir_private(directory)
        file=directory/'Dockerfile';write_same(R,file,raw)
        completed=directory/'completed.json'
        attempts=sorted(p for p in directory.iterdir() if p.name.isdecimal())
        if completed.exists():
            value=json.loads(R.direct(completed));prior=directory/value['attempt']
            need(prior in attempts and value['phase']==stage and value['recipeSha256']==sha(raw) and value['guardExitSha256']==sha(R.direct(prior/'automation-build-exit.json')),'automation_cold_completed_changed')
            outcome=json.loads(R.direct(prior/'automation-build-exit.json'))
            need(outcome['returncode']==0 and outcome['cancelledByGuard'] is False,'automation_cold_completed_not_successful')
            continue
        for old in attempts:
            if (old/'not-dispatched.json').exists():
                need(not (old/'automation-build.log').exists() and json.loads(R.direct(old/'not-dispatched.json'))=={'reason':'pressure_before_guard'},'automation_cold_dispatch_conflict')
                continue
            need((old/'automation-build-exit.json').exists(),'automation_cold_attempt_unconfirmed')
            outcome=json.loads(R.direct(old/'automation-build-exit.json'))
            need(retryable_attempt(R,stage,old,outcome),'automation_cold_final_export_requires_reconciliation' if stage=='publish' else 'automation_cold_attempt_unconfirmed')
            if seed and outcome['cancelledByGuard'] is True and outcome['maxKernelIoFullAvg10']>=8:
                write_same(R,fallback,{'contract':'rockingest.automation-remote-source-pressure-fallback.v1','attempt':str(old),'checkpointSha256':sha(R.direct(checkpoint)),'exitSha256':sha(R.direct(old/'automation-build-exit.json'))})
                deferred(R,checkpoint,'guarded_engine_build_pressure_refused')
        need(identity(bundle.lstat())==identity(st),'automation_cold_bundle_changed')
        attempt=directory/str(time.time_ns());dir_private(attempt)
        tag,argv=guard_argv(stage,file,seed,scope,attempt,target,source,bundle,commit,local_adds)
        R.write(attempt/'intent.json',{'argv':argv,'recipeSha256':sha(raw),'checkpointSha256':sha(R.direct(checkpoint))})
        try:R.guarded(SimpleNamespace(root=attempt),'automation',tag,argv,growth_gib=growth(stage))
        except ValueError as e:
            log=attempt/'automation-build.log';exit_path=attempt/'automation-build-exit.json'
            if not log.exists() and str(e) in PRESSURE:
                R.write(attempt/'not-dispatched.json',{'reason':'pressure_before_guard'})
                deferred(R,checkpoint,str(e))
            if exit_path.exists():
                outcome=json.loads(R.direct(exit_path))
                if stage=='publish' and not retryable_attempt(R,stage,attempt,outcome):
                    raise ValueError('automation_cold_final_export_requires_reconciliation') from None
                if retryable_attempt(R,stage,attempt,outcome):
                    if seed and outcome['cancelledByGuard'] is True and outcome['maxKernelIoFullAvg10']>=8 and local_adds is None:
                        write_same(R,fallback,{'contract':'rockingest.automation-remote-source-pressure-fallback.v1','attempt':str(attempt),'checkpointSha256':sha(R.direct(checkpoint)),'exitSha256':sha(R.direct(exit_path))})
                    deferred(R,checkpoint,'guarded_engine_build_pressure_refused')
            raise
        value={'phase':stage,'attempt':attempt.name,'recipeSha256':sha(raw),'guardExitSha256':sha(R.direct(attempt/'automation-build-exit.json'))}
        if stage=='publish':
            md=json.loads(R.direct(attempt/'metadata.json'));digest=md['containerimage.digest']
            need(R.DIGEST.fullmatch(digest),'automation_cold_export_digest_invalid')
            value.update({'metadataSha256':sha(R.direct(attempt/'metadata.json')),'digest':digest})
        write_same(R,completed,value)
    final=scope/f'{len(graph):02}-publish';done=json.loads(R.direct(final/'completed.json'));attempt=final/done['attempt']
    need(sha(R.direct(attempt/'metadata.json'))==done['metadataSha256'],'automation_cold_export_metadata_changed')
    descriptor=original_scope/'ingress-spec.json'
    spec={'contract':'rockingest.native-client-automation-cold-ingress-spec.v1','sourcePath':str(src),'sourceCommit':commit,'sourceTree':tree,'checkpointSha256':sha(R.direct(checkpoint)),
          'layout':str(attempt/'oci'),'recipeProvenanceSha256':sha(R.direct(scope/'recipe-provenance.json')) if local_adds is not None else None,'digest':done['digest'],'target':target,'guardExitSha256':done['guardExitSha256'],'metadataSha256':done['metadataSha256']}
    write_same(R,descriptor,spec)
    helper=src/'ops/native-clients/automation-cold.py'
    need(R.direct(helper)==R.git_file(src,commit,'ops/native-clients/automation-cold.py'),'automation_cold_helper_changed')
    stock=load(HERE/'registry-base.py','cold_registry_growth')
    layers,_,_,_,_=opened_layout(stock,Path(spec['layout']),spec['digest'],commit)
    ingress_growth=1+max((d['size']+1024**3-1)//1024**3 for d in layers)
    # One stock storage lease per layer; all confirmed offsets are retained.
    for _ in range(128):
        slice_admit()
        value=R.guarded_package_child(args,[R.GUARD,'run','--profile',R.HOST_PROFILE,'--expected-growth-gib',str(ingress_growth),'--label','rockingest stock automation OCI ingress','--','python3','-B',helper,'ingress',descriptor,'--sha256',sha(R.direct(descriptor))],
             {'rockingest.native-client-automation-cold-ingress.v1','rockingest.native-client-automation-cold-deferred.v1'},4200,checkpoint)
        if value['contract']=='rockingest.native-client-automation-cold-deferred.v1':
            need(value['reason'] in PRESSURE,'automation_cold_deferral_invalid');deferred(R,checkpoint,value['reason'])
        if value.get('complete'):
            ref=R.AUTOMATION_REPO+'@'+done['digest'];need(value['reference']==ref and R.registry_ref(target)==ref,'automation_cold_publication_changed')
            proof={'contract':'rockingest.guarded-stock-automation-publication.v1','provenance':'verified_guarded_stock_automation_equivalent_inputs' if local_adds is not None else 'verified_guarded_stock_automation_oci','reference':ref,'imageId':value['imageId'],'sourceCommit':commit,'sourceTree':tree,'checkpointSha256':sha(R.direct(checkpoint)),'ingressSpecSha256':sha(R.direct(descriptor)),'recipeProvenanceSha256':spec['recipeProvenanceSha256'],'stockPlan':stock_plan}
            write_same(R,root/'automation-registry-publish.json',proof)
            return ref
    raise ValueError('automation_cold_ingress_layer_bound_exceeded')

def ingress(path,pin):
    R=load(HERE/'release.py','cold_release')
    spec=R.pinned(path,pin);root=path.parent.parent;source=Path(spec['sourcePath']);rev=spec['sourceCommit']
    need(spec['contract']=='rockingest.native-client-automation-cold-ingress-spec.v1' and spec['checkpointSha256']==sha(R.direct(root/'automation-cold-checkpoint.json')),'automation_cold_ingress_spec_changed')
    def trusted(name):
        p=HERE/name
        need(R.direct(p)==R.git_file(source,rev,'ops/native-clients/'+name),'automation_cold_ingress_helper_changed')
        return load(p,'cold_'+name)
    stock=trusted('registry-base.py');core=trusted('stream-publish-core.py');upload=trusted('resume-upload.py')
    repo,name=stock.checked_reference(spec['target'])
    need(spec['target']==R.role_tag('automation',rev),'automation_cold_ingress_target_changed')
    layers,config,config_raw,manifests,blob=opened_layout(stock,Path(spec['layout']),spec['digest'],rev)
    scope=path.parent/'ingress';dir_private(scope)
    def admit():
        R.module().pressure(running=True)
        need(R.current_pressure()<8,'kernel_io_pressure_refused')
    registry=stock.Registry()
    try:
        admit();need(registry.head_manifest(repo,name) in (None,spec['digest']),'automation_cold_target_conflict')
        for layer in layers:
            if registry.head_blob(repo,layer):continue
            directory=scope/layer['digest'][7:];dir_private(directory);f,st,blob_path=blob(layer)
            with f:
                verified=directory/'verified.json';proof={'descriptor':layer,'identity':list(core.identity(st)),'ingressSpecSha256':pin}
                if verified.exists():need(R.direct(verified)==R.canonical(proof),'automation_cold_verified_blob_changed')
                else:
                    digest=hashlib.sha256()
                    while True:
                        admit();start=time.monotonic();chunk=f.read(1024**2)
                        if not chunk:break
                        digest.update(chunk);time.sleep(max(0,len(chunk)/(8*1024**2)-(time.monotonic()-start)))
                    core.unchanged(f,blob_path,st);need('sha256:'+digest.hexdigest()==layer['digest'],'automation_cold_layer_digest_changed')
                    write_same(R,verified,proof)
                upload.send(core,directory,registry,repo,f,blob_path,st,layer,sha(R.direct(verified)),admit=admit)
            return {'contract':'rockingest.native-client-automation-cold-ingress.v1','complete':False,'layer':layer['digest']}
        admit();registry.upload_config(repo,config,config_raw)
        for descriptor,raw in manifests:
            admit()
            registry.publish_manifest(repo,name if descriptor['digest']==spec['digest'] else descriptor['digest'],descriptor['mediaType'],raw)
        registry.read_manifest(repo,spec['digest']);need(registry.head_manifest(repo,name)==spec['digest'],'automation_cold_registry_manifest_changed')
        return {'contract':'rockingest.native-client-automation-cold-ingress.v1','complete':True,'reference':R.AUTOMATION_REPO+'@'+spec['digest'],'imageId':config['digest']}
    except (ValueError,upload.UploadDeferred) as e:
        if str(e) in PRESSURE:return {'contract':'rockingest.native-client-automation-cold-deferred.v1','reason':str(e)}
        raise
    finally:registry.close()
def source_stage(path,pin):
    R=load(HERE/'release.py','cold_source_release')
    spec=R.pinned(path,pin);root=path.parent.parent
    need(spec['contract']=='rockingest.automation-cold-source-spec.v1' and spec['checkpointSha256']==sha(R.direct(root/'automation-cold-checkpoint.json')),'automation_cold_source_spec_changed')
    src=Path(spec['source']);program=src/'ops/direct-release/deploy.py'
    need(sha(R.direct(program))==spec['stockDeploySha256'],'automation_cold_source_stock_changed')
    deploy=load(program,'automation_stock_deploy')
    try:
        R.module().pressure()
        source,bundle=deploy.stage_source(src,spec['commit'],spec['tree'])
    except ValueError as e:
        if str(e) in PRESSURE:return {'contract':'rockingest.native-client-automation-cold-deferred.v1','reason':str(e)}
        raise
    need(sha(R.direct(source/'workers/auto_patch/Dockerfile'))==spec['recipeSha256'] and json.loads(R.direct(source/'.direct-source.json'))=={'commit':spec['commit'],'tree':spec['tree']},'automation_cold_source_archive_wrong')
    f,st=secure_open(bundle,512*1024**2);digest=hashlib.sha256()
    try:
        with f:
            while True:
                R.module().pressure(running=True);need(R.current_pressure()<8,'kernel_io_pressure_refused')
                before=time.monotonic();chunk=f.read(1024**2)
                if not chunk:break
                digest.update(chunk);time.sleep(max(0,len(chunk)/(8*1024**2)-(time.monotonic()-before)))
            need(identity(os.fstat(f.fileno()))==identity(st)==identity(bundle.lstat()),'automation_cold_source_bundle_changed')
    except ValueError as e:
        if str(e) in PRESSURE:return {'contract':'rockingest.native-client-automation-cold-deferred.v1','reason':str(e)}
        raise
    return {'contract':'rockingest.automation-cold-source-receipt.v1','specSha256':pin,'source':str(source),'bundle':str(bundle),'bundleIdentity':identity(st),'bundleSha256':digest.hexdigest()}
def remote_input(path,pin,index):
    R=load(HERE/'release.py','cold_remote_release')
    spec=R.pinned(path,pin);root=path.parent.parent;src=Path(spec['source']);rev=spec['commit']
    need(spec['contract']=='rockingest.automation-remote-inputs-spec.v1' and spec['checkpointSha256']==sha(R.direct(root/'automation-cold-checkpoint.json')) and spec['fallbackSha256']==sha(R.direct(path.parent/'remote-fallback.json')),'automation_remote_spec_changed')
    for name in ('automation-remote-inputs.py','checkpoint-files.py','resume-upload.py'):
        helper=HERE/name;need(R.direct(helper)==R.git_file(src,rev,'ops/native-clients/'+name),'automation_remote_helper_changed')
    remote=load(HERE/'automation-remote-inputs.py','cold_fetch')
    recipe=R.git_file(src,rev,'workers/auto_patch/Dockerfile')
    need(sha(recipe)==spec['originalRecipeSha256'] and sha(remote.derived(recipe))==spec['derivedRecipeSha256'] and remote.artifacts(recipe)==spec['pins'] and 0<=index<len(spec['pins']) and Path(spec['store'])==path.parent/'remote-inputs','automation_remote_source_changed')
    def admit():
        R.module().pressure(running=True);need(R.current_pressure()<8,'kernel_io_pressure_refused')
    try:
        proof=remote.fetch(spec['pins'][index],Path(spec['store']),admit)
        return {'contract':'rockingest.automation-remote-input-result.v1','sha256':proof['sha256'],'bytes':proof['bytes']}
    except ValueError as e:
        if str(e) in PRESSURE:return {'contract':'rockingest.native-client-automation-cold-deferred.v1','reason':str(e)}
        raise
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('phase',choices=('ingress','source-stage','remote-input'));p.add_argument('spec',type=Path);p.add_argument('--sha256',required=True);p.add_argument('--index',type=int);a=p.parse_args()
    print(json.dumps(remote_input(a.spec,a.sha256,a.index) if a.phase=='remote-input' else (ingress if a.phase=='ingress' else source_stage)(a.spec,a.sha256),sort_keys=True))
if __name__=='__main__':main()
