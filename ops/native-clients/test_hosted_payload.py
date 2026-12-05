import hashlib,io,json,os,tarfile,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import hosted_payload as h

class Tests(unittest.TestCase):
    def test_exact_current_inputs(self):
        self.assertEqual(h.sha((h.HERE/'pins.json').read_bytes()),h.PINS)
        self.assertEqual(h.sha((h.HERE/'install.mjs').read_bytes()),h.INSTALLER)
    def test_triggers_and_source_binding(self):
        commit='a'*40;tree='b'*40
        e={'GITHUB_ACTIONS':'true','GITHUB_REPOSITORY':'Batestinha/rockingest','GITHUB_REF':h.BRANCH,'GITHUB_SHA':commit,
           'GITHUB_WORKFLOW_SHA':commit,'GITHUB_JOB':'engine-payload','GITHUB_WORKFLOW':h.WORKFLOW,
           'GITHUB_WORKFLOW_REF':'Batestinha/rockingest/'+h.WORKFLOW_FILE+'@'+h.BRANCH,'RUNNER_OS':'Linux','RUNNER_ARCH':'X64','GITHUB_RUN_ID':'10','GITHUB_RUN_ATTEMPT':'1'}
        self.assertEqual(h.metadata(e,commit,tree)['runId'],10)
        for key,value in [('GITHUB_REF','refs/heads/main'),('GITHUB_WORKFLOW_SHA','c'*40),('RUNNER_ARCH','ARM64'),('GITHUB_REPOSITORY','fork/rockingest')]:
            with self.subTest(key=key):
                with self.assertRaises(ValueError):h.metadata({**e,key:value},commit,tree)
    def test_immutable_node_config(self):
        shape={'Id':h.NODE_CONFIG,'Os':'linux','Architecture':'amd64','RepoDigests':[h.NODE.removeprefix('docker.io/library/')]}
        self.assertEqual(h.node_identity(shape)['platform'],'linux/amd64')
        with self.assertRaises(ValueError):h.node_identity({**shape,'Id':'sha256:'+'c'*64})
    def test_chunk_order_and_complete_digest(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);out=p/'out';out.mkdir();f=p/'layer';f.write_bytes(b'abcdefghijk')
            with patch.object(h,'CHUNK',4):
                rows,digest,n=h.chunks(f,out)
            self.assertEqual([r['offset'] for r in rows],[0,4,8]);self.assertEqual([r['size'] for r in rows],[4,4,3])
            self.assertEqual(b''.join((out/r['name']).read_bytes() for r in rows),f.read_bytes())
            self.assertEqual([r['sha256'] for r in rows],[h.sha((out/r['name']).read_bytes()) for r in rows])
            self.assertEqual((digest,n),('sha256:'+h.sha(f.read_bytes()),11))
    def test_stock_receipt_raw_stdout_and_runtime_binding(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);v={'contract':'rockingest.native-client-build.v1','role':'engine','pinSha256':h.PINS,'providers':[{'provider':'xai','version':'v','executableSha256':'a'*64}]}
            raw=json.dumps(v,separators=(',',':')).encode()+b'\n';pretty=json.dumps(v,indent=2).encode()+b'\n'
            (p/'installer-stdout.json').write_bytes(raw);(p/'stock-installer-receipt.json').write_bytes(pretty)
            r={'contract':'rockingest.native-client-runtime.v1','role':'engine','pinSha256':h.PINS,'buildReceiptSha256':h.sha(pretty),'providers':v['providers']}
            (p/'stock-runtime-receipt.json').write_bytes(json.dumps(r).encode())
            with self.assertRaisesRegex(ValueError,'stdout_changed'):h.receipts(p)
            with patch.object(h,'STOCK_STDOUT',h.sha(raw[:-1])):
                self.assertEqual(h.receipts(p)[0],v)
                r['buildReceiptSha256']='f'*64;(p/'stock-runtime-receipt.json').write_bytes(json.dumps(r).encode())
                with self.assertRaisesRegex(ValueError,'runtime_receipt_changed'):h.receipts(p)
    def test_member_hash_and_types(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'small.gz';N=h.load('native-layer')
            with tarfile.open(p,'w:gz') as tf:
                dr=tarfile.TarInfo(N.PREFIX);dr.type=tarfile.DIRTYPE;dr.mode=0o755;tf.addfile(dr)
                f=tarfile.TarInfo(N.PREFIX+'/file');f.size=3;f.mode=0o644;tf.addfile(f,io.BytesIO(b'abc'))
                link=tarfile.TarInfo(N.PREFIX+'/link');link.type=tarfile.SYMTYPE;link.linkname='file';tf.addfile(link)
            rows=h.member_rows(p,N)
            self.assertEqual([r['type'] for r in rows],['directory','file','symlink'])
            self.assertEqual(rows[1]['sha256'],h.sha(b'abc'));self.assertEqual(rows[2]['target'],'file')
    def test_source_only_paths_in_runtime_script(self):
        for n in ('/app/native-client-install.mjs','/app/native-client-pins.json','/opt/rockingest-native-clients'):
            self.assertIn(n,h.INSTALL_SCRIPT)
        self.assertNotIn('docker',h.INSTALL_SCRIPT)
        self.assertNotIn('tar -C / -cf /out/native-rootfs.tar .',h.INSTALL_SCRIPT)
if __name__=='__main__':unittest.main()
