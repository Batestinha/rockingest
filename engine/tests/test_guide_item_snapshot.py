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
        with patch.object(pages,'file_basis',return_value=[]), patch.object(pages,'media_basis',return_value=([],[])):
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

    def test_registered_gallery_checks_shared_asset_receipt_and_both_file_identities(self):
        asset='00000000-0000-4000-8000-000000000001'
        unit={'asset':asset,'frame':'b'*64,'projected':'c'*64}
        current={'asset':asset,'sha256':'c'*64,'image_blob':'c'*64,'width':16,'height':20,
                 'mime_type':'image/jpeg','receipt':{'sha256':'c'*64}}
        class Database:
            def __init__(self):self.asset=None;self.permission=True
            def execute(self,sql,params):
                if sql==pages._MEDIA_UNITS_SQL:return SimpleNamespace(fetchall=lambda:[unit])
                if sql==pages._MEDIA_PERMISSION_SQL:return SimpleNamespace(fetchone=lambda:{'permitted':self.permission})
                if sql==pages._MEDIA_SQL:
                    assert params==([asset],)
                    return SimpleNamespace(fetchall=lambda:[self.asset] if self.asset else [])
                return SimpleNamespace(fetchall=lambda:[])
        db=Database()
        with TemporaryDirectory() as tmp:
            path=Path(tmp);projected=path/('c'*64);frame=path/('b'*64)
            frame.write_bytes(b'actual frame');projected.write_bytes(b'actual projected')
            bound={'originals':[]}
            with patch.object(pages.blobs,'path',side_effect=lambda ref:path/ref):
                missing=pages.basis(db,self.row,bound)
                db.asset=current
                registered=pages.basis(db,self.row,bound)
                self.assertNotEqual(missing,registered)
                db.asset={**current,'receipt':{'different':True}}
                self.assertNotEqual(pages.basis(db,self.row,bound),registered)
                db.asset=current
                projected.unlink()
                removed=pages.basis(db,self.row,bound)
                self.assertNotEqual(removed,registered)
                frame.unlink()
                self.assertNotEqual(pages.basis(db,self.row,bound),removed)
                db.permission=False
                self.assertIsNone(pages.basis(db,self.row,bound))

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
