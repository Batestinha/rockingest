#!/usr/bin/env python3
"""Shared OCI publish primitives; caller owns verified source/plan/checkpoint authority."""
import copy,hashlib,importlib.util,json,os,re,time
from pathlib import Path
from urllib.parse import parse_qsl,quote,urlsplit
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('stream_registry_base',HERE/'registry-base.py')
R=importlib.util.module_from_spec(spec);spec.loader.exec_module(R)
HEX=re.compile(r'[a-f0-9]{64}\Z');OID=re.compile(r'[a-f0-9]{40}\Z')
RATE=4*1024*1024;CHUNK=1024*1024
def require(ok,reason):
    if not ok:raise ValueError(reason)

def identity(st):
    return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)

def unchanged(file,path,st):
    require(identity(os.fstat(file.fileno()))==identity(st)==identity(Path(path).lstat()),'streamed_native_checkpoint_changed')

def upload_location(headers,repo,expected_uuid=None):
    """Validate and retain only the same registry-assigned temp upload URL."""
    uuid=headers.get('docker-upload-uuid')
    require(isinstance(uuid,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}',uuid) and (expected_uuid is None or uuid==expected_uuid),
            'streamed_native_upload_uuid_changed')
    loc=headers.get('location');require(isinstance(loc,str) and 0<len(loc)<=8192 and not any(ord(c)<32 for c in loc),'streamed_native_upload_location_invalid')
    u=urlsplit(loc);expected=f'/v2/{repo}/blobs/uploads/{uuid}'
    require((not u.scheme and not u.netloc or u.scheme=='https' and u.netloc==R.REGISTRY) and not u.fragment and
            u.path==expected and len(u.query)<=4096,'streamed_native_upload_location_changed')
    try:pairs=parse_qsl(u.query,keep_blank_values=True,strict_parsing=True,max_num_fields=2)
    except ValueError:raise ValueError('streamed_native_upload_state_invalid') from None
    require(not pairs or len(pairs)==1 and pairs[0][0]=='_state' and len(pairs[0][1])>0 and all(32<=ord(c)<127 for c in pairs[0][1]),
            'streamed_native_upload_state_invalid')
    return uuid,u.path+('?' +u.query if u.query else '')

def upload_range(headers,offset):
    value=headers.get('range');expected='0-'+str(max(0,offset-1))
    require(value in (expected,'bytes='+expected),'streamed_native_upload_range_changed')

def put_layer(registry,repo,file,path,st,layer,admit=lambda:None,*,pace=True,chunk_size=CHUNK):
    """Use stock mTLS registry connection, bounded byte chunks and exact ranges."""
    require(type(chunk_size) is int and 1<=chunk_size<=RATE,'streamed_native_upload_chunk_invalid')
    if registry.head_blob(repo,layer):
        unchanged(file,path,st);return {'blobExisted':True,'uploadedBytes':0,'uploadChunks':0}
    admit()
    code,h,_=registry.metadata('POST',f'/v2/{repo}/blobs/uploads/',body=b'')
    require(code==202,'streamed_native_upload_start_refused')
    uuid,location=upload_location(h,repo)
    committed=False
    try:
        upload_range(h,0)
        file.seek(0);unchanged(file,path,st)
        digest=hashlib.sha256();sent=0;chunks=0;start=time.monotonic()
        while sent<layer['size']:
            admit()
            amount=min(chunk_size,layer['size']-sent)
            data=file.read(amount)
            require(len(data)==amount,'streamed_native_upload_source_truncated')
            digest.update(data)
            if pace:
                wait=start+(sent+amount)/RATE-time.monotonic()
                if wait>0:time.sleep(wait)
            admit()
            status,response,_=registry.metadata('PATCH',location,headers={'Content-Type':'application/octet-stream',
                'Content-Range':str(sent)+'-'+str(sent+amount-1),'Content-Length':str(amount)},body=data)
            require(status==202,'streamed_native_upload_patch_refused')
            # New state is usable for exact abort even on wrong range.
            _,location=upload_location(response,repo,uuid)
            sent+=amount;chunks+=1;upload_range(response,sent)
        require(not file.read(1) and sent==layer['size'] and 'sha256:'+digest.hexdigest()==layer['digest'],
                'streamed_native_upload_source_digest_changed')
        unchanged(file,path,st);admit()
        finish=location+('&' if '?' in location else '?')+'digest='+quote(layer['digest'],safe=':')
        status,h,_=registry.metadata('PUT',finish,headers={'Content-Type':'application/octet-stream','Content-Length':'0'},body=b'')
        require(status==201 and h.get('docker-content-digest')==layer['digest'],'streamed_native_upload_commit_unconfirmed')
        require(registry.head_blob(repo,layer),'streamed_native_upload_commit_blob_missing')
        committed=True
        return {'blobExisted':False,'uploadedBytes':sent,'uploadChunks':chunks}
    finally:
        if not committed:
            # Only the exact session from our POST and subsequent validated
            # responses. No repository-wide blob delete or retry.
            try:
                status,_,_=registry.metadata('DELETE',location)
                require(status in (202,204,404),'streamed_native_upload_abort_unconfirmed')
            except Exception:
                raise ValueError('streamed_native_upload_abort_unconfirmed') from None

