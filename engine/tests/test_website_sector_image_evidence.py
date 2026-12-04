from collections import Counter
from hashlib import sha256
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from rockingest_engine import capture, website_map_topo
from rockingest_engine.guide_observer_evidence import MAX_PREVIEW_SOURCE_PIXELS, preview
from rockingest_engine.website_sector_image_evidence import ImageBudget, ImageEvidenceHold, image_frame


class SectorImageEvidenceTests(TestCase):
    def jpeg(self):
        raw = BytesIO()
        with Image.effect_noise((320,240),40).convert('RGB') as frame:
            frame.save(raw,'JPEG',progressive=True)
        return raw.getvalue()

    def test_jpeg_evidence_and_native_preview_have_an_independent_map_decode_limit(self):
        raw = self.jpeg()
        with patch.object(website_map_topo,'MAX_PIXELS',5000):
            self.assertEqual(image_frame(raw),{'bytes':len(raw),'originalBytesVerified':True,'width':320,'height':240,
                                              'mediaType':'image/jpeg','nativePreview':'eligible',
                                              'validation':'reduced_jpeg_decode'})
            with self.assertRaisesRegex(capture.CaptureError,'linked_map_topo_pixel_limit'):
                website_map_topo.image_frame(raw)
        with Image.open(BytesIO(preview(raw,retained_gallery=True))) as shown:
            self.assertEqual(shown.size,(320,240))

    def test_rejects_truncation_false_dimensions_and_concatenated_frames(self):
        raw = self.jpeg()
        height_pos = raw.index(b'\xff\xc2')+5
        inflated = raw[:height_pos]+(800).to_bytes(2,'big')+raw[height_pos+2:]
        for data in (raw[:-2], raw[:-100]+b'\xff\xd9', b'\xff\xd8\xff', inflated,raw+raw):
            with self.subTest(length=len(data)), self.assertRaisesRegex(ImageEvidenceHold,'sector_capture_image_decode_failed'):
                image_frame(data)

    def test_large_frame_hold_keeps_verified_byte_and_header_evidence(self):
        raw = self.jpeg()
        pos = raw.index(b'\xff\xc2')+5
        oversized = raw[:pos]+(6500).to_bytes(2,'big')*2+raw[pos+4:]
        with self.assertRaises(ImageEvidenceHold) as raised:
            image_frame(oversized)
        details = raised.exception.details
        self.assertEqual((details['code'],details['originalBytesVerified'],details['limitPixels']),
                         ('sector_capture_image_preview_frame_limit',True,MAX_PREVIEW_SOURCE_PIXELS))
        self.assertEqual((details['width'],details['height'],details['bytes']),(6500,6500,len(raw)))

    def test_multi_frame_media_is_explicitly_unavailable(self):
        animated = BytesIO()
        with Image.new('RGB',(16,16),'blue') as first, Image.new('RGB',(16,16),'red') as second:
            first.save(animated,'GIF',save_all=True,append_images=[second])
        with self.assertRaisesRegex(ImageEvidenceHold,'sector_capture_image_multiple_frames'):
            image_frame(animated.getvalue())

    def test_missing_ambiguous_mismatched_and_over_budget_members_do_not_conflate(self):
        raw = b'12345678'
        ref = sha256(raw).hexdigest()
        mismatch = sha256(b'other').hexdigest()
        packet = BytesIO()
        with ZipFile(packet,'w') as archive:
            archive.writestr('sha256/'+ref,raw)
            archive.writestr('sha256/'+mismatch,raw)
        with ZipFile(packet) as archive:
            counts = Counter(archive.namelist())
            budget = ImageBudget(12)
            for reference, inventory, code in [('a'*64,counts,'sector_capture_missing_image_member'),
                                                (ref,counts+Counter({'sha256/'+ref:1}),'sector_capture_ambiguous_image_member'),
                                                (mismatch,counts,'sector_capture_image_integrity_failure'),
                                                (ref,counts,'sector_capture_image_total_byte_limit')]:
                with self.subTest(code=code), self.assertRaisesRegex(ImageEvidenceHold,code):
                    budget.archive_bytes(archive,inventory,reference)
            self.assertEqual(budget.remaining,4)
            with (patch.object(capture,'MAX_IMAGE',7), patch.object(archive,'read') as read,
                  self.assertRaisesRegex(ImageEvidenceHold,'sector_capture_image_resource_byte_limit')):
                budget.archive_bytes(archive,counts,ref)
            read.assert_not_called()
