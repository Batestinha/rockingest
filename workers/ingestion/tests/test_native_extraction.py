"""Explicit native qualification, executed only in the isolated engine lane."""
import os
import json
import base64
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont

from climbing_ingest_worker.georeference import fit_affine, gdal_manifest, gdal_project, geographic_geometry
from climbing_ingest_worker.ocr_regions import admit_region, run_recipe
from climbing_ingest_worker.rendered_tables import bounded_table_structure, recover_region_table


@unittest.skipUnless(os.environ.get("ROCKINGEST_NATIVE_TESTS") == "1", "explicit native extraction qualification")
class NativeExtractionTest(unittest.TestCase):
    def test_capture_cleanup_uses_offline_layout_and_preserves_visible_pages(self):
        import pikepdf
        from climbing_ingest_worker.capture_cleanup import clean_pdf, pdf_snapshot, run_offline
        import sys
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            image=Image.new('RGB',(1200,800),'white')
            font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',42)
            draw=ImageDraw.Draw(image)
            for row,text in enumerate(('Pedra do Urso','1 São João 6b+ ?','2 Via da Rocha 6a','Aproximação pelo trilho principal.')):
                draw.text((90,90+row*100),text,font=font,fill='black')
            bitmap=root/'bitmap.pdf';image.save(bitmap,'PDF',resolution=144)
            source=root/'dirty.pdf'
            with pikepdf.open(bitmap) as pdf:
                page=pdf.pages[0]
                page.Resources.Font=pikepdf.Dictionary(Fdirty=pikepdf.Dictionary(Type=pikepdf.Name.Font,Subtype=pikepdf.Name.Type1,BaseFont=pikepdf.Name.Helvetica))
                page.contents_add(b'BT /Fdirty 12 Tf 3 Tr 30 30 Td (zqxvzxv ROCK TEXTURE 999) Tj ET')
                pdf.save(source)
            # Exercise the same memory, process and network restrictions as a
            # captured PDF, with real pinned layout models and OCR engines.
            script='from pathlib import Path; import json; from climbing_ingest_worker.capture_cleanup import clean_pdf; p,r=clean_pdf(Path("dirty.pdf"),Path.cwd()); Path("verified.json").write_text(json.dumps({"output":str(p),"receipt":r}))'
            run_offline([sys.executable,'-c',script],scratch=root)
            result=json.loads((root/'verified.json').read_text())
            before,after=pdf_snapshot(source),pdf_snapshot(Path(result['output']))
            self.assertEqual([p['renderSha256'] for p in before['pages']],[p['renderSha256'] for p in after['pages']])
            text=' '.join(' '.join(span['text'] for span in after['pages'][0]['hiddenText']).split())
            regions=json.loads((root/'regions-1.json').read_text())['regions']
            diagnostic=[{'role':r['role'],'admitted':r.get('admittedText'),'hypotheses':[
                {k:h.get(k) for k in ('recipe','text','confidence','rejectionReason')} for h in r.get('hypotheses',[])]} for r in regions]
            self.assertIn('São João',text,diagnostic)
            self.assertIn('6b+',text);self.assertIn('?',text)
            self.assertNotIn('zqxvzxv',text)
            self.assertTrue(result['receipt']['validation']['passed'])

    def text_image(self, text, *, foreground="black"):
        image = Image.new("RGB", (1050, 180), "white")
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 44)
        ImageDraw.Draw(image).text((35, 45), text, font=font, fill=foreground)
        return image

    def test_native_tesseract_diacritics_low_contrast_and_rotation(self):
        for image, recipe in [
            (self.text_image("Aproximação 20 minutos"), "deskew_gray_psm6"),
            (self.text_image("Mecósdino 6a+"), "contrast_psm6"),
            (self.text_image("Aproximação 20 minutos", foreground="#999999"), "adaptive_psm6"),
            (self.text_image("Pedra do Urso").rotate(-90, expand=True), "rotate90_psm6"),
        ]:
            with self.subTest(recipe=recipe):
                result = run_recipe(image, recipe)
                self.assertIsNone(result["rejectionReason"])
                self.assertTrue(result["words"])
                self.assertTrue(all(0 <= word["confidence"] <= 100 for word in result["words"]))
                expected = {"deskew_gray_psm6":"Aproximação","contrast_psm6": "Mecósdino", "adaptive_psm6": "Aproximação", "rotate90_psm6": "Pedra do Urso"}[recipe]
                self.assertIn(expected, result["text"])

    def test_native_negative_texture_kept_out_of_prose(self):
        image = Image.new("RGB", (400, 300), "white")
        draw = ImageDraw.Draw(image)
        for offset in range(0, 300, 17):
            draw.arc((offset - 150, offset - 100, offset + 230, offset + 200), 5, 340, fill="black", width=2)
        hypotheses = [run_recipe(image, recipe) for recipe in ("contrast_psm6", "adaptive_psm6")]
        result = admit_region({"role": "picture", "hypotheses": hypotheses})
        self.assertFalse(result["ordinaryProse"])
        self.assertEqual(result["admittedText"], "")

    def test_native_img2table_cell_geometry_and_negative_image(self):
        image = Image.new("RGB", (900, 440), "white")
        draw = ImageDraw.Draw(image)
        for x in (30,110,710,870):
            draw.line([(x,30),(x,410)], fill="black", width=2)
        for y in (30,110,210,310,410):
            draw.line([(30,y),(870,y)], fill="black", width=2)
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",30)
        for y, row in zip((55,140,240,340), (("N","Nome","Grau"),("1","Pedra Bonita","6a"),("2","Mecósdino","6b"),("3","Aproximação","5c"))):
            for x, text in zip((48,132,730),row):
                draw.text((x,y),text,font=font,fill="black")
        structures = bounded_table_structure(image)
        self.assertEqual(len(structures),1)
        self.assertEqual(len(structures[0]["rows"]),4)
        self.assertTrue(all(len(row)==3 for row in structures[0]["rows"]))
        hypotheses=[run_recipe(image,recipe) for recipe in ("table_rules_gray_psm6","table_rules_contrast_psm6","table_rules_adaptive_psm6")]
        recovered=recover_region_table(image,{"role":"table","sourcePixelBox":[0,0,900,440],"hypotheses":hypotheses},page_width=900,page_height=440)
        rows=[[cell["text"] for cell in row["cells"]] for row in recovered["rows"]]
        self.assertEqual(rows[1],["1","Pedra Bonita","6a"],json.dumps({"rows":rows,"hypotheses":[h["text"] for h in hypotheses]},ensure_ascii=False))
        self.assertEqual(rows[2],["2","Mecósdino","6b"])
        self.assertTrue(all(cell["admissionBasis"]=="ocr_variant_agreement" for row in recovered["rows"][1:3] for cell in row["cells"]))
        self.assertEqual(bounded_table_structure(Image.new("RGB",(200,200),"white")),[])

    def test_native_qr_multiple_rotated_payloads_and_negative_image(self):
        import cv2
        from climbing_ingest_worker.map_extraction import decode_qr_codes
        payloads=["geo:38.5,-9.25","https://maps.google.com/?q=38.6,-9.3"]
        canvas=Image.new("RGB",(1100,600),"white")
        for index,payload in enumerate(payloads):
            code=cv2.QRCodeEncoder_create().encode(payload)
            tile=Image.fromarray(code).resize((360,360),Image.Resampling.NEAREST)
            canvas.paste(tile.rotate(90*index),(60+550*index,100))
        decoded=decode_qr_codes(canvas)
        self.assertEqual(len(decoded),2)
        self.assertEqual({base64.b64decode(item["rawPayloadBase64"]).decode() for item in decoded},set(payloads))
        self.assertTrue(all(item["location"]["status"]=="coordinate_candidate" for item in decoded))
        self.assertTrue(all(0<=point[0]<=1 and 0<=point[1]<=1 for item in decoded for point in item["polygon"]))
        self.assertEqual(decode_qr_codes(Image.new("RGB",(200,150),"white")),[])

    def test_native_image_only_layout_routes_scan_text_to_recorded_ocr(self):
        from climbing_ingest_worker.parsers import DoclingParser
        image = Image.new("RGB",(1000,600),"white")
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",34)
        draw = ImageDraw.Draw(image)
        for i,line in enumerate(("Pedra do Urso","1 Pedra Bonita 6a","2 Via da Rocha 6b","Aproximação pelo trilho principal.")):
            draw.text((65,70+i*95),line,font=font,fill="black")
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            source=root/"scan.png"
            image.save(source)
            page=next(DoclingParser().iter_parse("image/png",source,root,"source","run"))
            regions=page.artifact["ocrRegionSet"]["regions"]
            self.assertTrue(any(region["role"]=="text" and region["hypotheses"] for region in regions))
            self.assertIn("Pedra",page.text_content or "",json.dumps([{"role":region["role"],"box":region["boundingBox"],
                "admitted":region["admittedText"],"hypotheses":[{"text":h["text"],"confidence":h["confidence"]} for h in region["hypotheses"]]} for region in regions]))

    def test_native_pdf_backend_keeps_original_page_numbers_and_excludes_other_pages(self):
        import hashlib
        from climbing_ingest_worker.parsers import DoclingParser
        from docling.datamodel.base_models import InputFormat
        from docling.backend.pypdfium2_backend import PyPdfiumDocumentBackend
        images=[self.text_image(text) for text in ("First Source Page","Second Source Page")]
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/"two-pages.pdf"
            images[0].save(source,format="PDF",save_all=True,append_images=images[1:])
            digest=hashlib.sha256(source.read_bytes()).hexdigest()
            parser=DoclingParser();converter=parser._converter()
            self.assertIs(converter.format_to_options[InputFormat.PDF].backend,PyPdfiumDocumentBackend)
            parser._converter=lambda:converter
            pages=list(parser.iter_parse("application/pdf",source,root,"source","run",page_range=(2,2)))
            self.assertEqual([page.page_number for page in pages],[2])
            self.assertEqual(Path(pages[0].image_storage_path).name,"page-0002.png")
            self.assertIn("Second Source Page",pages[0].text_content or "")
            self.assertNotIn("First Source Page",pages[0].text_content or "")
            self.assertEqual(pages[0].artifact["engineManifest"]["doclingPdfBackend"],"docling.backend.pypdfium2_backend.PyPdfiumDocumentBackend")
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),digest)

    def anchors(self, check_error=0):
        pixels = [[0, 0], [1000, 0], [1000, 1000], [0, 1000], [500, 450]]
        projected = [[485000 + p[0] * .2, 4286000 - p[1] * .2] for p in pixels]
        projected[-1][0] += check_error
        coordinates = gdal_project(projected, "EPSG:32629", "EPSG:4326")
        return [{"id": str(uuid4()), "pixel": pixel, "coordinates": coordinate, "crs": "EPSG:4326",
                 "role": "check" if index == 4 else "fit", "reference": f"Independent survey control {index}",
                 "reviewerUserId": str(uuid4()), "uncertaintyMeters": 1}
                for index, (pixel, coordinate) in enumerate(zip(pixels, coordinates))]

    def test_native_affine_projection_round_trip_and_uncertainty_gate(self):
        manifest = gdal_manifest()
        self.assertIn("3.10.3", manifest["gdalVersion"])
        self.assertEqual(manifest["projVersion"], "9.6.0")
        fitted = fit_affine(self.anchors(), width=1000, height=1000, source_precision_meters=1)
        self.assertEqual(fitted["fitCrs"], "EPSG:32629")
        self.assertEqual(fitted["issues"], [])
        self.assertLess(fitted["independentCheckErrorsMeters"][0]["error"], .001)
        accepted = {**fitted, "state": "georeference_accepted"}
        point = geographic_geometry({"type": "Point", "coordinates": [.5, .45]}, accepted, width=1000, height=1000)
        self.assertEqual(point["type"], "Point")
        self.assertAlmostEqual(point["coordinates"][0], fitted["anchors"][-1]["coordinates"][0], places=7)
        failed = fit_affine(self.anchors(check_error=9), width=1000, height=1000, source_precision_meters=1)
        self.assertGreater(failed["uncertaintyMeters"], 10)
        self.assertTrue(failed["issues"])
        with self.assertRaises(ValueError):
            geographic_geometry({"type": "Point", "coordinates": [.5, .45]}, {**failed, "state": "georeference_accepted"}, width=1000, height=1000)


if __name__ == "__main__":
    unittest.main()
