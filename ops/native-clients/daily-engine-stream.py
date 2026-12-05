#!/usr/bin/env python3
"""Daily orchestration of the shared guarded cache-only and stream publisher.

This module validates plan/context/seed/checkpoint identities; compression,
tar verification, paced transfer and OCI assembly live in the shared V10
stream-export and streamed-native-layer implementations.
"""
import argparse,importlib.util,json,math,os,re,stat,sys
from pathlib import Path
from types import SimpleNamespace
HERE=Path(__file__).resolve().parent

def load(name):
    p=HERE/name
    s=importlib.util.spec_from_file_location('native_daily_'+name.replace('-','_'),p)
    m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
R=load('release.py')
HEX=R.HEX;DIGEST=R.DIGEST
PRESSURE=frozenset(('pressure_witness_stale','kernel_io_pressure_refused','io_pressure_refused','wabp_refused','streamed_native_kernel_pressure_guard'))
require=R.require
def stream_spec(args,x,src,context,dockerfile,prefix,payload,plabels,labels,base):
    s=x['source']
    manifest=R.sha(R.direct(HERE/'node-base-manifest.json'));config=R.sha(R.direct(HERE/'node-base-config.json'))
    require('sha256:'+manifest==R.NODE_TOOLCHAIN and json.loads(R.direct(HERE/'node-base-manifest.json'))['config']['digest']=='sha256:'+config,
            'daily_stream_node_toolchain_changed')
    return {'contract':'rockingest.native-client-daily-stream-spec.v1','planSha256':args.plan_sha,
            'sourceCommit':s['commit'],'sourceTree':s['tree'],'sourcePath':str(src),'context':str(context),
            'contextDockerfileSha256':R.sha(dockerfile),'installerSha256':R.sha(R.git_file(src,s['commit'],R.INSTALLER)),
            'pinsSha256':s['nativePinsSha256'],'prefix':prefix,'payloadTag':payload,'payloadLabels':plabels,'labels':labels,
            'baseReference':x['baseReference'],'baseImageId':x['baseImageId'],'baseLayerCount':len(base['RootFS']['Layers']),
            'baseDiffIdsSha256':R.sha(R.canonical(base['RootFS']['Layers'])),'target':R.role_tag('engine',s['commit']),
            'nodeBaseManifestSha256':manifest,'nodeBaseConfigSha256':config}

def validate_context(root,spec):
    p=Path(spec['context']);require(p==root/'engine-context' and p.resolve()==p and p.is_dir(),'daily_stream_context_changed')
    # Three exact leaves, no arbitrary source or alternative symlink.
    expected={'Dockerfile':spec['contextDockerfileSha256'],R.INSTALLER:spec['installerSha256'],R.PINS:spec['pinsSha256']}
    for directory in (p,p/'ops',p/'ops/native-clients'):
        st=directory.lstat();require(stat.S_ISDIR(st.st_mode) and st.st_uid==os.geteuid() and not st.st_mode&0o022,'daily_stream_context_directory_unsafe')
    entries=list(p.rglob('*'))
    require({str(f.relative_to(p)) for f in entries}==set(expected)|{'ops','ops/native-clients'} and
            all(not f.is_symlink() for f in entries) and all((p/n).is_dir() for n in ('ops','ops/native-clients')),'daily_stream_context_roster_changed')
    for n,h in expected.items():require(R.sha(R.direct(p/n))==h,'daily_stream_context_bytes_changed')
    return p

