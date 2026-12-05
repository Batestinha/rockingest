"""Task-owned mount/permission controls; actual container proof emitted by host operator."""
from pathlib import Path
import tempfile
import unittest

import host

class SharedMountControls(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();r=Path(self.temp.name)
        self.root=r/'meter';self.root.mkdir();self.stage=r/'stage';self.stage.mkdir()
        (self.root/'campaign.json').write_text('{}');(self.root/'operation.lock').write_bytes(b'')
        (self.root/'independent-failures').mkdir()
        (self.root/'independent-failures'/'checker-only.json').write_text('{"notForActor":true}')
        (self.root/'history.sqlite').write_bytes(b'stock')
    def tearDown(self):self.temp.cleanup()
    def mounts(self):
        options=host.shared_journal_mounts(self.stage,self.root)
        result=[]
        for option in options:
            if option=='--mount':continue
            fields=option.split(',');parts=dict(f.split('=',1) for f in fields if '=' in f)
            result.append({'Type':'bind','Source':parts['src'],'Destination':parts['dst'],'RW':'readonly' not in fields})
        return result
    def test_checker_and_campaign_nested_mounts_exact_and_readonly(self):
        items=self.mounts();peer={'Mounts':items}
        actual=host.verify_shared_mounts(peer,self.stage,self.root)
        self.assertTrue(actual['/journal'][1])
        self.assertFalse(actual['/journal/campaign.json'][1])
        self.assertFalse(actual['/journal/independent-failures'][1])
        self.assertEqual(list((self.stage/'checker-mask').iterdir()),[])
        self.assertEqual((self.stage/'operation-lock-mask').stat().st_size,0)
        self.assertTrue((self.root/'independent-failures/checker-only.json').exists())
        for changed in ([m for m in items if m['Destination']!='/journal/independent-failures'],
                        [{**m,'RW':True} if m['Destination']=='/journal/campaign.json' else m for m in items],
                        [{**m,'Source':str(self.root/'independent-failures')} if m['Destination']=='/journal/independent-failures' else m for m in items]):
            with self.assertRaisesRegex(ValueError,'actual_mounts_changed'):
                host.verify_shared_mounts({'Mounts':changed},self.stage,self.root)
    def test_unrelated_meter_artifact_refuses_even_before_mount(self):
        (self.root/'unrelated-private.json').write_text('{}')
        with self.assertRaisesRegex(ValueError,'unrelated_private_artifact'):
            host.shared_journal_mounts(self.stage,self.root)
if __name__=='__main__':unittest.main()
