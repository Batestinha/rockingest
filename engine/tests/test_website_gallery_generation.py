"""Scoped, complete optical generation and safe historical cache migration."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from unittest import TestCase
from unittest.mock import MagicMock, patch
from zipfile import ZipFile
from PIL import Image
import website_gallery_cache as gallery
import website_gallery_generation as generation
from rockingest_engine.db import digest


class GalleryGenerationTests(TestCase):
    def fixture(self):
        raw=BytesIO();Image.new('RGB',(30,20),(90,100,110)).save(raw,'PNG')
        first=raw.getvalue();raw=BytesIO()
        Image.new('RGB',(30,20),(10,20,30)).save(raw,'PNG');second=raw.getvalue()
        archive=BytesIO();originals=[];blocks=[]
        with ZipFile(archive,'w') as z:
            for i,b in enumerate((first,second)):
                checksum=sha256(b).hexdigest();url='https://publisher.test/media/photo'+str(i)+'.png'
                z.writestr('sha256/'+checksum,b)
                originals.append({'original':checksum,'image':checksum,'url':url})
                blocks.append({'galleryItem':{'index':i,'slug':'photo'+str(i)+'.png','assetUrl':url,
                    'title':'Some source photo','caption':''}})
        return archive,('manifest',{'documents':[{}],'originals':originals}),{'url':'source','blocks':blocks}

    def test_scoped_generation_omits_downstream_approval_and_additive_pass(self):
        self.assertTrue({'website_gallery_cache','read_website_photos','website_pitch_views',
             'website_composite_panels','website_swatch_numbers','rockingest_engine.web_sector_reading'}<=set(generation.CORE_MODULES))
        self.assertTrue({'website_photo_sources','foreground_website_rows','website_entry_inventory',
            'website_pending_appearance','website_effective_grades','rockingest_engine.climb_assembly',
            'rockingest_engine.reader_delivery'}.isdisjoint(generation.CORE_MODULES))
        # A changed reviewed extraction/dependency must disable the legacy bridge.
        with patch.object(generation,'LEGACY_CURRENT_PINS',(('website_gallery_cache','0'*64),)):
            self.assertIsNone(generation.legacy_gallery_revision())

    def test_complete_legacy_aggregate_reused_once_and_separately_retained(self):
        archive,manifest,doc=self.fixture();values={};native=[]
        def remember(version,kind,basis,reading):
            values[kind,digest(basis)]=deepcopy(reading)
        def reopen(version,kind,basis):return deepcopy(values.get((kind,digest(basis))))
        def measured(raw,checksum,g,**kwargs):
            native.append(checksum);return {'pixels':[30,20],'reading':'no_numbered_text_legend'}
        def execute():
            with ZipFile(archive) as z:
                return gallery.checked_plates(None,manifest,doc,archive=z,version='edition',
                     source_sha='original')
        with patch.object(generation,'core_revision',return_value='old-generation'), \
             patch.object(generation,'legacy_gallery_revision',return_value=None), \
             patch.object(gallery,'stored_reading',side_effect=reopen), \
             patch.object(gallery,'retain_reading',side_effect=remember), \
             patch.object(gallery,'inspect_original',side_effect=measured):
            cold=execute()
        old_key=next(key for key in values if key[0]=='verified_gallery_core_reading')
        values['verified_gallery_reading',old_key[1]]=values.pop(old_key)
        with patch.object(generation,'core_revision',return_value='new-generation'), \
             patch.object(generation,'legacy_gallery_revision',return_value='old-generation') as prior, \
             patch.object(gallery,'stored_reading',side_effect=reopen), \
             patch.object(gallery,'retain_reading',side_effect=remember), \
             patch.object(gallery,'inspect_original',side_effect=AssertionError('unexpected OCR')):
            self.assertEqual(execute(),cold)
            self.assertEqual(execute(),cold)
            prior.assert_called_once()
        self.assertEqual(len(native),2)
        self.assertEqual(len([k for k in values if k[0]=='verified_gallery_core_reading']),1)

    def test_incomplete_predecessor_is_not_a_complete_generation_or_mixed_with_new(self):
        archive,manifest,doc=self.fixture();native=[];reopened=[]
        def cache(version,kind,basis):
            reopened.append((kind,basis['reader']))
            if kind=='verified_gallery_reading':return {'1':{'wrong':'partial'}}
        def measured(raw,checksum,g,**kwargs):
            native.append(checksum);return {'pixels':[30,20],'reading':'no_numbered_text_legend'}
        with ZipFile(archive) as z, patch.object(generation,'core_revision',return_value='current'), \
             patch.object(generation,'legacy_gallery_revision',return_value='old'), \
             patch.object(gallery,'stored_reading',side_effect=cache), \
             patch.object(gallery,'retain_reading'),patch.object(gallery,'inspect_original',side_effect=measured):
            self.assertEqual(len(gallery.checked_plates(None,manifest,doc,archive=z,version='edition')),2)
        self.assertEqual(len(native),2)
        self.assertNotIn(('source_photo_reading','old'),reopened)

    def test_completed_receipt_must_reopen_exact_INPUT_and_complete_time(self):
        db=MagicMock();db.__enter__.return_value=db
        basis={'reader':'one','original':'photo'}
        for row in ({'input':{'reader':'another'},'completed_at':'now','receipt':{'sha256':'a'*64}},
                    {'input':basis,'completed_at':None,'receipt':{'sha256':'a'*64}},
                    {'input':basis,'completed_at':'now','receipt':{'sha256':'foreign'}}):
            db.execute.return_value.fetchone.return_value=row
            with patch.object(gallery,'connect',return_value=db),patch.object(gallery.blobs,'read') as body:
                with self.assertRaisesRegex(ValueError,'Invalid completed'):
                    gallery.stored_reading('edition','source_photo_reading',basis)
                body.assert_not_called()

class StorageCompatibilityTests(TestCase):
    fixture=GalleryGenerationTests.fixture
    def test_storage_transition_requires_exact_complete_old_and_current_code_rosters(self):
        import website_storage_equivalence as equivalent
        modules=generation.PRE_STORAGE_CORE_MODULES
        self.assertEqual({n for (n,a),(_,b) in zip(equivalent.PREVIOUS,equivalent.CURRENT) if a!=b},
                         {'rockingest_engine.blobs','website_gallery_cache','website_gallery_generation'})
        self.assertEqual(equivalent.reviewed(modules,lambda modules,pins:pins),(equivalent.with_schema77(equivalent.PREVIOUS),equivalent.PREVIOUS))
        bad=list(equivalent.CURRENT);bad[0]=(bad[0][0],'0'*64)
        with patch.object(equivalent,'CURRENT',tuple(bad)):
            self.assertEqual(equivalent.reviewed(modules,lambda *args:'unreachable'),())
        self.assertEqual(equivalent.reviewed(modules[:-1],lambda *args:'unreachable'),())
    def test_only_complete_original_bound_storage_predecessor_reused(self):
        archive,manifest,document=self.fixture();values={};native=[]
        def remember(version,kind,basis,reading):values[kind,digest(basis)]=deepcopy(reading)
        def reopen(version,kind,basis):return deepcopy(values.get((kind,digest(basis))))
        def measured(raw,sha,g,**kwargs):
            native.append(sha);return {'pixels':[30,20],'reading':'no_numbered_text_legend'}
        def execute():
            with ZipFile(archive) as z:
                return gallery.checked_plates(None,manifest,document,archive=z,version='edition',source_sha='original')
        common=(patch.object(gallery,'stored_reading',side_effect=reopen),patch.object(gallery,'retain_reading',side_effect=remember),
                patch.object(gallery,'inspect_original',side_effect=measured),patch.object(generation,'legacy_gallery_revision',return_value=None))
        from contextlib import ExitStack
        with ExitStack() as stack:
            for p in common:stack.enter_context(p)
            with patch.object(generation,'core_revision',return_value='pre-storage'),patch.object(generation,'storage_predecessor_core_revisions',return_value=()):
                cold=execute()
            self.assertEqual(len(native),2)
            with patch.object(generation,'core_revision',return_value='post-storage'),patch.object(generation,'storage_predecessor_core_revisions',return_value=('pre-schema77','pre-storage')):
                warm=execute()
            self.assertEqual(warm,cold);self.assertEqual(len(native),2)
            with patch.object(generation,'core_revision',return_value='pre-schema77'):
                old77=('verified_gallery_core_reading',digest(gallery.gallery_basis(manifest[0],document,'original',None,())))
            with patch.object(generation,'core_revision',return_value='pre-storage'):
                old76=('verified_gallery_core_reading',digest(gallery.gallery_basis(manifest[0],document,'original',None,())))
            self.assertIn(old76,values)
            values[old77]=deepcopy(values[old76]);values[old77]['1']['reading']='different reading'
            with patch.object(generation,'core_revision',return_value='new-collision-check'),patch.object(generation,'storage_predecessor_core_revisions',return_value=('pre-schema77','pre-storage')):
                with self.assertRaisesRegex(ValueError,'Conflicting retained storage-predecessor optical generations'):execute()
            values.pop(old77)
            values[old76].pop('2')
            with patch.object(generation,'core_revision',return_value='another-current'),patch.object(generation,'storage_predecessor_core_revisions',return_value=('pre-schema77','pre-storage')):
                with self.assertRaisesRegex(ValueError,'Incomplete retained storage-predecessor optical generation'):execute()
