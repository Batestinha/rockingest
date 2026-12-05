import importlib.util,os,subprocess,sys,tempfile,unittest
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('checkpoint',HERE/'checkpoint-files.py');A=importlib.util.module_from_spec(s);s.loader.exec_module(A)
CHILD=r"""
import importlib.util,sys,os
from pathlib import Path
s=importlib.util.spec_from_file_location('a',sys.argv[1]);a=importlib.util.module_from_spec(s);s.loader.exec_module(a)
root=Path(sys.argv[2]);mode=sys.argv[3]
x=a.Artifact(root,'frame','frame.part','frame.gz','frame.json',uid=os.geteuid());x.begin()
with x.part.open('xb') as f:
 f.write(b'precise payload');f.flush();os.fsync(f.fileno())
if mode!='partial':
 p=x.prepare({'bytes':15,'sha256':a.U.sha(b'precise payload')},15,a.U.sha(b'precise payload'))
 if mode=='renamed':x.part.rename(x.final);a.U.syncdir(root)
os._exit(71)
"""
class Tests(unittest.TestCase):
    def root(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);return Path(t.name)
    def tx(self,p):return A.Artifact(p,'frame','frame.part','frame.gz','frame.json',uid=os.geteuid())
    def kill(self,p,mode):
        result=subprocess.run([sys.executable,'-B','-c',CHILD,str(HERE/'checkpoint-files.py'),str(p),mode],timeout=10)
        self.assertEqual(result.returncode,71)
    def test_killed_writer_unsealed_partial_retires_only_its_bytes(self):
        p=self.root();self.kill(p,'partial')
        self.assertIsNone(self.tx(p).reopen(lambda:None))
        self.assertFalse((p/'frame.part').exists());self.assertFalse((p/'frame.json').exists())
        self.assertEqual(len(list(p.glob('frame-aborted-*.json'))),1)
        self.tx(p).begin()
    def test_killed_before_and_after_rename_recovers_actual_prepared_digest(self):
        for mode in ('prepared','renamed'):
            with self.subTest(mode=mode):
                p=self.root();self.kill(p,mode)
                result=self.tx(p).reopen(lambda:None)
                self.assertEqual(result['sha256'],A.U.sha(b'precise payload'))
                self.assertEqual((p/'frame.gz').read_bytes(),b'precise payload')
                self.assertFalse((p/'frame.part').exists())
                self.assertEqual(self.tx(p).reopen(lambda:self.fail('rehashed settled artifact')),result)
    def test_killed_prepared_mutation_refused_without_receipt(self):
        p=self.root();self.kill(p,'renamed');(p/'frame.gz').write_bytes(b'changed payload')
        with self.assertRaisesRegex(ValueError,'prepared_file_changed'):self.tx(p).reopen(lambda:None)
        self.assertFalse((p/'frame.json').exists())
    def test_graceful_pressure_records_unfinished_then_restarts(self):
        p=self.root();x=self.tx(p);x.begin();x.part.write_bytes(b'partial')
        x.abandon_current(lambda:None);self.assertIsNone(self.tx(p).reopen(lambda:None))
        self.assertEqual(len(list(p.glob('frame-aborted-*.json'))),1)
    def test_active_writer_or_foreign_partial_never_retired(self):
        p=self.root();x=self.tx(p);x.begin();x.part.write_bytes(b'active')
        with self.assertRaisesRegex(ValueError,'writer_still_active'):self.tx(p).reopen(lambda:None)
        self.assertEqual(x.part.read_bytes(),b'active')
        p=self.root();(p/'frame.part').write_bytes(b'foreign')
        with self.assertRaisesRegex(ValueError,'unattributed_partial'):self.tx(p).reopen(lambda:None)
if __name__=='__main__':unittest.main()
