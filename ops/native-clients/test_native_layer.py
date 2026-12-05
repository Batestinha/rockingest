import copy,gzip,hashlib,importlib.util,io,json,pathlib,tarfile,unittest
P=pathlib.Path(__file__).parent
spec=importlib.util.spec_from_file_location('payload',P/'native-layer.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);R=m.R
pins=json.loads((P/'pins.json').read_bytes())
rawpin=json.dumps(pins).encode();pinsha=hashlib.sha256(rawpin).hexdigest()
m.set_prefix('/opt/rockingest-native-clients-'+pinsha[:16],pinsha)
node=json.loads((P/'node-base-config.json').read_bytes());nm=json.loads((P/'node-base-manifest.json').read_bytes())
def synthetic(extra=(),alter=None):
    rows={}
    def item(path,kind,body=None):
        rows[path]=(kind,body)
        current=pathlib.PurePosixPath(path).parent
        while str(current)!='.':
            rows.setdefault(str(current),('dir',None));current=current.parent
    pinraw=json.dumps(pins).encode();install=b'fixture installer only'
    for path,raw in [('app/native-client-pins.json',pinraw),('app/native-client-install.mjs',install)]:item(path,'file',raw)
    providers=[]
    for p in pins['providers']:
        name=p['command'];rel='lib/node_modules/'+p['package']+'/'+p['bin'];binary=('test:'+name).encode()
        item(m.PREFIX+'/'+rel,'file',binary)
        item(m.PREFIX+'/bin/'+name,'link','../'+rel)
        providers.append({**{k:p[k] for k in ('provider','package','version','command')},'declaredBin':p['bin'],'actualBin':rel,'executableSha256':hashlib.sha256(binary).hexdigest()})
    item(m.RECEIPT,'file',json.dumps({'contract':'rockingest.native-client-build.v1','role':'engine','platform':pins['platform'],'pinSha256':hashlib.sha256(pinraw).hexdigest(),'providers':providers}).encode())
    for path,dest in m.CANON.items():item(path,'link',dest)
    rows.update(extra)
    if alter:alter(rows)
    out=io.BytesIO()
    with tarfile.open(fileobj=out,mode='w') as t:
        for path,(kind,body) in sorted(rows.items()):
            e=tarfile.TarInfo(path);e.uid=e.gid=0
            if kind=='dir':e.type=tarfile.DIRTYPE;e.mode=0o755
            elif kind=='link':e.type=tarfile.SYMTYPE;e.linkname=body;e.mode=0o777
            elif kind=='hard':e.type=tarfile.LNKTYPE;e.linkname=body;e.mode=0o755
            else:e.mode=0o644;e.size=len(body)
            t.addfile(e,io.BytesIO(body) if kind=='file' else None)
    raw=out.getvalue();gz=gzip.compress(raw,mtime=0)
    return gz,R.descriptor(R.GZIP_LAYER[R.OCI_MANIFEST],gz),R.digest(raw),{'app/native-client-pins.json':hashlib.sha256(pinraw).hexdigest(),'app/native-client-install.mjs':hashlib.sha256(install).hexdigest()}
class NativeTests(unittest.TestCase):
 def verify(self,**kw):
    raw,desc,diff,files=synthetic(**kw);return m.verify_layer(io.BytesIO(raw),desc,diff,files,pins,pace=False)
 def test_complete_payload(self):
    self.assertEqual(set(self.verify()['executables']),set(m.CMDS))
 def test_wrong_scope_residue_and_bad_link(self):
    for extra in [(('/root/.npm/secret',('file',b'x')),),(('tmp/secret',('file',b'x')),),((m.PREFIX+'/file',('link','../../../etc/passwd')),),((m.PREFIX+'/.wh.x',('file',b'')),),(('usr/local/bin/codex',('link','/usr/bin/other')),),((m.PREFIX+'/file',('hard','etc/passwd')),)]:
        with self.subTest(extra=extra),self.assertRaises(ValueError):self.verify(extra=extra)
 def test_wrong_pin_or_exec_data(self):
    for path in ('app/native-client-pins.json', m.PREFIX+'/lib/node_modules/'+pins['providers'][0]['package']+'/'+pins['providers'][0]['bin']):
        with self.assertRaises(ValueError):self.verify(alter=lambda r:r.update({path:('file',b'changed')}))
 def test_real_node_tail_metadata_and_wrong_base(self):
    raw,desc,diff,files=synthetic();pm=copy.deepcopy(nm);pm['layers'].append(desc);pc=copy.deepcopy(node)
    labels={'test':'only'};pc['config']['Labels']=labels;pc['history'].append({'created_by':'RUN /bin/sh -c /native-install/install.mjs engine /'+m.PREFIX+' # buildkit'})
    pc['rootfs']['diff_ids'].append(diff)
    self.assertEqual(m.checked_node_tail(pm,pc,labels,nm,node)[0],desc)
    for mutation in ('layers','diffids','history','config'):
        a,b=copy.deepcopy(pm),copy.deepcopy(pc)
        if mutation=='layers':a['layers'][0]['digest']='sha256:'+'a'*64
        if mutation=='diffids':b['rootfs']['diff_ids'][0]='sha256:'+'a'*64
        if mutation=='history':b['history'][1]['created_by']='different'
        if mutation=='config':b['config']['Cmd']=['other']
        with self.assertRaises(ValueError):m.checked_node_tail(a,b,labels,nm,node)
if __name__=='__main__':unittest.main()
