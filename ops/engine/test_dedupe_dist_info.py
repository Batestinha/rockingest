import base64,hashlib,importlib.util,os,tempfile,unittest
from pathlib import Path
spec=importlib.util.spec_from_file_location('dedupe',Path(__file__).with_name('dedupe-dist-info.py'))
dedupe=importlib.util.module_from_spec(spec);spec.loader.exec_module(dedupe)

def digest(data):return 'sha256='+base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()

def install(root,name,version,files):
    meta=root/f'{name}-{version}.dist-info';meta.mkdir()
    (meta/'METADATA').write_text(f'Name: {name}\nVersion: {version}\n')
    (meta/'RECORD').write_text(''.join(f'{p},{digest(c)},{len(c)}\n' for p,c in files.items())+f'{meta.name}/RECORD,,\n')
    return meta

class DedupeDistInfoTests(unittest.TestCase):
    def tree(self):
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup);return Path(directory.name)

    def test_keeps_the_copy_whose_record_matches_the_installed_files(self):
        root=self.tree();(root/'pkg').mkdir()
        installed={'pkg/__init__.py':b'v1','pkg/core.py':b'core v1'}
        for path,content in installed.items():(root/path).write_bytes(content)
        old=install(root,'pkg','1.0',installed)
        new=install(root,'pkg','2.0',{'pkg/__init__.py':b'v2','pkg/core.py':b'core v2','pkg/extra.py':b'x'})
        single=install(root,'other','3.0',{})
        self.assertEqual(dedupe.main([str(root),'--check']),1)
        self.assertEqual(dedupe.main([str(root)]),0)
        self.assertTrue(old.exists());self.assertFalse(new.exists());self.assertTrue(single.exists())
        # Module files are never touched.
        self.assertEqual((root/'pkg/core.py').read_bytes(),b'core v1')
        self.assertEqual(dedupe.main([str(root),'--check']),0)

    def test_normalizes_project_names(self):
        root=self.tree();(root/'rpds').mkdir();(root/'rpds/a.py').write_bytes(b'a')
        keep=install(root,'rpds_py','1',{'rpds/a.py':b'a'});drop=install(root,'rpds-py','2',{'rpds/a.py':b'b'})
        self.assertEqual(dedupe.main([str(root)]),0)
        self.assertTrue(keep.exists());self.assertFalse(drop.exists())

    def test_refuses_to_guess_when_no_copy_clearly_matches(self):
        root=self.tree();(root/'pkg').mkdir();(root/'pkg/a.py').write_bytes(b'neither')
        first=install(root,'pkg','1',{'pkg/a.py':b'one'});second=install(root,'pkg','2',{'pkg/a.py':b'two'})
        self.assertEqual(dedupe.main([str(root)]),1)
        self.assertTrue(first.exists() and second.exists())

if __name__=='__main__':unittest.main()
