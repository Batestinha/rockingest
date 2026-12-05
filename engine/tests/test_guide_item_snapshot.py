"""Unsigned pagination cache limits and dependency/frozen file identity."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from rockingest_engine import guide_item_snapshot as pages

class Snapshot(TestCase):
    def setUp(self):
        pages._cache.clear()
        self.addCleanup(pages._cache.clear)
        self.scope=('source','edition','inventory')
        self.row={'source_id':'source','id':'edition','sha256':'a'*64,'capture_closed':True}
        self.index={'key':({'key':'key','evidence':[]},{})}

    def basis(self,rows,originals=None):
        db=SimpleNamespace(execute=lambda sql,params:SimpleNamespace(fetchall=lambda:rows))
        with patch.object(pages,'file_basis',return_value=[]):
            return pages.basis(db,self.row,{'originals':originals or []})

    def test_unsigned_cache_reloads_on_committed_receipt_approval_or_projection_tuple(self):
        roster=[{'kind':kind,'key':kind,'stamp':'10'} for kind in
                ('outbox','decision','request','delivery','projection','fact','revision')]
        original=self.basis(roster)
        self.assertEqual(self.basis(list(reversed(roster))),original)
        for i in range(len(roster)):
            modified=[dict(r) for r in roster]
            modified[i]['stamp']='11'
            pages.put(self.scope,original,self.index,'snapshot')
            self.assertEqual(pages.get(self.scope,original),(self.index,'snapshot'))
            self.assertIsNone(pages.get(self.scope,self.basis(modified)))
        for kind in ('retired','withdrawn','audit'):
            changed=self.basis([*roster,{'kind':kind,'key':'new','stamp':''}])
            self.assertNotEqual(changed,original)

    def test_zero_cache_eligibility_for_excess_roster_or_unsigned_bytes(self):
        with patch.object(pages,'MAX_ROWS',1):
            self.assertIsNone(self.basis([{'kind':'k','key':'x','stamp':'1'}]*2))
        with patch.object(pages,'MAX_BYTES',1):
            pages.put(self.scope,'s',self.index,'snapshot')
            self.assertIsNone(pages.get(self.scope,'s'))
        with patch.object(pages,'MAX_SCOPES',1):
            pages.put(self.scope,'s',self.index,'snapshot')
            pages.put(('other','e','i'),'s',self.index,'snapshot')
            self.assertIsNone(pages.get(self.scope,'s'))

    def test_absolute_expiry_and_removed_or_replaced_original_invalidate(self):
        with patch.object(pages.time,'monotonic',return_value=10):
            pages.put(self.scope,'stamp',self.index,'snapshot')
        with patch.object(pages.time,'monotonic',return_value=10+pages.TTL):
            self.assertIsNone(pages.get(self.scope,'stamp'))
        with TemporaryDirectory() as tmp:
            file=Path(tmp)/'original';file.write_bytes(b'file')
            with patch.object(pages.blobs,'path',return_value=file):
                original=pages.file_basis(['a'*64]);file.unlink()
                missing=pages.file_basis(['a'*64]);self.assertNotEqual(original,missing)
                file.write_bytes(b'changed replacement')
                changed=pages.file_basis(['a'*64]);self.assertNotEqual(changed,original)
                self.assertNotEqual(changed,missing)
        self.assertIsNone(pages.file_basis(['not-a-checksum']))
