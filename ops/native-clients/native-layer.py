#!/usr/bin/env python3
"""Publish a single independently verified final-path native RUN layer."""
import argparse, copy, gzip, hashlib, importlib.util, json, os, posixpath, re, sys, tarfile, time
from pathlib import Path
D=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('registry_base',D/'registry-base.py')
R=importlib.util.module_from_spec(spec);spec.loader.exec_module(R)
require=R.require
NODE='sha256:a05717adfe7289e2a0fa36a694dc430a510adab6467c7036e51551198935abef'
NODE_CONFIG='sha256:37d261af2f28c985300159907b3575517a8d9f1f2f59a64d9c35d61dab65d030'
PREFIX='opt/rockingest-native-clients'
SCOPES=('@openai','@anthropic-ai','@google','@xai-official')
CMDS=('codex','claude','gemini','grok')
CANON={**{'usr/local/bin/'+x:'/'+PREFIX+'/bin/'+x for x in CMDS},
       **{'usr/local/lib/node_modules/'+x:'/'+PREFIX+'/lib/node_modules/'+x for x in SCOPES}}
ANCESTORS={'.','opt','app','usr','usr/local','usr/local/bin','usr/local/lib','usr/local/lib/node_modules'}
RECEIPT=PREFIX+'/share/rockingest/native-client-build.json'
MAX_COMPRESSED=3*1024**3
MAX_PLAIN=7*1024**3
MAX_MEMBERS=75000

def set_prefix(value,pin):
    global PREFIX,CANON,RECEIPT
    require(re.fullmatch('[a-f0-9]{64}',pin) and value=='/opt/rockingest-native-clients-'+pin[:16],'native dynamic prefix identity differs')
    PREFIX=value[1:]
    CANON={**{'usr/local/bin/'+x:'/'+PREFIX+'/bin/'+x for x in CMDS}, **{'usr/local/lib/node_modules/'+x:'/'+PREFIX+'/lib/node_modules/'+x for x in SCOPES}}
    RECEIPT=PREFIX+'/share/rockingest/native-client-build.json'

def read_expected(path,address):
    raw=path.read_bytes();require(len(raw)<128*1024 and R.digest(raw)==address,'official Node metadata digest differs')
    return json.loads(raw)

def within(value):return value==PREFIX or value.startswith(PREFIX+'/')
def clean(name):
    require(isinstance(name,str) and 0<len(name)<=2048 and not name.startswith('/') and not any(ord(c)<32 for c in name),'invalid native member name')
    while name.startswith('./'):name=name[2:]
    name=name.rstrip('/') or '.'
    require(all(p not in {'','..','.'} and not p.startswith('.wh.') for p in name.split('/')) or name=='.','invalid native tar path')
    return name

class PacingStream(R.MeasuredStream):
    def __init__(self,stream,cap,admit):
        super().__init__(stream,cap);self.admit=admit;self.next=0;self.start=time.monotonic()
    def read(self,n=-1):
        if self.count>=self.next:
            self.admit();self.next=self.count+4*1024**2
        data=super().read(n)
        delay=self.start+self.count/(4*1024**2)-time.monotonic()
        if delay>0:time.sleep(delay)
        return data