def seed_receipt(root,spec,stream):
    log=R.direct(root/'engine-build.log',limit=stream.PROGRESS_CAP)
    result_path=root/'engine-build-exit.json';result=json.loads(R.direct(result_path))
    require(type(result['returncode']) is int and type(result['cancelledByGuard']) is bool and
            (result['returncode']==0 and not result['cancelledByGuard'] or result['returncode']!=0 and result['cancelledByGuard']) and
            type(result['maxKernelIoFullAvg10']) in (int,float) and math.isfinite(result['maxKernelIoFullAvg10']),'daily_cache_seed_exit_unconfirmed')
    context=validate_context(root,spec)
    expected=stream.run_identity(R.direct(context/'Dockerfile'))
    stock=stream.decode_installer_run_logs(log.splitlines(),spec['pinsSha256'],expected)
    # A cache hit without an exact previously retained successful seed is
    # never a newly authenticated installer receipt. The plan-specific ARG
    # normally makes the initial cold seed unique.
    require(stock['cached'] is False and isinstance(stock['receipt'],dict) and HEX.fullmatch(stock['receiptLineSha256']) and DIGEST.fullmatch(stock['cacheVertex']),'daily_cache_seed_missing_stock_stdout')
    return {'contract':'rockingest.native-client-daily-cache-seed.v1','planSha256':spec['planSha256'],
            'contextDockerfileSha256':spec['contextDockerfileSha256'],'pinsSha256':spec['pinsSha256'],'installerSha256':spec['installerSha256'],
            'buildLogSha256':R.sha(log),'buildExitSha256':R.sha(R.direct(result_path)),
            'cacheVertex':stock['cacheVertex'],'nativeRunIdentity':stock['nativeRunIdentity'],'receiptLineSha256':stock['receiptLineSha256'],'buildReceipt':stock['receipt']}

def reopen_seed(root,spec,stream):
    """Revalidate the genuine cold seed; never overwrite an older receipt."""
    seed=seed_receipt(root,spec,stream);saved=R.direct(root/'engine-cache-seed.json')
    legacy={k:v for k,v in seed.items() if k!='nativeRunIdentity'}
    require(saved in (R.canonical(seed),R.canonical(legacy)),'native_cache_seed_receipt_changed')
    return seed

def stream_receipt_spec(root,spec,seed):
    return {**spec,'cacheSeedSha256':R.sha(R.direct(root/'engine-cache-seed.json')),
            'cacheSeedBuildLogSha256':seed['buildLogSha256'],'stockInstallerReceiptSha256':seed['receiptLineSha256'],
            'priorNativeRunVertex':seed['cacheVertex'],'priorNativeRunIdentity':seed['nativeRunIdentity']}

