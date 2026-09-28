import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from climbing_ingest_worker.ocr_adjudication import page_after_adjudication
from climbing_ingest_worker.ocr_regions import apply_action
from climbing_ingest_worker.parsers import DoclingParser, PageArtifact
from climbing_ingest_worker.db import IngestionJob
from climbing_ingest_worker.parsers import WEB_SNAPSHOT_MEDIA_TYPE
from climbing_ingest_worker.source_asset_storage import captured_pixel_boxes, store_lossless_crop, promote_page_assets


class EvidencePipelineTest(unittest.TestCase):
    def test_rendered_picture_promotion_paces_writes_and_hashes_without_changing_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/"page.png"
            Image.new("RGB",(120,80),"purple").save(source)
            original=source.read_bytes();chunks=[]
            budget=type("Budget",(),{"account":lambda _,count:chunks.append(count)})()
            page=PageArtifact(1,120,80,str(source),None,{"imageRegions":[
                {"boundingBox":{"x":0,"y":0,"width":1,"height":1}}]},"page")
            job=IngestionJob("run","document",str(root/"source.pdf"),"application/pdf","source.pdf","a"*64)
            with patch("climbing_ingest_worker.source_asset_storage.persist_source_asset",side_effect=lambda db,**args:dict(args["crop"])):
                assets=promote_page_assets(object(),job=job,page=page,storage_dir=root,io_budget=budget)
            self.assertEqual(len(assets),1)
            self.assertEqual(sum(chunks),len(original)+2*assets[0]["byteSize"])
            self.assertEqual(source.read_bytes(),original)
            self.assertEqual(Path(assets[0]["storagePath"]).read_bytes(),original)
            chunks.clear()
            with patch("climbing_ingest_worker.source_asset_storage.persist_source_asset",side_effect=lambda db,**args:dict(args["crop"])):
                repeated=promote_page_assets(object(),job=job,page=page,storage_dir=root,io_budget=budget)
            self.assertEqual(assets,repeated)
            self.assertEqual(sum(chunks),len(original)+3*assets[0]["byteSize"])

    def setUp(self):
        # These crop/decoding fixtures mock persistence and have no database.
        lookup = patch('climbing_ingest_worker.source_asset_storage._reused_captured_crop', return_value=None)
        lookup.start()
        self.addCleanup(lookup.stop)

    def test_page_streaming_converts_one_page_only_when_consumed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "large.pdf").write_bytes(b"%PDF-1.7\n")
            image_path = root / "page.png"
            Image.new("RGB", (100, 200), "white").save(image_path)
            calls = []
            def layout(*args, **kwargs):
                page_number = kwargs["page_range"][0]
                calls.append(kwargs["page_range"])
                return [PageArtifact(page_number, 100, 200, str(image_path), None,
                    {"regions": [{"regionId": f"page-{page_number}", "role": "picture", "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1}}], "tables": []})]
            with patch.object(DoclingParser, "_converter", return_value=object()), \
                 patch.object(DoclingParser, "_layout_pages", side_effect=layout), \
                 patch("climbing_ingest_worker.parsers.native_pdf_page_count", return_value=3), \
                 patch("climbing_ingest_worker.parsers.native_pdf_text", return_value=[]), \
                 patch("climbing_ingest_worker.parsers.native_pdf_layout_text", return_value=""), \
                 patch("climbing_ingest_worker.pdf_objects.native_pdf_vectors", return_value={"objects": []}), \
                 patch("climbing_ingest_worker.ocr_regions.engine_manifest", return_value={"qualified": "fixture"}):
                pages = DoclingParser().iter_parse("application/pdf", root / "large.pdf", root, "document", "run")
                self.assertEqual(calls, [])
                self.assertEqual(next(pages).page_number, 1)
                self.assertEqual(calls, [(1, 1)])
                self.assertEqual(next(pages).page_number, 2)
                self.assertEqual(calls, [(1, 1), (2, 2)])
                pages.close()
                self.assertEqual(len(calls), 2)

    def test_suppressed_ocr_never_enters_final_text_or_table(self):
        region = {"regionId": "r", "cropSha256": "a" * 64, "role": "text", "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1}, "hypotheses": [], "admittedText": "1 Fake route V7", "admissionBasis": "ocr_variant_agreement", "ordinaryProse": True}
        result = apply_action(region, {"action": "suppress", "regionId": "r", "cropSha256": "a" * 64, "reason": "Rock texture"}, runtime_review_id="review")
        page = PageArtifact(1, 100, 100, None, "1 Fake route V7", {"ocrRegionSet": {"regions": [region]}, "tables": []})
        final = page_after_adjudication(page, [result])
        self.assertEqual(final.text_content, "")
        self.assertEqual(final.artifact["textBlocks"], [])
        self.assertEqual(page.text_content, "1 Fake route V7")

    def test_lossless_crop_transform_digest_and_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Image.new("RGB", (100, 200), "blue")
            kwargs = {"box": {"x": .1, "y": .2, "width": .5, "height": .5}, "storage_dir": Path(directory)}
            first = store_lossless_crop(image, **kwargs)
            second = store_lossless_crop(image, **kwargs)
            self.assertEqual(first, second)
            self.assertEqual(first["sourceToCrop"], [1, 0, -10, 0, 1, -40])
            self.assertEqual((first["width"], first["height"]), (50, 100))
            self.assertEqual(hashlib.sha256(Path(first["storagePath"]).read_bytes()).hexdigest(), first["sha256"])
            with Image.open(first["storagePath"]) as crop:
                self.assertEqual(crop.getpixel((20, 40)), image.getpixel((30, 80)))
            self.assertEqual(list((Path(directory) / "source-assets").glob(".crop-*")), [])
            self.assertEqual(Path(first["storagePath"]).stat().st_mode & 0o222,0)

    def test_captured_original_asset_promotes_without_screenshot_or_live_fetch(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            original=io.BytesIO(); Image.new("RGB",(80,60),"blue").save(original,format="JPEG")
            digest=hashlib.sha256(original.getvalue()).hexdigest()
            entry=f"blobs/sha256/{digest[:2]}/{digest}"
            archive=root/"source.zip"
            with zipfile.ZipFile(archive,"w") as handle:
                handle.writestr(entry,original.getvalue())
            before=archive.read_bytes()
            job=IngestionJob("run","document",str(archive),WEB_SNAPSHOT_MEDIA_TYPE,"capture.zip","a"*64)
            page=PageArtifact(1,1200,800,None,None,{"imageRegions":[{"archiveStoragePath":entry,"sha256":digest,
                "mediaType":"image/jpeg","sourceUrl":"https://source.invalid/map.jpg","domPath":"main/img"}]},"page")
            with patch("climbing_ingest_worker.source_asset_storage.persist_source_asset",side_effect=lambda db,**args:args):
                assets=promote_page_assets(object(),job=job,page=page,storage_dir=root)
            self.assertEqual(len(assets),1)
            self.assertEqual(assets[0]["original_sha256"],digest)
            self.assertEqual(assets[0]["source_locator"]["pixelSource"],"captured_asset")
            self.assertEqual(assets[0]["crop"]["sourceToCrop"],[1,0,0,0,1,0])
            self.assertEqual((assets[0]["crop"]["width"],assets[0]["crop"]["height"]),(80,60))
            self.assertEqual(archive.read_bytes(),before)
            page.artifact["imageRegions"][0]["sha256"]="b"*64
            with self.assertRaisesRegex(ValueError,"content-addressed"):
                promote_page_assets(object(),job=job,page=page,storage_dir=root)

    def test_oversized_captured_raster_tiles_cover_original_without_resampling(self):
        boxes = captured_pixel_boxes(6587, 4392)
        self.assertEqual(len(boxes), 4)
        self.assertEqual(boxes, [(0, 0, 3584, 3584), (3584, 0, 6587, 3584),
                                 (0, 3584, 3584, 4392), (3584, 3584, 6587, 4392)])
        self.assertEqual(sum((right-left)*(bottom-top) for left,top,right,bottom in boxes), 6587*4392)
        self.assertTrue(all((right-left)*(bottom-top) <= 25_000_000 for left,top,right,bottom in boxes))
        self.assertEqual(captured_pixel_boxes(80, 60), [(0, 0, 80, 60)])
        with self.assertRaisesRegex(ValueError, "40 million"):
            captured_pixel_boxes(10000, 10000)

    def test_static_captured_gif_promotes_and_animated_gif_requires_review(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            still=Image.new("RGB",(40,30),"blue")
            animated=Image.new("RGB",(40,30),"red")
            single=io.BytesIO();still.save(single,format="GIF")
            multiple=io.BytesIO();still.save(multiple,format="GIF",save_all=True,
                append_images=[animated],duration=[100,100],loop=0)
            blobs=[]
            archive=root/"capture.zip"
            with zipfile.ZipFile(archive,"w") as handle:
                for data in (single.getvalue(),multiple.getvalue()):
                    digest=hashlib.sha256(data).hexdigest()
                    entry=f"blobs/sha256/{digest[:2]}/{digest}"
                    handle.writestr(entry,data)
                    blobs.append((digest,entry))
            job=IngestionJob("run","document",str(archive),WEB_SNAPSHOT_MEDIA_TYPE,"capture.zip","a"*64)
            def page(index):
                digest,entry=blobs[index]
                return PageArtifact(1,100,100,None,None,{"imageRegions":[
                    {"archiveStoragePath":entry,"sha256":digest,"mediaType":"image/gif"}]},"page")
            with patch("climbing_ingest_worker.source_asset_storage.persist_source_asset",
                side_effect=lambda db,**args:args):
                result=promote_page_assets(object(),job=job,page=page(0),storage_dir=root)
                self.assertEqual(len(result),1)
                self.assertEqual(result[0]["original_sha256"],blobs[0][0])
                with self.assertRaisesRegex(ValueError,"animated image"):
                    promote_page_assets(object(),job=job,page=page(1),storage_dir=root)

    def test_uncaptured_web_image_references_do_not_exhaust_asset_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "source.zip"
            with zipfile.ZipFile(archive, "w"):
                pass
            job = IngestionJob("run", "document", str(archive), WEB_SNAPSHOT_MEDIA_TYPE, "source.zip", "a" * 64)
            references = [{"sourceUrl": f"https://cdn.example/image-{index}.jpg"} for index in range(300)]
            page = PageArtifact(1, 1200, 800, None, None, {"imageRegions": references}, "page")
            self.assertEqual(promote_page_assets(object(), job=job, page=page, storage_dir=root), [])
            page.artifact["imageRegions"] = [{"archiveStoragePath": "blobs/sha256/aa/" + "a" * 64}] * 251
            with self.assertRaisesRegex(ValueError, "per-page bound"):
                promote_page_assets(object(), job=job, page=page, storage_dir=root)

    def test_existing_content_address_never_follows_or_overwrites_a_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            image=Image.new("RGB",(40,40),"white")
            args={"box":{"x":0,"y":0,"width":1,"height":1},"storage_dir":root}
            crop=store_lossless_crop(image,**args)
            target=Path(crop["storagePath"])
            external=root/"external.png"; external.write_bytes(target.read_bytes())
            target.unlink(); target.symlink_to(external)
            with self.assertRaisesRegex(ValueError,"hash mismatch"):
                store_lossless_crop(image,**args)
            self.assertEqual(hashlib.sha256(external.read_bytes()).hexdigest(),crop["sha256"])

    def test_typed_ocr_crops_promote_exact_bytes_for_asset_review_without_stamps(self):
        from climbing_ingest_worker.ocr_regions import extract_region_set
        from PIL import ImageDraw
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/"page.png"
            image=Image.new("RGB",(101,203),"white");ImageDraw.Draw(image).rectangle((15,45,45,70),fill="black");image.save(source)
            def empty(image,recipe):
                return {"recipe":recipe,"text":"","confidence":None,"words":[],"rejectionReason":"empty_ocr"}
            region_set=extract_region_set(image,{"regions":[{"role":"legend","boundingBox":{"x":.123,"y":.199,"width":.4,"height":.203}}]},manifest={},recipe_runner=empty)
            page=PageArtifact(1,101,203,str(source),None,{"imageRegions":[],"ocrRegionSet":region_set},"page")
            job=IngestionJob("run","document",str(root/"source.pdf"),"application/pdf","source.pdf","a"*64)
            def record(db,**args):
                return {**args["crop"],"sourceLocator":args["source_locator"],"assetType":args["asset_type"]}
            before=source.read_bytes()
            with patch("climbing_ingest_worker.source_asset_storage.persist_source_asset",side_effect=record):
                assets=promote_page_assets(object(),job=job,page=page,storage_dir=root)
            self.assertEqual(len(assets),1)
            self.assertEqual(assets[0]["assetType"],"ocr_region")
            self.assertEqual(assets[0]["sha256"],region_set["regions"][0]["cropSha256"])
            self.assertEqual(assets[0]["sourceToCrop"],region_set["regions"][0]["sourceToCrop"])
            self.assertEqual(assets[0]["sourceLocator"]["ocrBoundingBox"],region_set["regions"][0]["boundingBox"])
            self.assertEqual(before,source.read_bytes())
            self.assertNotIn("assetStampId",assets[0])
            for corrupt in ("cropSha256","sourceToCrop","boundingBox"):
                import copy
                broken=copy.deepcopy(page.artifact);region=broken["ocrRegionSet"]["regions"][0]
                region[corrupt]="b"*64 if corrupt=="cropSha256" else [1,0,0,0,1,0] if corrupt=="sourceToCrop" else {"x":.5,"y":.5,"width":.2,"height":.2}
                bad_page=PageArtifact(1,101,203,str(source),None,broken,"page")
                with self.subTest(corrupt=corrupt),self.assertRaisesRegex(ValueError,"Source OCR"):
                    promote_page_assets(object(),job=job,page=bad_page,storage_dir=root)

    def test_ocr_crop_reuses_identical_picture_asset_and_rejects_source_symlinks(self):
        from climbing_ingest_worker.ocr_regions import extract_region_set
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/"page.png";image=Image.new("RGB",(40,40),"blue");image.save(source)
            box={"x":0,"y":0,"width":1,"height":1}
            region_set=extract_region_set(image,{"regions":[{"role":"picture","boundingBox":box}]},manifest={})
            page=PageArtifact(1,40,40,str(source),None,{"imageRegions":[{"boundingBox":box}],"ocrRegionSet":region_set},"page")
            job=IngestionJob("run","document",str(root/"source.pdf"),"application/pdf","source.pdf","a"*64)
            with patch("climbing_ingest_worker.source_asset_storage.persist_source_asset",side_effect=lambda db,**args:dict(args["crop"])) as persist:
                self.assertEqual(len(promote_page_assets(object(),job=job,page=page,storage_dir=root)),1)
                self.assertEqual(persist.call_count,1)
            source.rename(root/"original.png");source.symlink_to(root/"original.png")
            with self.assertRaisesRegex(ValueError,"outside immutable storage"):
                promote_page_assets(object(),job=job,page=page,storage_dir=root)

    def test_oversized_lossless_asset_fails_before_decoding(self):
        class Oversized:
            width = 10000
            height = 10000
            def crop(self, *args):
                raise AssertionError("pixel allocation must not occur")
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, "25 million"):
            store_lossless_crop(Oversized(), box={"x": 0, "y": 0, "width": 1, "height": 1}, storage_dir=Path(directory))


if __name__ == "__main__":
    unittest.main()
