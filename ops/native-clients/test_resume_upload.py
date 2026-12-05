import hashlib,importlib.util,json,os,tempfile,unittest
from pathlib import Path
def load(name):
    s=importlib.util.spec_from_file_location(name,Path(__file__).with_name(name+'.py'));m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
C=load('stream-publish-core');U=load('resume-upload')
REPO='topomare/rockingest-engine-qualified'
class Registry:
    def __init__(self):
        self.data=b'';self.committed=False;self.post=0;self.patch=0;self.lost=False;self.bad=False;self.expire=False;self.gets=[]
    def head_blob(self,repo,layer):return self.committed and hashlib.sha256(self.data).hexdigest()==layer['digest'][7:]
    def metadata(self,method,path,headers=None,body=None):
        loc=f'/v2/{REPO}/blobs/uploads/test-id-{self.post or 1}'
        def h():return {'range':f'0-{max(0,len(self.data)-1)}','docker-upload-uuid':'test-id-'+str(self.post or 1),'location':loc+'?_state=opaque%2Bstate%3D'}
        if method=='POST':
            self.post+=1;loc=f'/v2/{REPO}/blobs/uploads/test-id-{self.post}';return 202,h(),b''
        if method=='GET':
            self.gets.append(path)
            if self.expire:self.expire=False;self.data=b'';return 404,{},b''
            return 204,{**h(),**({'range':'0-999'} if self.bad else {})},b''
        if method=='PATCH':
            self.patch+=1;self.data+=body
            if self.lost:self.lost=False;raise OSError('lost ACK')
            return 202,h(),b''
        if method=='PUT':
            self.committed=True;return 201,{'docker-content-digest':'sha256:'+hashlib.sha256(self.data).hexdigest()},b''
        raise AssertionError((method,path))
class Tests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.d=Path(t.name);self.path=self.d/'layer.gz';self.path.write_bytes(b'abcdefghijklmno');self.reg=Registry();self.uid=os.geteuid()
        self.layer={'digest':'sha256:'+U.sha(self.path.read_bytes()),'size':15,'mediaType':'gzip'}
    def send(self,admit=lambda:None):
        with self.path.open('rb') as f:return U.send(C,self.d,self.reg,REPO,f,self.path,self.path.stat(),self.layer,'a'*64,admit,pace=False,chunk_size=5,uid=self.uid)
    def test_pressure_resume_exact_uuid(self):
        def admit():
            if len(self.reg.data)>=5:raise ValueError('pressure')
        with self.assertRaisesRegex(ValueError,'pressure'):self.send(admit)
        self.assertEqual(self.reg.data,b'abcde')
        result=self.send();self.assertEqual(result['uploadedBytes'],10);self.assertEqual(self.reg.post,1);self.assertEqual(self.reg.patch,3)
        self.assertTrue(self.send()['blobExisted'])
    def test_lost_patch_ack_resume(self):
        self.reg.lost=True
        with self.assertRaisesRegex(U.UploadDeferred,'resume_required'):self.send()
        self.assertEqual(len(self.reg.data),5)
        self.assertEqual(self.send()['uploadedBytes'],10)
        self.assertEqual(self.reg.post,1);self.assertEqual(self.reg.data,self.path.read_bytes())
    def test_wrong_range_fails_without_new_write(self):
        self.reg.lost=True
        with self.assertRaisesRegex(U.UploadDeferred,'resume_required'):self.send()
        self.reg.bad=True
        with self.assertRaises(ValueError):self.send()
        self.assertEqual(self.reg.patch,1);self.assertEqual(self.reg.post,1)
    def test_opaque_status_query_and_confirmed_expired_session_only(self):
        def admit():
            if len(self.reg.data)>=5:raise ValueError('pressure')
        with self.assertRaisesRegex(ValueError,'pressure'):self.send(admit)
        self.reg.expire=True
        result=self.send()
        self.assertEqual(self.reg.post,2);self.assertEqual(result['uploadedBytes'],15)
        self.assertEqual(self.reg.gets,[f'/v2/{REPO}/blobs/uploads/test-id-1?_state=opaque%2Bstate%3D'])
        rows=[json.loads(p.read_text()) for p in sorted((self.d/'upload-state').glob('*.json'))]
        ev=next(v for v in rows if v['phase']=='expired')
        self.assertEqual((ev['status'],ev['offset'],ev['uuid'],ev['verifiedBlobAbsent']),(404,5,'test-id-1',True))
    def test_changed_file_refused(self):
        def admit():
            if len(self.reg.data)>=5:raise ValueError('pressure')
        with self.assertRaises(ValueError):self.send(admit)
        self.path.write_bytes(b'ABCDEFGHIJKLMNO')
        with self.assertRaisesRegex(ValueError,'binding_changed'):self.send()
if __name__=='__main__':unittest.main()
