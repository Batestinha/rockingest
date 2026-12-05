"""Actual immutable byte reuse and isolated pre-facts checkpoint controls."""
import os, io, json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from copy import deepcopy
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch, Mock
from PIL import Image
from rockingest_engine import blobs
import website_fact_photo_io as io_layer
import website_pre_facts_checkpoint as pre
import website_photo_sources as photo

class FactBytes(TestCase):
    def test_existing_unsynced_regular_blob_verified_without_scratch(self):
        with TemporaryDirectory() as directory,patch.dict(os.environ,ENGINE_EVIDENCE_DIR=directory):
            raw=b'example source body'*100
            key=blobs.put_stream(io.BytesIO(raw),len(raw),sync=False);p=blobs.path(key)
            layer=io_layer.EvidenceBytes()
            with patch.object(blobs,'put',side_effect=AssertionError('duplicate scratch write')),patch.object(os,'fsync',wraps=os.fsync) as synchronize:
                self.assertEqual(layer.put(raw),key);self.assertEqual(layer.put(raw),key)
                self.assertEqual(synchronize.call_count,2) # actual inode + its directory once
                self.assertEqual(layer.stats['existingBlobBytes'],len(raw))
                self.assertEqual(layer.stats['reusedBlobBytes'],len(raw))
                p.write_bytes(b'x'*len(raw))
                with self.assertRaisesRegex(RuntimeError,'evidence_integrity_failure'):layer.put(raw)
    def test_missing_corrupt_symlink_and_fresh_scope(self):
        with TemporaryDirectory() as directory,patch.dict(os.environ,ENGINE_EVIDENCE_DIR=directory):
            raw=b'fresh bytes';layer=io_layer.EvidenceBytes();key=layer.put(raw)
            self.assertEqual(blobs.read(key),raw);p=blobs.path(key);p.unlink()
            other=Path(directory)/'other';other.write_bytes(raw);p.symlink_to(other)
            with self.assertRaises(OSError):layer.put(raw)
            p.unlink();self.assertEqual(layer.put(raw),key)
    def test_registration_cache_is_exact_archive_and_frame_scope(self):
        version={'id':'version'};db=Mock();store=io_layer.EvidenceBytes();fn=Mock(return_value=({'id':'page'},'unit'))
        plate={'original':{'url':'test','original':'a','image':'b'},'pageNumber':7,'gallery':{'slug':'s'},
               'reading':{'pixels':[8,9]},'supplementReceipt':None}
        register=io_layer.PhotoStaging(db,version,store,fn)
        with ZipFile(io.BytesIO(),'w') as a,ZipFile(io.BytesIO(),'w') as b:
            register(db,version,a,plate);register(db,version,a,plate)
            self.assertEqual(fn.call_count,1);self.assertEqual(store.stats['photoRegistrationReuses'],1)
            register(db,version,b,plate);self.assertEqual(fn.call_count,2)
            other=deepcopy(plate);other['reading']['pixels']=[7,9]
            register(db,version,a,other);self.assertEqual(fn.call_count,3)
            with self.assertRaises(ValueError):register(Mock(),version,a,plate)
        with self.assertRaises(ValueError):register(db,version,a,plate)