def publish_verified_stream(registry,*,base,target,file,path,st,layer,diff_id,measured,labels,commit,base_id,
                            stream_receipt_sha,base_layer_count,admit=lambda:None,pace=True,chunk_size=CHUNK,compressed_cap=3*1024**3,receipt_kind="cache-stream",upload=None):
    """Compose already independently verified file bytes under caller's pinned authority.

    The caller must perform the exact stock allowed-path/receipt verification
    on this still-open file descriptor and bind its plan and source; this
    low-level operation never substitutes for that authority.
    """
    require(HEX.fullmatch(stream_receipt_sha) and OID.fullmatch(commit) and type(base_layer_count) is int and
            1<=base_layer_count<=125 and measured['compressedBytes']==layer['size'],'streamed_native_verified_input_invalid')
    R.checked_digest(diff_id);R.checked_digest(base_id);R.check_descriptor(layer,R.GZIP_ACCEPT,compressed_cap)
    repo,tag=R.checked_reference(target);b_repo,address=R.checked_reference(base);R.checked_digest(address)
    require(repo==b_repo and not tag.startswith('sha256:'),'streamed_native_verified_target_scope')
    unchanged(file,path,st)
    top,selected,old=R.read_base(registry,base);oc,ol=R.image_config(registry,repo,old)
    require(old['config']['digest']==base_id and len(ol)==base_layer_count and all(registry.head_blob(repo,e) for e in ol),
            'streamed_native_baseline_layers_changed')
    updated=copy.deepcopy(oc);key='ROCKINGEST_ENGINE_REVISION='
    env=updated['config']['Env'];require(sum(e.startswith(key) for e in env)==1,'streamed_native_engine_revision_undefined')
    updated['config']['Env']=[key+commit if e.startswith(key) else e for e in env]
    updated['config']['Labels']={**(updated['config'].get('Labels') or {}),**labels}
    updated['rootfs']['diff_ids'].append(diff_id)
    require(receipt_kind in ('cache-stream','official-package'),'native_publication_receipt_kind_invalid')
    updated['history'].append({'created_by':'Rockingest verified '+('streamed OCI native package' if receipt_kind=='cache-stream' else 'official native package units'),
                               'comment':receipt_kind+'-receipt-sha256:'+stream_receipt_sha})
    kind=old['mediaType'];raw=R.encoded(updated);manifest=copy.deepcopy(old)
    manifest['config']=R.descriptor(R.CONFIG[kind],raw)
    manifest['layers'].append(dict(layer,mediaType=R.GZIP_LAYER[kind]))
    mraw=R.encoded(manifest);leaf=R.digest(mraw)
    if selected:
        final=R.encoded({'schemaVersion':2,'mediaType':top['mediaType'],'manifests':[{'mediaType':kind,'digest':leaf,'size':len(mraw),'platform':R.PLATFORM}]})
        final_kind=top['mediaType']
    else:final=mraw;final_kind=kind
    expected=R.digest(final);existing=registry.head_manifest(repo,tag)
    require(existing in (None,expected),'streamed_native_target_exists_different')
    unchanged(file,path,st)
    transfer=(upload or put_layer)(registry,repo,file,path,st,layer,admit,pace=pace,chunk_size=chunk_size)
    admit();unchanged(file,path,st)
    registry.upload_config(repo,manifest['config'],raw)
    registry.publish_manifest(repo,leaf,kind,mraw)
    if selected:registry.publish_manifest(repo,expected,final_kind,final)
    registry.publish_manifest(repo,tag,final_kind,final)
    require(registry.head_manifest(repo,tag)==expected and registry.head_blob(repo,layer) and
            registry.read_manifest(repo,expected)==json.loads(final) and registry.read_manifest(repo,leaf)==manifest and
            registry.read_config(repo,manifest['config'])==updated,'streamed_native_registry_readback_changed')
    return {'containerimage.digest':expected,'runtimeManifestDigest':leaf,'runtimeConfigDigest':manifest['config']['digest'],
            'baseReference':base,'baseImageId':base_id,'targetTag':target,'sourceCommit':commit,'payloadLayerDigest':layer['digest'],'payloadDiffId':diff_id,
            'baseLayerCount':len(ol),'baseLayerBytes':sum(e['size'] for e in ol),'verified':measured,
            'targetAlreadyIdentical':existing==expected,**transfer}