def verify_seed_layer(seed,verified):
    # Exact stdout object from the original rawjson log preserves key
    # order. Stock installer writes the same object in JSON.stringify
    # two-space format + LF. Independent layer measurement must match both
    # that file's digest and the original executable hashes.
    receipt=seed['buildReceipt'];providers=receipt.get('providers')
    require(isinstance(providers,list) and len(providers)==4 and
            all(isinstance(p,dict) and isinstance(p.get('command'),str) and
                isinstance(p.get('executableSha256'),str) and HEX.fullmatch(p['executableSha256']) for p in providers) and
            {p['command'] for p in providers}=={'codex','claude','gemini','grok'} and isinstance(verified,dict),
            'daily_stream_stock_installer_layer_changed')
    pretty=(json.dumps(receipt,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()
    require(verified.get('buildReceiptSha256')==R.sha(pretty) and
            verified.get('executables')=={p['command']:p['executableSha256'] for p in providers},
            'daily_stream_stock_installer_layer_changed')

def validate_checkpoint(root,spec,seed):
    cp=root/'native-layer-checkpoint.json';c=json.loads(R.direct(cp));cp_sha=R.sha(R.direct(cp))
    require(set(c)=={'contract','gzipPath','compressedSha256','diffId','size','buildStreamReceiptSha256'} and c['contract']=='rockingest.streamed-native-layer-checkpoint.v1' and
            DIGEST.fullmatch(c['compressedSha256']) and DIGEST.fullmatch(c['diffId']) and type(c['size']) is int and 0<c['size']<=3*1024**3,'daily_stream_checkpoint_invalid')
    path=Path(c['gzipPath']);require(path==root/'native-layer.tar.gz' and path.resolve()==path and path.is_file() and path.stat().st_size==c['size'],'daily_stream_checkpoint_file_changed')
    rr=R.pinned(root/'engine-stream-receipt.json',c['buildStreamReceiptSha256'])
    expect=stream_receipt_spec(root,spec,seed)
    stream=load('stream-export.py');stream.N.set_prefix(spec['prefix'],spec['pinsSha256'])
    context=validate_context(root,spec);expected=stream.run_identity(R.direct(context/'Dockerfile'))
    progress=R.direct(root/'engine-stream-progress.jsonl',limit=stream.PROGRESS_CAP)
    graph=stream.verify_cached_progress(progress.splitlines(),expected)
    require(graph['baseVertex']==seed['nativeRunIdentity']['baseVertex'],'daily_stream_base_graph_changed')
    legacy='priorNativeRunIdentity' not in rr and 'cachedNativeRunIdentity' not in rr
    # An older successful stream receipt had to bind the same solve vertex.
    # Reopen the original raw graph and keep immutable receipt bytes, never
    # upgrade a failed/ambiguous stream or waive a missing new graph field.
    old_same_vertex=legacy and graph['runVertex']==seed['cacheVertex']
    require((old_same_vertex or rr.get('cachedNativeRunIdentity')==graph) and
            all(rr.get(k)==v for k,v in expect.items() if not (old_same_vertex and k=='priorNativeRunIdentity')) and rr['contract']=='rockingest.native-client-cache-stream.v1'
            and rr['cachedRunObserved'] is True and rr['cacheMiss'] is False and rr['buildExit']==0
            and rr['cacheVertex']==graph['runVertex'] and (rr['filteredLayerSha256'],rr['filteredLayerDiffId'],rr['filteredLayerBytes'])==(c['compressedSha256'],c['diffId'],c['size'])
            and type(rr['guardPeakKernelFull']) in (int,float) and 0<=rr['guardPeakKernelFull']<=8
            and rr['buildProgressSha256']==R.sha(progress),'daily_stream_checkpoint_receipt_changed')
    exit=json.loads(R.direct(root/'engine-stream-exit.json'))
    require(exit['contract']=='rockingest.native-client-cache-stream-exit.v1' and exit['returncode']==0 and exit['cachedRunObserved'] is True and exit['cacheMiss'] is False and exit['cacheVertex']==graph['runVertex'] and (old_same_vertex and 'priorNativeRunVertex' not in exit and 'cachedNativeRunIdentity' not in exit or exit.get('priorNativeRunVertex')==seed['cacheVertex'] and exit.get('cachedNativeRunIdentity')==graph) and exit['reason'] is None,'daily_stream_exit_unconfirmed')
    verify_seed_layer(seed,rr['verifiedLayer'])
    return {'checkpoint':c,'checkpointSha256':cp_sha,'receipt':rr,'path':path}

def validate_publication(value,spec,checked):
    c=checked['checkpoint'];rr=checked['receipt']
    require(value['contract']=='rockingest.native-client-streamed-oci-publication.v1' and value['provenance']=='verified_streamed_oci_package' and value['buildKitImageReceiptCreated'] is False and
            value['baseReference']==spec['baseReference'] and value['baseImageId']==spec['baseImageId'] and value['checkpointSha256']==checked['checkpointSha256'] and
            value['buildStreamReceiptSha256']==c['buildStreamReceiptSha256'] and value['payloadLayerDigest']==c['compressedSha256'] and value['payloadDiffId']==c['diffId'] and
            value['targetTag']==spec['target'] and value['sourceCommit']==spec['sourceCommit'] and value['baseLayerCount']==spec['baseLayerCount'] and
            value['verified']==rr['verifiedLayer'] and DIGEST.fullmatch(value['containerimage.digest']),'daily_stream_publication_receipt_changed')

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=('stream','publish'));p.add_argument('spec',type=Path);p.add_argument('--spec-sha',required=True);a=p.parse_args()
    spec=R.pinned(a.spec,a.spec_sha);root=a.spec.parent
    # Reopen immutable daily plan, ordinary candidate source and exact
    # helper bytes even inside the guarded child. No caller-provided rootfs.
    require(a.spec==root/'engine-stream-spec.json' and spec['contract']=='rockingest.native-client-daily-stream-spec.v1','daily_stream_spec_scope')
    x,src=R.plan_open(SimpleNamespace(plan=root/'plan.json',sha256=spec['planSha256']))
    for name in R.STREAM_HELPERS:require(R.direct(HERE/name)==R.git_file(src,x['source']['commit'],'ops/native-clients/'+name),'daily_stream_tool_changed:'+name)
    context=root/'engine-context';expected=stream_spec(SimpleNamespace(plan_sha=spec['planSha256']),x,src,context,R.engine_dockerfile(src,x['source'],spec['planSha256']),R.PREFIX,R.payload_tag(x['source']['commit']),R.payload_labels(x),R.engine_labels(x),R.engine_base(R.module()))
    require(spec==expected,'daily_stream_spec_changed')
    validate_context(root,spec)
    stream=load('stream-export.py');stream.N.set_prefix(spec['prefix'],spec['pinsSha256'])
    pins=R.parse_pins(R.direct(context/R.PINS))
    seed=reopen_seed(root,spec,stream)
    if a.action=='stream':
        try:value=stream.stream_run(root,stream_receipt_spec(root,spec,seed),context,pins,seed['buildReceipt'],spec['payloadLabels'],spec['payloadTag'],admit_module='release_runtime')
        except ValueError as error:
            # Only a guard refused before the actual stream process starts.
            # A settled/unknown interrupted export is retained independently.
            if str(error) not in PRESSURE or any((root/n).exists() for n in ('engine-stream-progress.jsonl','engine-stream-exit.json','native-layer.tar.gz.part','native-layer.tar.gz','engine-stream-receipt.json','native-layer-checkpoint.json')):raise
            value={'contract':'rockingest.native-client-engine-stream-deferred.v1','reason':str(error),'checkpointSha256':R.sha(R.direct(root/'engine-cache-seed.json'))}
    else:
        checked=validate_checkpoint(root,spec,seed)
        try:
            value=publish(spec,checked,pins,seed)
            validate_publication(value,spec,checked)
        except ValueError as error:
            # Shared registry core aborts and confirms exact temporary
            # upload on pressure. An unconfirmed abort is a different error
            # and is never classified as resumable. Immutable equal blobs
            # and manifests are independently reopened on the next attempt.
            if str(error) not in PRESSURE:raise
            value={'contract':'rockingest.native-client-engine-stream-deferred.v1','reason':str(error),'checkpointSha256':checked['checkpointSha256']}
    print(json.dumps(value,sort_keys=True))
def publish(spec,checked,pins,seed):
    # Generic, shared independent re-verification and registry publication.
    publisher=load('stream-publish-core.py');native=load('native-layer.py')
    native.set_prefix(spec['prefix'],spec['pinsSha256'])
    live=R.module()
    def admit():
        live.pressure(running=True)
        require(R.current_pressure()<=8,'streamed_native_kernel_pressure_guard')
    registry=publisher.R.Registry()
    try:
        c=checked['checkpoint'];rr=checked['receipt'];path=checked['path']
        layer={'mediaType':publisher.R.GZIP_LAYER[publisher.R.OCI_MANIFEST],'digest':c['compressedSha256'],'size':c['size']}
        files={'app/native-client-pins.json':spec['pinsSha256'],'app/native-client-install.mjs':spec['installerSha256']}
        st=path.lstat()
        require(path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1 and not st.st_mode&0o022 and
                0<st.st_size<=native.MAX_COMPRESSED,'daily_stream_untrusted_layer')
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,'rb') as f:
            publisher.unchanged(f,path,st)
            require(st.st_size==c['size'],'daily_stream_verified_layer_size_changed')
            measured=native.verify_layer(f,layer,c['diffId'],files,pins,admit,True)
            require(measured==rr['verifiedLayer'],'daily_stream_independent_layer_receipt_changed')
            publisher.unchanged(f,path,st)
            published=publisher.publish_verified_stream(registry,base=spec['baseReference'],target=spec['target'],file=f,path=path,st=st,layer=layer,diff_id=c['diffId'],
                       measured=measured,labels=spec['labels'],commit=spec['sourceCommit'],base_id=spec['baseImageId'],
                       stream_receipt_sha=c['buildStreamReceiptSha256'],base_layer_count=spec['baseLayerCount'],admit=admit)
        return {'contract':'rockingest.native-client-streamed-oci-publication.v1','provenance':'verified_streamed_oci_package',
                'checkpointSha256':checked['checkpointSha256'],'buildStreamReceiptSha256':c['buildStreamReceiptSha256'],
                **published,'buildKitImageReceiptCreated':False}
    finally:registry.close()

if __name__=='__main__':main()