class Checkpoint(TestCase):
    def state(self):
        plate={'original':{'original':'a'*64,'image':'b'*64},'pageNumber':1,'gallery':{'slug':'x'},
               'supplementReceipt':None,'reading':{'originalSha256':'a'*64,'pixels':[10,20],'slot':1,
               'sourceUrl':'source','frozenManifestSha256':'c'*64}}
        base={1:plate};row={'place':'wall','name':'route','label':'2'}
        readings={'tableClimbs':[row],'unresolvedLegends':[]}
        value={k:{} for k in pre.FIELDS};value.update(gallery_plates=deepcopy(base),readings=readings,checked=[row],
          inventory=[{'place':'wall','number':'2','appearances':[]}],documentary_errors={},
          coreFingerprint=pre.fingerprint(base),catalogueFingerprint=pre.fingerprint(readings))
        value['gallery_plates'][1]['reading']['lines']=[{'label':'2'}]
        return value,base
    def test_preserve_exact_core_and_catalogue_and_typed_identity(self):
        value,base=self.state();restored=pre.unpack(pre.pack(value))
        self.assertEqual(restored,value)
        self.assertTrue(pre.validate(restored,base,{},value['catalogueFingerprint']))
        self.assertIs(restored['checked'][0],restored['readings']['tableClimbs'][0])
        wrong=deepcopy(base);wrong[1]['reading']['lines']=[{'label':'wrong'}]
        self.assertFalse(pre.validate(restored,wrong,{},value['catalogueFingerprint']))
        self.assertFalse(pre.validate(restored,base,{},'wrong'))
        self.assertFalse(pre.validate(restored,base,{1:'missing'},value['catalogueFingerprint']))
    def test_pre_facts_checkpoint_does_not_require_completed_source_inventory(self):
        scope=pre.basis({'versionId':'edition','sourceId':'source','archiveSha256':'a'*64,'readerBasis':'b'*64})
        value,base=self.state();db=Mock()
        with TemporaryDirectory() as directory,patch.dict(os.environ,ENGINE_EVIDENCE_DIR=directory):
            store=io_layer.EvidenceBytes()
            packed=pre.pack(value);expected={'sha256':sha256(packed).hexdigest(),'compressedBytes':len(packed)}
            db.execute.return_value.fetchone.side_effect=[{'present':1},None,{'receipt':expected}]
            with patch.object(pre,'foreground_unit',return_value='unit'):
                self.assertTrue(pre.save(db,scope,value,store.put))
            db.reset_mock();db.execute.return_value.fetchone.side_effect=None
            db.execute.return_value.fetchone.return_value={'input':scope,'receipt':expected,'completed_at':True,'error_code':None}
            loaded=pre.load(db,scope)
            self.assertEqual(loaded,value);self.assertNotIn('source_import_sections',db.execute.call_args.args[0])
            blobs.path(expected['sha256']).write_bytes(b'invalid')
            self.assertIsNone(pre.load(db,scope))

class RowChecks(TestCase):
    def test_single_pitch_drawing_and_verified_location_remain_same_publisher_row(self):
        from foreground_website_rows import row_checks
        entry={'place':'Wall','label':'2','name':'Route','legends':[{'slot':7,'label':'2'}]}
        plates={7:{'pageNumber':12,'reading':{'singlePitchCheck':{'labels':['2']},
            'lines':[{'label':'2','stationProof':True,'points':[(.2,.9),(.2,.1)]}]}}}
        rows={('Wall','2','Route'):{},('Other','2','Route'):{}}
        scope={'complete':True};parent={'sourceSubjectId':'cliff'};drawings={}
        verified={'kind':'source-scoped-location','sha256':'a'*64}
        with patch('rockingest_engine.website_sector_capture.location_proof',return_value=verified) as check:
            row_checks(entry,'subject',plates,drawings,rows,scope,None,None,parent)
        check.assert_called_once_with(scope,entry,None,None,parent)
        self.assertEqual(drawings,{('subject',12):{'2':[(.2,.9),(.2,.1)]}})
        self.assertEqual(rows,{('Wall','2','Route'):{'websiteLocationProof':verified},('Other','2','Route'):{}})

class GenericBlobStore(TestCase):
    def test_ordinary_put_reuses_existing_streamed_inode_and_refuses_corruption(self):
        with TemporaryDirectory() as directory,patch.dict(os.environ,ENGINE_EVIDENCE_DIR=directory):
            data=b'source body'*1024;key=blobs.put_stream(io.BytesIO(data),len(data),sync=False);p=blobs.path(key)
            original=p.stat().st_ino
            with patch.object(blobs,'uuid4',side_effect=AssertionError('unexpected scratch')),                    patch.object(os,'fsync',wraps=os.fsync) as sync:
                self.assertEqual(blobs.put(data),key);self.assertEqual(sync.call_count,2)
                self.assertEqual(p.stat().st_ino,original)
                p.write_bytes(b'x'*len(data))
                with self.assertRaisesRegex(RuntimeError,'evidence_integrity_failure'):blobs.put(data)
    def test_concurrent_link_winner_reopens_actual_unsynced_inode(self):
        with TemporaryDirectory() as directory,patch.dict(os.environ,ENGINE_EVIDENCE_DIR=directory):
            data=b'original';sha=sha256(data).hexdigest();target=blobs.path(sha)
            original=os.link
            def racing(src,dest):
                target.write_bytes(data)
                raise FileExistsError
            with patch.object(os,'link',side_effect=racing),patch.object(os,'fsync',wraps=os.fsync) as sync:
                self.assertEqual(blobs.put(data),sha)
                self.assertEqual(sync.call_count,3) # scratch, actual winner inode, directory
            self.assertEqual(blobs.read(sha),data)