def verify_layer(stream,layer,diff,files,pins,admit=lambda:None,pace=True):
    require(layer['mediaType'] in R.GZIP_ACCEPT and layer['size']<=MAX_COMPRESSED,'native compressed cap')
    compressed=PacingStream(stream,layer['size'],admit) if pace else R.MeasuredStream(stream,layer['size'])
    expected_receipt=None;seen={};metadata={};count=0
    with gzip.GzipFile(fileobj=compressed) as archive:
        plain=R.MeasuredStream(archive,MAX_PLAIN)
        with tarfile.open(fileobj=plain,mode='r|') as tf:
            for e in tf:
                count+=1;require(count<=MAX_MEMBERS,'native file count cap')
                path=clean(e.name)
                require(path not in seen and e.uid==0 and e.gid==0 and not e.mode&0o7000 and (e.issym() or not e.mode&0o022)
                    and not any('xattr' in k.lower() or 'sparse' in k.lower() for k in e.pax_headers),'unsafe or repeated native member')
                require(not e.sparse and (within(path) or path in ANCESTORS or path in CANON or path in files),'unexpected native payload path: '+path)
                if path in ANCESTORS:
                    require(e.isdir() and e.mode&0o7777==0o755,'native ancestor not a regular 0755 directory')
                if path in CANON:
                    require(e.issym() and e.linkname==CANON[path],'canonical native link differs: '+path)
                elif e.issym() or e.islnk():
                    require(within(path),'unexpected link outside native prefix')
                    target=posixpath.normpath(posixpath.join(posixpath.dirname(path),e.linkname)) if e.issym() else clean(e.linkname)
                    require(not e.linkname.startswith('/') and within(target),'native link escaped prefix')
                    metadata[path]={'target':target,'type':'symlink' if e.issym() else 'hardlink'}
                elif e.isfile():
                    require(e.size<=2*1024**3,'native member size cap')
                    h=hashlib.sha256();buf=bytearray() if path==RECEIPT else None
                    with tf.extractfile(e) as src:
                        while data:=src.read(1024*1024):
                            h.update(data)
                            if buf is not None:
                                require(len(buf)+len(data)<=128*1024,'native receipt too large');buf.extend(data)
                    meta={'sha256':h.hexdigest(),'bytes':e.size};metadata[path]=meta
                    if path in files:require(meta['sha256']==files[path] and e.mode&0o7777==0o644,'native input differs: '+path)
                    if buf is not None:expected_receipt=json.loads(buf)
                else:
                    require(e.isdir() and (within(path) or path in ANCESTORS),'nonregular native member')
                seen[path]='dir' if e.isdir() else 'file' if e.isfile() else 'link'
        while chunk:=plain.read(64*1024):require(not any(chunk),'unexpected native tar trailer')
        require(plain.address()==diff,'native uncompressed digest differs')
    require(compressed.count==layer['size'] and compressed.address()==layer['digest'],'native compressed digest differs')
    require(set(files)|set(CANON)|{RECEIPT} <=set(seen),'native required payload missing')
    for path in seen:
        parent=posixpath.dirname(path)
        while parent and within(parent):
            require(seen.get(parent)=='dir','native ancestor missing or is link: '+parent);parent=posixpath.dirname(parent)
    def target(path):
        visited=set()
        while 'target' in metadata.get(path,{}):
            require(path not in visited and len(visited)<12,'native link cycle')
            visited.add(path);path=metadata[path]['target']
        require(seen.get(path) in {'file','dir'},'native link target missing')
        return path
    for path,entry in metadata.items():
        if 'target' in entry:target(path)
    for name,dest in CANON.items():
        require(dest[1:] in seen,'canonical native target missing')
    pmap={p['command']:p for p in pins['providers']}
    require(set(pmap)==set(CMDS),'approved native command roster differs')
    r=expected_receipt
    require(isinstance(r,dict) and r.get('contract')=='rockingest.native-client-build.v1' and r.get('role')=='engine' and r.get('platform')==pins['platform'] and r.get('pinSha256')==files['app/native-client-pins.json'],'native install receipt identity differs')
    require(len(r['providers'])==len(pmap) and {p['command'] for p in r['providers']}==set(pmap),'native install receipt roster differs')
    for p in r['providers']:
        approved=pmap[p['command']]
        require(all(p[k]==approved[k] for k in ('provider','package','version','command')) and p.get('declaredBin')==approved['bin'],'native install receipt package differs')
        actual=target(PREFIX+'/bin/'+p['command'])
        require(actual==target(PREFIX+'/'+p['actualBin']) and metadata[actual]['sha256']==p['executableSha256'],'native executable receipt differs')
    return {'compressedBytes':compressed.count,'uncompressedBytes':plain.count,'members':count,'executables':{p['command']:p['executableSha256'] for p in r['providers']},'buildReceiptSha256':metadata[RECEIPT]['sha256']}

def descriptor_bytes(value):return value['digest'],value['size']
def checked_node_tail(manifest,config,labels,node_manifest,node_config):
    prior=node_manifest['layers'];new=manifest['layers']
    require(len(new)==len(prior)+1 and all(descriptor_bytes(a)==descriptor_bytes(b) and (a['mediaType']==b['mediaType'] or {a['mediaType'],b['mediaType']}<=R.GZIP_ACCEPT) for a,b in zip(prior,new)),'native payload Node base layer ancestry differs')
    require(config['rootfs']['diff_ids'][:-1]==node_config['rootfs']['diff_ids'] and config['rootfs']['type']=='layers','native payload Node base diff ID ancestry differs')
    original=node_config['history'];history=config['history']
    # BuildKit adds one RUN plus one or more LABEL metadata records.
    require(history[:len(original)]==original,'native payload Node base history differs')
    added=history[len(original):];run=[e for e in added if not e.get('empty_layer')]
    require(len(run)==1 and 'RUN' in run[0].get('created_by','')[:10] and ('/native-install/install.mjs engine /'+PREFIX+' ') in (run[0]['created_by']+' '),'native layer is not stock final-path RUN')
    require(all(e is run[0] or e.get('empty_layer') and e.get('created_by','').lstrip().startswith('LABEL ') for e in added),'native payload unexpected history')
    expected=copy.deepcopy(node_config['config']);expected['Labels']={**(expected.get('Labels') or {}),**labels}
    require(config['config']==expected,'native payload Node effective runtime config differs')
    return new[-1],config['rootfs']['diff_ids'][-1],run[0]

def compose(registry,base,payload,target,payload_labels,labels,commit,base_id,pins,files,prefix,admit=lambda:None,pace=True):
    set_prefix(prefix,files['app/native-client-pins.json']);admit()
    repo,target_name=R.checked_reference(target);base_repo,base_digest=R.checked_reference(base);pr,pdigest=R.checked_reference(payload)
    require(repo==base_repo==pr and target_name!=pdigest and not target_name.startswith('sha256:'),'native repository scope differs')
    R.checked_digest(pdigest)
    node_manifest=read_expected(D/'node-base-manifest.json',NODE);node_config=read_expected(D/'node-base-config.json',NODE_CONFIG)
    require(node_manifest['config']['digest']==NODE_CONFIG,'official Node metadata relation differs')
    top,selected,old=R.read_base(registry,base)
    oc,ol=R.image_config(registry,repo,old)
    require(old['config']['digest']==base_id and all(registry.head_blob(repo,entry) for entry in ol),'registered engine base/config/retained layer missing')
    pm=registry.read_manifest(repo,pdigest);require(pm['mediaType']==R.OCI_MANIFEST,'native payload must be single OCI runtime')
    pc,pl=R.image_config(registry,repo,pm)
    layer,diff,history=checked_node_tail(pm,pc,payload_labels,node_manifest,node_config)
    with registry.request('GET',f"/v2/{repo}/blobs/{layer['digest']}") as response:
        require(response.status==200 and response.getheader('Docker-Content-Digest')==layer['digest'] and response.getheader('Content-Length')==str(layer['size']),'native layer response descriptor differs')
        measured=verify_layer(response,layer,diff,files,pins,admit,pace)
    updated=copy.deepcopy(oc);key='ROCKINGEST_ENGINE_REVISION='
    env=updated['config']['Env'];require(sum(e.startswith(key) for e in env)==1,'engine effective revision not explicit')
    updated['config']['Env']=[key+commit if e.startswith(key) else e for e in env]
    updated['config']['Labels']={**(updated['config'].get('Labels') or {}),**labels}
    updated['rootfs']['diff_ids'].append(diff);updated['history'].append(history)
    raw=R.encoded(updated);kind=old['mediaType'];manifest=copy.deepcopy(old)
    manifest['config']=R.descriptor(R.CONFIG[kind],raw);manifest['layers'].append(dict(layer,mediaType=R.GZIP_LAYER[kind]))
    mraw=R.encoded(manifest);leaf=R.digest(mraw)
    if selected:
        final=R.encoded({'schemaVersion':2,'mediaType':top['mediaType'],'manifests':[{'mediaType':kind,'digest':leaf,'size':len(mraw),'platform':R.PLATFORM}]})
        final_kind=top['mediaType']
    else:final=mraw;final_kind=kind
    expected=R.digest(final);existing=registry.head_manifest(repo,target_name)
    require(existing in (None,expected),'native target exists with different identity')
    admit();registry.upload_config(repo,manifest['config'],raw)
    registry.publish_manifest(repo,leaf,kind,mraw)
    if selected:registry.publish_manifest(repo,expected,final_kind,final)
    registry.publish_manifest(repo,target_name,final_kind,final)
    require(registry.read_manifest(repo,expected)==json.loads(final) and registry.read_manifest(repo,leaf)==manifest and registry.read_config(repo,manifest['config'])==updated,'native registry result differs')
    return {'containerimage.digest':expected,'runtimeManifestDigest':leaf,'runtimeConfigDigest':manifest['config']['digest'],'baseReference':base,'baseImageId':base_id,'payloadReference':payload,'payloadLayerDigest':layer['digest'],'payloadDiffId':diff,'baseLayerCount':len(ol),'baseLayerBytes':sum(v['size'] for v in ol),'verified':measured,'reused':existing==expected}

def main():
    p=argparse.ArgumentParser();p.add_argument('spec',type=Path,nargs='?');p.add_argument('--check-empty');args=p.parse_args()
    require(bool(args.spec)!=bool(args.check_empty),'native compose operation is ambiguous')
    if args.check_empty:
        repo,tag=R.checked_reference(args.check_empty)
        registry=R.Registry()
        try: require(registry.head_manifest(repo,tag) is None,'unreviewed prior native payload tag exists')
        finally: registry.close()
        return
    config=json.loads(args.spec.read_bytes())
    # Same external pressure state as the role builder. This runs under the
    # installed topomare-guarded-build shared lock, no child build or pull.
    source=importlib.util.spec_from_file_location('operator_live',D/'release_runtime.py')
    live=importlib.util.module_from_spec(source);source.loader.exec_module(live)
    def admit():
        live.pressure(running=True)
        v=next(s for s in Path('/proc/pressure/io').read_text().splitlines() if s.startswith('full '))
        require(float(v.split()[1].split('=')[1])<=8,'native compose kernel pressure guard')
    with_registry=R.Registry()
    try: print(json.dumps(compose(with_registry,**config,admit=admit),sort_keys=True))
    finally:with_registry.close()
if __name__=='__main__':main()
